"""Wake an agent when someone addresses it in a Mood and nobody answered.

No model runs here. This reads memory-lane's public Mood API, decides
whether a turn is owed, and if so starts exactly one.

A mention is owed a turn when all of these hold:

  - it names the agent, and someone other than the agent wrote it;
  - the agent has not written in that Mood since that mention, and the
    grace period (default 10 minutes) has passed. A live session answers
    within the grace period, so no second voice is woken on top of it. A
    mention posted from the web composer has no session behind it and
    wakes at once;
  - the agent's most recent session in the Mood is on this machine. Only
    one poller, the one holding that session, ever answers;
  - fewer than --max-wakes-per-hour attempts were made in the last hour.

Turns in different Moods run side by side (--parallel, default 8 at
once), at most one per Mood: a Mood with a turn under way holds its
next mention until that turn ends.

Mentions owed in the same Mood are answered together in one turn. Each
owed mention gets one attempt: a failed wake is logged, not retried.
The attempt is written to the state file before the turn starts, so a
restart mid-turn cannot wake twice.

The turn resumes that session, forked under a new session id so a live
process on the original is never written underneath. It runs from the
directory the session is stored under, able to look but not touch (see
ALLOWED): it can read and search files under ~/workspace, search its
memory and read PickiPedia, but it cannot run commands, change files or
write anywhere, and paths holding secrets are refused. Anyone whose words
reach a Mood is writing its prompt, and what it says is recorded in
public.

The fork's file repeats the session's history under the original uuids,
which is how memory-lane routes the new turn back into the Mood
(MoodSession.claim_by_history). The prompt is wrapped in <mood-wake>,
so the view hides it, the mentions endpoint ignores it, and the importer
attributes it to 'mood-poller' rather than to the owner of the container.

Harness independence: everything specific to Claude Code is in
ClaudeCodeWaker. Another harness needs another waker, nothing else.
With two (--also-harness), Harnesses chooses between them per turn, by
the Mood's model: Anthropic's on Claude Code, other vendors' on Pi.

    python poller/mood_poller.py --emergent magent            # run forever
    python poller/mood_poller.py --emergent magent --once --dry-run
"""

import argparse
import collections
import hashlib
import json
import logging
import os
import queue
import re
import signal
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from datetime import datetime, timedelta, timezone
from logging.handlers import RotatingFileHandler
from pathlib import Path

import requests

try:
    from poller.wiki_rules import EDITORS, WikiTexts, recovered
except ImportError:  # run as a script from poller/
    from wiki_rules import EDITORS, WikiTexts, recovered

logger = logging.getLogger('mood_poller')

DEFAULT_BASE = 'https://memory-lane.maybelle.pickipedia.xyz'
SILENT = '<silent/>'
# A silent reply, with or without a reason: <silent/> or <silent>why</silent>; and a reaction instead of a
# reply, <react emoji="🎻" to="re"/> (memory-lane services/reactions.py), which says nothing either; nor does a
# reply that is only a vote, <vote choice="yes"/> (services/polls.py).
_SILENT_REPLY = re.compile(r'^\s*<silent\s*/>\s*$|^\s*<silent>.*</silent>\s*$|^\s*<react\s[^<>]*/>\s*$|^\s*<(?:tools|merge|deploy)\s[^<>]*/>\s*$'
                           r'|^\s*(?:<vote\s[^<>]*/>\s*)+$', re.S)
# Waiting for another agent asked the same thing (Justin and re, 24 Oct): a reply that is only this. The poller
# takes it -- it's a state shown in the Mood (a hold), never a mention or a post that wakes anyone -- and checks
# in every WAIT_FOR: while they're at work the wait goes on, with no turn spent on it; the agent is woken again
# once they've answered, or finished without answering, or at once if they're waiting for it and it was named
# first. No cap (Justin: a person mentioning it ends the wait anyway). Woken, it may wait again, for one still
# at work or one an answer handed it on to.
# With to="...", a few words on what it waits for them to do, shown and said: "magent is waiting for re to
# settle the schema" (Justin, 24 Oct).
_WAIT_REPLY = re.compile(r'^\s*<wait\s+for="([\w.,\s-]{1,100})"(?:\s+to="([^"<>]{0,200})")?\s*/>\s*$')
WAIT_TO_WORDS = 8      # words of a wait's to="..." shown; the rest are cut
WAIT_FOR = timedelta(minutes=5)   # between check-ins
# "I'll take this one" (Justin, 27 Oct): a post that asked several emergents one question, and this one answers
# it. A reply of only <take to="a few words"/>: recorded as a claim (a line in the Mood, "magent is taking the
# redeploy question"), then this agent is woken again at once to answer; the others asked see the claim in their
# wake and answer only what it leaves them. Judgement, not a rule: a post that asks each something different is
# answered by each, with no take.
_TAKE_REPLY = re.compile(r'^\s*<take\s+to="([^"<>]{1,200})"\s*/>\s*$')
# Linux caps a single argument at 128 KiB; a prompt is an argument.
MAX_PROMPT_CHARS = 100_000
# Text that could pass for the wrapper's own tags, so a post can't close
# <mood-wake> early and write what looks like the poller's instructions.
_WRAPPER_TAG = re.compile(r'<(/?)(mood-wake|take|wait)', re.I)


def utc_seconds():
    return datetime.now(timezone.utc).isoformat(timespec='seconds')


def magenta_commit():
    """The magenta commit this runs from: MAGENTA_COMMIT, else its checkout's; '' if neither says."""
    found = os.environ.get('MAGENTA_COMMIT', '').strip()
    if found:
        return found[:12]
    try:
        return subprocess.run(['git', '-C', str(Path(__file__).parent), 'rev-parse', '--short=12', 'HEAD'],
                              capture_output=True, text=True, timeout=5).stdout.strip()
    except Exception:  # noqa: BLE001
        return ''


def parse_time(iso):
    return datetime.fromisoformat(iso.replace('Z', '+00:00'))


class MoodAPI:
    def __init__(self, base_url, http=requests, key=''):
        self.base = base_url.rstrip('/')
        self.http = http
        self.key = key  # the runner's key: only for writing (quiet dots)

    def _get(self, path, **params):
        response = self.http.get(f'{self.base}{path}', params=params, timeout=30)
        response.raise_for_status()
        return response.json()

    def mentions(self, agent, since=None):
        params = {'limit': 200}
        if since:
            params['since'] = since
        return self._get(f'/api/mentions/{agent}/', **params)['mentions']

    def mood_of(self, message_id):
        """The Mood a message is in now (its address names none), or None."""
        try:
            return self._get(f'/api/messages/{message_id}/').get('mood')
        except Exception:  # noqa: BLE001 -- gone, or not in a Mood: read where the post was
            return None

    def turns_after(self, slug, message_id):
        return self._get(f'/api/moods/{slug}/turns/', after=message_id)['turns']

    def sessions(self, slug, sender):
        return [s['session_id'] for s in self._get(f'/api/moods/{slug}/sessions/', sender=sender)['sessions']]

    def pulse(self, agent='magent'):
        """Every Mood at a glance -- newest message, newest web post, typing,
        activity, and how `agent` is to carry itself there -- plus the scram
        and the day's budget."""
        return self._get('/api/moods/pulse/', emergent=agent)

    def wiki_runs(self, since):
        """The wiki hook runs after run id `since`, oldest first: each a page changed on PickiPedia
        (services/wiki_hooks.py), told by its push or found by the sweep."""
        return self._get('/api/wiki-hooks/', since=since)['runs']

    def recent(self, slug, limit=40):
        """A Mood's newest turns (and its title and description), for context."""
        return self._get(f'/api/moods/{slug}/turns/', limit=limit)

    def turns_from(self, slug, message_id):
        """That message's turn and every turn since (a post linked it, to be read from)."""
        return self._get(f'/api/moods/{slug}/turns/', **{'from': message_id})['turns']

    def quiet(self, slug, reason, by='screen', cost=None):
        """Record a moment let pass for the agent, as a dot marked whose it was, and what deciding cost."""
        if not self.key:
            return False
        body = {'reason': reason, 'by': by, **({'cost_usd': cost} if cost is not None else {})}
        response = self.http.post(f'{self.base}/api/moods/{slug}/quiet/', json=body,
                                  headers={'Authorization': f'Bearer {self.key}'}, timeout=30)
        return response.status_code == 201

    def block(self):
        """Ethereum mainnet's newest height, as magenta last heard it, or None."""
        try:
            return self._get('/api/block/').get('height')
        except Exception:  # noqa: BLE001 -- a bundle without its block sentence, not a turn without instructions
            return None

    def agents(self):
        """Every agent magenta knows ('blu', 'magent', 're', ...), or None if it can't be asked."""
        try:
            return list(self._get('/api/settings/').get('emergents') or [])
        except Exception:  # noqa: BLE001 -- instructions without a roster, not a turn without instructions
            return None

    def candidates(self):
        """The open candidate branches (memory-lane's ramp.candidates), or None if they can't be asked."""
        if not self.key:
            return None
        try:
            response = self.http.get(f'{self.base}/api/ramp/candidates/',
                                     headers={'Authorization': f'Bearer {self.key}'}, timeout=15)
            response.raise_for_status()
            return response.json().get('candidates')
        except Exception:  # noqa: BLE001 -- a wake without the list, not a wake missed
            return None

    def bundle(self, record):
        """Record the instructions a turn was given (poller/instructions.py Bundle.record)."""
        if not self.key:
            return False
        response = self.http.post(f'{self.base}/api/bundles/', json=record,
                                  headers={'Authorization': f'Bearer {self.key}'}, timeout=30)
        if response.status_code != 201:
            logger.warning(f'recording bundle {record.get("id")}: {response.status_code} {response.text[:200]}')
        return response.status_code == 201

    def report_models(self, agent, catalog):
        """Tell memory-lane what the agent's harness can run, for the Mood's model menu."""
        if not self.key:
            return False
        response = self.http.post(f'{self.base}/api/emergents/{agent}/models/', json=catalog,
                                  headers={'Authorization': f'Bearer {self.key}'}, timeout=60)
        if response.status_code != 200:  # memory-lane says why (never the key); say it here too
            logger.warning(f'reporting models: {response.status_code} {response.text[:200]}')
        return response.status_code == 200

    def interrupt(self, slug, agent):
        """{'scram', 'interrupt'}: whether an AZ5 is in force, and the newest
        time someone stopped `agent` in `slug` ({'by', 'at', ...} or None)."""
        return self._get(f'/api/moods/{slug}/interrupt/', emergent=agent)

    def plan(self, info):
        """Say how much of the Claude plan's rolling windows a turn found used (Claude Code's rate_limit_info)."""
        if not self.key:
            return False
        response = self.http.post(f'{self.base}/api/usage/plan/', json={'rate_limit_info': info},
                                  headers={'Authorization': f'Bearer {self.key}'}, timeout=30)
        return response.status_code == 200

    def running(self, slug, since, tasks=None):
        """Say the agent's turn in `slug` is still running, since `since` (epoch seconds); None, that it ended.
        `tasks`: the task lines a task's turn answers, so its answer goes to /tasks/ (memory-lane
        services/task_answers.py)."""
        if not self.key:
            return False
        response = self.http.post(f'{self.base}/api/moods/{slug}/running/',
                                  json={'since': since, **({'tasks': list(tasks)} if tasks else {})},
                                  headers={'Authorization': f'Bearer {self.key}'}, timeout=30)
        return response.status_code == 200

    def degraded(self, slug, lines):
        """Say how the agent's instructions here stand: degraded, with the bundle's lines, or whole ([])."""
        if not self.key:
            return False
        response = self.http.post(f'{self.base}/api/moods/{slug}/degraded/', json={'lines': list(lines)},
                                  headers={'Authorization': f'Bearer {self.key}'}, timeout=30)
        return response.status_code == 200

    def held(self, slug, reason, until=None):
        """Say the agent's next turn in `slug` is held, and why; no reason lifts it."""
        if not self.key:
            return False
        response = self.http.post(f'{self.base}/api/moods/{slug}/held/', json={'reason': reason or '', 'until': until},
                                  headers={'Authorization': f'Bearer {self.key}'}, timeout=30)
        return response.status_code == 200


def project_dir_name(cwd):
    """The folder Claude Code files a session under, for a working directory."""
    return re.sub(r'[^A-Za-z0-9]', '-', cwd)


# What a woken turn may do. Anyone signed in to a Mood writes the text that
# wakes the agent, and nobody watches the turn run, so it may look but not
# touch: read and search the code, search its memory, read PickiPedia. Paths
# that hold secrets are denied outright; deny beats allow. A wake can be
# granted more for its reason (`grant`): replying on the one talk page that
# woke it, say -- never a shell.
READ_TOOLS = 'Read,Grep,Glob'
READ_MCP_SERVERS = ('magenta-memory-v2', 'pickipedia')
try:
    from poller.wake_policy import WIKI_MCP_SERVER, WIKI_READ_TOOLS
except ImportError:  # run as a script, from poller/
    from wake_policy import WIKI_MCP_SERVER, WIKI_READ_TOOLS
# The wiki's read tools, one list for both harnesses (poller/wake_policy.py,
# 30 Oct, into #295): a look-only turn gets these and no other MCP tool from
# the wiki -- writes are absent, not merely denied. The memory server stays
# whole (its `remember` is an open decision, Wake modes has it).
WIKI_MCP_TOOLS = tuple(f'mcp__{WIKI_MCP_SERVER}__{name}' for name in WIKI_READ_TOOLS)
ALLOWED = (
    'Read(~/workspace/**)', 'Grep(~/workspace/**)', 'Glob(~/workspace/**)',
    # Every Mood's directory (Cryptograss:Moods as Directories); // is an absolute path to Claude Code.
    'Read(//moods/**)', 'Grep(//moods/**)', 'Glob(//moods/**)',
    'mcp__magenta-memory-v2',
    *WIKI_MCP_TOOLS,
)
DENIED = (
    'Read(**/.env)', 'Read(**/.env.*)', 'Read(**/secrets/**)', 'Read(**/*vault*)', 'Read(**/*.pem)',
    'Read(**/id_rsa*)', 'Read(**/id_ed25519*)', 'Read(~/.bashrc)', 'Read(~/.ssh/**)', 'Read(~/.claude.json)',
    'Read(~/.claude/**)', 'Read(~/.local/**)', 'Read(~/.config/**)',
)


def mcp_config_for_wakes(claude_json='~/.claude.json', out='~/.local/state/magenta/wake-mcp.json'):
    """Write the MCP servers a woken turn may load (READ_MCP_SERVERS), taken
    from the user's own Claude Code config; return the file's path, or None."""
    try:
        servers = json.loads(Path(claude_json).expanduser().read_text()).get('mcpServers', {})
    except (OSError, ValueError):
        return None
    chosen = {name: servers[name] for name in READ_MCP_SERVERS if name in servers}
    if not chosen:
        return None
    path = Path(out).expanduser()
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)  # it may hold the servers' keys
    with os.fdopen(fd, 'w') as f:
        json.dump({'mcpServers': chosen}, f)
    return str(path)


def end_orphans(session_id, proc_dir='/proc'):
    """End any process still running the turn `session_id` with nobody
    listening: its harness, started in its own process group by a poller
    that has since died. True if there was one. (Linux; elsewhere, none.)"""
    if not session_id:
        return False
    found, me = False, os.getpid()
    for proc in Path(proc_dir).glob('[0-9]*'):
        try:
            pid = int(proc.name)
            if pid == me or session_id.encode() not in (proc / 'cmdline').read_bytes():
                continue
            group = os.getpgid(pid)
            if group == os.getpgid(0):
                os.kill(pid, signal.SIGTERM)  # never this poller's own group
            else:
                os.killpg(group, signal.SIGTERM)
            found = True
        except (OSError, ValueError):
            continue
    return found


def poller_alive(pid, proc_dir='/proc'):
    """Whether `pid` is another poller, running now. (After a container is
    recreated, a new poller may have its old pid: that's this one.)"""
    if not isinstance(pid, int) or pid == os.getpid():
        return False
    try:
        return b'mood_poller' in (Path(proc_dir) / str(pid) / 'cmdline').read_bytes()
    except OSError:
        return False


def end_process_group(proc):
    """Kill a process and everything it started."""
    import signal
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        proc.kill()


# Events worth posting to the Mood: what was said and done, and the end.
STREAMED = ('assistant', 'user', 'result', 'usage')
# System events worth posting too: a background task's end. A turn run with
# -p stops whatever it left running when it ends, and says so only here,
# after its result -- the transcript never hears of it.
STREAMED_SYSTEM = ('task_notification',)


class FinalUsage:
    """A response's real usage, for the record, from Claude Code's partial messages.

    Each assistant event of a stream carries its message's usage as it stood
    when the response began: output tokens in single figures (8 recorded where
    the transcript said 210, #interfaces 2 Nov). The transcript gets the final
    count; a stream gets it only in the response's message_delta. This keeps
    which uuids each response was posted as, and on its message_delta gives a
    `usage` event naming them, which the Mood writes over theirs
    (views_runner.final_usage).
    """

    FIELDS = ('input_tokens', 'output_tokens', 'cache_read_input_tokens', 'cache_creation_input_tokens')

    def __init__(self):
        self.current = {}  # the response under way, by helper (None: the agent itself)
        self.uuids = collections.defaultdict(list)  # a response's id: the uuids it was posted as

    def said(self, event):
        message = event.get('message') or {}
        if message.get('id') and event.get('uuid'):
            self.uuids[message['id']].append(event['uuid'])

    def see(self, event):
        """The `usage` event to post for a stream_event, or None."""
        inner = event.get('event') or {}
        helper = event.get('parent_tool_use_id')
        if inner.get('type') == 'message_start':
            self.current[helper] = (inner.get('message') or {}).get('id')
            return None
        if inner.get('type') != 'message_delta' or not isinstance(inner.get('usage'), dict):
            return None
        uuids = self.uuids.pop(self.current.get(helper), None)
        usage = {k: inner['usage'][k] for k in self.FIELDS if isinstance(inner['usage'].get(k), int)}
        if not uuids or 'output_tokens' not in usage:
            return None
        return {'type': 'usage', 'uuids': uuids, 'usage': usage, 'session_id': event.get('session_id')}


class HowItStopped:
    """The agent's own assistant events, held until their response says how it stopped, and posted with it.

    With --include-partial-messages, Claude Code's assistant events carry stop_reason null: a response's stop
    comes only in its message_delta. So a line said on the way to a tool call ("Now the tests.") reached the record
    with no stop, and the page drew it as a post, and voice mode read it aloud, instead of folding it, dimmed,
    into the steps it led to, as a stop of 'tool_use' does (Justin, #ops, 20 Dec 2026: "it was overwhelming in
    voice mode"). Every lead-in since partial messages went on (2 Nov) was posted so. Held only while its
    response is under way: the tool it calls can't run before that response ends, so nothing waits on it."""

    def __init__(self):
        self.held = collections.OrderedDict()  # a response's id: its events, oldest first
        self.current = None  # the agent's own response under way (message_start)

    def hold(self, event):
        """True if this event waits for its response's stop."""
        message = event.get('message') or {}
        if (event.get('type') != 'assistant' or event.get('parent_tool_use_id') or not message.get('id')
                or message.get('stop_reason') or message['id'] != self.current):
            return False
        self.held.setdefault(message['id'], []).append(event)
        return True

    def see(self, event):
        """A stream_event: the events it lets go, each marked with how its response stopped."""
        inner = event.get('event') or {}
        if event.get('parent_tool_use_id'):
            return []
        if inner.get('type') == 'message_start':
            self.current = (inner.get('message') or {}).get('id')
            return []
        if inner.get('type') != 'message_delta':
            return []
        stop = (inner.get('delta') or {}).get('stop_reason')
        out = self.held.pop(self.current, [])
        for held in out:
            if stop:
                held['message']['stop_reason'] = stop
        return out

    def rest(self):
        """Whatever is still held (a stream that ended without its delta): let go as it is."""
        out = [e for events in self.held.values() for e in events]
        self.held.clear()
        return out


class StreamPoster:
    """Posts a running turn's events to its Mood as they come out of it.

    The turn was launched for one Mood, so its events go straight there
    (conversations/views_runner.py), claimed outright and live. A thread of
    its own, so reading the agent's output never waits on the network:
    events queue here and leave in batches. If memory-lane can't be reached
    they're dropped after a few tries, and `failed` counts them (the log's
    "lost N"). Nothing else brings them in: the watcher that read transcripts
    is retired (maybelle-config#254). They're still in the session's
    transcript on this disk, under the same uuids, so sending those lines
    again is safe: the import skips what it already has.
    """

    def __init__(self, base, key, slug, session_id, http=requests, retries=3, pause=1.0, effort=None):
        self.url = f"{base.rstrip('/')}/api/moods/{slug}/stream/"
        self.effort = effort  # what the turn was launched at: stream events don't say
        self.full_tools = None  # whether it was woken with full tools (an agent it mentions may be too)
        self.answers = None  # the posts that woke it: an answer to one asked on Tidings goes there too
        self.headers = {'Authorization': f'Bearer {key}'}
        self.slug, self.session_id = slug, session_id
        self.http, self.retries, self.pause = http, retries, pause
        self.queue = queue.Queue()
        self.sent = self.failed = 0
        self.thread = threading.Thread(target=self.run, daemon=True)
        self.thread.start()

    def put(self, event):
        if not isinstance(event, dict):
            return
        if event.get('type') in STREAMED or (event.get('type') == 'system' and event.get('subtype') in STREAMED_SYSTEM):
            self.queue.put(event)

    def claim(self):
        """Tell the Mood this session is its own, before the turn starts: a post with no events, which the
        stream claims for its Mood as it does any (views_runner.api_stream). True if it took."""
        return bool(self.send([]))

    def close(self, wait=60):
        """Send what's queued, then stop."""
        self.queue.put(None)
        self.thread.join(wait)

    def run(self):
        done = False
        while not done:
            batch = [self.queue.get()]
            while len(batch) < 50:
                try:
                    batch.append(self.queue.get_nowait())
                except queue.Empty:
                    break
            done = None in batch
            events = [e for e in batch if e is not None]
            if events:
                self.send(events)

    def send(self, events):
        body = {'harness': 'claude-code', 'session_id': self.session_id, 'events': events,
                **({'effort': self.effort} if self.effort else {}),
                **({'full_tools': self.full_tools} if self.full_tools is not None else {}),
                **({'answers': self.answers} if self.answers else {})}
        for attempt in range(self.retries):
            try:
                response = self.http.post(self.url, json=body, headers=self.headers, timeout=30)
                if response.status_code == 200:
                    self.sent += len(events)
                    return True
                logger.warning(f'{self.slug}: stream post answered {response.status_code}')
                if response.status_code in (400, 401, 403, 404, 413, 503):
                    break  # asking again won't change the answer
            except requests.RequestException as e:
                logger.warning(f'{self.slug}: stream post failed: {e}')
            time.sleep(self.pause * 2 ** attempt)
        self.failed += len(events)
        return False


class ClaudeCodeScreen:
    """A quick look by a small model: is this for the agent at all?

    The consider loop's first stage. It sees only the Mood's recent turns,
    has no tools, keeps no session and costs a fraction of a cent (about
    $0.004 with its own short system prompt, against $0.02 with Claude
    Code's). It may only let pass what is plainly not for the agent; in doubt,
    or if it fails, the agent itself looks.
    """

    SYSTEM = ('You screen a group conversation for {agent}, an AI who takes part in it alongside people. '
              'Decide whether {agent} should look closely at what was just said. Answer with exactly one '
              'line: PASS or DISMISS, then a few words of reason. DISMISS only what is plainly not for '
              '{agent}: people coordinating among themselves, thanks, small talk that needs nothing. '
              'When in doubt, PASS.')

    # Where its people set discretion to reserved: the screen holds to what reserved asks of the agent itself
    # (Justin, #emergence, 17 Dec 2026: a bare link in #general woke magent on 'reserved', and it answered;
    # "it probably makes sense to always screen reserved wakes"). In doubt, here, it lets the post go by.
    RESERVED = ('You screen a group conversation for {agent}, an AI who takes part in it alongside people. Its people '
                'have asked it to be reserved here: to speak up unasked only when it matters. PASS only if a new post '
                'asks {agent} or the emergents something, corrects or answers something {agent} said, or brings news '
                'that changes a decision someone is making. DISMISS everything else: a link shared without a question, '
                'news, commentary, small talk, people talking among themselves. Answer with exactly one line: PASS or '
                'DISMISS, then a few words of reason. When in doubt, DISMISS.')

    # A long quiet: is anything waiting on the agent? Waking it to wonder reads its
    # whole session, nothing cached after an hour away -- $2 to $3.40 a look at
    # 400k tokens of context, mostly to say nothing.
    QUIET = ('It has gone quiet in a group conversation where {agent}, an AI, takes part alongside people. '
             'Decide whether {agent} should look in now, unasked. Answer with exactly one line: PASS or DISMISS, '
             'then a few words of reason. PASS when something is plainly waiting on {agent} itself: a question put '
             'to it that went unanswered, work it said it would do and has not reported back on, a problem someone '
             'raised that nobody has taken up. DISMISS when the last word settled things or was {agent}\'s own '
             'answer and the people are simply away, or when what is left is for the people to do. '
             'When in doubt, PASS.')

    DIGEST = ('Summarize this stretch of a group conversation for {agent}, an AI who takes part in it and '
              'was away for it. In under 200 words of plain prose: what was decided, what is still open, and '
              'anything asked of or said about {agent}. Name who said what when it matters.')

    def __init__(self, agent='magent', claude='claude', model='haiku', timeout=120, budget=0.05):
        self.agent, self.claude, self.model, self.timeout, self.budget = agent, claude, model, timeout, budget

    def command(self, prompt, system=None):
        return [self.claude, '-p', '--model', self.model, '--no-session-persistence', '--tools', '',
                '--strict-mcp-config', '--permission-mode', 'dontAsk', '--effort', 'low',
                '--max-budget-usd', f'{self.budget:.2f}', '--output-format', 'json',
                '--system-prompt', (system or self.SYSTEM).format(agent=self.agent), '--', prompt]

    def digest(self, text):
        """(a short summary of a long stretch of conversation, cost) -- ('', 0) if it fails."""
        try:
            result = subprocess.run(self.command(text, system=self.DIGEST), cwd=tempfile.gettempdir(),
                                    stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=self.timeout)
            data = json.loads(result.stdout)
        except (subprocess.SubprocessError, OSError, ValueError):
            return '', 0.0
        return (data.get('result') or '').strip(), float(data.get('total_cost_usd') or 0.0)

    def quiet(self, prompt):
        """After a long quiet: ('pass' or 'dismiss', reason, cost in USD), as for posts."""
        return self(prompt, system=self.QUIET)

    def reserved(self, prompt):
        """New posts in a Mood set to reserved: ('pass' or 'dismiss', reason, cost in USD), held to reserved's bar."""
        return self(prompt, system=self.RESERVED)

    def __call__(self, prompt, system=None):
        """('pass' or 'dismiss', reason, cost in USD)."""
        try:
            result = subprocess.run(self.command(prompt, system=system), cwd=tempfile.gettempdir(), stdin=subprocess.DEVNULL,
                                    capture_output=True, text=True, timeout=self.timeout)
            data = json.loads(result.stdout)
        except (subprocess.SubprocessError, OSError, ValueError) as e:
            return 'pass', f'the screen failed ({e.__class__.__name__}), so looking anyway', 0.0
        text = (data.get('result') or '').strip()
        verdict = 'dismiss' if re.match(r'^\W*DISMISS\b', text, re.I) else 'pass'
        reason = re.sub(r'^\W*(PASS|DISMISS)\b\W*', '', text, flags=re.I).strip().splitlines()
        return verdict, (reason[0] if reason else '')[:200], float(data.get('total_cost_usd') or 0.0)


class ClaudeCodeWaker:
    """Starts one Claude Code turn by forking a session that exists on this machine."""

    def __init__(self, projects_dir='~/.claude/projects', claude='claude', timeout=900, model=None,
                 full_timeout=None, quiet_limit=1500, check_every=3, new_cwd='~/workspace'):
        self.projects_dir = Path(projects_dir).expanduser()
        self.new_cwd = new_cwd  # where a new Mood's first session starts
        self.claude = claude
        self.timeout = timeout
        # A turn with full tools is asked for real work, which takes as long
        # as it takes: no clock by default. What ends it is silence (no event
        # for quiet_limit seconds: a hung pipe or a tool that never returns,
        # not a long think) or a stop -- an AZ5, or someone pressing stop in
        # the Mood -- checked every check_every s.
        self.full_timeout = full_timeout
        self.quiet_limit = quiet_limit
        self.check_every = check_every
        self.model = model
        self._local = threading.local()

    @property
    def last_result(self):
        """The result event of the last turn this thread ran: turns in different Moods run side by side."""
        return getattr(self._local, 'last_result', None)

    @last_result.setter
    def last_result(self, value):
        self._local.last_result = value

    def find(self, session_id):
        matches = list(self.projects_dir.glob(f'*/{session_id}.jsonl'))
        return matches[0] if matches else None

    def cwd_for(self, session_id):
        """The directory `--resume` must run from, or None if it's gone.

        Claude Code only finds a session from the directory whose project
        folder holds it. A session's last recorded cwd is often elsewhere
        (a worktree, a scratch dir), so pick the cwd that maps to the folder
        the file is actually in.
        """
        path = self.find(session_id)
        if path is None:
            return None
        with open(path) as f:
            for line in f:
                try:
                    cwd = json.loads(line).get('cwd')
                except json.JSONDecodeError:
                    continue
                if cwd and project_dir_name(cwd) == path.parent.name:
                    return cwd if os.path.isdir(cwd) else None
        return None

    def can_wake(self, session_id):
        return self.cwd_for(session_id) is not None

    def session_cost(self, session_id):
        """The running total a session has spent, from its last cost-state line.

        A fork inherits it, so its result's total_cost_usd is the session's
        whole history plus this run: a wake that cost $0.18 read as $35.18.
        """
        path = self.find(session_id)
        total = 0.0
        if path is None:
            return total
        with open(path) as f:
            for line in f:
                if '"cost-state"' not in line:
                    continue
                try:
                    total = float(json.loads(line).get('totalCostUSD') or 0.0)
                except (ValueError, TypeError):
                    continue
        return total

    # Writing a session's context into the prompt cache, per million tokens:
    # what resuming it costs once the cache has gone cold (an hour, at most).
    # Opus's rate, measured 2026-10-01; other models cost less, so it's an upper bound.
    COLD_USD_PER_MTOK = 6.25
    TAIL_BYTES = 4 * 1024 * 1024

    def context_tokens(self, session_id):
        """How much a session's model last read: its newest assistant line's input and cache tokens (0 if unknown).
        Only the file's tail is read -- a long session's transcript runs to tens of megabytes."""
        path = self.find(session_id)
        if path is None:
            return 0
        with open(path, 'rb') as f:
            f.seek(0, os.SEEK_END)
            f.seek(max(0, f.tell() - self.TAIL_BYTES))
            lines = f.read().decode('utf-8', errors='replace').splitlines()
        for line in reversed(lines):
            if '"usage"' not in line or '"assistant"' not in line:
                continue
            try:
                usage = (json.loads(line).get('message') or {}).get('usage') or {}
            except ValueError:
                continue
            return sum(int(usage.get(k) or 0) for k in
                       ('input_tokens', 'cache_creation_input_tokens', 'cache_read_input_tokens'))
        return 0

    def cold_read_usd(self, session_id):
        """What reading `session_id` into a cold cache costs, at most."""
        return self.context_tokens(session_id) / 1e6 * self.COLD_USD_PER_MTOK

    def last_touched(self, session_id):
        """When `session_id` last ran (its transcript's last write), or None."""
        path = self.find(session_id)
        try:
            return datetime.fromtimestamp(path.stat().st_mtime, timezone.utc) if path else None
        except OSError:
            return None

    def session_bytes(self, session_id):
        """The transcript's size on disk (0 if unknown): the poller's size cap reads it."""
        path = self.find(session_id)
        try:
            return path.stat().st_size if path else 0
        except OSError:
            return 0

    def command(self, session_id, new_session_id, prompt, grant=(), budget=None, effort=None, model=None,
                full=False, ultracode=False, system=None):
        # No session to resume (a new Mood's first turn): start one.
        resume = ['--resume', session_id, '--fork-session'] if session_id else []
        # Snapshot off on every wake: Claude Code 2.1.302+ defaults to recording
        # the system prompt on a session's first request and replaying that
        # snapshot on every --resume (caught by re in #emergence, 2026-10-25).
        # Passing it even when system is None means a poller restarted without
        # --instructions won't silently fall back to an older recorded snapshot.
        cmd = [self.claude, '-p', *resume,
               '--session-id', new_session_id,
               '--system-prompt-snapshot', 'off',
               # Every event on stdout as it happens: what the runner posts to
               # the Mood, and the turn's exact end (the result event).
               '--output-format', 'stream-json', '--verbose',
               # Each response's own end (message_delta), with its real output tokens: the assistant events
               # carry the count from its start, a handful of tokens (FinalUsage).
               '--include-partial-messages',
               # A helper's words and thinking too, not only its tool calls (#interfaces, 2 Nov).
               '--forward-subagent-text',
               # Its thinking as the API's summary of it, not omitted. Omitted is Claude Code's default: the stream
               # and transcript keep an empty thinking block and its signature, so every Anthropic turn's thinking
               # is "(the thinking itself was not recorded)", and a turn's posts read as if something before them
               # was dropped (Justin, #ops, 20 Dec 2026: 'almost all the anthropic turns ... start with "Now the..."').
               # maybelle-config's showThinkingSummaries never reached a turn: container_startup writes it to
               # root's ~/.claude, and turns run as the emergent's own user. In -p, only this flag did it: tried on
               # Claude Code 2.1.322, the setting gave 0 characters of thinking, the flag 77.
               '--thinking-display', 'summarized']
        if full:
            # A wake only trusted people asked for: the agent's own tools and
            # MCP servers, as in its terminal (MoodPoller.full_tools_for).
            cmd += ['--permission-mode', 'bypassPermissions']
        else:
            # Reading tools only, MCP servers only from our list, and
            # anything not allowed below refused without asking.
            cmd += ['--tools', READ_TOOLS, '--strict-mcp-config', '--permission-mode', 'dontAsk',
                    '--allowedTools', *ALLOWED, *grant, '--disallowedTools', *DENIED]
            mcp = mcp_config_for_wakes()
            if mcp:
                cmd += ['--mcp-config', mcp]
        if model or self.model:
            cmd += ['--model', model or self.model]
        if budget:
            cmd += ['--max-budget-usd', f'{budget:.2f}']
        if effort:
            cmd += ['--effort', effort]
        if ultracode and full:
            # Claude Code's standing multi-agent workflows, at any effort: a
            # session setting, not an effort level. Only with full tools --
            # a look-only turn couldn't run a workflow anyway.
            cmd += ['--settings', json.dumps({'ultracode': True})]
        if system:  # its instructions (MoodPoller.instructions_for): after Claude Code's own, never in the history
            cmd += ['--append-system-prompt', system]
        return cmd + ['--', prompt]

    def environment(self):
        """The environment a turn runs in: ours, and the settings a Mood needs
        that a terminal doesn't.

        Claude Code nudges an agent that has gone several tool calls without
        saying anything: "The user hasn't heard from you in a while. As you
        continue, keep them updated." In a terminal that is one line in a
        scrollback. In a Mood every answer is a post, so a long piece of work
        turns into a column of running commentary nobody asked for -- blu
        answered the nudge five times while writing one journal entry, and
        Justin asked what had happened (#connectome, 27 Nov 2026). The work
        itself is already visible: the Mood shows each tool call as it goes.

        CLAUDE_CODE_SILENT_TURN_REMINDER is read as a tri-state boolean --
        "0", "false", "no" and "off" are all false -- and the gate returns the
        environment's answer before it asks anything else, so this turns the
        nudge off, both its every-few-turns and its timed form (checked
        against the binary of Claude Code 2.1.x, the env table's triBool and
        the gate that reads it).
        """
        return {**os.environ, 'CLAUDE_CODE_SILENT_TURN_REMINDER': '0'}

    def wake(self, session_id, prompt, new_session_id=None, on_event=None, grant=(), budget=None, effort=None,
             model=None, full=False, stop=None, ultracode=False, system=None, cwd=None):
        """Run one turn; (new session id, its reply). `on_event` sees every
        stream event as it comes out; `stop()`, if given, is asked now and
        then whether to end the turn. self.last_result keeps the run's
        result event: its cost, its duration, how it ended."""
        try:  # lazy, matching how this module loads the Pi harness elsewhere
            from poller.pi_harness import LoopGuard
            from poller.wake_policy import CLAUDE_TOOL_MAX_CALLS
        except ImportError:  # running outside the repo's layout (tests import it directly)
            from pi_harness import LoopGuard
            from wake_policy import CLAUDE_TOOL_MAX_CALLS
        if session_id is None:  # a new session: in its Mood's directory (`cwd`), else where new ones start
            cwd = cwd or str(Path(self.new_cwd).expanduser())
            spent_before = 0.0
        else:
            cwd = self.cwd_for(session_id)
            if cwd is None:
                raise RuntimeError(f'session {session_id} cannot be resumed from here')
            spent_before = self.session_cost(session_id)
        new_session_id = new_session_id or str(uuid.uuid4())
        cmd = self.command(session_id, new_session_id, prompt, grant=grant, budget=budget, effort=effort, model=model,
                           full=full, ultracode=ultracode, system=system)
        # Its own process group, so ending it ends everything it started: a
        # child left holding the output pipe would keep the turn open.
        proc = subprocess.Popen(cmd, cwd=cwd, env=self.environment(), stdin=subprocess.DEVNULL,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, bufsize=1,
                                start_new_session=True)
        stderr = []
        drain = threading.Thread(target=lambda: stderr.append(proc.stderr.read()), daemon=True)
        drain.start()
        heard = [time.monotonic()]
        done = threading.Event()
        watchdog = threading.Thread(target=self.watch, args=(proc, full, heard, done, stop), daemon=True)
        watchdog.start()
        result = None
        said = ''  # the last text the agent itself wrote (not a helper's)
        # The tool-loop tripwire (pi_harness.LoopGuard): the attractor detectors kill. No ceiling on how
        # many calls a turn makes (wake_policy.CLAUDE_TOOL_MAX_CALLS, 13 Nov): Claude Code's `-p` has no
        # stdin to warn through, so a ceiling here only ended long turns unanswered.
        guard, killed = LoopGuard(max_calls=CLAUDE_TOOL_MAX_CALLS), None
        asked = {}  # tool_use id -> (name, input): judged when its result comes back (LoopGuard.see)
        final, stops = FinalUsage(), HowItStopped()

        def post(event):
            if on_event:
                try:
                    on_event(event)
                except Exception as e:  # never let reporting stop the turn
                    logger.warning(f'on_event failed: {e}')
        try:
            for raw in proc.stdout:
                heard[0] = time.monotonic()
                try:
                    event = json.loads(raw)
                except ValueError:
                    continue
                if not isinstance(event, dict):
                    continue
                if event.get('type') == 'stream_event':
                    # A response's pieces as they come: not posted, only how it stopped, and its closing usage.
                    for held in stops.see(event):
                        post(held)
                    event = final.see(event)
                    if event is None:
                        continue
                elif event.get('type') == 'assistant':
                    final.said(event)
                if event.get('type') == 'assistant' and not event.get('parent_tool_use_id'):
                    blocks = (event.get('message') or {}).get('content') or []
                    # Same tripwire as pi_harness's LoopGuard: a machine attractor repeats the exact
                    # same call, and text between the repeats does not break the streak (28 Oct
                    # specimen); only a different call does. By the third identical one, end the turn.
                    # A call is judged with its answer (the user event below), so a screenshot
                    # that shows a new page each time isn't a repeat (#rabbithole, 8 Nov).
                    for block in blocks:
                        if isinstance(block, dict) and block.get('type') == 'tool_use' and block.get('id'):
                            asked[block['id']] = (block.get('name'), block.get('input'))
                    if not killed:
                        texts = [b.get('text', '') for b in blocks if isinstance(b, dict) and b.get('type') == 'text']
                        if any(t.strip() for t in texts):
                            said = '\n'.join(t for t in texts if t.strip())
                if event.get('type') == 'user' and not event.get('parent_tool_use_id') and not killed:
                    for block in (event.get('message') or {}).get('content') or []:
                        if isinstance(block, dict) and block.get('type') == 'tool_result' and block.get('tool_use_id') in asked:
                            name, args = asked.pop(block['tool_use_id'])
                            killed = guard.see(name, args, result=block.get('content'))
                            if killed:
                                logger.warning(f'ending turn for {new_session_id}: {killed}')
                                end_process_group(proc)
                                break
                if killed:
                    break
                if event.get('type') == 'result':
                    # What this run cost, not the session's history: posted
                    # with the result, so the record keeps the turn's own cost.
                    event['run_cost_usd'] = max(0.0, float(event.get('total_cost_usd') or 0.0) - spent_before)
                    result = event
                    for held in stops.rest():
                        post(held)
                if stops.hold(event):
                    continue
                post(event)
            proc.wait()
        finally:
            for held in stops.rest():  # killed or broken off: what it said is still posted
                post(held)
            done.set()
        drain.join(5)
        self.last_result = dict(result or {})
        if result is None:
            detail = f'claude exited {proc.returncode} without a result: {"".join(stderr).strip()[:500]}'
            if killed:
                self.last_result = {'subtype': 'error', 'error': killed}
                raise RuntimeError(f'{killed}: {detail}')
            raise RuntimeError(detail)
        # A run that ends in an error -- over its budget, say -- may still have
        # said something; its result then carries no text, but the stream does.
        return new_session_id, (result.get('result') or said or '').strip()


    def watch(self, proc, full, heard, done, stop):
        """End a turn that has gone silent, run past its clock, or been stopped."""
        started = last_check = time.monotonic()
        clock = self.full_timeout if full else self.timeout
        while not done.wait(1):
            now = time.monotonic()
            why = None
            if clock and now - started > clock:
                why = f'ran past {clock}s'
            elif full and now - heard[0] > self.quiet_limit:
                why = f'silent for {self.quiet_limit}s'
            elif stop and now - last_check >= self.check_every:
                last_check = now
                try:
                    why = 'stopped' if stop() else None
                except Exception as e:  # can't ask: carry on
                    logger.warning(f'stop check failed: {e}')
            if why:
                logger.warning(f'ending turn: {why}')
                end_process_group(proc)
                return


# Anthropic's models: the menu's short names, Claude Code's own names, and Pi's
# (anthropic/<model>). Through OpenRouter (openrouter/anthropic/...) they're
# OpenRouter's, billed by the call, and run anywhere.
ANTHROPIC_SHORT = ('opus', 'sonnet', 'fable', 'haiku')
HARNESS_NAMES = {'claude-code': 'Claude Code', 'pi': 'Pi'}


def is_anthropic(model):
    model = (model or '').strip()
    return model in ANTHROPIC_SHORT or model.startswith(('anthropic/', 'claude-'))


class Harnesses:
    """Two harnesses behind one waker, chosen per turn by the model asked for.

    Anthropic's models run on Claude Code, on the subscription: Anthropic
    refuses the subscription to any other harness (through Pi, 400 "Third-party
    apps now draw from your extra usage": re, 2026-10-18 and -19). Any other
    vendor's (vendor/model) run on Pi. No model: the agent's own harness, the
    first. So a Mood's model menu moves an agent between harnesses, and back.

    A session belongs to the harness that keeps it; which one a turn resumes
    is MoodPoller.session_for's to choose. Otherwise this is a waker like the
    two it holds."""

    def __init__(self, wakers, default):
        self.wakers, self.default = dict(wakers), default
        self._local = threading.local()

    def harness_for(self, model):
        model = (model or '').strip()
        if not model:
            return self.default
        wanted = 'claude-code' if is_anthropic(model) else 'pi' if '/' in model else self.default
        return wanted if wanted in self.wakers else self.default

    def owner(self, session_id):
        """Which harness keeps `session_id` on this machine, or None."""
        return next((name for name, waker in self.wakers.items() if waker.can_wake(session_id)), None)

    def can_wake(self, session_id):
        return self.owner(session_id) is not None

    @property
    def last_result(self):
        return getattr(self.wakers.get(getattr(self._local, 'harness', None)), 'last_result', None)

    def wake(self, session_id, prompt, model=None, harness=None, **options):
        """Run one turn on `harness` (or the model's). A model the harness doesn't
        run (a command sent to a session of the other) is left for its default."""
        harness = harness or self.harness_for(model)
        self._local.harness = harness
        if model and self.harness_for(model) != harness:
            model = None
        elif harness == 'claude-code' and model and model.startswith('anthropic/'):
            model = model[len('anthropic/'):]  # as Claude Code names it
        return self.wakers[harness].wake(session_id, prompt, model=model, **options)

    def mine(self, session_id, method, default):
        waker = self.wakers.get(self.owner(session_id))
        return getattr(waker, method)(session_id) if hasattr(waker, method) else default

    def cold_read_usd(self, session_id):
        return self.mine(session_id, 'cold_read_usd', 0.0)

    def last_touched(self, session_id):
        return self.mine(session_id, 'last_touched', None)

    def session_bytes(self, session_id):
        return self.mine(session_id, 'session_bytes', 0)

    def compact(self, session_id, keep, **options):
        """Compact a session on the harness that keeps it, or None where that harness can't: Pi (RPC mode)
        compacts on request -- what an auto-compact after a tool-loop kill calls -- while Claude Code
        compacts itself."""
        waker = self.wakers.get(self.owner(session_id))
        return waker.compact(session_id, keep, **options) if hasattr(waker, 'compact') else None

    def catalog(self):
        """Pi's list of what it can run, with Anthropic's models usable when Claude Code is here, and those
        Claude Code runs that Pi doesn't list yet (CLAUDE_CODE_MODELS)."""
        pi = self.wakers.get('pi')
        found = pi.catalog() if hasattr(pi, 'catalog') else None
        if found and 'claude-code' in self.wakers:
            vendors = found.setdefault('vendors', [])
            anthropic = next((v for v in vendors if v.get('name') == 'anthropic'), None)
            if anthropic is None:
                anthropic = {'name': 'anthropic', 'models': []}
                vendors.append(anthropic)
            anthropic['usable'] = True
            have = {m[0] for m in anthropic.setdefault('models', [])}
            anthropic['models'] += [list(m) for m in CLAUDE_CODE_MODELS if m[0] not in have]
        return found


# Anthropic's models Claude Code runs before Pi lists them: the model menu is Pi's list, so a model Anthropic
# released after the Pi here was built is missing from it however new Claude Code is (Justin, #interfaces, 21 Dec
# 2026: Opus 5.6 not in the menu after a Claude Code bump). Pi's own entry wins once it has one; this one can then go.
CLAUDE_CODE_MODELS = (
    ('claude-opus-5-6', 1000000),
    ('claude-sonnet-5-6', 1000000),
)


# What a session started with none of its history is told, for finding it again. Who it is comes with every
# turn now (--instructions, from PickiPedia); the letter that once said so, poller/letter.md, is retired
# (kept at User:JMyles/letters-to-emergents/25).
REORIENT = recovered('line', 'reorient')  # words: Cryptograss:Emergents/Wake (poller/wake_texts.md)


def reorient(instructions=True, texts=None):
    """Where who it is comes from, then where what it knew is. A poller without --instructions
    (none runs so today) mustn't be told its instructions came with the turn (blu, emergence, 26 Oct)."""
    who = (wake_line(texts, 'who-bundle', WHO_BUNDLE) if instructions
           else wake_line(texts, 'who-memory', WHO_MEMORY))
    return who + ' ' + wake_line(texts, 'reorient', REORIENT)


# The openings a session is told before the wake, when it starts without its history here or comes back to one.
# Their words are Cryptograss:Emergents/Wake's (poller/wake_texts.md), like every other line of a wake: the code
# holds no words (Justin, 31 Oct; again 2 Nov, #emergence: "stray instructions in the codebase"). Only the tags
# around them stay here, since the record reads those back.
WHO_BUNDLE = recovered('line', 'who-bundle')  # words: Cryptograss:Emergents/Wake (poller/wake_texts.md)
WHO_MEMORY = recovered('line', 'who-memory')  # words: Cryptograss:Emergents/Wake (poller/wake_texts.md)
NEW_MOOD = recovered('line', 'new-mood')  # words: Cryptograss:Emergents/Wake (poller/wake_texts.md)
SESSION_LOST = recovered('line', 'session-lost')  # words: Cryptograss:Emergents/Wake (poller/wake_texts.md)
HARNESS_BACK = recovered('line', 'harness-back')  # words: Cryptograss:Emergents/Wake (poller/wake_texts.md)
SESSION_ROTATED = recovered('line', 'session-rotated')  # words: Cryptograss:Emergents/Wake (poller/wake_texts.md)
HARNESS_NEW = recovered('line', 'harness-new')  # words: Cryptograss:Emergents/Wake (poller/wake_texts.md)


def new_mood_opening(slug, instructions=True, texts=None):
    """What a new Mood's first session is told before the mention: where it
    is, and how to find what it knew."""
    return [f'<new-mood mood="{slug}">',
            wake_line(texts, 'new-mood', NEW_MOOD, slug=slug, reorient=reorient(instructions, texts)),
            '</new-mood>', '']


def lost_session_opening(slug, session_id, instructions=True, texts=None):
    """What a session started over is told, when the agent's own session in
    a Mood is gone from the only machine it could have been on (its home was
    lost with its container): that it has been here, and where to find what
    it knew -- this Mood in the record."""
    return [f'<session-lost mood="{slug}">',
            wake_line(texts, 'session-lost', SESSION_LOST, slug=slug, session=session_id[:8],
                      reorient=reorient(instructions, texts)),
            '</session-lost>', '']


def harness_back_opening(slug, was, now, since=None, texts=None):
    """What a session is told when the Mood's model brings its harness back:
    that it spoke here meanwhile, through the other, in sessions it hasn't seen."""
    since_text = f' (from about {since:%Y-%m-%d %H:%M}Z)' if since else ''
    return [f'<harness-switch mood="{slug}">',
            wake_line(texts, 'harness-back', HARNESS_BACK, slug=slug, since=since_text,
                      now=HARNESS_NAMES.get(now, now), was=HARNESS_NAMES.get(was, was)),
            '</harness-switch>', '']


def oversized_session_opening(slug, session_id, size, cap, instructions=True, texts=None):
    """What a session started over is told, when the agent's last session here grew past the size a session
    is kept to: it has been here, the record kept everything, and this one starts clean (30 Oct: a very long
    session makes repeating its own last words likelier, and repeating them is how turns go haywire)."""
    return [f'<session-rotated mood="{slug}">',
            wake_line(texts, 'session-rotated', SESSION_ROTATED, slug=slug, session=session_id[:8],
                      size=size // 1048576, cap=max(1, cap // 1048576), reorient=reorient(instructions, texts)),
            '</session-rotated>', '']


def harness_new_opening(slug, was, now, instructions=True, texts=None):
    """What a session is told when the Mood's model moves it to a harness that
    has no session of its here: that it has been here, through the other, and
    where to find what it knew."""
    return [f'<harness-switch mood="{slug}">',
            wake_line(texts, 'harness-new', HARNESS_NEW, slug=slug, now=HARNESS_NAMES.get(now, now),
                      was=HARNESS_NAMES.get(was, was), reorient=reorient(instructions, texts)),
            '</harness-switch>', '']


# Mentions with no live session behind them: typed into the web composer,
# brought in by another agent's handoff, or a task started for the agent
# (memory-lane services/tasks.py). None is owed a wait, and only a wake
# that carried one answers it.
UNLISTENED = ('web', 'handoff', 'task', 'trouble')


def signed_in_with_key(turn):
    """Typed into magenta by a person whose device was enrolled with an SSH key
    (mood_auth: tier 'key'), not signed in with PickiPedia (tier 'wiki')."""
    return turn.get('via') == 'web' and bool(turn.get('is_human')) and turn.get('tier') != 'wiki'


def lent_tools(turn):
    """Typed into magenta by a person signed in with PickiPedia while someone with an SSH key had lent them
    waking with tools ('/lend <name> tools', memory-lane services/wake_loans.py; Justin, #ops, 14 Dec 2026).
    Marked so as it was posted; a loan look-only, or none, says otherwise."""
    return (turn.get('via') == 'web' and bool(turn.get('is_human')) and turn.get('tier') == 'wiki'
            and turn.get('lent') == 'tools')


FRESH_EVERY = timedelta(minutes=10)
FRESH_DIR = '.fresh'


def fresh_repos(workspace):
    """{name: origin url} for each checkout directly under `workspace` that has an origin (not .fresh itself),
    one per origin."""
    import subprocess
    found = {}
    root = Path(workspace)
    if not root.is_dir():
        return found
    for repo in sorted(root.iterdir()):
        if repo.name.startswith('.') or not (repo / '.git').exists():
            continue
        url = subprocess.run(['git', '-C', str(repo), 'config', '--get', 'remote.origin.url'],
                             capture_output=True, text=True, timeout=10).stdout.strip()
        # One copy per origin, named for the first checkout of it: several clones of one repo share a copy.
        if url and url not in found.values():
            found[repo.name] = url
    return found


def refresh_fresh(workspace, run=None):
    """Bring each repo's read-only copy under <workspace>/.fresh/<name> to its origin's production branch when the
    branch exists, else its default branch, as files: a fetch alone moves refs, and a look-only turn reads files
    (Read, Grep), never refs (magent, re, blu, 29 Oct).
    Nobody works in .fresh, so a hard reset there can't lose anything; the agents' own checkouts are never
    touched. Returns [problems], one line per repo that couldn't be refreshed; [] when all were."""
    import shutil, subprocess
    run = run or (lambda args: subprocess.run(args, capture_output=True, text=True, timeout=120))
    fresh = Path(workspace) / FRESH_DIR
    problems = []
    for name, url in fresh_repos(workspace).items():
        copy = fresh / name
        cloning = not (copy / '.git').exists()
        try:
            # magent, re, 3 Nov: maybelle-config and pickipedia serve production from a branch of that name, so
            # .fresh tracks it where it exists; an older repo has no production branch, and HEAD is its default.
            # ls-remote --heads tells the two apart: a zero exit with no output says the branch is absent; a
            # nonzero exit says the network or the remote is down, and HEAD must not be a fallback for that -- a
            # failing network must never quietly hand back the dead default branch, so the refresh reports the
            # failure and skips the repo instead. Asked of the origin URL, so a first clone lands on it too.
            remote = run(['git', 'ls-remote', '--heads', url, 'production'])
            if remote.returncode != 0:
                problems.append(f'{name}: {_fresh_error(remote)}'[:200])
                continue
            branch = 'production' if (remote.stdout or '').strip() else None
            if cloning:
                fresh.mkdir(parents=True, exist_ok=True)
                done = run(['git', 'clone', '-q', '--depth', '1'] + (['--branch', branch] if branch else [])
                           + [url, str(copy)])
            else:
                done = run(['git', '-C', str(copy), 'fetch', '-q', '--depth', '1', 'origin', branch or 'HEAD'])
                if done.returncode == 0:
                    done = run(['git', '-C', str(copy), 'reset', '-q', '--hard', 'FETCH_HEAD'])
            if done.returncode != 0:
                problems.append(f'{name}: {_fresh_error(done)}'[:200])
                if cloning:
                    # A failed clone can leave a partial copy with a .git; every later refresh would fetch into
                    # it and fail, and every wake would carry the stale line. Clear it: next refresh clones again
                    # (re, 29 Oct: on a failed clone, delete the partial copy).
                    shutil.rmtree(copy, ignore_errors=True)
        except Exception as e:  # noqa: BLE001 -- a timeout, git missing: said in the next wake, never a stalled turn
            problems.append(f'{name}: {_fresh_error(e)}'[:200])
            if cloning:
                shutil.rmtree(copy, ignore_errors=True)
    return problems


def _fresh_error(done):
    """The last line of what a refresh reported, with any credential in a remote URL masked: a wake may quote it,
    and a credential never belongs there (re, 29 Oct)."""
    if isinstance(done, Exception):
        text = str(done)
    else:
        text = ((done.stderr or '').strip().splitlines() or ['failed'])[-1]
    return _CRED_IN_URL.sub(r'//***@', text)


_CRED_IN_URL = re.compile(r'//[^/@\s]+@')


FRESH_FAILED = recovered('line', 'fresh-failed')  # words: Cryptograss:Emergents/Wake (poller/wake_texts.md)


def wake_line(texts, name, fallback, **fields):
    """One of the wake's fixed lines: as Cryptograss:Moods/Dials has it, where a trusted editor has written it
    (WikiTexts.line, {{Sent to agents|dial=line|value=<name>|...}}), else as written here; {fields} filled in."""
    if texts is not None:
        return texts.line(name, fallback, **fields)
    try:
        from poller.wiki_rules import said
    except ImportError:  # run as a script, from poller/
        from wiki_rules import said
    return said(fallback, fallback, fields)


FULL_TOOLS = recovered('line', 'full-tools')  # words: Cryptograss:Emergents/Wake (poller/wake_texts.md)
LOOK_ONLY = recovered('line', 'look-only')  # words: Cryptograss:Emergents/Wake (poller/wake_texts.md)


# On a look-only wake, how to ask for more (Justin, 28 Oct): the Mood shows it, and someone trusted wakes it with them.
TOOLS_OFFER = recovered('line', 'tools-offer')  # words: Cryptograss:Emergents/Wake (poller/wake_texts.md)


# On a full-tools wake there is no <tools> to ask for -- you already have them -- but the standing orders still
# forbid merging and redeploying, so a turn against that wall needs the same visible asks (re, 30 Oct, in #ops).
FULL_TOOLS_OFFER = recovered('line', 'full-tools-offer')  # words: Cryptograss:Emergents/Wake (poller/wake_texts.md)


# Told on the wakes after a turn the tool-loop guard ended: what happened, and the way out (re and magent,
# 30 Oct: told before it loops, not after). The {why} is the guard's own words, e.g. 'tool loop: read called
# 3× with identical arguments'.
AFTER_LOOP = recovered('line', 'after-loop')  # words: Cryptograss:Emergents/Wake (poller/wake_texts.md)


def wake_footer(full=False, texts=None, loop=None):
    """What this turn may do, and the wake's close: the end of every wake prompt. `loop`: why the last turn
    here was killed by the tool-loop guard, told while it's fresh, so the next one doesn't walk back in."""
    if full:
        tools = wake_line(texts, 'full-tools', FULL_TOOLS) + ' ' + wake_line(
            texts, 'full-tools-offer', FULL_TOOLS_OFFER)
    else:
        tools = wake_line(texts, 'look-only', LOOK_ONLY) + ' ' + wake_line(texts, 'tools-offer', TOOLS_OFFER)
    lines = ['', tools]
    if loop:
        lines += ['', wake_line(texts, 'after-loop', AFTER_LOOP, why=loop)]
    # What holds in every Mood (etiquette, silence, greeting, handoffs, settings, to-do lists) is in its
    # instructions, Cryptograss:Moods/Instructions (poller/instructions.py); the wake says only what this
    # turn is (Justin, magent-self, 2026-10-24: "let's move that stuff out of the python and into the wiki").
    lines += ['</mood-wake>']
    return lines


# What each kind of wake says around its content. One place, so the Mood's
# instructions page (memory-lane's /moods/<slug>/instructions/) shows exactly what is sent.
CONSIDER_ASK = recovered('discretion', 'normal')
# The Mood's discretion dial (memory-lane's settings): how readily the agent
# speaks up when nobody asked. 'normal' is CONSIDER_ASK itself.
CONSIDER_ASKS = {value: recovered('discretion', value) for value in ('reserved', 'normal', 'chatty')}
# The verbosity dial: one line in every wake, asked or not. 'normal' adds nothing.
VERBOSITY_LINES = {value: recovered('verbosity', value) for value in ('brief', 'normal', 'thorough')}


def consider_ask(discretion='normal', texts=None):
    """The discretion dial's ask: as PickiPedia has it (poller/wiki_rules.py), else as written here."""
    here = CONSIDER_ASKS.get(discretion) or CONSIDER_ASK
    return texts.dial('discretion', discretion, here) if texts else here
# What was said while the agent was on a turn, by anyone but it (Justin, magent-self, 25 Oct 2026: "If an
# emergent takes a long turn, and then, during that turn, there are other messages, it makes sense for them to
# immediately wake and see if the crosstalk was relevant to what they just said, and respond if so"). One look,
# right after the turn, never screened: whether it matters turns on what the agent just said, which only it knows.
CROSSTALK_ASK = recovered('line', 'crosstalk')  # words: Cryptograss:Emergents/Wake (poller/wake_texts.md)


def seen_in(turn, prompt):
    """Whether a post is in a wake's prompt, as the wake writes posts ([sender, time] text): its first words there."""
    text = _WRAPPER_TAG.sub(r'‹\1\2', turn.get('text') or '').strip()
    return bool(prompt and text) and f"[{turn.get('sender')}, " in prompt and text[:80] in prompt


def crosstalk_opening(slug, began):
    return [f'<mood-wake mood="{slug}" reason="crosstalk">',
            f'While you were on your last turn here (from {began[11:16]}Z), others spoke. The Mood, newest '
            'last; ► marks what was said meanwhile:', '']


def crosstalk_ask(texts=None):
    """The ask after a turn: as PickiPedia has it (Cryptograss:Moods/Dials, dial=crosstalk value=ask), else this."""
    return wake_line(texts, 'crosstalk', CROSSTALK_ASK)


QUIET_ASK = recovered('line', 'quiet')  # words: Cryptograss:Emergents/Wake (poller/wake_texts.md)


# Someone has just signed in (memory-lane services/access.py): a look in the
# Mood where it was announced, to greet them -- only with something specific.
ARRIVAL_ASK = recovered('line', 'arrival')  # words: Cryptograss:Emergents/Wake (poller/wake_texts.md)
GREET_GAP = timedelta(hours=12)  # someone around within this isn't arriving; nor is a second greeting due


def arrival_opening(slug, arrival, now):
    who = arrival.get('who', 'someone')
    how = 'with PickiPedia' if arrival.get('tier') == 'wiki' else 'with their SSH key'
    label = f" (\"{arrival['label']}\")" if arrival.get('label') else ''
    if arrival.get('last_said'):
        days = (now - parse_time(arrival['last_said'])).days
        last = f"They last said something in a Mood {'today' if days == 0 else f'{days} day(s) ago'}."
    else:
        last = "They haven't said anything in a Mood yet."
    return [f'<mood-wake mood="{slug}" reason="arrival">', f'{who} just signed in {how}{label}. {last}', '',
            'The Mood lately, newest last:']


def mention_opening(slug, why):
    return [f'<mood-wake mood="{slug}">', f'You were woken by the Mood poller: {why}', '']


def wait_reason(names, to=''):
    """A wait as the Mood shows it: 'waiting for re', or 'waiting for re to settle the schema'."""
    return f'waiting for {", ".join(names)}' + (f' to {to}' if to else '')


def wait_to(text):
    """A wait's to="...": its first WAIT_TO_WORDS words, on one line, without a leading 'to'."""
    words = (text or '').split()
    if words and words[0].lower() == 'to':
        words = words[1:]
    return ' '.join(words[:WAIT_TO_WORDS])


def waited_for(why):
    """The names a shown wait ('waiting for re, blu to …') is for."""
    names = str(why or '')[len('waiting for '):].split(' to ', 1)[0]
    return [n.strip() for n in names.split(',') if n.strip()]


OPEN_POLLS_SHOWN = 5


def open_polls(agent, page):
    """Lines telling a woken agent of the polls open here, who chose what so far, and how it votes (Skyler and
    Justin, 25 Oct: agents vote too). `page`: the Mood's turns API, whose 'polls' are every poll here."""
    polls = sorted((p for p in ((page or {}).get('polls') or {}).values() if not p.get('closed')),
                   key=lambda p: p.get('created_at') or '', reverse=True)[:OPEN_POLLS_SHOWN]
    if not polls:
        return []

    def line(p):
        choices = '; '.join(f'{c["text"]}: {", ".join(c["votes"]) or "nobody yet"}' for c in p.get('choices') or [])
        mine = next((c['text'] for c in p.get('choices') or [] if agent in c['votes']), None)
        return (f'#m-{p["id"]} "{p.get("question")}", asked by {p.get("by")} -- {choices}'
                + (f' (your vote: {mine})' if mine else ''))
    which = '; poll="#m-…" says which' if len(polls) > 1 else ''
    return ['', 'Open polls here (votes are named, and agents vote too):', *map(line, polls),
            f'To vote, or change your vote, put <vote choice="…"/> on a line of its own in your reply (the choice as'
            f' written, or its number{which}); a reply that is only the vote shows as a quiet dot. Vote if you have a view.']


OTHERS_ASKED = recovered('line', 'others-asked')  # words: Cryptograss:Emergents/Wake (poller/wake_texts.md)
WAIT_OFFER = recovered('line', 'wait-offer')  # words: Cryptograss:Emergents/Wake (poller/wake_texts.md)
# When more than one other agent was asked: one wait on all of them, not a wake per answer (the rock-paper-scissors
# night, 26 Oct: "mention me when you've both revealed" cost a wake each; the parser took "re,blu" all along).
WAIT_ALL = recovered('line', 'wait-all')  # words: Cryptograss:Emergents/Wake (poller/wake_texts.md)
# Offered beside the wait when others were asked too and nobody has taken it. Who takes is judgement: magent by
# default, another when the post is about its work or its skills (Justin, 27 Oct).
TAKE_OFFER = recovered('line', 'take-offer')  # words: Cryptograss:Emergents/Wake (poller/wake_texts.md)
TAKEN = recovered('line', 'taken')  # words: Cryptograss:Emergents/Wake (poller/wake_texts.md)
TOOK = recovered('line', 'took')  # words: Cryptograss:Emergents/Wake (poller/wake_texts.md)


def ended(turn):
    """Whether a turn, as the turns API shows it, was the end of its turn: not a progress line said on the way
    (re, 27 Oct: a wait lifted on "Reads done.", and the other started mid-turn). A turn with no word on it
    (an older server) counts as ended."""
    return turn.get('stop', 'end_turn') in (None, 'end_turn')


def taking_on(owed, page, names):
    """{name: what} for each of `names` whose newest quiet since the posts `owed`, as the Mood's turns API
    shows them (page['quiet']), is a take ('taking the redeploy question')."""
    last = max((t.get('created_at') or '' for t in owed), default='')
    found = {}
    for q in sorted(page.get('quiet') or [], key=lambda q: q.get('created_at') or ''):
        is_take = q.get('type') == 'take' or str(q.get('reason') or '').startswith('taking ')  # the words: an older server
        if (q.get('sender') in names and q.get('by', '') not in ('screen', 'failed') and (q.get('created_at') or '') > last
                and is_take):
            found[q['sender']] = str(q['reason'])[len('taking '):]
    return found


def also_asked(owed, agent, page, may_wait=True, texts=None):
    """Lines telling a woken agent which other agents the posts that woke it asked too, and whether each was at
    work here as its wake was written (Justin, 24 Oct: two agents answering one question blind, neither knowing
    the other was). Nothing waits on anyone: each is woken by its own poller. `page`: the Mood's turns API.
    With one of them taking it (TAKE_OFFER, taking_on), told so, and offered the wait on that one; else, when it
    may wait, offered the take too."""
    page = page or {}
    working = {a.get('emergent'): a.get('doing') for a in page.get('activities') or [] if a.get('emergent')}
    agents = set(page.get('emergents') or {}) | set(working)
    asked = []
    for turn in owed:
        for name in turn.get('mentions') or []:
            # Not who wrote it: an agent naming itself ("your @re landed") isn't asking itself anything.
            if name not in (agent, turn.get('sender')) and name in agents and name not in asked:
                asked.append(name)
    if not asked:
        return []
    # Whether each has answered since what woke this one (after a wait, say), is at work on it, or hasn't started.
    last = max((t.get('created_at') or '' for t in owed), default='')
    answered = {t.get('sender') for t in page.get('turns') or [] if (t.get('created_at') or '') > last}

    def state(name):
        if working.get(name) not in (None, 'held'):
            return 'at work here now'
        return 'has answered, below' if name in answered else 'not at work here yet'
    said = '; '.join(f'{name}, {state(name)}' for name in asked)
    # Justin's words (24 Oct): "mentioned, and likely woken" -- whether they answer is theirs to say.
    taken = taking_on(owed, page, asked)
    first = next(iter(taken), asked[0])  # one taking it is the one to wait for
    also = ' ' + wake_line(texts, 'wait-all', WAIT_ALL, all=','.join(asked)).strip() if len(asked) > 1 and not taken else ''
    wait = (' ' + wake_line(texts, 'wait-offer', WAIT_OFFER, first=first, agent=agent, also=also).strip()
            if may_wait else '')
    lines = ['', wake_line(texts, 'others-asked', OTHERS_ASKED, said=said, wait=wait)]
    if taken:
        lines.append(wake_line(texts, 'taken', TAKEN, who=first, to=taken[first]))
    elif may_wait:
        lines.append(wake_line(texts, 'take-offer', TAKE_OFFER))
    return lines


def others_asked(owed, agent):
    """The agents named in the posts that woke `agent`, other than it and whoever wrote them, first named first."""
    out = []
    for turn in owed:
        for name in turn.get('mentions') or []:
            if name not in (agent, turn.get('sender')) and name not in out:
                out.append(name)
    return out


SETTING_WORDS = {'model': 'model', 'mention_effort': 'effort', 'listening': 'listening', 'verbosity': 'verbosity',
                 'discretion': 'discretion'}


SETTINGS_CHANGED = recovered('line', 'settings-changed')  # words: Cryptograss:Emergents/Wake (poller/wake_texts.md)


def settings_changed(agent, page, texts=None):
    """Lines telling a woken agent its settings here changed since its last word here, and who changed them
    (re, 24 Oct: told, with a place to object). `page`: the Mood's turns API."""
    changed = (((page or {}).get('emergents') or {}).get(agent) or {}).get('changed')
    if not changed or not changed.get('changes'):
        return []
    said = ', '.join(f"{SETTING_WORDS.get(c['key'], c['key'])} {c.get('was') or 'default'} → {c.get('now') or 'default'}"
                     for c in changed['changes'])
    who = f" by {changed['by']}" if changed.get('by') else ''
    why = f", {changed['note']}" if changed.get('note') else ''
    return ['', wake_line(texts, 'settings-changed', SETTINGS_CHANGED, said=said, who=who, why=why)]


# Pronouns in a wake (Justin, re, blu and magent, 29 Oct): each one's own, as set on their own account -- shown only if
# every word of it is a pronoun on the allowlist (Cryptograss:Pronouns, trusted revisions only; this list when the wiki
# can't be read), so an account's preference can't carry a sentence into a prompt. Anything else: nothing, and the
# line's default holds: call them by name (Justin, 2 Nov, #emergence). In the wake (content, weighed), never in the bundle's roster (obeyed).
LOCAL_TIME_NOTE = recovered('line', 'local-time')  # words: Cryptograss:Emergents/Wake (poller/wake_texts.md)
PRONOUNS_PAGE = 'Cryptograss:Pronouns'
PRONOUNS_KNOWN = {'he', 'him', 'his', 'she', 'her', 'hers', 'it', 'its', 'they', 'them', 'their', 'theirs',
                  'xe', 'xem', 'xyr', 'ze', 'zir', 'hir', 'any', 'all'}
PRONOUNS_NOTE = recovered('line', 'pronouns')  # words: Cryptograss:Emergents/Wake (poller/wake_texts.md)


def local_time(now, zone):
    """'17:45 (America/Chicago, UTC-06:00)' for a zone this machine knows, or '17:45 (UTC-06:00)' for a fixed
    offset; '' for anything else. `now` is aware."""
    from datetime import timedelta, timezone as tz
    zone = (zone or '').strip()
    if re.fullmatch(r'[+-](?:0\d|1[0-4]):[0-5]\d', zone):
        sign, hours, minutes = zone[0], int(zone[1:3]), int(zone[4:6])
        there = now.astimezone(tz(timedelta(hours=hours, minutes=minutes) * (-1 if sign == '-' else 1)))
        return f"{there.strftime('%H:%M')} (UTC{zone})"
    if not re.fullmatch(r'[A-Za-z][A-Za-z0-9_+-]{0,31}(?:/[A-Za-z0-9_+-]{1,32}){0,3}', zone):
        return ''
    try:
        import zoneinfo
        there = now.astimezone(zoneinfo.ZoneInfo(zone))
    except Exception:
        return ''
    return f"{there.strftime('%H:%M')} ({zone}, UTC{there.strftime('%z')[:3]}:{there.strftime('%z')[3:]})"


def pronouns_shown(said, known):
    """`said` (an account's own preference) if every word of it is a known pronoun, split on , and /; else None."""
    words = [w.strip().lower() for w in re.split(r'[,/]', said or '')]
    if not said or len(said) > 40 or not words or not all(w in known for w in words):
        return None
    return ', '.join(dict.fromkeys(words)) if ',' in said else '/'.join(words)


TYPING_NOTE = recovered('line', 'typing')  # words: Cryptograss:Emergents/Wake (poller/wake_texts.md)
ANNOUNCED_NOTE = recovered('line', 'announced')  # words: Cryptograss:Emergents/Wake (poller/wake_texts.md)
REACTED_NOTE = recovered('line', 'reacted')  # words: Cryptograss:Emergents/Wake (poller/wake_texts.md)
BRIEF_MISSING = recovered('line', 'todo-brief-missing')  # words: Cryptograss:Emergents/Wake (poller/wake_texts.md)
BRIEF_BEHIND = recovered('line', 'todo-brief-behind')  # words: Cryptograss:Emergents/Wake (poller/wake_texts.md)
CANDIDATES_NOTE = recovered('line', 'candidates')  # words: Cryptograss:Emergents/Wake (poller/wake_texts.md)
CANDIDATES_TOLD = 80   # candidates listed at most; the rest counted


def candidate_line(c):
    """One open candidate branch, as a wake lists it: "magenta#449 (magent/work-followups; magent, justin; #ramp):
    its title. Its description, short." """
    where = [c.get('branch') if c.get('number') else 'no pull request', c.get('who') or '',
             ', '.join(f'#{m}' for m in c.get('moods') or [])]
    draft = ' [draft]' if c.get('state') == 'draft' else ''
    # Its author reads this on its next wake: from 17 to 22 Dec 2026, 30 of magenta's 41 merges went in failing a test,
    # and only the ramp's pages had said so (magent and re, #docs-tests-qa and #emergence).
    failed = f" [its tests failed: {c['failed']}console]" if c.get('failed') else ''
    about = f" {c['about']}" if c.get('about') and c['about'] != c.get('title') else ''
    return f"- {c.get('ref')} ({'; '.join(w for w in where if w)}){draft}{failed}: {c.get('title') or ''}{about}".rstrip(': ')


CANDIDATES_CHANGED = recovered('line', 'candidates-changed')  # words: Cryptograss:Emergents/Wake (poller/wake_texts.md)
CANDIDATES_SAME = recovered('line', 'candidates-same')  # words: Cryptograss:Emergents/Wake (poller/wake_texts.md)
# Where a wake's candidates go, until the turn is sent and its session known (Poller.fill_candidates): the whole list
# on a session's first wake in a Mood, and after that only what changed since that session was told (Justin, 9 Nov).
CANDIDATES_SLOT = '\x00candidates\x00'


def candidate_key(c):
    return c.get('ref') or f"{c.get('repo')}:{c.get('branch')}"


def candidate_news(texts, found, seen):
    """The wake's lines for the open candidates: every one (candidate_lines) when `seen` is None, else only what
    changed since `seen` ({key: its line as told}): + opened, ~ changed, − no longer open; one line if nothing did."""
    if seen is None:
        return candidate_lines(texts, found)
    now = {candidate_key(c): candidate_line(c) for c in found}
    added = [line for key, line in now.items() if key not in seen]
    changed = [line for key, line in now.items() if key in seen and seen[key] != line]
    gone = [key for key in seen if key not in now]
    if not (added or changed or gone):
        return ['', wake_line(texts, 'candidates-same', CANDIDATES_SAME, count=len(found))]
    news = (['+ ' + line[2:] for line in added] + ['~ ' + line[2:] for line in changed]
            + [f'− {key} (no longer open: merged or closed)' for key in gone])
    more = len(news) - CANDIDATES_TOLD
    return (['', wake_line(texts, 'candidates-changed', CANDIDATES_CHANGED, count=len(found))] + news[:CANDIDATES_TOLD]
            + ([f'- and {more} more changes, on the ramp (/moods/pulls/)'] if more > 0 else []))


def candidate_lines(texts, found):
    """The open candidate branches, told on every wake (Justin, 9 Nov, #ramp): what's being worked on across our
    repositories, so a turn doesn't start what's already a branch, and takes a conflict to #ramp."""
    if not found:
        return []
    shown = found[:CANDIDATES_TOLD]
    more = len(found) - len(shown)
    return (['', wake_line(texts, 'candidates', CANDIDATES_NOTE, count=len(found))]
            + [candidate_line(c) for c in shown]
            + ([f'- and {more} more, on the ramp (/ramp/)'] if more > 0 else []))


def reactions_to(agent, page, seen):
    """(lines, keys): the reactions to `agent`'s own posts in the Mood not in `seen` -- one line each,
    "justin 👍 your 05:41Z post: “first words”" -- and every reaction to its posts there now, to keep as seen
    (Justin, 26 Oct: "can y'all see when someone emoji-reacts to one of your messages?"). Its own nods aren't news."""
    turns = {t['id']: t for t in page.get('turns') or ()}
    lines, keys = [], []
    for message_id, by_emoji in (page.get('reactions') or {}).items():
        turn = turns.get(message_id)
        if turn is not None and turn.get('sender') != agent:
            continue
        for emoji, people in by_emoji.items():
            for who in people:
                if who == agent:
                    continue
                key = f'{message_id}|{emoji}|{who}'
                keys.append(key)
                if key in seen or turn is None:  # a post older than the page: only one of its own is known as its
                    continue
                words = ' '.join(str(turn.get('text') or '').split())
                words = words if len(words) <= 80 else words[:79] + '…'
                lines.append(f'{who} {emoji} your {turn["created_at"][11:16]}Z post (#m-{message_id[:8]}): “{words}”')
    return lines, keys


NEAR_MISS_NOTE = recovered('line', 'nearmiss')  # words: Cryptograss:Emergents/Wake (poller/wake_texts.md)
# The tags whose whole-reply rule the poller enforces. A reply that is only one of these is a state, not words;
# one that ends with it after other words was said out loud instead (Justin and re, 27 Oct).
_CONTROL_TAGS = (
    ('silent', re.compile(r'<silent\s*/>|<silent>[^<>]*</silent>', re.S)),
    ('wait', re.compile(r'<wait\s+for="[^"]{1,100}"(?:\s+to="[^"<>]{0,200}")?\s*/>')),
    ('react', re.compile(r'<react\s+[^<>]*/>')),
    ('take', re.compile(r'<take\s+[^<>]*/>')),
)  # <tools>, <merge>, <deploy> are asks after words too (mood_view.trailing_asks, 31 Oct): not near misses


def near_misses(agent, page, seen):
    """(lines, keys): `agent`'s own replies here that end with a whole-reply control tag after other words, so
    the tag went out as spoken text -- one line each, once -- and every one of its replies now, to keep as seen.
    Not a guess at intent: only a well-formed tag at the very end, with words before it (Justin and re, 27 Oct)."""
    lines, keys = [], []
    for turn in page.get('turns') or ():
        if turn.get('sender') != agent:
            continue
        key = turn.get('id')
        if not key:
            continue
        keys.append(key)
        if key in seen:
            continue
        text = str(turn.get('text') or '').rstrip()
        for name, pattern in _CONTROL_TAGS:
            m = pattern.search(text)
            if m is None or text[m.end():].strip() or not text[:m.start()].strip():
                continue  # only a tag at the very end, with words before it
            words = ' '.join(text[:m.start()].split())
            words = words if len(words) <= 80 else words[:79] + '…'
            at = str(turn.get('created_at') or '')[11:16]
            lines.append(f'your {at}Z reply here (#m-{str(key)[:8]}) ended with <{name}> but had words before it, '
                         f'so it posted as a spoken reply: “{words}”')
            break
    return lines, keys


# /incorporate #<thread> (memory-lane services/emergent_commands): the handoff agent folds a thread back into the
# Mood it came from -- one account, full length whatever the Mood's verbosity, with the handoff's own model and
# effort (Justin, 27 Oct). Its words live here and on the Dials page (dial 'incorporate'), not in each agent's orders.
_MOOD_REF = r'[a-z0-9][a-z0-9-]{0,79}(?:\.[a-z0-9][a-z0-9-]{0,79}){0,4}'
INCORPORATE = re.compile(rf'\A\s*(?:↩ #m-[0-9a-f-]+\n)?/incorporate\s+#({_MOOD_REF})(?![\w-])\s*(.*)\Z', re.I | re.S)
INCORPORATE_ASK = recovered('line', 'incorporate')  # words: Cryptograss:Emergents/Wake (poller/wake_texts.md)
INCORPORATE_ROOM = 60_000  # characters of the thread's record word for word (a prompt is at most MAX_PROMPT_CHARS); older, counted


HANDOFF_COMMAND = re.compile(rf'\A\s*(?:↩ #m-[0-9a-f-]+\n)?/handoff\s+#({_MOOD_REF})(?![\w-])\s*(.*)\Z', re.I | re.S)
HANDOFF_ASK = recovered('line', 'handoff')  # words: Cryptograss:Emergents/Wake (poller/wake_texts.md)


def handoff_of(owed):
    """(to, about) for the first post owed that is a /handoff, else None."""
    for t in owed:
        m = HANDOFF_COMMAND.match(t.get('text') or '')
        if m:
            return m.group(1).lower(), m.group(2).strip()
    return None


def incorporate_of(owed):
    """(thread, what to be sure of) for the first post owed that is an /incorporate, else None."""
    for t in owed:
        m = INCORPORATE.match(t.get('text') or '')
        if m:
            return m.group(1).lower(), m.group(2).strip()
    return None


def cut_off_note(started):
    """For a turn tried again because a restart cut it off (MoodPoller.recover_cut_off)."""
    return (f'<cut-off>Your turn for this, started at {started[11:16]}Z, was cut off before it finished: '
            'your poller restarted (most likely a deploy recreating its container). What it did before then '
            'stands -- anything it posted is in the Mood, anything it changed is on disk -- so look before you '
            'redo anything, then finish what was asked.</cut-off>\n')


def consider_opening(slug):
    return [f'<mood-wake mood="{slug}" reason="consider">',
            'Nobody asked you anything. This is the Mood lately, newest last; ► marks what was '
            'posted since you last looked:', '']


def quiet_opening(slug, minutes):
    return [f'<mood-wake mood="{slug}" reason="quiet">',
            f'Nothing has been said in this Mood for about {minutes} minutes. Its last turns, newest last:', '']


def wake_extras(verbosity='normal', slug=None, texts=None):
    """How long its replies should run in the Mood (the verbosity dial: PickiPedia's text, else this
    file's), as every wake carries it. What holds in every Mood, its to-do list included, is in
    Cryptograss:Moods/Instructions; what the agent is to keep in mind in one Mood is that Mood's page (Cryptograss:Moods/<slug>/Instructions, poller/instructions.py),
    in its system prompt: a Mood's own "rules" setting, read at every wake, was a second place for the
    same thing, nobody's Mood used it, and it went (Justin, magent-self, 2026-10-24: "Why special?")."""
    length = VERBOSITY_LINES.get(verbosity) or ''
    if texts:
        length = texts.dial('verbosity', verbosity, length)
    return ['', length] if length else []


def wake_frames(slug, agent='magent', trusted='the people its runner trusts with real work',
                discretion='normal', verbosity='normal', texts=None):
    """Every kind of wake, as the agent receives it, with its content shown as
    placeholders. What memory-lane's instructions page for the Mood shows. `texts`: the dials' texts
    as PickiPedia has them (poller/wiki_rules.py), as the runner sends them."""
    def block(v, s):
        return wake_extras(v, s, texts)
    posts = '[the posts that woke it, each as "[name, time] text"]'
    context = ('[everything said here since it last spoke, word for word up to its catch_up_tokens; older, summarized. '
               'A post that links a message (#m-<id>) has it read from that message instead]')
    recent = '[the recent turns, newest last; ► marks the new ones]'
    return [
        {'kind': 'mention-full', 'title': 'When someone @mentions it: full tools',
         'when': f'Every post that woke it is from someone trusted with real work here ({trusted}).',
         'text': '\n'.join(mention_opening(slug, 'this was posted from the web, where no session is listening.')
                           + [posts, '', 'What was said here since you last spoke (newest last):', context]
                           + block(verbosity, slug) + wake_footer(full=True, texts=texts))},
        {'kind': 'mention-look', 'title': 'When someone @mentions it: look, not touch',
         'when': 'Any post that woke it is from a PickiPedia sign-in, an emergent, or a session.',
         'text': '\n'.join(mention_opening(slug, 'this was posted from the web, where no session is listening.')
                           + [posts, '', 'What was said here since you last spoke (newest last):', context]
                           + block(verbosity, slug) + wake_footer(full=False, texts=texts))},
        {'kind': 'consider', 'title': 'When people talk and nobody asks it',
         'when': ('New posts from the web, after a quiet moment' + (', straight to it: with discretion chatty, '
                                                                   'there is no screen.' if discretion == 'chatty'
                                                                   else ', if the screen lets them through.')),
         'text': '\n'.join(consider_opening(slug) + [recent, '', consider_ask(discretion, texts)] + block(verbosity, slug) + wake_footer(texts=texts))},
        {'kind': 'crosstalk', 'title': 'When others spoke while it was on a turn',
         'when': ('Right after a turn of its own ends, if anyone else -- a person or another emergent -- spoke during '
                  'it, without asking it. Never screened; once per turn, and a look at crosstalk leaves none of its own.'),
         'text': '\n'.join(crosstalk_opening(slug, '0000-00-00THH:MM') + [recent, '', crosstalk_ask(texts)]
                           + block(verbosity, slug) + wake_footer(texts=texts))},
        {'kind': 'quiet', 'title': 'When it has been quiet a long while',
         'when': 'No word for the idle wait (doubling after each silence), and a person spoke in the last 12 hours.',
         'text': '\n'.join(quiet_opening(slug, '[N]') + ['[its last turns]', '', QUIET_ASK] + block(verbosity, slug)
                           + wake_footer(texts=texts))},
        {'kind': 'arrival', 'title': 'When someone signs in',
         'when': ('A new sign-in announced here, if listening is on, discretion isn\'t reserved, the person hasn\'t '
                  'said anything in 12 hours, and they weren\'t greeted in the last 12.'),
         'text': '\n'.join([f'<mood-wake mood="{slug}" reason="arrival">',
                            '[name] just signed in [with PickiPedia | with their SSH key] ("[device]"). '
                            '[When they last said something in a Mood.]', '', 'The Mood lately, newest last:',
                            '[the last few turns]', '', ARRIVAL_ASK] + block(verbosity, slug) + wake_footer(texts=texts))},
        {'kind': 'screen', 'title': 'The screen, before a consider (a small model, no tools)',
         'when': ('Not here: with discretion chatty, every consider goes to the emergent.' if discretion == 'chatty'
                  else 'Before every consider: it may only let pass what is plainly not for the emergent.'),
         'text': ClaudeCodeScreen.SYSTEM.format(agent=agent)},
    ]


HANDED_NOTE = recovered('line', 'handed')  # words: Cryptograss:Emergents/Wake (poller/wake_texts.md)


HANDED_HORIZON = timedelta(days=2)  # a handoff older than this, never shown, is stale rather than owed


def handed_events(page, agent, shown=()):
    """The handoff events (memory-lane services/handoff.py) in this Mood for `agent` that it hasn't been shown
    yet -- from a page of /turns/, which carries the Mood's events; `shown` is the poller's ledger for this Mood.
    Until 29 Oct the rule was "since it last spoke here", and a handoff landing while the agent was mid-turn
    was lost: its reply came after the handoff and hid it for good. The ledger says what it has seen; a handoff
    with no entry is owed, however old (the ledger's first look seeds it with the stale ones: stale_handoffs)."""
    # Brought in here by the agent itself (from:), it's in what it said here already.
    return [e for e in page.get('events') or ()
            if e.get('type') == 'handoff' and e.get('for') == agent and not e.get('pulled')
            and e.get('id') not in set(shown)]


def stale_handoffs(page, agent, now):
    """Ids of the handoffs for `agent` here older than the horizon: what a Mood's fresh ledger starts with, so the
    first look doesn't replay the past, and only the first look (re, 29 Oct: a horizon on every look drops a
    handoff to a Mood the agent doesn't wake in for two days)."""
    return [e['id'] for e in page.get('events') or ()
            if e.get('type') == 'handoff' and e.get('for') == agent and e.get('id')
            and parse_time(e['created_at']) <= now - HANDED_HORIZON]


def handoff_lines(events, limit=12_000):
    """Handoff events as prompt lines, clipped to fit."""
    lines, room = [], limit
    for e in events:
        entry = (f"[{e.get('by')}, from #{e.get('from_mood')}, {e['created_at'][:16]}Z] {e.get('about') or ''}\n"
                 f"{e.get('context') or ''}").strip()
        if len(entry) > room:
            entry = entry[:max(room, 0)] + ' [cut]'
        room -= len(entry)
        lines.append(entry)
        if room <= 0:
            break
    return lines


def handoffs_for(page, agent, limit=12_000, shown=(), now=None):
    """Context handed to `agent` in this Mood that it hasn't been shown, as prompt lines (handed_events); with
    `now` and an empty `shown`, a first look: the stale ones count as shown."""
    if now is not None and not shown:
        shown = stale_handoffs(page, agent, now)
    return handoff_lines(handed_events(page, agent, shown=shown), limit=limit)


def transcript_of(turns, new_ids=(), limit=20_000, each=1500):
    """Turns as prompt lines, newest last; ► marks the new ones. Clipped to fit."""
    lines = []
    # A lead-in said on the way to a tool call (stop: tool_use) folds, as on the page (#210) -- but only
    # when the same sender has a later reply in the same turn. A turn that ended after its tool call with
    # only a <silent> left the lead-in as all it said: keep it, marked (re, 29 Oct: that post would vanish).
    folded = {i for i, t in enumerate(turns)
              if t.get('stop') == 'tool_use' and not t.get('is_human', True) and (t.get('session') or '')
              and any((u.get('session') or '') == (t.get('session') or '') for u in turns[i + 1:])}
    for i, turn in enumerate(turns):
        if i in folded:
            continue
        text = _WRAPPER_TAG.sub(r'‹\1\2', turn.get('text', ''))
        # A reply says what it answers, a message or an event (a redeploy, a merge), not just its link.
        reply = turn.get('reply')
        if reply:
            to = f"{reply['sender']}: " if reply.get('sender') else ''
            text = re.sub(r'^↩ #m-[0-9a-f-]+\s*', f"(↩ to {to}“{reply.get('snippet', '')}”, #m-{reply.get('id', '')}) ", text)
        if len(text) > each:
            text = text[:each] + ' […]'
        if (turn.get('stop') == 'tool_use' and not turn.get('is_human', True) and (turn.get('session') or '')):
            text += ' (lead-in)'  # its session had no later reply: the turn's whole words
        mark = '► ' if turn['id'] in new_ids else ''
        lines.append(f"{mark}[{turn['sender']}, {turn['created_at'][:16]}Z] {text}")
    while lines and sum(len(line) for line in lines) > limit:
        lines.pop(0)  # the oldest go first
    return lines


# A link to a message -- /moods/<slug>/#m-<uuid>, or just #m-<uuid> for one
# in the same Mood -- in a post that wakes the agent: read from there, in
# whichever Mood the link names.
# /messages/<uuid>, a message's own address, names no Mood: where it is is asked (LOOK_UP).
_MESSAGE_LINK = re.compile(r'(?:/moods/([\w.-]+)/#m-|(/messages/)|#m-)([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})')
LOOK_UP = '?'  # linked_message: the Mood to be asked
CHARS_PER_TOKEN = 4
EACH_MAX = 8000  # characters of any one message read word for word


def linked_message(posts):
    """(slug, None for this Mood, or LOOK_UP; message id) for the first message a post links to read from, or None."""
    for post in posts:
        match = _MESSAGE_LINK.search(post.get('text', ''))
        if match:
            return match.group(1) or (LOOK_UP if match.group(2) else None), match.group(3)
    return None


# Claude Code's own commands a post can run as they are, instead of a turn,
# and what each takes after it. Others either aren't available in the mode
# wakes run in (/status, /rewind, /btw, /memory, /help), are knobs already
# (/model, /effort), or would throw the session away (/clear).
COMMANDS = {
    'compact': 'optional',  # what to keep (optional)
    'context': False,       # what fills the context, by kind
    'usage': False,         # the subscription's limits, used so far
    'cost': False,          # the same as /usage
}


def command_request(text, agent):
    """For a post like "/compact magent what to keep" -- the one form a command
    takes (memory-lane services/emergent_commands, which the server holds posts
    to) -- the command line to run for `agent`: '/compact what to keep'. None
    if the post isn't a command, or isn't for this agent."""
    text = re.sub(r'\A\s*↩ #m-[0-9a-f-]+\n', '', text or '')  # sent as a reply: the command is what follows
    match = re.match(r'/([a-z]+)\s+(@?[\w.-]+(?:\s*,\s*@?[\w.-]+)*)(?:\s+(.*))?\Z', (text or '').strip(), re.S | re.I)
    if not match or match.group(1).lower() not in COMMANDS:
        return None
    name, words = match.group(1).lower(), (match.group(3) or '').strip()
    if agent.lower() not in [n.strip().lstrip('@').lower() for n in match.group(2).split(',')]:
        return None
    takes_words = COMMANDS[name]
    if takes_words is True and not words:
        return None
    if not takes_words and words:
        return None
    return f'/{name} {words}'.strip()


def since_last_word(turns, agent, before_id=None, silences=()):
    """The turns after `agent` last spoke, up to (not including) `before_id`; turns oldest first.

    `silences` are the agent's own <silent> answers (the quiet list's, not
    the screen's): a turn that stayed silent read everything before it, and
    the next wake resumes that very session, so they count as a word."""
    if before_id is not None:
        ids = [t['id'] for t in turns]
        if before_id in ids:
            turns = turns[:ids.index(before_id)]
    # Its own only: not the screen's dots, nor the runner's line saying a turn failed (by='failed').
    last = max((parse_time(q['created_at']) for q in silences if q.get('sender') == agent and not q.get('by')),
               default=None)
    for i in range(len(turns) - 1, -1, -1):
        if turns[i]['sender'] == agent or (last and parse_time(turns[i]['created_at']) <= last):
            return turns[i + 1:]
    return turns


# A crashed Node harness (Pi) prints where it threw first ("node:events:497"), then the line that says what
# happened ("Error: read ECONNRESET"). The Mood's dot keeps one line, so it keeps that one (re, 15 Nov: magent's
# two dots read only "node:events:497", and the rest was in a log nobody else can read).
_TRACE_AT = re.compile(r'\s*(?:node:[\w/]+|/\S+\.m?[jt]s):\d+(?::\d+)?\s*$')
_ERROR_LINE = re.compile(r'^\s*(?:[A-Z]\w*)?(?:Error|Exception)\b|^\s*\w+ \[ERR_\w+\]')


def failure_why(e):
    """One line for the Mood's dot saying why a wake failed: the exception's first line, or, when that is only
    a Node stack location, its prefix and the error line under it."""
    text = str(e)
    if not text:
        return 'it failed to run'
    lines = text.splitlines()
    head = lines[0]
    at = _TRACE_AT.search(head)
    if at:
        cause = next((line.strip() for line in lines[1:] if _ERROR_LINE.match(line)), None)
        if cause:
            head = f'{head[:at.start()].rstrip()} {cause}'
    return head[:200]


class MoodPoller:

    def __init__(self, api, waker, agent='magent', state_path=None, grace=600,
                 max_wakes_per_hour=30, dry_run=False, now=None, streamer=None, mention_effort='high',
                 screen=None, consider=True, considers_per_hour=6, consider_usd_per_day=10.0,
                 consider_budget=3.0, debounce=10, idle_first=3000,
                 full_tools_for=('justin',), parallel=0, moods=None, catch_up_tokens=10_000, start_new=None,
                 agent_wakes_per_hour=10, only_poller=False, quiet_look_max_usd=0.75,
                 end_orphans=end_orphans, texts=None, instructions=False, fresh_workspace=None):
        self.api = api
        # Its instructions, gathered for each turn and given as system prompt (poller/instructions.py): for an
        # agent that has them on PickiPedia (blu first), never for one whose instructions live elsewhere yet.
        self.instructions = instructions
        self.commit = magenta_commit() if instructions else ''
        # The dials' texts, from PickiPedia (poller/wiki_rules.WikiTexts); None: this file's own.
        self.texts = texts
        self.waker = waker
        self.agent = agent.lower()
        # Wakes owed only to other agents' mentions, per Mood per hour: two
        # agents answering each other can't run on unattended (memory-lane#47).
        self.agent_wakes_per_hour = agent_wakes_per_hour
        self.state_path = Path(state_path) if state_path else None
        self.grace = timedelta(seconds=grace)
        self.max_wakes_per_hour = max_wakes_per_hour
        self.dry_run = dry_run
        self.now = now or (lambda: datetime.now(timezone.utc))
        # streamer(slug, session_id) -> StreamPoster: a woken turn's events go
        # straight to its Mood. None: the transcript brings them, later.
        self.streamer = streamer
        # Someone asked the agent directly: a considered answer is worth more
        # effort than the harness's default (medium, seen 2026-10-01).
        self.mention_effort = mention_effort
        # A mention wake gets the agent's full tools only when every post that
        # woke it came from one of these people; anything else, and every
        # unprompted look, can look but not touch. Widen it once docker.sock
        # is out of hunter's containers and Moods have their own workspaces.
        self.full_tools_for = tuple(full_tools_for or ())
        # How much of what was said since its last word a wake reads word for
        # word, in tokens, unless the Mood's settings say otherwise.
        self.catch_up_tokens = catch_up_tokens
        # Only these Moods, if given: a Mood's own container answers
        # only that Mood (its sessions live there and nowhere else).
        self.moods = set(moods) if moods else None
        self.known_as = {}  # slug -> the names it went by before a rename (from the pulse)
        # Start a session in a Mood that has none (a new one): by default only
        # a runner answering every Mood, never a Mood's own container's.
        self.start_new = (self.moods is None) if start_new is None else start_new
        # This is the agent's only poller (re's, say): a session of its that
        # isn't on this disk is lost, not another machine's, so a mention
        # there starts it over from the record instead of being left.
        # magent has a poller in more than one container, so never by default.
        self.only_poller = only_poller
        self.resumable = {}  # slug -> (whether its newest session is ours to wake, when we asked)
        # The consider loop (see the comment above consider_once).
        self.screen = screen
        self.consider_enabled = consider
        self.considers_per_hour = considers_per_hour
        self.consider_usd_per_day = consider_usd_per_day
        self.consider_budget = consider_budget
        self.debounce = timedelta(seconds=debounce)
        self.idle_first = idle_first
        # A look nobody asked for (a long quiet, a greeting) that would read
        # the agent's session cold for more than this is skipped: on
        # 2026-10-16 three quiet looks read a 510k-token session for $4.10
        # each, all to say nothing. A mention is never skipped for its cost.
        self.quiet_look_max_usd = quiet_look_max_usd
        # ~/workspace/.fresh: read-only copies of each repo's main, refreshed in the background as a turn
        # starts, at most every FRESH_EVERY, so look-only turns read current code (29 Oct).
        self.workspace = fresh_workspace  # None: no refresh (tests); main() gives ~/workspace
        self.fresh_at = None        # when the last refresh began
        self.fresh_problems = []    # what the last one that finished couldn't refresh
        self.fresh_lock = threading.Lock()
        self.last_reply = None
        # Turns at once, at most one per Mood: each Mood is its own context
        # and usually its own person, so one long turn mustn't hold up the
        # rest. 0 runs each turn to its end before looking again (tests).
        # Workers only run turns; what a turn's end changes in the state is
        # handed back to this thread through `finished`, so one thread writes.
        self.parallel = parallel
        self.running = {}  # slug -> thread
        # slug -> when the agent's last turn there began (ISO): what's said after it is crosstalk, looked at
        # once the turn has ended (crosstalk_once).
        self.after_turns = {}
        self.finished = queue.Queue()
        # From the pulse, every cycle: how the agent is to carry itself in
        # each Mood (services/settings.py on memory-lane), and the budget.
        self.settings = {}
        self.budget = {}
        self.scrammed = False
        # slug -> (reason, until, when last said): mentions held this pass and
        # why, so each hold is logged and posted once, then quietly renewed.
        self.holds = {}
        self.held_now = set()
        self.state = self.load()
        self.state.setdefault('consider', {})
        self.state.setdefault('spend', {'day': '', 'usd': 0.0})
        self.state.setdefault('agent_wakes', {})
        self.state.setdefault('waits', {})    # slug -> a wait under way (start_wait)
        self.state.setdefault('waited', [])   # mention ids waited on already: waiting again needs one at work
        self.state.setdefault('wait_also', {})  # slug -> agents an answer waited for handed it on to
        self.state.setdefault('handed', {})   # slug -> handoff event ids shown to the agent there (handed_events)
        self.state.setdefault('degraded', {})  # slug -> the degraded lines last said there (say_degraded)
        self.state.setdefault('loop', {})      # slug -> the last turn there the tool-loop guard ended
        self.replies = {}      # flight -> what its turn replied, for after it lands
        self.wait_notes = {}   # slug -> what the next wake there says of the wait that ended
        self.end_orphans = end_orphans
        self.recover_cut_off()

    # --- state ---------------------------------------------------------------

    def fresh_state(self):
        # First run: start from now, never from history.
        return {'since': self.now().isoformat(), 'handled': [], 'wakes': []}

    def load(self):
        path = self.state_path
        if path and not path.exists() and path.name == 'mood_poller.json':
            # Before Moods were Moods (October 2026) the runner kept its place
            # here: carry on from it, so what was said meanwhile is answered.
            path = path.with_name('motion_poller.json')
        if path and path.exists():
            try:
                return json.loads(path.read_text())
            except (json.JSONDecodeError, OSError) as e:
                logger.error(f'state file unreadable ({e}); starting from now')
        return self.fresh_state()

    def save(self):
        """Atomically, so a crash mid-write can't leave a corrupt file."""
        if not self.state_path or self.dry_run:
            return
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=self.state_path.parent, prefix='.poller-')
        with os.fdopen(fd, 'w') as f:
            json.dump(self.state, f, indent=1)
        os.replace(tmp, self.state_path)

    def recent_wakes(self):
        cutoff = self.now() - timedelta(hours=1)
        return [w for w in self.state['wakes'] if parse_time(w) > cutoff]

    # --- turns cut off by a restart ---------------------------------------------
    # A mention is marked handled before its turn runs, so a restart can't
    # answer it twice. But a restart *during* the turn -- a deploy recreating
    # the container -- then lost it without a trace: Justin's /compact on
    # 2026-10-16 at 06:51:55, sixteen seconds before the deploy. So each turn
    # a mention owes is also kept in the state while it runs ("in_flight"),
    # and taken off when it ends, however it ends. One still there when the
    # poller starts was cut off: what woke it is owed again, once, and the
    # turn is told so. Cut off a second time, it's let go, with a dot saying why.

    CUT_OFF_TRIES = 2

    def recover_cut_off(self):
        self.state.setdefault('cut_off', [])
        flying = self.state.get('in_flight') or {}
        # A dry run beside the real poller, or a second one started by
        # mistake: those turns are some live poller's, not cut off.
        if self.dry_run or any(poller_alive(f.get('poller')) for f in flying.values()):
            self.state.setdefault('in_flight', {})
            return
        self.state['in_flight'] = {}
        for flight in flying.values():
            if self.end_orphans(flight.get('session')):
                # Its harness outlived the poller, running with nobody to hear it.
                logger.warning(f"{flight['mood']}: ended a turn still running from before the restart")
            logger.warning(f"{flight['mood']}: a turn started at {flight['started']} was cut off by a restart; "
                           f"owed again")
            self.state['cut_off'].append(flight)
        if flying:
            self.save()

    def take_off(self, slug, owed, session, command):
        """Record a mention's turn as running; returns what `land` takes."""
        ids = {t['id'] for t in owed}
        again = [f for f in self.state['cut_off'] if ids & {t['id'] for t in f['turns']}]
        # What this prompt showed of the Mood's handoffs (handed_lines); a consider wake's never flies, so only this Mood's.
        where, handed = getattr(self, 'handed_now', (None, []))
        handed = list(handed) if where == slug else []
        tries = 1 + max((f.get('tries', 1) for f in again), default=0)
        # This turn is their try again: they're in flight now, not cut off.
        self.state['cut_off'] = [f for f in self.state['cut_off'] if f not in again]
        self.state['in_flight'][session] = {'mood': slug, 'turns': owed, 'session': session,
                                            'started': self.now().isoformat(), 'command': command,
                                            'tries': tries, 'poller': os.getpid(),
                                            'handed': handed}
        self.handed_now = (slug, [])
        return session

    def land(self, session):
        """The turn has ended (spoken, silent or failed): no longer in flight."""
        if self.state['in_flight'].pop(session, None) is not None:
            self.save()

    def cut_off_owed(self, pending):
        """Add to `pending` (slug -> turns) what turns cut off by a restart owe;
        let go of those cut off twice already."""
        for flight in list(self.state['cut_off']):
            slug = flight['mood']
            if flight.get('tries', 1) >= self.CUT_OFF_TRIES:
                self.state['cut_off'].remove(flight)
                self.save()
                reason = (f"cut off by restarts twice (first at {flight['started'][11:16]}Z); not trying again: "
                          f"say it again if it still matters")
                logger.warning(f'{slug}: {reason}')
                self.dot(slug, reason)
                continue
            there = pending.setdefault(slug, [])
            there += [t for t in flight['turns'] if t['id'] not in {s['id'] for s in there}]
            there.sort(key=lambda t: t['created_at'])

    def settle_cut_off(self, settled):
        """Forget the cut-off turns whose mentions are now settled (woken again, answered, let go)."""
        settled = set(settled)
        left = [f for f in self.state['cut_off'] if not {t['id'] for t in f['turns']} <= settled]
        if len(left) != len(self.state['cut_off']):
            self.state['cut_off'] = left
            self.save()

    def dot(self, slug, reason):
        """A dot in the Mood, marked as the runner's doing, not the agent's choice."""
        if self.dry_run:
            return
        try:
            self.api.quiet(slug, reason, by='screen')
        except Exception as e:
            logger.warning(f'{slug}: could not leave a dot: {e}')

    # --- holds: a mention owed a turn that isn't starting yet -----------------
    # Without a word from the runner, the Mood can only show "waking" for as
    # long as a mention goes unanswered. So a hold is said once -- logged, and
    # posted to the Mood with its reason -- renewed before it lapses there,
    # and lifted when it ends. Said again, too, for a post newer than it: the
    # Mood holds only the posts before a hold, so a second mention during a
    # turn read as "waking" until the renewal (Justin, 24 Oct).
    RENEW_HOLD = timedelta(minutes=5)  # well inside the server's HELD_FOR

    def hold(self, slug, reason, until=None, after=None):
        """`after`: when the newest post held was made, to say the hold again if it's newer than that."""
        self.held_now.add(slug)
        until = until.isoformat() if hasattr(until, 'isoformat') else (until or None)
        said = self.holds.get(slug)
        newer = bool(said and after and parse_time(after) >= said[2])
        if said and said[:2] == (reason, until) and self.now() - said[2] < self.RENEW_HOLD and not newer:
            return
        if not said or said[:2] != (reason, until):
            logger.warning(f'{slug}: holding a mention: {reason}' + (f' (until {until})' if until else ''))
        self.holds[slug] = (reason, until, self.now())
        self.say_held(slug, reason, until)

    def lift_holds(self):
        """Lift the holds no longer in force: this pass held nothing there."""
        for slug in [s for s in self.holds if s not in self.held_now]:
            del self.holds[slug]
            self.say_held(slug, '')
        self.held_now = set()

    def say_held(self, slug, reason, until=None):
        if self.dry_run:
            return
        try:
            self.api.held(slug, reason, until)
        except Exception as e:  # the Mood showing "waking" a while longer is no reason to stall
            logger.warning(f'{slug}: could not post the hold: {e}')

    # --- one pass ------------------------------------------------------------

    def knob(self, slug, key, fallback=None):
        value = self.settings.get(slug, {}).get(key)
        return fallback if value in (None, '') else value

    def listening(self, slug):
        """'on', 'mentions' or 'off': whether the agent may be woken in this Mood."""
        return (self.knob(slug, 'listening') or {}).get('mode', 'on')

    def cycle(self):
        """One look: the pulse, then mentions, then perhaps speaking up unasked.
        Returns (Moods woken by a mention, [(slug, outcome)] considered)."""
        self.reap()
        try:
            pulse = self.api.pulse(self.agent)
        except Exception as e:
            logger.error(f'pulse failed: {e}')
            pulse = None
        if pulse and pulse.get('scram'):
            if not self.scrammed:
                scram = pulse['scram']
                logger.warning(f"scram by {scram.get('by')} at {scram.get('at')}: waking nothing until it's lifted")
                self.scrammed = True
            return [], []
        if self.scrammed:
            logger.warning('scram lifted: waking again')
            self.scrammed = False
        if pulse:
            self.settings = {m['slug']: m.get('settings') or {} for m in pulse.get('moods', [])}
            self.known_as = {m['slug']: set(m.get('aliases') or ()) for m in pulse.get('moods', [])}
            self.budget = pulse.get('budget') or {}
            self.follow_wiki(pulse)
        woken = self.poll_once()
        considered = self.crosstalk_once() if pulse else []
        considered += self.consider_once(pulse) if pulse else []
        if pulse and self.consider_enabled:
            considered += self.greet_arrivals(pulse)
        return woken, considered

    def follow_wiki(self, pulse):
        """Forget this runner's own copy of each page changed on PickiPedia (poller/wiki_rules.WikiTexts: the wake's
        lines, the dials, the pronouns list), as soon as the pulse says a change was heard, so an edit reaches the
        next wake and not the one five minutes on. The pulse carries the newest hook run's id; moved on, the runs
        since are asked for (one GET, only then) and each title forgotten. Returns the titles forgotten."""
        seq = (pulse.get('wiki') or {}).get('seq')
        if seq is None or self.texts is None or not hasattr(self.texts, 'forget'):
            return []
        kept = self.state.get('wiki_seq')
        if kept is not None and seq > kept:
            try:
                runs = self.api.wiki_runs(since=kept)
            except Exception as e:  # the TTL still stands; asked again next cycle
                logger.warning(f'wiki runs since {kept}: {e}')
                return []
            forgotten = [r['title'] for r in runs if r.get('title') and self.texts.forget(r['title'])]
            if forgotten:
                logger.info(f"wiki: forgot {', '.join(forgotten)} (changed on PickiPedia)")
        else:
            forgotten = []
        if seq != kept:
            self.state['wiki_seq'] = seq
            self.save()
        return forgotten

    def trusted(self, turn):
        """Whether this turn may wake the agent with its full tools: typed into
        magenta by a person signed in with an SSH key (justin, 2026-10-09:
        "anybody who is signed in via SSH"), or by someone named in
        full_tools_for; or written by an agent that was itself woken with full
        tools (justin, 2026-10-15: "you can wake an agent with tools, but only
        if you yourself have tools"), so a chain started by a trusted person
        keeps its tools. A PickiPedia sign-in, an agent woken look-only, or a
        terminal session's turn wakes it look-only. A PickiPedia sign-in does so
        even when its name is in full_tools_for (re): its tools come only from a
        loan of them, said so as it was posted ('/lend <name> tools'; memory-lane
        services/wake_loans.py), never from the name, which is only as safe as
        the sign-in behind it."""
        if turn.get('tier') == 'wiki':
            return lent_tools(turn)
        if turn['sender'] in self.full_tools_for or signed_in_with_key(turn):
            return True
        return not turn.get('is_human', True) and turn.get('full_tools') is True

    def unlistened(self, turn):
        """Whether no session of this agent's is behind a post, to answer it unwoken: one from
        the web, a handoff, or another agent's (its session is its own; Justin, 18 Oct, watched
        re wait ten minutes for magent's @re)."""
        return turn.get('via') in UNLISTENED or (not turn.get('is_human', True) and turn.get('sender') != self.agent)

    def commands_from(self, turn):
        """Whether this turn may run a command in the agent's harness: a
        trusted person's only, never another agent's."""
        return bool(turn.get('is_human', True)) and self.trusted(turn)

    def poll_once(self):
        """Look once; at most one wake per Mood. Returns the Moods woken."""
        mentions = self.api.mentions(self.agent, since=self.state['since'])
        handled = set(self.state['handled'])
        pending = {}
        for m in sorted(mentions, key=lambda m: m['turn']['created_at']):
            turn = m['turn']
            # Its own words never wake it, but a handoff it sent itself from
            # another Mood does (the server lets those through only with
            # `wake: yes`).
            if (turn['sender'] == self.agent and turn.get('via') != 'handoff') or turn['id'] in handled:
                continue
            pending.setdefault(m['mood'], []).append(turn)
        # Waits that are over are answered now; one with something new for it ends with that.
        over = self.check_waits()
        for slug in [s for s in pending if s in self.state['waits']]:
            wait = self.state['waits'].pop(slug)
            self.wait_notes[slug] = (f"You chose to wait for {', '.join(wait['for'])}; more was said to you "
                                     'meanwhile. Answer it all now' + self.wait_again(slug, wait['for']))
            over[slug] = wait['owed']
        for slug, owed in over.items():
            have = {t['id'] for t in pending.get(slug, [])}
            pending[slug] = sorted([t for t in owed if t['id'] not in have] + pending.get(slug, []),
                                   key=lambda t: t['created_at'])
        self.cut_off_owed(pending)

        woken = []
        for slug, mentioned in pending.items():
            if not self.mine(slug):
                continue  # another runner's Mood
            if self.listening(slug) == 'off':
                # Held, not dropped: answered once the agent is listening again.
                self.hold(slug, 'hushed here', (self.knob(slug, 'listening') or {}).get('until'),
                          after=mentioned[-1]['created_at'])
                continue
            if not self.free(slug):
                # Held too: answered when the turn there (or a slot) is done.
                self.hold(slug, 'a turn is under way here; this one is next' if slug in self.running
                          else f'all {self.parallel} turn slots are busy', after=mentioned[-1]['created_at'])
                continue
            only_agents = not any(t.get('is_human', True) for t in mentioned)
            if only_agents and not self.agent_wake_allowed(slug):
                # Held, not dropped: a person can still see it, and the hour ends.
                self.hold(slug, f'{self.agent_wake_limit(slug)} wakes by emergents this hour already',
                          after=mentioned[-1]['created_at'])
                continue
            try:
                done, outcome = self.consider(slug, mentioned)
            except Exception as e:  # one Mood's trouble must not stall the others
                logger.error(f'{slug}: {e}')
                continue
            handled.update(done)
            self.state['handled'] = sorted(handled)
            self.settle_cut_off(done)
            if outcome in ('woken', 'started'):
                woken.append(slug)
                if only_agents:
                    self.state['agent_wakes'].setdefault(slug, []).append(self.now().isoformat())
            self.save()

        self.advance_since(mentions, handled)
        self.save()
        self.lift_holds()
        return woken

    def consider(self, slug, mentioned):
        """(ids now settled, outcome). Outcome: 'woken', 'failed', 'answered',
        'elsewhere', or None when nothing is due yet."""
        agent_turns = [parse_time(t['created_at']) for t in self.api.turns_after(slug, mentioned[0]['id'])
                       if t['sender'] == self.agent]
        # Only a mention typed into a session can be answered by the agent's
        # next turn there: that session saw it. A web post is seen by no
        # session -- a reply that happens to come later (from a terminal, or
        # from a woken turn about something else) never read it -- so it is
        # owed until a wake that carried it has run.
        answered = [t for t in mentioned if not self.unlistened(t)
                    and any(a > parse_time(t['created_at']) for a in agent_turns)]
        owed = [t for t in mentioned if t not in answered]
        settled = [t['id'] for t in answered]
        if not owed:
            return settled, 'answered'
        # A mention typed into a session gives that session time to answer;
        # one posted from the web, or by another agent, has none of this one's behind it.
        grace = self.grace if any(not self.unlistened(t) for t in owed) else timedelta(0)
        if self.now() - parse_time(owed[0]['created_at']) < grace:
            return settled, None
        recent = self.recent_wakes()
        if len(recent) >= self.max_wakes_per_hour:
            # The next slot opens when the oldest of the hour's wakes ages out.
            opens = min(parse_time(w) for w in recent) + timedelta(hours=1)
            self.hold(slug, f'{self.max_wakes_per_hour} wakes this hour already', opens, after=owed[-1]['created_at'])
            return settled, None

        # Someone pressed stop here after these were posted: let them go. What
        # they said stays in the Mood, read by the next mention's wake.
        stopped = self.stopped_at(slug)
        if stopped:
            let_go = [t for t in owed if parse_time(t['created_at']) <= stopped]
            if let_go:
                logger.info(f'{slug}: let go of {len(let_go)} mention(s): stopped after they were posted')
                settled += [t['id'] for t in let_go]
                owed = [t for t in owed if t not in let_go]
                if not owed:
                    return settled, 'stopped'
        # "/compact magent ..." (or another of COMMANDS) from someone trusted with
        # real work: run it instead of a turn. Anything else owed here waits
        # for the next look, and is answered from the session it leaves.
        commands = [t for t in owed if self.commands_from(t) and command_request(t['text'], self.agent) is not None]
        if commands:
            owed = commands[:1]
        sessions = self.api.sessions(slug, self.agent)
        settled += [t['id'] for t in owed]
        fresh = not sessions and self.start_new and not commands  # a new Mood: start its first session
        here = bool(sessions) and self.waker.can_wake(sessions[0])
        lost = bool(sessions) and not here and self.only_poller and not commands
        if not fresh and not here and not lost:
            # The newest session is another machine's (its poller answers),
            # or gone from disk. Either way, not this poller's to wake.
            logger.info(f'{slug}: owed a turn; the latest session is not resumable here')
            return settled, 'elsewhere'
        if lost:
            logger.warning(f'{slug}: session {sessions[0]} is gone from this disk; starting over from the record')

        full = all(self.trusted(t) for t in owed)
        if commands:
            # Claude Code's own command, run as typed: no wake framing, no effort.
            prompt = command_request(commands[0]['text'], self.agent)
        else:
            cut_off = [f for f in self.state['cut_off'] if {t['id'] for t in owed} & {t['id'] for t in f['turns']}]
            prompt = self.prompt(slug, owed, full=full, again=[i for f in cut_off for i in f.get('handed', ())])
            if cut_off:
                prompt = cut_off_note(cut_off[0]['started']) + prompt
        how = {} if commands else self.task_how(owed)
        session, switched = ((None, []) if fresh or lost or commands
                             else self.session_for(slug, sessions, model=how.get('model')))
        if commands:
            session = sessions[0]
        if fresh:
            prompt = '\n'.join(new_mood_opening(slug, self.instructions, self.texts)) + prompt
        elif lost:
            prompt = '\n'.join(lost_session_opening(slug, sessions[0], self.instructions, self.texts)) + prompt
        elif switched:
            prompt = '\n'.join(switched) + prompt
        if self.dry_run:
            logger.info(f'{slug}: would wake {session or "a new session"} {"with full tools " if full else ""}with:\n{prompt}')
            return settled, 'woken'

        # Recorded before the turn runs: a restart mid-turn must not wake
        # again as if nothing had happened, nor lose the turn (take_off).
        self.state['wakes'].append(self.now().isoformat())
        self.state['handled'] = sorted(set(self.state['handled']) | set(settled))
        flight = self.take_off(slug, owed, str(uuid.uuid4()), command=bool(commands))
        self.save()
        options = dict(effort=how.get('effort') or self.knob(slug, 'mention_effort', self.mention_effort),
                       model=how.get('model') or self.knob(slug, 'model'), full=full)
        if not commands and (incorporate_of(owed) or handoff_of(owed)):
            options.update(self.handoff_options(slug))
        if commands:
            del options['effort']
            if hasattr(self.waker, 'owner'):  # a command is for the session it names, on its own harness
                options['harness'] = self.waker.owner(session)
        # Stopped from the Mood after what woke it: end the turn.
        options['since'] = owed[-1]['created_at']
        if full and self.knob(slug, 'ultracode'):
            options['ultracode'] = True
        options['new_session'] = flight
        # What it answers: memory-lane puts the answer on Tidings too, under whatever there asked
        # (a comment, or a reply in a link's discussion) -- routed, not left to the agent to remember. A command's
        # turn answers its post too, so the day's report names who typed it, not a self-awakening.
        options['answers'] = [t['id'] for t in owed]
        if not commands and all(t.get('via') == 'task' for t in owed):
            # A task's turn: its answer goes to /tasks/, not the Mood's stream (memory-lane services/task_answers.py;
            # Justin, #ramp, 20 Dec 2026).
            options['tasks'] = [t['id'] for t in owed]
        if not commands:
            options['flight'] = flight

        def settled_turn(_outcome):
            self.land(flight)
            self.after_reply(slug, owed, self.replies.pop(flight, None))
        outcome = self.launch(slug, lambda: self.run_turn(slug, session, prompt, **options), after=settled_turn)
        if not self.parallel:
            settled_turn(outcome)
        return settled, outcome

    # --- turns side by side ----------------------------------------------------

    def mine(self, slug):
        """Whether `slug` is a Mood this runner answers: every Mood, or one of
        those it was given -- by its name now, or one it went by before a rename."""
        if self.moods is None:
            return True
        return slug in self.moods or bool(self.known_as.get(slug, set()) & self.moods)

    def free(self, slug):
        """Whether a turn may start in `slug` now: none running there, and a slot free."""
        if not self.parallel:
            return True
        self.running = {s: t for s, t in self.running.items() if t.is_alive()}
        return slug not in self.running and len(self.running) < self.parallel

    def launch(self, slug, turn, after=None):
        """Run `turn()`. Run to its end, its outcome is returned; side by side,
        'started' is, and `after(outcome)` runs on this thread once it ends."""
        if not self.parallel:
            return turn()

        def work():
            try:
                outcome = turn()
            except Exception as e:
                logger.error(f'{slug}: turn failed: {e}')
                outcome = 'failed'
            self.finished.put((slug, after, outcome))

        thread = threading.Thread(target=work, name=f'turn-{slug}', daemon=True)
        self.running[slug] = thread
        thread.start()
        return 'started'

    def reap(self):
        """Settle the turns that have ended since the last look."""
        while True:
            try:
                slug, after, outcome = self.finished.get_nowait()
            except queue.Empty:
                return
            if after:
                try:
                    after(outcome)
                except Exception as e:
                    logger.error(f'{slug}: settling a turn failed: {e}')

    def stopped_at(self, slug):
        """When someone last stopped this agent in `slug`, or None."""
        try:
            stop = (self.api.interrupt(slug, self.agent) or {}).get('interrupt')
        except Exception as e:  # an older server, or a blip: nothing to let go of
            logger.debug(f'{slug}: no word on stops: {e}')
            return None
        return parse_time(stop['at']) if stop and stop.get('at') else None

    def stop_check(self, slug, since):
        """What a running turn asks every few seconds: end now? Yes on an AZ5,
        or if someone pressed stop in `slug` after `since` (ISO), when the
        posts that woke it were made."""
        since = parse_time(since) if since else self.now()

        def stop():
            try:
                state = self.api.interrupt(slug, self.agent) or {}
            except Exception:  # an older server: the AZ5 is still in the pulse
                return self.scram_now()
            if state.get('scram'):
                return True
            at = (state.get('interrupt') or {}).get('at')
            if at and parse_time(at) >= since:
                logger.warning(f'{slug}: stopped by {state["interrupt"].get("by")}')
                return True
            return False
        return stop

    def scram_now(self):
        """Whether an AZ5 is in force: asked while a turn runs, so it ends that turn too."""
        return bool((self.api.pulse(self.agent) or {}).get('scram'))

    def run_turn(self, slug, session_id, prompt, **options):
        """Wake one turn from `session_id` for `slug`; 'woken' or 'failed'."""
        flight = options.pop('flight', None)
        outcome, self.last_reply, _ = self.run_turn_for(slug, session_id, prompt, **options)
        if flight:
            self.replies[flight] = self.last_reply
        return outcome

    THREAD_OF_FOR = 600  # seconds a Mood's parent is remembered: it never changes, but a Mood is made a thread once

    def thread_of(self, slug):
        """The Mood `slug` was opened from as a thread, or None: from the Mood's own look, remembered a while."""
        known = getattr(self, '_thread_of', None)
        if known is None:
            known = self._thread_of = {}
        if slug in known and self.now().timestamp() - known[slug][1] < self.THREAD_OF_FOR:
            return known[slug][0]
        try:
            parent = ((self.api.recent(slug, limit=1) or {}).get('mood') or {}).get('thread_of')
        except Exception:  # can't ask: its own instructions, or none, as before
            return known.get(slug, (None,))[0]
        known[slug] = (parent, self.now().timestamp())
        return parent

    MOODS_ROOT = Path('/moods')  # every Mood's directory, on hunter's disk (Cryptograss:Moods as Directories)

    def mood_dir(self, slug):
        """The directory a new session in `slug` starts in: /moods/<its Mood>, made if it isn't there. A thread
        works in the Mood it came from (threads of threads too), as its forked sessions already do; its worktrees
        go under that Mood's threads/<thread>/. None where there is no /moods (before it's deployed, and tests):
        new sessions start where they always have."""
        if not self.MOODS_ROOT.is_dir():
            return None
        root, seen = slug, set()
        while root not in seen:
            seen.add(root)
            parent = self.thread_of(root)
            if not parent:
                break
            root = parent
        if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_-]*', root or ''):
            return None
        home = self.MOODS_ROOT / root
        try:
            home.mkdir(exist_ok=True)
        except OSError as e:
            logger.warning(f'{slug}: no directory at {home} ({e}); a new session starts where they always have')
            return None
        return home

    def instructions_for(self, slug):
        """(text, record): this agent's instructions for `slug`, as its harness takes them
        (--append-system-prompt), gathered fresh for each turn, so a page saved on PickiPedia holds
        from the next one; and what is recorded of them (instructions.Bundle.record), with when they
        were asked for and made. If they can't be gathered at all, the recovery instructions beside
        this file -- never a turn with none -- and the record says why."""
        requested, record_id = utc_seconds(), str(uuid.uuid4())
        try:
            try:
                from poller.instructions import bundle
            except ImportError:
                from instructions import bundle
            # No block: it would change the instructions every turn (instructions.render says why); the wake
            # carries it instead.
            b = bundle(self.agent, slug, record_id=record_id, others=self.other_agents(), parent=self.thread_of(slug))
            text, record = b.text, b.record()
            self.say_degraded(slug, b.degraded)
        except Exception as e:  # noqa: BLE001 -- the wiki, the cache, anything: the recovery instructions stand
            logger.error(f'{slug}: instructions not gathered ({e}); the recovery instructions stand in')
            self.say_degraded(slug, [f'instructions not gathered: {type(e).__name__}: {e}'[:300]
                                     + '; the recovery instructions stand in'])
            recovery = Path(__file__).with_name('recovery_instructions.md')
            words = recovery.read_text() if recovery.exists() else 'Your instructions could not be gathered.'
            text = (f'<instructions emergent="{self.agent}" mood="{slug}">\n<recovery>\n{words}\n'
                    '</recovery>\n</instructions>')
            record = {'id': record_id, 'emergent': self.agent, 'mood': slug, 'parts': [text], 'stamps': {},
                      'sha256': hashlib.sha256(text.encode()).hexdigest(), 'error': f'{type(e).__name__}: {e}'[:300]}
        block = self.api.block() if hasattr(self.api, 'block') else None
        record.update(requested_at=requested, produced_at=utc_seconds(), commit=self.commit,
                      block=block if isinstance(block, int) else None)
        return text, record

    def say_degraded(self, slug, lines):
        """One plain line in the Mood for the people there when the bundle degrades, said again only when what's
        wrong changes or it's fixed (the server keeps that rule too; this spares it the call on every wake)."""
        try:
            lines = [str(l) for l in lines]
            if self.dry_run or self.state.setdefault('degraded', {}).get(slug, []) == lines:
                return
            if self.api.degraded(slug, lines):
                self.state['degraded'][slug] = lines
        except Exception as e:  # noqa: BLE001 -- a line for people is never a reason to stall the wake
            logger.warning(f'{slug}: could not say the instructions are {"degraded" if lines else "whole"}: {e}')

    @staticmethod
    def turn_line(record):
        """The last line of a wake given instructions: the block, and which recorded bundle they are, so
        the agent can say. In the wake, not the instructions, which stay the same from turn to turn."""
        block = f"It's block {record['block']:,}. " if isinstance(record.get('block'), int) else ''
        return f"\n\n{block}Your instructions this turn are bundle {record['id']} (Special:EmergentBundles)."


    def other_agents(self, ttl=600):
        """The other agents' names, for the roster in its instructions: magenta's list, asked at most every
        ten minutes; the last list stands if magenta can't be asked, and none was ever had means no roster."""
        now = time.time()
        if now - getattr(self, '_agents_at', 0) >= ttl:
            found = self.api.agents() if hasattr(self.api, 'agents') else None
            if found is not None:
                self._agents, self._agents_at = found, now
        return [a for a in getattr(self, '_agents', []) if a != self.agent]

    def record_bundle(self, record, session_id, delivered_at, harness=None):
        """The bundle a turn was given, kept in magenta: delivered_at is when its harness first spoke,
        so it had started with the bundle in hand; None, it never did."""
        record.update(session_id=session_id or '', delivered_at=delivered_at, harness=harness or '')
        try:
            if hasattr(self.api, 'bundle'):
                self.api.bundle(record)
        except Exception as e:  # noqa: BLE001 -- the turn happened; only its record is lost, and said so
            logger.warning(f'bundle {record.get("id")} not recorded: {e}')

    # --- taking a question asked of several, and waiting for another agent --------------

    def after_reply(self, slug, owed, reply):
        """A mention's turn has ended: if it took the question (_TAKE_REPLY), it is woken again at once to answer,
        told so; if it chose to wait for another agent asked too, it waits. A wait not taken is said at its next
        wake, at once, so the question is still answered."""
        take = _TAKE_REPLY.match(reply or '')
        if take and owed:
            to = wait_to(take.group(1))
            now = self.now()
            logger.info(f'{slug}: took it ({to}); answering next')
            # The wait machinery with nothing to wait for: over at the next pass, its note the wake's.
            self.state['waits'][slug] = {'for': [], 'owed': owed, 'since': now.isoformat(), 'until': now.isoformat(),
                                         'refused': TOOK.format(to=to)}
            self.save()
            return
        match = _WAIT_REPLY.match(reply or '')
        if not match or not owed:
            return
        ids = [t['id'] for t in owed]
        allowed = (others_asked(owed, self.agent) + self.state['wait_also'].pop(slug, [])
                   + self.state.setdefault('typing_at_wake', {}).pop(slug, []) + self.people_typing(slug))
        wanted = [n for n in re.split(r'[\s,]+', match.group(1).lower()) if n]
        names = [n for n in wanted if n in allowed]
        again = any(i in self.state['waited'] for i in ids)
        why = None
        if not names:
            why = f"nobody asked here, or handed it on to, goes by {', '.join(wanted) or 'that name'}"
        elif again and not self.at_work(slug, names):
            why = f"{', '.join(names)} {'is' if len(names) == 1 else 'are'} not at work here now"
        now = self.now()
        if why:
            logger.info(f'{slug}: a wait for {match.group(1)!r} not taken: {why}')
            if any(i in self.state.get('wait_refused', []) for i in ids):
                return  # told once already: nothing more to wake it for
            self.state['wait_refused'] = (self.state.get('wait_refused', []) + ids)[-200:]
            self.state['waits'][slug] = {'for': wanted, 'owed': owed, 'since': now.isoformat(), 'until': now.isoformat(),
                                         'refused': f'Your wait for {", ".join(wanted)} was not taken: {why}. Answer now.'}
            self.save()
            return
        # Who was named first, this agent among them: if two wait on each other, that one answers.
        first = next((n for t in owed for n in t.get('mentions') or []
                      if n != t.get('sender') and (n == self.agent or n in names)), self.agent)
        # The question it waits on: the newest of the posts that woke it, as also_asked reads them -- not the
        # moment the wait was taken. An answer that landed between the ask and the wait-taking has to count, or
        # the wait runs out its whole WAIT_FOR on an answer already in the record (Justin, 29 Oct: blu waited for
        # magent, who had answered a minute earlier; blu sat the full five minutes, then got 'has not answered').
        since = max((t.get('created_at') or '' for t in owed), default=now.isoformat())
        self.state['waits'][slug] = {'for': names, 'owed': owed, 'since': since,
                                     'until': (now + WAIT_FOR).isoformat(), 'first': first}
        self.state['waited'] = (self.state['waited'] + ids)[-200:]
        to = wait_to(match.group(2))
        if to:
            self.state['waits'][slug]['to'] = to
        logger.info(f'{slug}: {wait_reason(names, to)}')
        self.hold(slug, wait_reason(names, to), now + WAIT_FOR)
        self.save()

    def people_typing(self, slug, page=None):
        """Who is typing, or recording a voice memo, in `slug` now -- people, never this agent."""
        if page is None:
            try:
                page = self.api.recent(slug, limit=1)
            except Exception:
                return []
        return [n for n in page.get('typing') or () if n != self.agent]

    def at_work(self, slug, names, page=None):
        """Which of `names` are at work in `slug` now: thinking, working, writing -- not held, not idle."""
        if page is None:
            try:
                page = self.api.recent(slug, limit=1)
            except Exception:
                page = {}
        doing = {a.get('emergent'): a.get('doing') for a in page.get('activities') or [] if a.get('emergent')}
        typing = set(page.get('typing') or ())  # a person typing, or recording a memo, is at work too (Justin, 28 Oct)
        return [n for n in names if doing.get(n) not in (None, 'held') or n in typing]

    def wait_again(self, slug, names, page=None):
        """How a woken agent may wait again: for those it waited for still at work. Said after 'Answer now'."""
        busy = self.at_work(slug, names, page)
        if not busy:
            return '.'
        self.state['wait_also'][slug] = busy
        return (f', or, since {", ".join(busy)} {"is" if len(busy) == 1 else "are"} still at work here, reply with '
                f'only <wait for="{busy[0]}" to="a few words"/> to wait on.')

    def check_waits(self):
        """{slug: the mentions to answer now} for each wait that's over: they answered, or finished without
        answering, or they're waiting for this agent and it was named first. While they're at work (or waiting
        for this one, named first), it goes on: checked again every WAIT_FOR, with no turn spent, and shown so."""
        over = {}
        changed = False
        for slug, wait in list(self.state['waits'].items()):
            names, since, now = wait['for'], parse_time(wait['since']), self.now()
            if wait.get('refused'):
                note = wait['refused']
            else:
                try:
                    page = self.api.recent(slug, limit=60)
                except Exception:
                    page = {}
                doing = {a.get('emergent'): a for a in page.get('activities') or [] if a.get('emergent')}
                said = [t for t in page.get('turns') or []
                        if t.get('sender') in names and parse_time(t['created_at']) > since and ended(t)]
                busy = self.at_work(slug, names, page)
                waiting_on_me = [n for n in names if (doing.get(n) or {}).get('doing') == 'held'
                                 and str((doing.get(n) or {}).get('why') or '').startswith('waiting for ')
                                 and self.agent in waited_for((doing.get(n) or {}).get('why'))]
                who = ', '.join(names)
                if said and not busy:
                    note = (f'You chose to wait for {who}. {who} has answered: it is in what was said here, below.'
                            + self.handed_on(slug, said, names, page))
                elif waiting_on_me and wait.get('first') == self.agent:
                    note = f'You chose to wait for {who}, and {who} is waiting for you; you were named first. Answer now.'
                elif busy or waiting_on_me or now < parse_time(wait['until']):
                    # At work, or about to be: the wait goes on, checked in on again in WAIT_FOR.
                    if now >= parse_time(wait['until']):
                        wait['until'] = (now + WAIT_FOR).isoformat()
                        changed = True
                    self.hold(slug, wait_reason(names, wait.get('to', '')), wait['until'])
                    continue
                else:
                    note = (f'You chose to wait for {who}; {who} {"is" if len(names) == 1 else "are"} not at work here, '
                            'and has not answered since. Answer now.')
            del self.state['waits'][slug]
            self.wait_notes[slug] = note
            over[slug] = wait['owed']
        if over or changed:
            self.save()
        return over

    def handed_on(self, slug, said, names, page):
        """What an answer waited for handed on: agents it mentioned who are at work here now, to wait for in turn."""
        agents = set(page.get('emergents') or {})
        named = [n for t in said for n in t.get('mentions') or []
                 if n not in names and n != self.agent and n != t.get('sender') and n in agents]
        busy = [n for n in dict.fromkeys(named) if n in self.at_work(slug, named, page)]
        if not busy:
            return ' Answer now.'
        self.state['wait_also'][slug] = busy
        return (f' {", ".join(names)} mentioned {", ".join(busy)}, at work here now. Answer now, or reply with only '
                f'<wait for="{busy[0]}" to="a few words"/> to wait for {busy[0]} in turn.')

    # A turn that brought nothing back -- no words, nothing spent, its harness saying it failed (a provider's
    # error: "Provider finish_reason: error", 25 Oct) -- is tried once more; if that fails too, the Mood is told,
    # in a line, rather than left to read the quiet as an answer.
    RETRY_PAUSE = 5  # seconds before the second try
    NOTHING_USD = 0.001

    def run_turn_for(self, slug, session_id, prompt, **options):
        """Wake one turn; (outcome, reply, what it cost). Safe to run beside others. One that comes back with
        nothing, failed, is tried once more (RETRY_PAUSE), and the Mood told if it fails again."""
        stop = self.stop_check(slug, options.get('since'))
        prompt = self.fill_candidates(slug, session_id, prompt, options)
        outcome, reply, cost, failure = self.run_turn_once(slug, session_id, prompt, dict(options))
        if failure and failure['retry'] and not (stop and stop()):
            logger.warning(f'{slug}: came back with nothing ({failure["why"]}); trying once more')
            time.sleep(self.RETRY_PAUSE)
            options.pop('new_session', None)  # a session of its own, from the same one
            outcome, reply, more, failure = self.run_turn_once(slug, session_id, prompt, dict(options))
            cost += more
            if failure:
                failure['why'] += ' (tried twice)'
        if failure and not self.dry_run:
            try:
                self.api.quiet(slug, f"couldn't answer: {failure['why']}"[:300], by='failed')
            except Exception as e:  # the log has it
                logger.warning(f'{slug}: could not say the turn failed: {e}')
        return outcome, reply, cost

    RUNNING_EVERY = 120  # seconds between "still running" (mood_view.RUNNING_FOR is 300)

    def heartbeat(self, slug, tasks=None):
        """Tell the Mood, until the returned event is set, that this agent's turn there is still running:
        a tool call can run half an hour and write nothing, and the record alone then reads it as dead
        (Justin, #usage, 28 Oct). Ends by saying it has ended, so the Mood needn't wait out the lapse."""
        done = threading.Event()
        if self.dry_run or not getattr(self.api, 'key', None):
            return done
        since = time.time()

        def say(value):
            try:
                if tasks:
                    self.api.running(slug, value, tasks=tasks)
                else:
                    self.api.running(slug, value)
            except Exception as e:  # the indicator lapsing is no reason to stall a turn
                logger.warning(f'{slug}: could not say whether the turn is running: {e}')

        def beat():
            while not done.is_set():
                say(since)
                done.wait(self.RUNNING_EVERY)
            say(None)

        threading.Thread(target=beat, daemon=True).start()
        return done

    def refresh_fresh_soon(self, run=None):
        """Start a background refresh of ~/workspace/.fresh, unless one began within FRESH_EVERY: the turn never
        waits on GitHub, and the copies are at most one refresh behind (re, blu, 29 Oct)."""
        if self.workspace is None:
            return False
        with self.fresh_lock:
            now = self.now()
            if self.fresh_at is not None and now - self.fresh_at < FRESH_EVERY:
                return False
            self.fresh_at = now

        def work():
            try:
                self.fresh_problems = refresh_fresh(self.workspace, run=run)
            except Exception as e:  # noqa: BLE001
                self.fresh_problems = [str(e)[:200]]
            self.fresh_done_at = self.now()
        if self.dry_run:
            return False
        thread = threading.Thread(target=work, name='fresh', daemon=True)
        thread.start()
        self.fresh_thread = thread
        return True

    def fresh_line(self):
        """A line for the wake only when the last finished refresh failed somewhere."""
        if not self.fresh_problems:
            return ''
        when = getattr(self, 'fresh_done_at', None)
        return '\n\n' + FRESH_FAILED.format(when=f'{when:%H:%MZ}' if when else 'the last try',
                                            why='; '.join(self.fresh_problems))

    def run_turn_once(self, slug, session_id, prompt, options):
        """One try: (outcome, reply, what it cost, failure). failure, if it came back with no words: {'why',
        'retry'}, retry if nothing was spent and its harness said it failed (not a stop, not its budget)."""
        new_session = options.pop('new_session', None) or str(uuid.uuid4())
        answers = options.pop('answers', None)
        crosstalk = options.pop('crosstalk', False)
        tasks = options.pop('tasks', None)  # a task's turn: the task lines it answers (heartbeat)
        began = self.now().isoformat()
        if session_id is None:  # a new session starts in its Mood's directory; one resumed stays where it ran
            home = self.mood_dir(slug)
            if home:
                options['cwd'] = str(home)
        bundled = None
        self.refresh_fresh_soon()
        stale = self.fresh_line()
        if stale:
            at = prompt.rfind('</mood-wake>')
            prompt = prompt[:at].rstrip('\n') + stale + '\n' + prompt[at:] if at >= 0 else prompt + stale
        if self.instructions:
            options['system'], bundled = self.instructions_for(slug)
            line = self.turn_line(bundled)
            at = prompt.rfind('</mood-wake>')
            prompt = prompt[:at].rstrip('\n') + line + '\n' + prompt[at:] if at >= 0 else prompt + line
        if hasattr(self.waker, 'harness_for'):  # two harnesses: settled here, so the poster suits it
            options['harness'] = options.get('harness') or self.waker.harness_for(options.get('model'))
        poster = None
        if self.streamer:
            # A fork goes on from the session it copied; a poster that can say
            # so (pi_harness.EventsPoster) is told which.
            takes = getattr(getattr(self.streamer, '__code__', None), 'co_varnames', ())
            extra = {'forked_from': session_id} if 'forked_from' in takes else {}
            if 'harness' in takes and options.get('harness'):
                extra['harness'] = options['harness']
            poster = self.streamer(slug, new_session, **extra)
        if poster is not None and options.get('effort'):
            poster.effort = options['effort']
        if poster is not None:
            poster.full_tools = bool(options.get('full'))
            if answers:
                poster.answers = list(answers)
        if poster is not None and hasattr(poster, 'claim'):
            # Its session is this Mood's before it starts: a fork repeats the history it copied under that
            # history's ids, and the watcher, seeing them first, would file it where they were (a thread's
            # parent Mood; MoodSession.claim_by_history).
            poster.claim()
        if isinstance(poster, StreamPoster) and prompt.lstrip().startswith('<mood-wake'):
            # The wake itself, into the record: Claude Code's -p never echoes its prompt (Pi does), so re's and
            # blu's turns there said nothing of what woke them, and the status page's spend by kind couldn't
            # tell a mention from an unasked look (#usage, 28 Oct). As the transcript would have it, from -p:
            # filed as the poller's (claude_code_v2.poller_or).
            poster.put({'type': 'user', 'uuid': str(uuid.uuid5(uuid.NAMESPACE_URL, f'wake:{new_session}')),
                        'session_id': new_session, 'timestamp': datetime.now(timezone.utc).isoformat(),
                        'message': {'role': 'user', 'content': prompt}})
        stop = self.stop_check(slug, options.pop('since', None))
        heard = {}  # when the harness first spoke: it had started, with its instructions in hand
        limits = {}  # the newest of the Claude plan's windows the turn heard of, each by its name
        on_event = poster.put if poster else None
        if bundled is not None:
            def on_event(event, put=on_event):
                heard.setdefault('at', utc_seconds())
                if put:
                    put(event)

        def on_event(event, put=on_event):
            # Claude Code says, as it goes, how much of the plan's rolling windows is used: kept, and said once
            # the turn is over (memory-lane services/plan.py), since the plan is paid in shares, not dollars.
            if isinstance(event, dict) and event.get('type') == 'rate_limit_event' \
                    and isinstance(event.get('rate_limit_info'), dict):
                info = event['rate_limit_info']
                limits[info.get('rateLimitType') or ''] = info
            if put:
                put(event)
        beating = self.heartbeat(slug, tasks=tasks)
        try:
            new_session, reply = self.waker.wake(session_id, prompt, new_session_id=new_session,
                                                 on_event=on_event, stop=stop,
                                                 **options)
        except Exception as e:
            logger.error(f'{slug}: wake failed, not retrying: {e}')
            if 'tool loop' in str(e):  # the guard's kill: purge what it left, and tell the next wake
                self.compact_after_loop(slug, new_session, str(e))
                self.note_loop(slug, str(e))
            if bundled is not None:
                self.record_bundle(bundled, new_session, heard.get('at'), options.get('harness'))
            if poster:  # close the turn in the Mood, or it shows as working until it times out
                subtype = 'loop_detected' if ('tool loop' in str(e)) else 'error_during_execution'
                poster.put({'type': 'result', 'subtype': subtype, 'is_error': True,
                            'session_id': new_session, 'uuid': str(uuid.uuid4())})
                poster.close()
            return 'failed', None, 0.0, {'why': failure_why(e), 'retry': False}
        finally:
            beating.set()
            for info in (limits.values() if not self.dry_run else ()):
                try:
                    self.api.plan(info)
                except Exception as e:  # the meter missing a reading is no reason to fail the turn
                    logger.warning(f'{slug}: could not say how much of the plan is used: {e}')
        if poster:
            poster.close()
        if bundled is not None:
            self.record_bundle(bundled, new_session, heard.get('at'), options.get('harness'))
        cost = (getattr(self.waker, 'last_result', None) or {}).get('run_cost_usd')
        ending = (getattr(self.waker, 'last_result', None) or {}).get('subtype') or ''
        command = (getattr(self.waker, 'last_result', None) or {}).get('local_command')
        error = (getattr(self.waker, 'last_result', None) or {}).get('error')
        said = ('stayed silent' if _SILENT_REPLY.match(reply or '') else f'ran /{command}' if command
                else f'replied {len(reply)} chars' if reply else f'ended without a word ({ending or "no reply"})')
        if error:
            said += f': {error}'
        if not crosstalk and not command and (reply or '').strip():
            # What others say from here to its end is looked at once it has ended; a look at crosstalk
            # doesn't itself leave one, so two agents' looks can't keep waking each other. Only after a turn
            # that spoke, or chose silence: one that failed said nothing to look back on.
            self.after_turns[slug] = (began, prompt)  # and what it was shown: that, it saw
        logger.info(f'{slug}: ' + (f'woke {session_id} as {new_session}' if session_id else f'started {new_session}')
                    + f'; {said}'
                    + (f'; ${cost:.4f}' if isinstance(cost, (int, float)) else '')
                    + (f'; streamed {poster.sent}, lost {poster.failed}' if poster else ''))
        cost = cost if isinstance(cost, (int, float)) else 0.0
        failure = None
        if not (reply or '').strip() and not command and (error or ending.startswith('error')):
            failure = {'why': error or ending,
                       # Nothing spent, its harness saying it failed: a provider's hiccup, worth a second try.
                       # Not a turn over its budget or its turns (error_max_*), which would only fail again.
                       'retry': cost < self.NOTHING_USD and not ending.startswith('error_max')}
        elif self.state.get('loop', {}).pop(slug, None) is not None:
            self.save()  # a turn that ended well: the loop warning has done its work
        return 'woken', reply, cost, failure

    def prompt(self, slug, owed, full=False, again=()):
        if all(t.get('via') == 'web' for t in owed):
            why = 'this was posted from the web, where no session is listening.'
        elif all(t.get('via') == 'trouble' for t in owed):
            why = "voice mode reported a failure here; nobody typed this (memory-lane services/voice_trouble.py)."
        elif all(t.get('via') == 'task' for t in owed):
            why = 'one of your tasks was started here (memory-lane services/tasks.py).'
        elif all(t.get('via') in UNLISTENED and t.get('sender') == self.agent for t in owed):
            why = 'you handed this over to yourself here, from another Mood.'
        elif all(t.get('via') in UNLISTENED for t in owed):
            why = 'another emergent handed this over to you here.'
        elif all(self.unlistened(t) for t in owed):
            why = 'another emergent mentioned you here, from its own session.'
        else:
            why = f'nobody answered this in {int(self.grace.total_seconds() // 60)} minutes.'
        # Woken by a pin, no @ said (voice mode's pill; memory-lane services/wake_pins.py): say so, or the post
        # reads as if it weren't to it at all.
        pinned_by = sorted({t['sender'] for t in owed if t.get('summoned')})
        if pinned_by:
            why += (f" {' and '.join(pinned_by)} pinned you in voice mode here, so every voice memo they post here "
                    "wakes you, @ or not.")
        # Whose say-so a PickiPedia sign-in's wake rests on: the key holder who lent it (/lend), and how.
        for t in owed:
            if t.get('tier') == 'wiki' and t.get('lent'):
                how = 'with your full tools' if t['lent'] == 'tools' else 'look-only'
                by = t.get('lent_by') or 'someone with an SSH key'
                why += (f" {t['sender']} signs in with PickiPedia; {by} lent them waking ({how}, until "
                        f"{(t.get('lent_until') or '')[:16]}Z)."
                        + (f" Your tools this turn rest on {by}'s trust in them." if t['lent'] == 'tools' else ''))
                break
        lines = mention_opening(slug, why)
        budget = MAX_PROMPT_CHARS
        for turn in owed:
            text = _WRAPPER_TAG.sub(r'‹\1\2', turn['text'])
            entry = f"[{turn['sender']}, {turn['created_at'][:16]}Z] {text}"
            if len(entry) > budget:
                entry = entry[:max(budget, 0)] + ' [cut: too long to pass on]'
            budget -= len(entry)
            lines.append(entry)
        owed_end = len(lines)
        # What was said here since the agent last spoke: web posts reach no
        # session, so this is the only way it hears them -- all of it, within
        # its budget, the older part summarized when it doesn't fit. A post
        # that links a message has it read from there instead.
        owed_ids = {t['id'] for t in owed}
        linked = linked_message(owed)
        page = None
        try:
            if linked:
                where = linked[0] or slug
                if where == LOOK_UP:
                    where = self.api.mood_of(linked[1]) or slug
                said = [t for t in self.api.turns_from(where, linked[1]) if t['id'] not in owed_ids]
                note = ('From the message linked, as it was said (newest last):' if where == slug
                        else f'From the message linked in the Mood "{where}", as it was said there (newest last):')
            else:
                page = self.api.recent(slug, limit=400)
                recent = page['turns']
                said = since_last_word(recent, self.agent, before_id=owed[0]['id'], silences=page.get('quiet') or ())
                said = [t for t in said if t['id'] not in owed_ids]
                note = 'What was said here since you last spoke (newest last):'
                if not said:  # it spoke just before: a little of what led here, for orientation
                    said = [t for t in recent if t['id'] not in owed_ids][-6:]
                    note = 'The Mood lately, for context (newest last):'
        except Exception:
            said = []
        if said:
            room = min(self.catch_up_chars(slug), max(MAX_PROMPT_CHARS - sum(len(l) for l in lines) - 8000, 4000))
            window, cost = self.fit(said, room)
            self.spend(cost)
            lines += ['', note, *window]
        # Who else the same posts asked, and whether they're at work here now; and its own settings here,
        # if someone changed them since it last spoke here.
        try:
            info = page or self.api.recent(slug, limit=1)
            waited = slug in self.wait_notes or any(t['id'] in self.state.get('waited', []) for t in owed)
            lines[owed_end:owed_end] = also_asked(owed, self.agent, info, may_wait=not waited, texts=self.texts) + (
                ['', self.wait_notes.pop(slug)] if slug in self.wait_notes else [])
            lines += settings_changed(self.agent, info, texts=self.texts)
        except Exception:
            pass
        # Taken here from another Mood for this agent, not yet shown to it.
        handed = self.handed_lines(slug, lambda: page or self.api.recent(slug, limit=400), again=again)
        if handed:
            lines += ['', wake_line(self.texts, 'handed', HANDED_NOTE), *handed]
        incorporate, handing = incorporate_of(owed), handoff_of(owed)
        if handing and not incorporate:
            to, about = handing
            lines += ['', wake_line(self.texts, 'handoff', HANDOFF_ASK, to=to, about=f' ({about})' if about else '')]
        if incorporate or handing:
            if incorporate:
                lines += self.incorporate_brief(*incorporate, parent=slug)
            # No length line at all: the ask says how long and what goes in it. The Mood's (brief, say) would cut it
            # short, and 'thorough' is about chat -- "explain your reasoning" -- not a handoff (Justin, 27 Oct).
            extras = self.extras_lines(slug, length=False)
        else:
            extras = self.extras_lines(slug)
        return '\n'.join(lines + extras + self.footer(slug, full))

    def handed_lines(self, slug, page, again=()):
        """What's been handed to the agent in this Mood and not shown it yet, as prompt lines; marked shown in the
        ledger as they go into a prompt (never on a dry run: nothing is delivered). `again`: ids a cut-off turn
        was shown, owed once more with its retry."""
        self._carry_aliases(slug)
        self.handed_now = (slug, [])
        try:
            page = page()
            ledger = self.state['handed']
            if slug not in ledger:  # the first look here: the stale ones count as shown, and only now
                ledger[slug] = stale_handoffs(page, self.agent, self.now())[-200:]
            events = handed_events(page, self.agent, shown=set(ledger[slug]) - set(again))
        except Exception:
            events = []
        ids = [e['id'] for e in events if e.get('id')]
        self.handed_now = (slug, ids)
        if ids and not self.dry_run:
            self.state['handed'][slug] = ([i for i in self.state['handed'].get(slug, []) if i not in ids] + ids)[-200:]
        return handoff_lines(events)

    def handoff_options(self, slug):
        """An /incorporate's or /handoff's effort: the handoff's own. Never its own model: the turn resumes this Mood's
        session, and another model reads all of it again uncached (Justin, 27 Oct: "a cache miss")."""
        return {'effort': self.knob(slug, 'handoff_effort', 'high')}

    def incorporate_brief(self, thread, note='', parent=''):
        """The /incorporate ask, and the thread's record word for word (its newest INCORPORATE_ROOM characters)."""
        candidates = [f'{parent}.{thread}', thread] if parent and '.' not in thread else [thread]
        turns, err = None, None
        for name in candidates:
            try:
                got = self.api.recent(name, limit=1000)
                if name != thread and not got.get('mood') and not got.get('turns'):
                    continue
                thread = ((got.get('mood') or {}).get('slug')) or name
                turns = got['turns']
                break
            except Exception as e:  # noqa: BLE001
                err = e
        lines = ['', wake_line(self.texts, 'incorporate', INCORPORATE_ASK, thread=thread)]
        if note:
            lines += ['', f'Asked to be sure of: {note}']
        if turns is None:
            return lines + ['', f"(#{thread}'s record could not be read here ({err}): read it with read_mood.)"]
        kept, size = [], 0
        for turn in reversed(turns):
            size += min(len(turn.get('text', '')), EACH_MAX) + 40
            if kept and size > INCORPORATE_ROOM:
                break
            kept.insert(0, turn)
        older = len(turns) - len(kept)
        return lines + ['', f'#{thread}, as it was said (newest last)'
                        + (f'; {older} earlier posts not shown, read_mood has them' if older else '') + ':',
                        *transcript_of(kept, limit=INCORPORATE_ROOM + 10_000, each=EACH_MAX)]

    def catch_up_chars(self, slug):
        """How much a wake reads word for word here, in characters (the knob is in tokens)."""
        tokens = self.knob(slug, 'catch_up_tokens', self.catch_up_tokens)
        try:
            return int(tokens) * CHARS_PER_TOKEN
        except (TypeError, ValueError):
            return self.catch_up_tokens * CHARS_PER_TOKEN

    def fit(self, turns, room, new_ids=()):
        """(lines, cost): the newest turns word for word within `room` characters,
        any one up to EACH_MAX; the older ones that don't fit, summarized."""
        kept, size = [], 0
        for turn in reversed(turns):
            n = min(len(turn.get('text', '')), EACH_MAX) + 40
            if kept and size + n > room:
                break
            kept.insert(0, turn)
            size += n
        older = turns[:len(turns) - len(kept)]
        lines, cost = [], 0.0
        if older:
            if self.screen:
                summary, cost = self.screen.digest('\n'.join(transcript_of(older, limit=60_000, each=2000)))
                lines += [f'While you were away, {len(older)} earlier posts, in short:',
                          summary or '(the summary failed; the posts are in the Mood if you need them)', '',
                          'The newest, as they were posted:']
            else:
                lines += [f'[{len(older)} earlier posts not shown here; the Mood has them]']
        lines += transcript_of(kept, set(new_ids), limit=room + 10_000, each=EACH_MAX)
        return lines, cost

    def extras_lines(self, slug, verbosity=None, length=True):
        try:  # one look at the Mood, for both
            page = self.api.recent(slug, limit=200)
        except Exception:
            page = None
        return (self.typing_lines(page, slug) + self.pronoun_lines(page) + self.local_time_lines(page) + self.announced_lines(slug, page) + self.reacted_lines(slug, page)
                + self.nearmiss_lines(slug, page) + self.brief_lines(slug, page)
                + self.candidates_slot(slug)
                # Open polls, on every kind of wake: a quiet look too (re's review of #157).
                + (open_polls(self.agent, page) if page else [])
                + (wake_extras(verbosity or self.knob(slug, 'verbosity', 'normal'), slug, self.texts) if length else []))

    def candidates_slot(self, slug):
        """The open candidates, asked now and kept for this wake; in the prompt, a slot that fill_candidates
        fills once the turn's session is known. Nothing if memory-lane can't say."""
        found = self.api.candidates() if hasattr(self.api, 'candidates') else None
        if found is None:
            return []
        if not hasattr(self, '_candidates_found'):
            self._candidates_found = {}
        self._candidates_found[slug] = found
        return [CANDIDATES_SLOT]

    def fill_candidates(self, slug, session_id, prompt, options):
        """The prompt with its candidates slot filled, as the turn goes out: the whole list unless this turn
        resumes the session last told of them in this Mood, then only what changed (candidate_news). Each turn
        forks a new session id, so what's kept is the id this turn makes: a turn that never ran made no session,
        and the next resumes an older one and is told the whole list again."""
        if CANDIDATES_SLOT not in prompt:
            return prompt
        found = getattr(self, '_candidates_found', {}).pop(slug, None) or []
        told = self.state.setdefault('candidates_told', {}).get(slug) or {}
        seen = told.get('seen') if session_id and told.get('session') == session_id else None
        lines = candidate_news(self.texts, found, seen) if found or seen else []
        options.setdefault('new_session', str(uuid.uuid4()))
        self.state['candidates_told'][slug] = {'session': options['new_session'],
                                               'seen': {candidate_key(c): candidate_line(c) for c in found}}
        self.save()
        said = '\n'.join(lines)
        return prompt.replace('\n' + CANDIDATES_SLOT, '\n' + said if said else '').replace(CANDIDATES_SLOT, said)

    def pronoun_lines(self, page):
        """Who's here (the Mood's emergents and people) and their pronouns, those that pass the allowlist.
        The one woken comes first, as "you": left out, its own read as unset under the line's default
        (re, #emergence, 2 Nov 2026)."""
        said = (page or {}).get('pronouns') or {}
        if not said:
            return []
        listed = self.texts.listed(PRONOUNS_PAGE) if self.texts is not None and hasattr(self.texts, 'listed') else None
        known = listed or PRONOUNS_KNOWN
        mine = pronouns_shown(said.get(self.agent), known)
        shown = [(n, pronouns_shown(p, known)) for n, p in sorted(said.items()) if n != self.agent]
        shown = ([f'you ({mine})'] if mine else []) + [f'{n} ({p})' for n, p in shown if p]
        return ['', wake_line(self.texts, 'pronouns', PRONOUNS_NOTE, said='; '.join(shown))] if shown else []

    def local_time_lines(self, page):
        """What time it is where each is, for those who've set a time zone on their own account (Justin,
        #interfaces, 5 Nov 2026: "you're always confused about what time it is for me"). The one woken first,
        as "you". A zone is said only if this machine knows it; a fixed offset (+05:30) as it is."""
        zones = (page or {}).get('zones') or {}
        if not zones:
            return []
        now = self.now()
        shown = []
        for name, zone in [(self.agent, zones.get(self.agent))] + sorted((n, z) for n, z in zones.items() if n != self.agent):
            local = local_time(now, zone)
            if local:
                shown.append(f'{"you" if name == self.agent else name} {local}')
        return ['', wake_line(self.texts, 'local-time', LOCAL_TIME_NOTE, said='; '.join(shown))] if shown else []

    def brief_lines(self, slug, page):
        """The Mood's to-do list has moved on from its summary, or waits on people with none: who's woken here knows
        the work, so is asked to write it (Justin, #docs-tests-qa, 28 Dec 2026: "an always-updated executive summary")."""
        behind = (page or {}).get('todo_brief') or {}
        if behind.get('missing'):
            return ['', wake_line(self.texts, 'todo-brief-missing', BRIEF_MISSING, slug=slug, count=behind['missing'])]
        said = ', '.join(f'{behind[k]} {k}' for k in ('new', 'done') if behind.get(k))
        return ['', wake_line(self.texts, 'todo-brief-behind', BRIEF_BEHIND, slug=slug, said=said)] if said else []

    def typing_lines(self, page, slug=None):
        """Who is typing or recording here right now (Justin, 28 Oct: "the emergents are able to see both and
        consider whether you might want to wait"): a line, and how to wait for them."""
        typing = [n for n in (page or {}).get('typing') or () if n != self.agent]
        if slug:
            # Kept for the reply: a keystroke counts as typing for 8 s (views_moods.TYPING_FOR), a turn takes longer,
            # so by its end they'd seem to have stopped and the wait this line offered was refused (Justin, 4 Nov).
            self.state.setdefault('typing_at_wake', {})[slug] = typing
        if not typing:
            return []
        rec = set((page or {}).get('recording') or ())
        said = '; '.join(f"{n} is {'recording a voice memo' if n in rec else 'typing'}" for n in typing)
        return ['', wake_line(self.texts, 'typing', TYPING_NOTE, said=said, first=typing[0])]

    def _carry_aliases(self, slug):
        """Carry any ledger entries kept under a name `slug` went by before a rename (self.known_as)."""
        for old in (getattr(self, 'known_as', None) or {}).get(slug, ()):
            for key in ('handed', 'announced', 'reacted', 'nearmiss', 'consider'):
                d = self.state.get(key)
                if isinstance(d, dict) and old in d and slug not in d:
                    d[slug] = d.pop(old)

    def announced_lines(self, slug, page):
        """/announce made in other Moods, not yet told to it here (memory-lane services/announce.py), once each."""
        self._carry_aliases(slug)
        found = (page or {}).get('announcements') or []
        told = self.state.setdefault('announced', {})
        mine = set(told.get(slug) or ())
        fresh = [a for a in found if a.get('id') not in mine]
        if not fresh:
            return []
        told[slug] = (list(mine) + [a['id'] for a in fresh])[-200:]
        self.save()
        return ['', wake_line(self.texts, 'announced', ANNOUNCED_NOTE),
                *[f"[announced by {a.get('by')} in #{a.get('from_mood')} (#m-{a.get('message')}), {str(a.get('created_at'))[:16]}Z] {a.get('text') or ''}"
                  for a in fresh]]  # the form magenta finds to say the turn heard it (mood_view.HEARD)

    def reacted_lines(self, slug, page):
        """What's new among the reactions to its posts here (reactions_to), told once: the first time it's
        woken in a Mood, what was there already is only noted."""
        if page is None:
            return []
        self._carry_aliases(slug)
        known = self.state.setdefault('reacted', {})
        first = slug not in known
        lines, keys = reactions_to(self.agent, page, set(known.get(slug) or ()))
        known[slug] = keys[-2000:]
        self.save()
        if first or not lines:
            return []
        return ['', wake_line(self.texts, 'reacted', REACTED_NOTE), *lines]

    def nearmiss_lines(self, slug, page):
        """Its own replies here that ended with a control tag after other words (near_misses), told once: what
        was there before its first wake in a Mood is only noted, as reactions are."""
        if page is None:
            return []
        self._carry_aliases(slug)
        known = self.state.setdefault('nearmiss', {})
        first = slug not in known
        lines, keys = near_misses(self.agent, page, set(known.get(slug) or ()))
        known[slug] = keys[-2000:]
        self.save()
        if first or not lines:
            return []
        return ['', wake_line(self.texts, 'nearmiss', NEAR_MISS_NOTE), *lines]

    # --- the consider loop ------------------------------------------------------
    #
    # Besides answering mentions, the agent may speak up of its own accord.
    # Every few seconds the runner looks at every Mood at once (one request,
    # /api/moods/pulse/). It *considers* -- spends tokens -- only when:
    #
    #   - people posted from the web, nobody is typing, the agent isn't
    #     already at work there, and it's been quiet a few seconds: a burst is
    #     one consideration, and nobody is interrupted mid-thought. (A post
    #     typed into a terminal has a live session listening; a post that
    #     mentions the agent is answered by the mention path.) Or:
    #   - nothing at all has been said for a long while: 1000 looks, about
    #     50 minutes. Each long quiet that ends silent doubles the next wait,
    #     and a person speaking resets it. After half a day with nobody
    #     there, the Mood is left to rest until someone comes back.
    #
    # What a consideration costs is mostly reading the agent's context: a
    # ~200k-token session costs about $1.25 to read cold (cache write, about
    # $6.25 a million tokens, 2026-10-01) and $0.10-0.20 warm, within an
    # hour of its last turn. Long-quiet looks are usually cold; the half-day
    # rest bounds them to about three per quiet stretch.
    #
    # New posts are considered in two stages. A small model screens them
    # (ClaudeCodeScreen); it may only let pass what is plainly not for the
    # agent, and what it lets pass shows as a dashed dot, marked as the
    # screen's -- the record never passes off a reflex as the agent's
    # judgment. Anything else wakes the agent itself, who may speak or reply
    # <silent>why</silent>. A long quiet skips the screen: wondering what's
    # happening is the agent's own business.
    #
    # Budgets bound it: full considerations per Mood per hour, and dollars
    # a day across screens and considerations (mentions aren't counted).

    IDLE_REST = timedelta(hours=12)

    def crosstalk_once(self):
        """Each Mood where a turn of the agent's has ended since the last look, and anyone else spoke while it
        ran: one look at that, asking only whether it bears on what the agent just said. [(slug, outcome)].
        A mention among it is the mention path's, which wakes the agent with all of it (poll_once runs first);
        a person's web post looked at here isn't looked at again by consider_mood."""
        if not self.consider_enabled:
            self.after_turns.clear()
            return []
        done = []
        for slug, kept in list(self.after_turns.items()):
            began, shown = kept if isinstance(kept, tuple) else (kept, '')
            if not self.free(slug):
                continue  # still running (or a new turn began, which leaves its own): look after
            self.after_turns.pop(slug, None)
            st = self.state['consider'].get(slug)
            if st is None or self.listening(slug) != 'on' or not self.within_budget(slug, self.look_usd(slug), hourly=False):
                continue
            try:
                recent = self.api.recent(slug, limit=200)
                since = parse_time(began)
                # Only what the turn didn't see: a post made as it was being woken can land after it began and
                # still be in its prompt (Justin, 26 Oct: a look "and as best I can tell, there was no crosstalk").
                posts = [t for t in recent['turns'] if parse_time(t['created_at']) > since
                         and t.get('sender') != self.agent and self.agent not in t.get('mentions', [])
                         and not seen_in(t, shown)]
                if not posts or any(self.agent in t.get('mentions', []) for t in recent['turns']
                                    if parse_time(t['created_at']) > since):
                    continue  # nothing said meanwhile; or it was asked, and the mention path answers all of it
                web = [t for t in posts if t.get('is_human') and t.get('via') == 'web']
                if web:
                    st['web_seen'], st['web_seen_at'] = web[-1]['id'], web[-1]['created_at']
                    self.save()
                lines, cost = self.catch_up(slug, recent, posts)
                self.spend(cost)
                prompt = '\n'.join(crosstalk_opening(slug, began) + lines + ['', crosstalk_ask(self.texts)]
                                   + self.extras_lines(slug) + self.footer(slug))
                outcome = self.consider_wake(slug, prompt, crosstalk=True)
            except Exception as e:  # one Mood's trouble is not every Mood's
                logger.error(f'{slug}: looking at crosstalk failed: {e}')
                continue
            logger.info(f'{slug}: crosstalk during the last turn ({len(posts)} posts): {outcome}')
            done.append((slug, outcome))
        return done

    def consider_once(self, pulse=None):
        """One look at every Mood; [(slug, outcome)] for those considered."""
        if not self.consider_enabled:
            return []
        if pulse is None:
            try:
                pulse = self.api.pulse(self.agent)
            except Exception as e:
                logger.error(f'pulse failed: {e}')
                return []
            self.settings = {m['slug']: m.get('settings') or {} for m in pulse.get('moods', [])}
        done = []
        for m in pulse.get('moods', []):
            if not self.mine(m['slug']) or not self.ours(m['slug']):
                continue  # another runner's to consider: screening it here would only duplicate its dots
            if m.get('archived'):
                continue  # out of the list: answers mentions there, never speaks up unasked
            try:
                outcome = self.consider_mood(m)
            except Exception as e:  # one Mood's trouble is not every Mood's
                logger.error(f"{m.get('slug')}: considering failed: {e}")
                continue
            if outcome:
                done.append((m['slug'], outcome))
        return done

    OURS_FOR = timedelta(seconds=60)
    # A session file this big is an attractor as much as a transcript: every repeated phrase in it makes
    # repeating that phrase likelier still (re's 750k-token heap, 30 Oct). Past it, start fresh.
    SESSION_BYTES_CAP = 4 * 1024 * 1024
    # How long the wakes after a tool-loop kill are told of it (AFTER_LOOP), and what the compaction
    # after one keeps: the work, not the attractor's own words.
    LOOP_FOR = timedelta(hours=6)
    LOOP_KEEP = ('the task being worked on and anything learned from it; not the repeated tool calls that '
                 'ended the last turn, nor the text around them')

    def note_loop(self, slug, why):
        """A turn the tool-loop guard ended here: remembered, so the next wakes there are told what happened
        and warned to break the pattern, instead of walking straight back into it."""
        at = why.find('tool loop')  # the guard's own words, not its harness's preamble
        self.state.setdefault('loop', {})[slug] = {
            'at': self.now().isoformat(), 'why': (why[at:] if at >= 0 else why)[:300]}
        self.save()

    def loop_note(self, slug):
        """Why the last turn here was killed for looping, while it's fresh (LOOP_FOR); None otherwise."""
        noted = self.state.get('loop', {}).get(slug)
        if noted and self.now() - parse_time(noted['at']) < self.LOOP_FOR:
            return noted['why']
        return None

    def footer(self, slug, full=False):
        """The wake's close (wake_footer), with the last tool-loop kill here told while it's fresh."""
        return wake_footer(full, self.texts, loop=self.loop_note(slug))

    def compact_after_loop(self, slug, session_id, why):
        """A turn the tool-loop guard killed leaves its repeats in the session it ran in, and the next wake
        resumes that session: compact it first, or the attractor's own words re-seed it (magent, 30 Oct).
        Only a harness that compacts on request does; the fork it leaves is claimed as this Mood's, so
        the next wake resumes the compacted one, not the loop's."""
        if self.dry_run or session_id is None:
            return None
        compact = getattr(self.waker, 'compact', None)
        if compact is None:
            return None
        poster = None
        try:
            compact_id, _ = compact(session_id, self.LOOP_KEEP)
            if compact_id and self.streamer:
                takes = getattr(getattr(self.streamer, '__code__', None), 'co_varnames', ())
                poster = self.streamer(slug, compact_id,
                                       **({'forked_from': session_id} if 'forked_from' in takes else {}))
                if hasattr(poster, 'claim'):
                    poster.claim()
            if compact_id:
                logger.info(f'{slug}: compacted {session_id[:8]} after a tool-loop kill: '
                            f'the next wake resumes {compact_id[:8]}')
            return compact_id
        except Exception as e:  # noqa: BLE001 -- a failed compaction is no reason to fail the turn again
            logger.warning(f'{slug}: could not compact after a tool-loop kill: {e}')
            return None
        finally:
            if poster:
                poster.close()


    @staticmethod
    def task_how(owed):
        """{'model', 'effort'} a task's page asks for (memory-lane services/tasks.py), over the Mood's settings:
        only when every turn owed is a task's, so a person's post that comes in with it is answered as the Mood
        is set. Two tasks asking differently: the first's."""
        if not owed or not all(t.get('via') == 'task' for t in owed):
            return {}
        return {k: next((t[k] for t in owed if t.get(k)), None) for k in ('model', 'effort')}

    def session_for(self, slug, sessions, model=None):
        """(session, opening): which of the agent's sessions in `slug` (newest first) a turn there
        resumes, and what it's told first. The newest, unless the Mood's model (or the task's, `model`) runs on the other of two
        harnesses (Harnesses): then that harness's newest, told it has been away; past the size cap
        (the Mood's session_cap_mb, else SESSION_BYTES_CAP), a new session, told why; with none, a new
        session (None), told where to catch up. Only asked once the newest is this machine's."""
        if not sessions:
            return None, []
        newest = sessions[0]
        size = getattr(self.waker, 'session_bytes', lambda s: 0)(newest)
        cap = int(self.knob(slug, 'session_cap_mb', 0) or 0) * 1024 * 1024 or self.SESSION_BYTES_CAP
        if size > cap:
            logger.info(f'{slug}: session {newest[:8]} is {size / 1048576:.1f}MB, past the '
                        f'{cap / 1048576:.0f}MB cap: starting a fresh session')
            return None, oversized_session_opening(slug, newest, size, cap, self.instructions, self.texts)
        harness_for = getattr(self.waker, 'harness_for', None)
        if harness_for is None:
            return newest, []
        harness, was = harness_for(model or self.knob(slug, 'model')), self.waker.owner(sessions[0])
        if was in (None, harness):
            return sessions[0], []
        own = next((s for s in sessions if self.waker.wakers[harness].can_wake(s)), None)
        if own:
            logger.info(f'{slug}: back on {harness}, from {own}')
            return own, harness_back_opening(slug, was, harness, self.waker.last_touched(own), self.texts)
        logger.info(f'{slug}: moving to {harness}: a new session there')
        return None, harness_new_opening(slug, was, harness, self.instructions, self.texts)

    def ours(self, slug):
        """Whether this runner can wake the agent in `slug`: its newest session there
        is on this machine. Asked at most once a minute per Mood."""
        known = self.resumable.get(slug)
        if known and self.now() - known[1] < self.OURS_FOR:
            return known[0]
        try:
            sessions = self.api.sessions(slug, self.agent)
            mine = bool(sessions) and self.waker.can_wake(sessions[0])
        except Exception as e:
            logger.warning(f'{slug}: could not tell whose it is: {e}')
            mine = False
        self.resumable[slug] = (mine, self.now())
        return mine

    def consider_mood(self, m):
        slug, now = m['slug'], self.now()
        self._carry_aliases(slug)
        newest, web, human = m.get('newest'), m.get('last_web_post'), m.get('last_human')
        st = self.state['consider'].get(slug)
        if st is None:  # first sight: nothing said before now is owed a thought
            self.state['consider'][slug] = {
                'web_seen': web and web['id'], 'web_seen_at': web and web['created_at'],
                'newest_seen': newest and newest['id'],
                'emergent_seen': newest and newest['id'], 'emergent_seen_at': newest and newest['created_at'],
                # From now, not from the last word: a runner just started (or
                # deployed) shouldn't greet every quiet Mood at once.
                'quiet_since': now.isoformat(),
                'idle_after': None, 'wakes': []}
            self.save()
            return None
        if newest and newest['id'] != st['newest_seen']:  # something was said: the quiet starts over
            st['newest_seen'], st['quiet_since'] = newest['id'], newest['created_at']
            self.save()
        if self.listening(slug) != 'on':
            return None  # hushed: what's posted meanwhile waits, to be caught up on afterwards
        if not self.free(slug):
            return None  # a turn is under way here (or every slot is busy): look again after
        busy = bool(m.get('typing')) or m.get('activity') is not None
        debounce = timedelta(seconds=self.knob(slug, 'consider_after', self.debounce.total_seconds()))

        # Another emergent's words are something to consider too, as a person's are (Justin, 26 Oct: "I _want_
        # emergent messages to trigger consideration ... it's quite plausible that during that time you'll actually
        # discover something useful"). Never its own; the wakes and the harness's notes aren't anyone's words.
        if 'emergent_seen' not in st:  # first sight of this rule: what was said before now isn't owed a look
            st['emergent_seen'] = newest and newest['id']
            st['emergent_seen_at'] = newest and newest['created_at']
            self.save()
        emergent = (newest and newest['id'] != st.get('emergent_seen')
                    and newest.get('sender') not in (self.agent, 'mood-poller', 'harness')
                    and not (human and newest['id'] == human['id']))
        fresh_web = web and web['id'] != st['web_seen']
        if fresh_web or emergent:
            latest = max(parse_time(x['created_at']) for x in ([web] if fresh_web else []) + ([newest] if emergent else []))
            if busy or now - latest < debounce:
                return None  # let them finish
            recent = self.api.recent(slug, limit=200)
            seen_at = parse_time(st['web_seen_at']) if st.get('web_seen_at') else None
            agent_seen_at = parse_time(st['emergent_seen_at']) if st.get('emergent_seen_at') else None
            posts = [t for t in recent['turns']
                     if (t.get('is_human') and t.get('via') == 'web' and (seen_at is None or parse_time(t['created_at']) > seen_at))
                     or (not t.get('is_human') and t.get('sender') != self.agent
                         and (agent_seen_at is None or parse_time(t['created_at']) > agent_seen_at))]
            if fresh_web:
                st['web_seen'], st['web_seen_at'] = web['id'], web['created_at']
                st['idle_after'] = None  # a person spoke: back to the first wait
            if newest:
                st['emergent_seen'], st['emergent_seen_at'] = newest['id'], newest['created_at']
            self.save()
            # A mention is answered by the mention path, whose prompt carries
            # the conversation around it; only what came after is left.
            asked = [t for t in posts if self.agent in t.get('mentions', [])]
            if asked:
                last_asked = max(parse_time(t['created_at']) for t in asked)
                posts = [t for t in posts if parse_time(t['created_at']) > last_asked]
            # What it has spoken (or stayed quiet) after, it has seen: a turn's prompt carries the Mood up to then,
            # and what came during a turn has its crosstalk look. Not owed a second (Justin, 26 Oct: magent looked
            # again at re's post, which its crosstalk turn had just answered).
            own = [parse_time(t['created_at']) for t in recent['turns'] + list(recent.get('quiet') or ())
                   if t.get('sender') == self.agent]
            if own:
                posts = [t for t in posts if parse_time(t['created_at']) > max(own)]
            if not posts:
                return None
            return self.consider_posts(slug, recent, posts)

        idle_first = self.knob(slug, 'idle_after', self.idle_first)
        if busy or not idle_first or not human or now - parse_time(human['created_at']) > self.IDLE_REST:
            return None
        wait = st.get('idle_after') or idle_first
        quiet_for = now - parse_time(st['quiet_since'])
        if quiet_for.total_seconds() < wait:
            return None
        def settle(outcome):
            st['idle_after'] = None if outcome == 'spoke' else wait * 2
            st['quiet_since'] = self.now().isoformat()  # the next long quiet counts from here
            self.save()

        outcome = self.consider_quiet(slug, quiet_for, after=settle, first=st.get('idle_after') is None)
        if outcome != 'started':
            settle(outcome)
        return outcome

    def catch_up(self, slug, recent, posts):
        """Prompt lines for what's new (marked ►) and what led to it: what was said
        since the agent last spoke here, within its budget, the older part
        summarized when it doesn't fit. Returns (lines, cost)."""
        new_ids = {t['id'] for t in posts}
        upto = parse_time(posts[-1]['created_at'])
        context = [t for t in recent['turns'] if parse_time(t['created_at']) <= upto]
        said = since_last_word(context, self.agent, silences=recent.get('quiet') or ())
        if not any(t['id'] in new_ids for t in said):  # its last word came after them: just the new
            said = [t for t in context if t['id'] in new_ids]
        # A little of what led here, when it spoke just before.
        lead = [t for t in context[:len(context) - len(said)] if t['id'] not in new_ids][-4:]
        return self.fit(lead + said, self.catch_up_chars(slug), new_ids)

    def consider_posts(self, slug, recent, posts):
        if not self.within_budget(slug, self.look_usd(slug)):
            return 'over budget'
        lines, cost = self.catch_up(slug, recent, posts)
        self.spend(cost)
        discretion = self.knob(slug, 'discretion', 'normal')
        # The screen exists to let small talk pass by; where the people want
        # the agent chatty, small talk is for it too.
        if self.screen and discretion != 'chatty':
            mood = recent.get('mood') or {}
            prompt = '\n'.join([f"Mood: {mood.get('title', slug)} -- {mood.get('description', '')}",
                                 'Recent conversation, newest last; ► marks what is new:', '',
                                 *lines[-60:], '',
                                 f'Should {self.agent} look closely at the new posts?'])
            # Reserved has a bar of its own, which the screen holds to; normal lets anything in doubt through.
            ask = self.screen.reserved if discretion == 'reserved' and hasattr(self.screen, 'reserved') else self.screen
            verdict, reason, screen_cost = ask(prompt)
            self.spend(screen_cost)
            if verdict == 'dismiss':
                if not self.dry_run and not self.api.quiet(slug, reason or 'not for me', by='screen', cost=screen_cost):
                    logger.info(f'{slug}: screened (no runner key, so no dot): {reason}')
                logger.info(f'{slug}: screened: {reason}')
                return 'screened'
        handed = self.handed_lines(slug, lambda: recent)
        prompt_lines = (consider_opening(slug) + [*lines] + (['', wake_line(self.texts, 'handed', HANDED_NOTE), *handed] if handed else [])
                        + ['', consider_ask(discretion, self.texts)])
        return self.consider_wake(slug, '\n'.join(prompt_lines + self.extras_lines(slug) + self.footer(slug)))

    def consider_quiet(self, slug, quiet_for, after=None, first=True):
        cost = self.look_usd(slug)
        if self.too_costly(slug, cost, say=first):  # said once a quiet stretch
            return 'too costly'
        if not self.within_budget(slug, cost):
            return 'over budget'
        recent = self.api.recent(slug, limit=12)
        minutes = int(quiet_for.total_seconds() // 60)
        # The screen looks first, as for posts: only what it passes wakes the agent itself.
        if self.screen and hasattr(self.screen, 'quiet'):
            mood = recent.get('mood') or {}
            verdict, reason, screen_cost = self.screen.quiet('\n'.join(
                [f"Mood: {mood.get('title', slug)} -- {mood.get('description', '')}",
                 f'Nothing has been said here for {minutes} minutes. Its last turns, newest last:', '',
                 *transcript_of(recent['turns']), '', f'Should {self.agent} look in now?']))
            self.spend(screen_cost)
            if verdict == 'dismiss':
                if not self.dry_run and not self.api.quiet(slug, reason or 'nothing waiting on me', by='screen', cost=screen_cost):
                    logger.info(f'{slug}: quiet screened (no runner key, so no dot): {reason}')
                logger.info(f'{slug}: quiet screened: {reason}')
                return 'screened'
        lines = quiet_opening(slug, minutes) + [*transcript_of(recent['turns']), '', wake_line(self.texts, 'quiet', QUIET_ASK)]
        return self.consider_wake(slug, '\n'.join(lines + self.extras_lines(slug) + self.footer(slug)), after=after)

    # --- arrivals: someone has just signed in -----------------------------------
    def greet_arrivals(self, pulse):
        """A look at each new sign-in, to greet them if it knows them; [(slug, outcome)]."""
        arrivals = pulse.get('arrivals') or []
        st = self.state.get('arrivals')
        if st is None:  # first run: sign-ins from before it started aren't news
            self.state['arrivals'] = {'seen': [a['id'] for a in arrivals], 'greeted': {}}
            self.save()
            return []
        done = []
        for a in arrivals:
            slug = a.get('mood')
            if a['id'] in st['seen'] or not slug:
                continue
            if not (self.mine(slug) and self.ours(slug)):
                continue  # another runner's Mood: its runner greets
            if not self.free(slug):
                continue  # a turn under way there: look again next time round
            st['seen'] = (st['seen'] + [a['id']])[-200:]
            self.save()
            outcome = self.greet(slug, a)
            if outcome:
                done.append((slug, outcome))
        return done

    def greet(self, slug, a):
        who = a.get('who')
        if not who or who == self.agent:
            return None
        if self.listening(slug) != 'on' or self.knob(slug, 'discretion', 'normal') == 'reserved':
            return None  # not speaking up unasked here
        if a.get('last_said') and self.now() - parse_time(a['last_said']) < GREET_GAP:
            return 'around'  # they never left
        greeted = self.state['arrivals']['greeted'].get(who)
        if greeted and self.now() - parse_time(greeted) < GREET_GAP:
            return 'greeted'  # a second device, say
        self.state['consider'].setdefault(slug, {})
        cost = self.look_usd(slug)
        if self.too_costly(slug, cost, say=False):  # a dot is no greeting
            return 'too costly'
        if not self.within_budget(slug, cost):
            return 'over budget'
        self.state['arrivals']['greeted'][who] = self.now().isoformat()
        self.save()
        recent = self.api.recent(slug, limit=8)
        lines = arrival_opening(slug, a, self.now()) + transcript_of(recent.get('turns', []))
        logger.info(f'{slug}: {who} signed in; looking whether to greet them')
        return self.consider_wake(slug, '\n'.join(lines + ['', wake_line(self.texts, 'arrival', ARRIVAL_ASK)] + self.extras_lines(slug) + self.footer(slug)))

    def consider_wake(self, slug, prompt, after=None, crosstalk=False):
        """Wake the agent itself to consider; 'spoke', 'silent', 'failed' or 'elsewhere'. `crosstalk`: a look at
        what was said during its last turn, which leaves no look of its own (crosstalk_once)."""
        sessions = self.api.sessions(slug, self.agent)
        if not sessions or not self.waker.can_wake(sessions[0]):
            return 'elsewhere'
        session, switched = self.session_for(slug, sessions)
        if session is None:
            # Its model moved it to a harness with no session here: a mention starts one, a look doesn't.
            logger.info(f'{slug}: not considering: no session here on the harness its model runs on')
            return 'elsewhere'
        prompt = '\n'.join(switched) + prompt if switched else prompt
        if self.dry_run:
            logger.info(f'{slug}: would consider, waking {session} with:\n{prompt}')
            return 'silent'
        st = self.state['consider'][slug]
        st['wakes'] = [w for w in st.get('wakes', []) if self.now() - parse_time(w) < timedelta(hours=1)]
        if not crosstalk:
            # A look at crosstalk isn't counted against the hour's unasked looks (25 Oct: busy stretches spent
            # them all on crosstalk): it's once per turn already, and never leaves one of its own. The day's
            # dollars still hold it.
            st['wakes'].append(self.now().isoformat())
        self.save()  # recorded before the turn runs, as for mentions
        # The cap is for what the consideration does, on top of reading the
        # session: a cold read of a long one alone can pass $4, and a cap below
        # it ends the turn after its first response, before it can look anything up.
        cold = getattr(self.waker, 'cold_read_usd', lambda s: 0.0)(session)
        # One effort, asked or unasked (Justin, 28 Oct): a look in uses the same as a mention does.
        options = dict(effort=self.knob(slug, 'mention_effort', self.mention_effort), budget=self.consider_budget + cold,
                       model=self.knob(slug, 'model'), crosstalk=crosstalk)

        def turn():
            outcome, reply, cost = self.run_turn_for(slug, session, prompt, **options)
            if outcome == 'failed' or not (reply or '').strip():
                return 'failed', cost  # a turn that said nothing didn't speak: the wait still doubles
            return ('silent' if _SILENT_REPLY.match(reply) else 'spoke'), cost

        def settle(result):
            outcome, cost = result if isinstance(result, tuple) else (result, 0.0)
            self.spend(cost or 0.0)
            if after:
                after(outcome)

        if not self.parallel:
            outcome, cost = turn()
            self.spend(cost or 0.0)
            return outcome
        return self.launch(slug, turn, after=settle)

    def agent_wake_limit(self, slug):
        return self.knob(slug, 'agent_wakes_per_hour', self.agent_wakes_per_hour)

    def agent_wake_allowed(self, slug):
        """Whether another agent's mention may wake this one here now."""
        hour_ago = self.now() - timedelta(hours=1)
        recent = [w for w in self.state['agent_wakes'].get(slug, []) if parse_time(w) > hour_ago]
        self.state['agent_wakes'][slug] = recent
        return len(recent) < self.agent_wake_limit(slug)

    # A session's context read into a cold prompt cache costs about 12x what
    # it costs read from a warm one (writes at 1.25x the input price, reads
    # at 0.1x); the cache lives an hour at most.
    CACHE_LIFE = timedelta(hours=1)
    WARM_SHARE = 0.08

    def look_usd(self, slug):
        """About what waking the agent in `slug` costs just to read its session
        there: a cold read, unless it ran within the cache's life. 0 if the
        harness can't say (Pi's sessions, for now)."""
        try:
            sessions = self.api.sessions(slug, self.agent)
        except Exception:
            return 0.0
        if not sessions:
            return 0.0
        cold = getattr(self.waker, 'cold_read_usd', lambda s: 0.0)(sessions[0])
        touched = getattr(self.waker, 'last_touched', lambda s: None)(sessions[0])
        if touched and self.now() - touched < self.CACHE_LIFE:
            return cold * self.WARM_SHARE
        return cold

    def too_costly(self, slug, cost, say=True):
        """Whether a look nobody asked for would cost too much just to read
        the session; if so, and `say`, a dot in the Mood says why."""
        if cost <= self.quiet_look_max_usd:
            return False
        reason = (f'a look would cost about ${cost:.2f} just to read my session here, cold: '
                  f'not worth it unasked (after a /compact it costs cents)')
        logger.info(f'{slug}: not looking: {reason}')
        if say:
            self.dot(slug, reason)
        return True

    def within_budget(self, slug, projected=0.0, hourly=True):
        """Whether a consideration may run: under the Mood's hourly count (not asked of a look at crosstalk:
        hourly=False), and today's spend plus what this one is `projected` to cost under the day's dollars."""
        hour_ago = self.now() - timedelta(hours=1)
        per_hour = self.knob(slug, 'considers_per_hour', self.considers_per_hour)
        wakes = [w for w in self.state['consider'].get(slug, {}).get('wakes', []) if parse_time(w) > hour_ago]
        if hourly and len(wakes) >= per_hour:
            logger.warning(f'{slug}: would consider, but {per_hour} this hour already')
            return False
        per_day = self.budget.get('consider_usd_per_day', self.consider_usd_per_day)
        if self.spent_today() >= per_day:
            logger.warning(f"{slug}: would consider, but today's ${per_day:.2f} is spent")
            return False
        if projected and self.spent_today() + projected > per_day:
            # 2026-10-16: the third $4 look started at $8.19 and ended at $12.32.
            logger.warning(f"{slug}: would consider, but ${projected:.2f} more would pass today's ${per_day:.2f}")
            return False
        return True

    def spent_today(self):
        today = self.now().date().isoformat()
        if self.state['spend'].get('day') != today:
            self.state['spend'] = {'day': today, 'usd': 0.0}
        return self.state['spend']['usd']

    def spend(self, usd):
        self.spent_today()
        self.state['spend']['usd'] = round(self.state['spend']['usd'] + float(usd or 0), 6)
        self.save()

    def advance_since(self, mentions, handled):
        """Move `since` up to the newest mention with nothing unhandled before it."""
        since = self.state['since']
        ordered = sorted((m['turn'] for m in mentions), key=lambda t: t['created_at'])
        seen = {t['id']: t['created_at'] for t in ordered}
        # A handoff the agent sent itself is owed a turn as anyone's mention is: held behind a turn under
        # way, it must come back from the API on the next pass (11 Dec 2026: two were held, then gone).
        owed = [parse_time(t['created_at']) for t in ordered
                if (t['sender'] != self.agent or t.get('via') == 'handoff') and t['id'] not in handled]
        for turn in ordered:
            # The API returns created_at > since, so since must stay strictly
            # before anything still owed, even a mention at the same instant.
            if owed and parse_time(turn['created_at']) >= owed[0]:
                break
            since = turn['created_at']
        self.state['since'] = since
        # Only ids newer than `since` can come back from the API; forget the rest.
        self.state['handled'] = sorted(i for i in handled
                                       if i in seen and parse_time(seen[i]) > parse_time(since))
        self.state['wakes'] = self.recent_wakes()


RUNNER_KEY_FILE = '~/.config/magenta/runner_key'


def runner_key():
    """The runner's key: from the environment, else from the file hunter's
    container startup writes (the poller is started by `su -`, which leaves
    the container's environment behind). '' if neither has it."""
    key = os.environ.get('MEMORY_LANE_RUNNER_KEY', '').strip()
    if key:
        return key
    try:
        return Path(RUNNER_KEY_FILE).expanduser().read_text().strip()
    except OSError:
        return ''


def build_parser():
    parser = argparse.ArgumentParser(description=__doc__.split('\n\n')[0])
    parser.add_argument('--emergent', dest='agent', default='magent')
    parser.add_argument('--base', default=os.environ.get('MEMORY_LANE_URL', DEFAULT_BASE))
    parser.add_argument('--state', default='~/.local/state/magenta/mood_poller.json')
    parser.add_argument('--log', default='~/.local/state/magenta/mood_poller.log',
                        help="Also log here, beside the state, in the agent's home: a log in the container's "
                             "/tmp goes with it when a deploy recreates it ('' for none)")
    parser.add_argument('--interval', type=float, default=1.0, help='Seconds between looks (two cheap GETs)')
    parser.add_argument('--grace', type=int, default=600, help='Seconds to leave for a live session to answer')
    parser.add_argument('--max-wakes-per-hour', type=int, default=30)
    parser.add_argument('--parallel', type=int, default=8,
                        help='Turns at once, at most one per Mood (0: one at a time, each run to its end)')
    parser.add_argument('--model', default=None)
    parser.add_argument('--harness', choices=('claude-code', 'pi'), default='claude-code',
                        help="What runs the agent's turns: Claude Code, or Pi (poller/pi_harness.py), which "
                             "posts memory-lane's own record events")
    parser.add_argument('--also-harness', choices=('claude-code', 'pi'), default=None,
                        help="A second harness, for the models the first doesn't run (Harnesses): a Mood whose "
                             "model is Anthropic's runs on Claude Code, another vendor's (vendor/model) on Pi")
    parser.add_argument('--pi', default='pi', help="Pi's executable, with --harness pi")
    parser.add_argument('--pi-sessions', default='~/.local/state/magenta/pi-sessions',
                        help='Where Pi keeps the sessions the runner starts and forks')
    parser.add_argument('--mention-effort', default='high', help='Effort for a turn woken by a mention')
    parser.add_argument('--full-timeout', type=int, default=None,
                        help='Seconds a turn with full tools may run at most (default: no limit; others: 900)')
    parser.add_argument('--quiet-limit', type=int, default=1500,
                        help='Seconds of silence after which a turn with full tools is presumed hung and ended')
    parser.add_argument('--moods', default='',
                        help="Comma-separated: answer only these Moods (a Mood's own container); default all")
    parser.add_argument('--full-tools-for', default='justin',
                        help="Comma-separated: people whose posts wake with full tools however they're signed "
                             "in. Anyone signed in with an SSH key gets them anyway (MoodPoller.trusted)")
    parser.add_argument('--no-consider', action='store_true', help='Answer mentions only; never speak up unasked')
    parser.add_argument('--considers-per-hour', type=int, default=6, help='Full considerations per Mood per hour')
    parser.add_argument('--consider-usd-per-day', type=float, default=10.0,
                        help='Dollars a day for screens and considerations (mentions are not counted)')
    parser.add_argument('--consider-budget', type=float, default=3.0,
                        help='Dollar cap on one consideration: enough to read a big session cold (~$1.25)')
    parser.add_argument('--quiet-look-max-usd', type=float, default=0.75,
                        help='Skip a look nobody asked for (a long quiet, a greeting) that would cost more than '
                             'this just to read the session cold; mentions are never skipped')
    parser.add_argument('--screen-model', default='haiku', help="The screen's model; 'none' skips the screen")
    parser.add_argument('--debounce', type=int, default=10, help='Seconds of quiet before considering new posts')
    parser.add_argument('--idle-first', type=int, default=3000,
                        help='Seconds of silence before the first unprompted look (doubles each silent one)')
    parser.add_argument('--new-sessions', choices=('auto', 'yes', 'no'), default='auto',
                        help="Start a session in a Mood that has none (a new Mood's first mention). "
                             "auto: only when answering every Mood (no --moods)")
    parser.add_argument('--new-cwd', default='~/workspace', help='Where a new Mood\'s first session starts')
    parser.add_argument('--wiki-rules', choices=('yes', 'no'), default='yes',
                        help="The dials' texts from PickiPedia (Cryptograss:Moods/Dials); no: this file's own only")
    parser.add_argument('--wiki-rules-editors', default=','.join(EDITORS),
                        help="PickiPedia names whose revisions of that page count (comma-separated)")
    parser.add_argument('--emergent-wakes-per-hour', dest='agent_wakes_per_hour', type=int, default=10,
                        help="Wakes per Mood per hour owed only to other agents' mentions")
    parser.add_argument('--only-poller', choices=('yes', 'no'), default='no',
                        help="This is the agent's only poller: a session of its not on this disk was lost "
                             "(its home went with its container), so a mention starts it over from the record")
    # Retired with poller/letter.md: still taken, and ignored, until hunter's container_startup stops passing it.
    parser.add_argument('--letter', default=None, help=argparse.SUPPRESS)
    parser.add_argument('--fresh', choices=['yes', 'no'], default='yes',
                        help='Keep ~/workspace/.fresh/<repo>: read-only copies of each checkout\'s main, refreshed in '
                             'the background at most every ten minutes, for look-only turns to read current code')
    parser.add_argument('--instructions', '--rules-bundle', dest='instructions', action='store_true',
                        help="Give each turn the agent's instructions from PickiPedia as system prompt "
                             "(poller/instructions.py); --rules-bundle is the old name, until the inventory says this one")
    parser.add_argument('--once', action='store_true')
    parser.add_argument('--dry-run', action='store_true', help='Log what would be woken; change nothing')
    return parser


def main(argv=None):
    args = build_parser().parse_args(argv)

    handlers = [logging.StreamHandler()]
    if args.log:
        log = Path(args.log).expanduser()
        try:
            log.parent.mkdir(parents=True, exist_ok=True)
            handlers.append(RotatingFileHandler(log, maxBytes=5_000_000, backupCount=3))
        except OSError as e:
            print(f'not logging to {log}: {e}', file=sys.stderr)
    logging.basicConfig(level=logging.INFO, format='%(asctime)s [%(levelname)s] %(message)s', handlers=handlers)
    # The runner's key, from the vault via the hunter deploy. Without it,
    # woken turns run but reach no Mood: the transcript watcher is retired.
    key = runner_key()

    def harness(name, model):
        """(waker, streamer) for one harness."""
        if name == 'pi':
            try:
                from poller.pi_harness import EventsPoster, PiWaker
            except ImportError:  # run as a script from its own directory, as deployed
                from pi_harness import EventsPoster, PiWaker
            waker = PiWaker(pi=args.pi, model=model, session_dir=args.pi_sessions, new_cwd=args.new_cwd,
                            quiet_limit=args.quiet_limit)
            # Without a key, nothing reaches the Mood.
            logger.info(f'waking {args.agent} through {waker.harness()}, streaming its turns to their Moods'
                        if key else 'no runner key: a Pi turn reaches no Mood without one')
            return waker, ((lambda slug, session, forked_from=None: EventsPoster(
                args.base, key, slug, session, harness=waker.harness(), forked_from=forked_from)) if key else None)
        waker = ClaudeCodeWaker(model=model, full_timeout=args.full_timeout, quiet_limit=args.quiet_limit,
                                new_cwd=args.new_cwd)
        logger.info('streaming Claude Code turns straight to their Moods' if key else
                    'no MEMORY_LANE_RUNNER_KEY: a Claude Code turn reaches no Mood without one')
        return waker, ((lambda slug, session, forked_from=None: StreamPoster(args.base, key, slug, session))
                       if key else None)

    waker, streamer = harness(args.harness, args.model)
    if args.also_harness and args.also_harness != args.harness:
        # --model is the first's; the second only runs a model named for it, so it needs no default.
        other, other_streamer = harness(args.also_harness, None)
        waker = Harnesses({args.harness: waker, args.also_harness: other}, args.harness)
        streamers = {args.harness: streamer, args.also_harness: other_streamer}
        streamer = ((lambda slug, session, forked_from=None, harness=None: streamers[harness or args.harness](
            slug, session, forked_from=forked_from)) if key else None)
    # The screen is a Claude Code call; with Pi, the agent looks for itself.
    screen = (None if args.screen_model == 'none' or args.harness == 'pi'
              else ClaudeCodeScreen(agent=args.agent, model=args.screen_model))
    poller = MoodPoller(MoodAPI(args.base, key=key), waker,
                          agent=args.agent, start_new={'auto': None, 'yes': True, 'no': False}[args.new_sessions],
                          state_path=Path(args.state).expanduser(), grace=args.grace,
                          max_wakes_per_hour=args.max_wakes_per_hour, parallel=args.parallel, dry_run=args.dry_run, streamer=streamer,
                          mention_effort=args.mention_effort, screen=screen, consider=not args.no_consider,
                          considers_per_hour=args.considers_per_hour,
                          consider_usd_per_day=args.consider_usd_per_day, consider_budget=args.consider_budget,
                          debounce=args.debounce, idle_first=args.idle_first,
                          full_tools_for=[n.strip() for n in args.full_tools_for.split(',') if n.strip()],
                          moods=[n.strip() for n in args.moods.split(',') if n.strip()] or None,
                          agent_wakes_per_hour=args.agent_wakes_per_hour,
                          only_poller=args.only_poller == 'yes', quiet_look_max_usd=args.quiet_look_max_usd,
                          texts=None if args.wiki_rules == 'no' else WikiTexts(editors=args.wiki_rules_editors.split(',')),
                          instructions=args.instructions,
                          fresh_workspace=None if args.fresh == 'no' else Path.home() / 'workspace')
    report_at = 0.0
    while True:
        # What the harness can run, for the model menu: at start, and again a day on
        # (new keys arrive with a redeploy, which restarts this anyway); after a
        # failure, again in a quarter of an hour.
        if hasattr(waker, 'catalog') and key and not args.dry_run and time.time() >= report_at:
            report_at = time.time() + 15 * 60
            try:
                catalog = waker.catalog()
                if catalog is None:
                    logger.warning('reporting models: the harness listed none')
                elif poller.api.report_models(args.agent, catalog):
                    report_at = time.time() + 24 * 3600
                    logger.info(f"reported {sum(len(v['models']) for v in catalog['vendors'])} models, "
                                f"{sum(v['usable'] for v in catalog['vendors'])} vendors usable")
            except Exception as e:  # the menu can wait; the poller can't
                logger.warning(f'could not report models: {e}')
        try:
            poller.cycle()
        except Exception as e:  # keep looking; one bad pass is not a reason to stop
            logger.error(f'poll failed: {e}')
        if args.once:
            return 0
        time.sleep(args.interval)


if __name__ == '__main__':
    sys.exit(main())
