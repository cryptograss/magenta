"""A real Pi turn, translated by the runner and posted as record events,
becomes the same kind of rows any turn does (poller/pi_harness.py)."""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import uuid
from pathlib import Path

from django.test import TestCase, override_settings
from unittest import TestCase as PlainCase  # for tests that need no database

from conversations.models import Message, Mood, ThinkingEntity, ToolResult, ToolUse
from poller.pi_harness import EventsPoster, LoopGuard, PiTranslator, PiWaker

FIXTURE = Path(__file__).with_name('fixtures') / 'pi-1.1.0-turn.jsonl'  # Pi 1.1.0, local model, 2026-10-11
KEY = 'k' * 64
SESSION = '01a12c78-a26d-70bf-9a54-ad9e286ba1d3'
COST_SESSION = 'c0575e55-0000-4000-8000-000000000001'


def translated(session=SESSION):
    t = PiTranslator(session, turn='t1')
    events = []
    for line in FIXTURE.read_text().splitlines():
        events += t.feed(json.loads(line))
    return t, events


class TranslatorTest(TestCase):

    def test_a_real_run_becomes_a_turn_of_record_events(self):
        t, events = translated()
        self.assertEqual([e['type'] for e in events],
                         ['turn_started', 'user_message', 'tool_call', 'tool_result', 'assistant_message', 'turn_ended'])
        prompt, call, result, reply, ended = events[1:]
        self.assertEqual(prompt['from'], 'mood-poller')
        self.assertIn('Use the read tool', prompt['text'])  # Pi says the prompt; Claude Code's -p doesn't
        self.assertEqual((call['name'], call['call_id']), ('read', result['call_id']))
        self.assertEqual(call['input']['path'], 'x.txt')
        self.assertIn('banjo', result['output'])
        self.assertEqual(reply['model'], 'qwen2.5-1.5b-instruct-q4_k_m')
        self.assertEqual((ended['outcome'], ended['stop_reason']), ('completed', 'end_turn'))
        self.assertEqual(ended['usage']['input'], 1438 + 36)  # summed over the run's two model responses
        self.assertEqual(t.reply, reply['text'])

    def test_ids_are_the_same_every_time_and_differ_by_session(self):
        _, once = translated()
        _, again = translated()
        _, other = translated(session=str(uuid.uuid4()))
        ids = lambda evs: [e.get('id') for e in evs if e['type'] not in ('turn_started', 'turn_ended')]
        self.assertEqual(ids(once), ids(again))
        self.assertFalse(set(ids(once)) & set(ids(other)))

    def test_the_system_prompt_is_not_recorded(self):
        _, events = translated()
        self.assertFalse(any('expert coding assistant' in json.dumps(e) for e in events))

    def test_a_refused_call_ends_the_turn_saying_why(self):
        # re on Anthropic through Pi, 2026-10-19: the subscription refused, and the Mood saw nothing.
        t = PiTranslator(SESSION)
        refusal = ('400 {"type":"error","error":{"type":"invalid_request_error","message":"Third-party apps now '
                   'draw from your extra usage, not your plan limits."}}')
        t.feed({'type': 'session', 'timestamp': '2026-10-19T17:29:36.413Z'})
        said = t.feed({'type': 'message_end', 'message': {'role': 'assistant', 'content': [], 'stopReason': 'error',
                                                          'errorMessage': refusal, 'usage': {}}})
        self.assertEqual(said, [])
        ended = t.feed({'type': 'agent_settled'})[0]
        self.assertEqual(ended['outcome'], 'failed')
        self.assertIn('Third-party apps', ended['error'])

    def test_a_text_on_the_way_to_a_tool_call_is_not_the_turns_end(self):
        # re, 27 Oct: Pi turns carried no stop, so every progress line read as an ended turn to the poller.
        t = PiTranslator(SESSION)
        t.feed({'type': 'session', 'timestamp': '2026-10-27T10:54:00.000Z'})
        on_the_way = t.feed({'type': 'message_end', 'message': {
            'role': 'assistant', 'stopReason': 'toolUse', 'usage': {},
            'content': [{'type': 'text', 'text': 'Checking the deploy.'},
                        {'type': 'toolCall', 'id': 'c1', 'name': 'read', 'arguments': {'path': 'x'}}]}})
        self.assertEqual([e['type'] for e in on_the_way], ['assistant_message', 'tool_call'])
        self.assertEqual(on_the_way[0]['stop_reason'], 'tool_use')
        answer = t.feed({'type': 'message_end', 'message': {
            'role': 'assistant', 'stopReason': 'stop', 'usage': {},
            'content': [{'type': 'text', 'text': 'Yes, redeploy.'}]}})
        self.assertEqual(answer[0]['stop_reason'], 'end_turn')

    def test_a_compaction_and_an_aborted_run(self):
        t = PiTranslator(SESSION)
        compacted = t.feed({'type': 'compaction_end', 'reason': 'threshold',
                            'result': {'summary': 'Banjo setlist.', 'tokensBefore': 150000, 'estimatedTokensAfter': 32000}})
        self.assertEqual((compacted[0]['type'], compacted[0]['trigger'], compacted[0]['tokens_before']),
                         ('compaction', 'auto', 150000))
        self.assertEqual(t.feed({'type': 'compaction_end', 'reason': 'manual', 'errorMessage': 'too small'}), [])
        self.assertEqual(t.feed({'type': 'agent_settled', 'aborted': True})[0]['outcome'], 'canceled')


class CommandTest(TestCase):

    def test_look_only_reads_and_a_fork_names_its_parent(self):
        waker = PiWaker(pi='pi', model='local/qwen', session_dir='/tmp/s')
        cmd = waker.command('old', 'new', effort='max')  # RPC mode: the prompt goes on stdin, not argv
        self.assertEqual(cmd[:2], ['pi', '--mode'])
        self.assertIn('--fork', cmd)
        self.assertEqual(cmd[cmd.index('--session-id') + 1], 'new')
        tools = cmd[cmd.index('--tools') + 1]
        self.assertTrue(tools.startswith('read,grep,find,ls,codemode,'))
        # MCP tools are allowlisted by name (poller/wake_policy.py): the wiki's
        # reads, the memory server whole -- and nothing else. No write tool, no
        # playwright: on a look-only turn they are not present, not merely denied.
        mcp = [t for t in tools.split(',') if t.startswith('mcp__')]
        from poller.wake_policy import WIKI_READ_TOOLS
        # Each in both spellings: the allowlist's hyphens and Pi's underscores. With
        # hyphens alone, Pi matched only `whoami` and a look-only turn couldn't read
        # the wiki (re, #emergence, 2 Nov 2026).
        self.assertEqual(sorted(set(mcp)), sorted(
            {f'mcp__pickipedia__{name}' for name in WIKI_READ_TOOLS}
            | {f'mcp__pickipedia__{name.replace("-", "_")}' for name in WIKI_READ_TOOLS}
            | {'mcp__magenta-memory-v2__*', 'mcp__magenta_memory_v2__*'}))
        for read in ('get_page', 'search_page', 'smw_query', 'get_pages'):
            self.assertIn(f'mcp__pickipedia__{read}', mcp)
        self.assertFalse([t for t in mcp if any(w in t for w in
                         ('create', 'update', 'delete', 'move', 'protect', 'upload', 'browser'))])
        self.assertNotIn('mcp__pickipedia__update_page', mcp)
        self.assertEqual(cmd[cmd.index('--thinking') + 1], 'xhigh')
        # A full wake adds the shell and the editors, rather than naming nothing: with no --tools, Pi restores
        # the session's last loadout, look-only if the last wake was (magent, re, 15 Nov).
        full = waker.command('old', 'new', full=True)
        self.assertEqual(full[full.index('--tools') + 1], '+bash,+edit,+write')
        self.assertTrue(all(t.startswith('+') for t in full[full.index('--tools') + 1].split(',')))  # no allowlist
        self.assertEqual(cmd[1:3], ['--mode', 'rpc'])
        self.assertNotIn('hi', cmd)  # the prompt never rides the command line: stdin carries it

    def test_every_wake_loads_the_loop_guard_extension(self):
        # Repeats are stopped inside Pi before they run (pi_extensions/loop_guard.ts, vendored
        # pi-death-loop-guard 0.1.2), on look-only and full-tools wakes alike.
        from poller.pi_harness import LOOP_GUARD_EXTENSION
        self.assertTrue(LOOP_GUARD_EXTENSION.is_file())
        waker = PiWaker(pi='pi', model='local/qwen', session_dir='/tmp/s')
        for cmd in (waker.command('old', 'new'), waker.command(None, 'new', full=True)):
            self.assertEqual(cmd[cmd.index('-e') + 1], str(LOOP_GUARD_EXTENSION))

    def test_a_look_only_wake_loads_the_path_rule_and_a_full_one_does_not(self):
        from poller.pi_harness import LOOK_ONLY_PATHS_EXTENSION
        self.assertTrue(LOOK_ONLY_PATHS_EXTENSION.is_file())
        waker = PiWaker(pi='pi', model='local/qwen', session_dir='/tmp/s')
        self.assertIn(str(LOOK_ONLY_PATHS_EXTENSION), waker.command('old', 'new'))
        self.assertNotIn(str(LOOK_ONLY_PATHS_EXTENSION), waker.command('old', 'new', full=True))


LOOK_ONLY_PATHS_CHECK = r'''
import fs from 'node:fs';
const [ext, home] = process.argv.slice(2);
const on = {};
(await import(ext)).default({ on: (name, handler) => { on[name] = handler; } });
const ask = (toolName, path, cwd = home + '/workspace/repo') => {
  const event = { toolName, input: path === undefined ? {} : { path } };
  const said = on.tool_call(event, { cwd });
  return said?.block ? 'blocked' : event.input.path;
};
const out = {
  asked: Object.fromEntries(JSON.parse(fs.readFileSync(0, 'utf8')).map(p => [p, ask('read', p)])),
  nowhere: ask('grep', undefined), nowhere_at_home: ask('grep', undefined, home), other: ask('codemode', '/etc/passwd'),
  grep: on.tool_result({ toolName: 'grep', content: [{ type: 'text', text:
    'a.py:1: vault: x\n.env:3: KEY=1\nsub/.env.local-4- KEY=2\nsub/b.py-2- y\n\n[100 matches limit reached]' }] }),
};
console.log(JSON.stringify(out));
'''


class LookOnlyPathsTest(TestCase):
    '''pi_extensions/look_only_paths.mjs, run by node as Pi runs it: its handlers, asked about real files.'''

    def test_only_the_workspace_and_the_moods_and_no_secrets(self):
        node = shutil.which('node')
        if not node:
            self.skipTest('needs node')
        from poller.pi_harness import LOOK_ONLY_PATHS_EXTENSION
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp).resolve() / 'home'
            repo = home / 'workspace' / 'repo'
            repo.mkdir(parents=True)
            (home / 'workspace-old').mkdir()
            for f in (repo / 'a.py', repo / '.env', home / '.claude.json', home / 'workspace-old' / 'x'):
                f.write_text('x')
            (repo / 'out').symlink_to(home / '.claude.json')
            (repo / 'config').symlink_to(repo / '.env')
            check = Path(tmp) / 'check.mjs'
            check.write_text(LOOK_ONLY_PATHS_CHECK)
            fine = {'a.py': 'a.py', '~/workspace/repo/a.py': 'a.py', '@a.py': 'a.py', 'not/there': 'not/there'}
            refused = ['../../.claude.json', '~/.claude.json', '@~/.claude.json', str(home / '.claude.json'), '~', '/',
                       '/proc/self/environ', '../../workspace-old/x', 'out', 'config', '.env', '.env.local',
                       'secrets/a', 'group_vars/vault.yml', 'k.pem', 'id_ed25519.pub']
            ran = subprocess.run([node, str(check), str(LOOK_ONLY_PATHS_EXTENSION), str(home)],
                                 input=json.dumps([*fine, *refused]), capture_output=True, text=True,
                                 env={**os.environ, 'HOME': str(home)})
            self.assertEqual(ran.returncode, 0, ran.stderr)
            out = json.loads(ran.stdout)
            self.assertEqual(out['asked'], {**{p: str(repo / to) for p, to in fine.items()},
                                            **{p: 'blocked' for p in refused}})
            self.assertEqual((out['nowhere'], out['nowhere_at_home']), (str(repo), 'blocked'))
            self.assertEqual(out['other'], '/etc/passwd')  # not a file tool: its own calls are asked about one by one
            self.assertEqual(out['grep']['content'][0]['text'],
                             'a.py:1: vault: x\nsub/b.py-2- y\n\n[100 matches limit reached]')


# A Pi in RPC mode, as Pi 1.1.0 answers `compact` (tried on hunter, 18 Oct): its events, then the response.
FAKE_RPC_PI = r'''#!PYTHON
import json, sys
open(sys.argv[0] + '.argv', 'w').write(json.dumps(sys.argv[1:]))
asked = json.loads(sys.stdin.readline())
open(sys.argv[0] + '.asked', 'w').write(json.dumps(asked))
small = 'too small' in asked['customInstructions']
print(json.dumps({'type': 'compaction_start', 'reason': 'manual'}), flush=True)
if small:
    print(json.dumps({'type': 'compaction_end', 'reason': 'manual', 'aborted': False,
                      'errorMessage': 'Compaction failed: Nothing to compact (session too small)'}))
    print(json.dumps({'id': asked['id'], 'type': 'response', 'command': 'compact', 'success': False,
                      'error': 'Nothing to compact (session too small)'}), flush=True)
else:
    result = {'summary': 'Kept: the setlist.', 'firstKeptEntryId': 'abc123', 'tokensBefore': 150000,
              'estimatedTokensAfter': 32000, 'usage': {'cost': {'total': 0.03}}}
    print(json.dumps({'type': 'compaction_end', 'reason': 'manual', 'aborted': False, 'willRetry': False,
                      'result': result}))
    print(json.dumps({'id': asked['id'], 'type': 'response', 'command': 'compact', 'success': True,
                      'data': result}), flush=True)
sys.stdin.read()  # until the runner closes it, as Pi does
'''


class CompactTest(TestCase):

    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.pi = os.path.join(self.dir, 'pi')
        Path(self.pi).write_text(FAKE_RPC_PI.replace('PYTHON', sys.executable))
        os.chmod(self.pi, 0o755)
        sessions = Path(self.dir, 's')
        sessions.mkdir()
        (sessions / f'2026-10-18T15-00-00-000Z_{SESSION}.jsonl').write_text(
            json.dumps({'type': 'session', 'version': 3, 'id': SESSION, 'cwd': self.dir}) + '\n')
        self.waker = PiWaker(pi=self.pi, model='opus', session_dir=str(sessions))

    def test_a_sessions_size_on_disk(self):
        path = self.waker.find(SESSION)
        self.assertEqual(self.waker.session_bytes(SESSION), path.stat().st_size)
        self.assertEqual(self.waker.session_bytes('no-such-session'), 0)

    def test_compact_asks_pis_rpc_mode_from_a_fork_and_records_what_it_kept(self):
        events = []
        new, reply = self.waker.wake(SESSION, '/compact keep the setlist', new_session_id='new-1',
                                     on_event=events.append, effort='high')
        self.assertEqual((new, reply), ('new-1', ''))
        argv = json.loads(Path(self.pi + '.argv').read_text())
        self.assertEqual(argv[:2], ['--mode', 'rpc'])
        self.assertEqual((argv[argv.index('--fork') + 1], argv[argv.index('--session-id') + 1]), (SESSION, 'new-1'))
        self.assertEqual(argv[argv.index('--model') + 1], 'anthropic/claude-opus-5-5')
        self.assertEqual(json.loads(Path(self.pi + '.asked').read_text())['customInstructions'], 'keep the setlist')
        self.assertEqual([e['type'] for e in events], ['turn_started', 'compaction', 'turn_ended'])
        self.assertEqual((events[1]['trigger'], events[1]['summary']), ('manual', 'Kept: the setlist.'))
        self.assertEqual((events[2]['outcome'], events[2]['cost_usd']), ('completed', 0.03))
        self.assertEqual(self.waker.last_result['local_command'], 'compact')

    def test_one_pi_wont_do_is_a_failed_turn_saying_why(self):
        events = []
        self.waker.wake(SESSION, '/compact too small', new_session_id='new-2', on_event=events.append)
        self.assertEqual([e['type'] for e in events], ['turn_started', 'turn_ended'])
        self.assertEqual(events[-1]['outcome'], 'failed')
        self.assertIn('Nothing to compact', events[-1]['error'])
        self.assertEqual(self.waker.last_result['subtype'], 'error')

    def test_an_ordinary_wake_that_mentions_compact_is_a_turn(self):
        self.assertNotIn('/compact', self.waker.command(SESSION, 'n')[-1])  # the prompt rides stdin, not argv
        self.assertIsNone(__import__('poller.pi_harness', fromlist=['COMPACT']).COMPACT.match('woken: /compact x'))


class LoopGuardTest(PlainCase):
    """The tripwire both wakers share: three identical calls is a runaway;
    text between the repeats doesn't help (the 28 Oct specimen had escape text every few seconds).
    Also checks alternating loops and max call ceiling."""

    def test_with_its_answer_a_repeat_is_the_same_call_and_the_same_answer(self):
        guard = LoopGuard(window_size=10, window_limit=5)
        for i in range(8):  # a screenshot after each change: alike calls, new pages
            self.assertEqual(guard.see('browser_take_screenshot', {}, result=[{'type': 'image', 'data': f'p{i}'}]), '')
        same = LoopGuard()
        same.see('browser_take_screenshot', {}, result='p')
        same.see('browser_take_screenshot', {}, result='p')
        self.assertIn('called 3× with identical arguments', same.see('browser_take_screenshot', {}, result='p'))

    def test_three_identical_calls_trip_it(self):
        guard = LoopGuard()
        self.assertEqual(guard.see('read', {'path': 'x'}), '')
        self.assertEqual(guard.see('read', {'path': 'x'}), '')
        self.assertIn('tool loop: read called 3×', guard.see('read', {'path': 'x'}))

    def test_a_different_call_breaks_the_streak(self):
        guard = LoopGuard()
        guard.see('read', {'path': 'x'})
        guard.see('read', {'path': 'x'})
        self.assertEqual(guard.see('read', {'path': 'y'}), '')  # the different one: 1
        self.assertEqual(guard.see('read', {'path': 'x'}), '')  # 1 again, y broke it
        self.assertEqual(guard.see('read', {'path': 'x'}), '')  # 2
        self.assertIn('tool loop', guard.see('read', {'path': 'x'}))  # 3

    def test_text_between_repeats_does_not_break_the_streak(self):
        # The 28 Oct specimen said "let me check that again" between every repeat: it still loops.
        guard = LoopGuard()
        for _ in range(2):
            self.assertEqual(guard.see('read', {'path': 'x'}), '')
        self.assertIn('tool loop', guard.see('read', {'path': 'x'}))  # the guard never sees the text

    def test_the_same_tool_with_different_args_is_not_a_loop(self):
        guard = LoopGuard()
        for i in range(5):
            self.assertEqual(guard.see('read', {'path': f'f{i}'}), '')

    def test_alternating_calls_trip_sliding_window(self):
        guard = LoopGuard(window_size=10, window_limit=5)
        calls = [('grep', {'path': 'x'}), ('read', {'path': 'y'})] * 4  # 8 calls: 4 grep, 4 read
        for name, inp in calls:
            self.assertEqual(guard.see(name, inp), '')
        # 9th call: 5th grep in 9 calls
        self.assertIn('tool loop: grep called 5× within last 9 calls', guard.see('grep', {'path': 'x'}))

    def test_total_tool_calls_cap_trips(self):
        guard = LoopGuard(max_calls=10)
        for i in range(9):
            self.assertEqual(guard.see(f'tool_{i}', {'path': str(i)}), '')
        self.assertIn('maximum tool calls limit (10)', guard.see('tool_9', {'path': '9'}))

    def test_with_detectors_off_only_the_budget_stops_it(self):
        # The Pi wake: the extension owns repeats, so LoopGuard keeps the budget alone.
        guard = LoopGuard(limit=None, window_limit=None, max_calls=10)
        for _ in range(9):
            self.assertEqual(guard.see('read', {'path': 'x'}), '')
        self.assertIn('maximum tool calls limit (10)', guard.see('read', {'path': 'x'}))

    def test_no_ceiling_at_zero(self):
        """Claude Code turns run with max_calls=0 (13 Nov): many calls, all different, never trip it."""
        guard = LoopGuard(max_calls=0)
        self.assertEqual([guard.see(f'read_{i}', {'path': f'f{i}'}) for i in range(1000)], [''] * 1000)
        self.assertIsNone(guard.warn)
        for _ in range(2):
            guard.see('read', {'path': 'same'})
        self.assertIn('identical arguments', guard.see('read', {'path': 'same'}))  # a real loop still does

    def test_default_max_calls_is_150(self):
        guard = LoopGuard()
        self.assertEqual(guard.max_calls, 150)

    def test_the_budget_warns_at_two_thirds_without_killing(self):
        # 31 Oct: the 50-call ceiling stopped two productive magent turns cold (#interfaces).
        # Now the ceiling is a 150-call budget, and at 2/3 of it the guard hands the harness
        # a wrap-up warning to steer in -- the turn goes on unless a loop trips first.
        guard = LoopGuard()
        for i in range(99):
            self.assertEqual(guard.see(f'read_{i}', {'path': f'f{i}'}), '')
        self.assertIsNone(guard.warn)
        self.assertEqual(guard.see('read_99', {'path': 'f99'}), '')  # call 100: warned, not killed
        self.assertEqual(guard.warn.split('.')[0], 'tool budget: 100 of 150 tool calls used this turn')
        for i in range(100, 149):  # the warning fires once; the turn lives on to the ceiling
            self.assertEqual(guard.see(f'read_{i}', {'path': f'f{i}'}), '')
        self.assertIn('tool budget: 100 of 150', guard.warn)
        self.assertIn('maximum tool calls limit (150)', guard.see('read_149', {'path': 'f149'}))


# A pi in RPC mode, as the waker now runs it (pi_harness, 31 Oct): the prompt arrives on stdin.
# Its loop mode is a machine attractor, as re's was on 28 Oct: the same read over and over, with
# escape text every time, until something kills it.
FAKE_LOOP_PI = r'''#!PYTHON
import json, sys, time

mode = json.loads(sys.stdin.readline())['message']

# RPC pi echoes the prompt as a user message (the translator turns it into the wake's user_message).
print(json.dumps({'type': 'message_end', 'message': {'role': 'user', 'timestamp': 1793519999000,
                  'content': [{'type': 'text', 'text': mode}]}}), flush=True)

lines = [{'type': 'turn_start'}]

if 'alternating' in mode or 'repeat' in mode:
    for i in range(10):
        tool = 'grep' if ('alternating' in mode and i % 2 == 0) else 'read'
        lines.append({'type': 'message_end', 'message': {'role': 'assistant', 'stopReason': 'toolUse', 'usage': {},
                      'content': [{'type': 'toolCall', 'id': f'c{i}', 'name': tool, 'arguments': {'path': 'x'}}]}})
    lines.append({'type': 'message_end', 'message': {'role': 'assistant', 'stopReason': 'stop', 'usage': {},
                  'content': [{'type': 'text', 'text': 'Done reading.'}]}})
    lines.append({'type': 'agent_settled', 'aborted': False})
elif 'normal' in mode:
    for i in range(3):
        lines.append({'type': 'message_end', 'message': {'role': 'assistant', 'stopReason': 'toolUse', 'usage': {},
                      'content': [{'type': 'toolCall', 'id': f'c{i}', 'name': 'read', 'arguments': {'path': f'f{i}'}}]}})
    lines.append({'type': 'message_end', 'message': {'role': 'assistant', 'stopReason': 'stop', 'usage': {},
                  'content': [{'type': 'text', 'text': 'Done reading.'}]}})
    lines.append({'type': 'agent_settled', 'aborted': False})
    for line in lines:
        print(json.dumps(line), flush=True)
    sys.exit(0)
elif 'steering' in mode:
    # 120 distinct calls: past the 2/3 warning (100), short of the 150 ceiling. Print 100
    # first (the runner steers the warning at call 100), then read the steer -- a readline
    # before the prints would deadlock: the runner would wait for calls never printed.
    for i in range(100):
        print(json.dumps({'type': 'message_end', 'message': {'role': 'assistant', 'stopReason': 'toolUse',
                          'usage': {}, 'content': [{'type': 'toolCall', 'id': f'c{i}', 'name': 'read',
                                                    'arguments': {'path': f'f{i}'}}]}}), flush=True)
    steer = json.loads(sys.stdin.readline())  # blocks until the runner steers it in
    open(sys.argv[0] + '.steered', 'w').write(json.dumps(steer))
    lines = [{'type': 'message_end', 'message': {'role': 'user', 'timestamp': 1793520000000,
              'content': [{'type': 'text', 'text': steer['message']}]}},
             {'type': 'message_end', 'message': {'role': 'assistant', 'stopReason': 'stop', 'usage': {},
              'content': [{'type': 'text', 'text': 'Wrapped up early.'}]}},
             {'type': 'agent_settled', 'aborted': False}]
    for line in lines:
        print(json.dumps(line), flush=True)
    sys.exit(0)
else:  # a runaway: distinct calls past the 150-call budget (the steer at 100 goes unread)
    for i in range(160):
        lines.append({'type': 'message_end', 'message': {'role': 'assistant', 'stopReason': 'toolUse', 'usage': {},
                      'content': [{'type': 'toolCall', 'id': f'c{i}', 'name': 'read', 'arguments': {'path': f'f{i}'}}]}})

for line in lines:
    print(json.dumps(line), flush=True)

time.sleep(60)  # until the tripwire kills us
'''


class LoopKillTest(PlainCase):
    """The tripwire in PiWaker.wake: the budget only; repeats are the loop-guard extension's."""

    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.pi = os.path.join(self.dir, 'pi')
        Path(self.pi).write_text(FAKE_LOOP_PI.replace('PYTHON', sys.executable))
        os.chmod(self.pi, 0o755)
        sessions = Path(self.dir, 's')
        sessions.mkdir()
        (sessions / f'2026-10-18T15-00-00-000Z_{SESSION}.jsonl').write_text(
            json.dumps({'type': 'session', 'version': 3, 'id': SESSION, 'cwd': self.dir}) + '\n')
        self.waker = PiWaker(pi=self.pi, model='opus', session_dir=str(sessions), new_cwd=self.dir)

    def test_repeats_are_left_to_the_extension(self):
        # Pi stops repeats itself, before they run (pi_extensions/loop_guard.ts): five identical
        # reads, ping-pong or straight, are no longer the harness's to kill. A real Pi with the
        # extension would have blocked the 5th; this fake has none, so the turn just ends.
        for mode in ('repeat test', 'alternating test'):
            _, reply = self.waker.wake(SESSION, mode, new_session_id='new-9')
            self.assertEqual(reply, 'Done reading.')
            self.assertEqual(self.waker.last_result['subtype'], 'success')

    def test_the_budget_still_stops_a_runaway(self):
        events = []
        with self.assertRaises(RuntimeError) as ctx:
            self.waker.wake(SESSION, 'runaway test', new_session_id='new-10', on_event=events.append)
        self.assertIn('maximum tool calls limit (150)', str(ctx.exception))
        self.assertIn('tool loop', self.waker.last_result['error'])
        self.assertIn('⚠️ Turn stopped by loop tripwire', events[-1]['text'])

    def test_different_tool_calls_do_not_trip_tripwire(self):
        events = []
        _, reply = self.waker.wake(SESSION, 'normal test', new_session_id='new-11', on_event=events.append)
        self.assertEqual(reply, 'Done reading.')
        self.assertEqual(self.waker.last_result['subtype'], 'success')

    def test_the_tool_budget_warns_mid_turn_and_the_turn_survives(self):
        # 31 Oct, magent in #interfaces: two productive turns died at the 50-call ceiling with no
        # word to anyone. Now the ceiling is a 150-call budget; at call 100 the harness steers
        # the warning in, pi delivers it as the poller's user message, and the turn ends when
        # the agent wraps up -- not by a kill.
        events = []
        _, reply = self.waker.wake(SESSION, 'steering test', new_session_id='new-12', on_event=events.append)
        self.assertEqual(reply, 'Wrapped up early.')
        self.assertEqual(self.waker.last_result['subtype'], 'success')
        steer = json.loads(Path(self.pi + '.steered').read_text())
        self.assertEqual((steer.get('type'), steer.get('message').split('.')[0]),
                         ('steer', 'tool budget: 100 of 150 tool calls used this turn'))
        warned = [e for e in events if e['type'] == 'user_message']
        self.assertEqual([e['text'] for e in warned],
                         ['steering test', 'tool budget: 100 of 150 tool calls used this turn. '
                          'Wrap up soon: finish what is in hand, then post your reply and stop calling tools.'])

@override_settings(MOOD_RUNNER_KEYS={'re': KEY}, TOOL_RESULT_CONTENT_CHARS=20000)
class EndToEndTest(TestCase):

    @classmethod
    def setUpTestData(cls):
        ThinkingEntity.objects.get_or_create(name='re', defaults={'is_biological_human': False})
        cls.mood = Mood.objects.create(slug='docs-tests-qa')

    def test_a_pi_turn_reaches_the_mood_as_re(self):
        _, events = translated()
        client = self.client

        class Through:  # the poster's HTTP, through Django's test client
            @staticmethod
            def post(url, json=None, headers=None, timeout=None):
                return client.post(url.replace('http://ml', ''), data=__import__('json').dumps(json),
                                   content_type='application/json', HTTP_AUTHORIZATION=headers['Authorization'])

        poster = EventsPoster('http://ml', KEY, 'docs-tests-qa', SESSION, harness='pi 1.1.0', http=Through)
        poster.send(events)  # here, not on the poster's thread: a test's database is this thread's
        poster.close()
        self.assertEqual((poster.sent, poster.failed, poster.errors), (len(events), 0, []))

        rows = Message.objects.filter(session_id=SESSION)
        self.assertEqual(rows.get(sender_id='mood-poller').mood, self.mood)
        self.assertEqual(ToolUse.objects.get(session_id=SESSION).tool_name, 'read')
        self.assertIn('banjo', ToolResult.objects.get(session_id=SESSION).content)
        said = rows.filter(sender_id='re').exclude(tooluse__isnull=False).get()
        self.assertEqual((said.client_version, said.model_backend), ('pi 1.1.0', 'qwen2.5-1.5b-instruct-q4_k_m'))
        self.assertEqual(said.stop_reason, 'end_turn')
        turns = self.client.get('/api/moods/docs-tests-qa/turns/').json()
        self.assertEqual(len(turns['turns']), 1)
        self.assertEqual([s['tool'] for s in turns['steps']], ['read'])

    def test_every_call_counts_with_what_pi_says_it_cost(self):
        """A response that's only thinking and a tool call still carries its usage (on its last
        block), and Pi's own price for it: the turn's head counts every call, and its cost."""
        t = PiTranslator(SESSION, turn='t2')
        usage = {'input': 900, 'output': 120, 'cacheRead': 40000, 'cacheWrite': 0, 'cost': {'total': 0.0123}}
        events = t.feed({'type': 'message_end', 'message': {
            'role': 'assistant', 'timestamp': 1760800000000, 'model': 'deepseek/deepseek-v4-pro', 'usage': usage,
            'stopReason': 'toolUse', 'content': [{'type': 'thinking', 'thinking': 'Look first.'},
                                                 {'type': 'toolCall', 'id': 'c1', 'name': 'grep', 'arguments': {}}]}})
        self.assertNotIn('usage', events[0])
        self.assertEqual(events[1]['usage']['cost'], 0.0123)
        self.assertEqual(t.usage['output'], 120)  # the turn's sums stay token counts

        client = self.client

        class Through:
            @staticmethod
            def post(url, json=None, headers=None, timeout=None):
                return client.post(url.replace('http://ml', ''), data=__import__('json').dumps(json),
                                   content_type='application/json', HTTP_AUTHORIZATION=headers['Authorization'])

        poster = EventsPoster('http://ml', KEY, 'docs-tests-qa', COST_SESSION, harness='pi 1.1.0', http=Through)
        poster.send([t.event('turn_started', '2026-10-18T15:00:00+00:00'), *events])
        poster.close()
        step = ToolUse.objects.get(session_id=COST_SESSION)
        self.assertEqual((step.output_tokens, step.cache_read_input_tokens, step.cost_usd), (120, 40000, 0.0123))
        shown = self.client.get('/api/moods/docs-tests-qa/turns/').json()['steps'][0]
        self.assertEqual((shown['out'], shown['ctx'], shown['usd'], shown['paid']), (120, 40900, 0.0123, True))

    def test_a_routed_call_is_recorded_as_what_ran_at_what_openrouter_billed(self):
        """A router ('openrouter/pareto-code') is priced at $0 in Pi's list; OpenRouter ran Fable 5.1 and
        billed $6.11 (magent, 28 Oct). The record keeps the model that ran and the bill, and the turn's end
        says the bill's sum."""
        t = PiTranslator(SESSION, turn='t3')
        usage = {'input': 610065, 'output': 156, 'cacheRead': 0, 'cacheWrite': 0, 'cost': {'total': 0}}
        said = t.feed({'type': 'message_end', 'message': {
            'role': 'assistant', 'timestamp': 1793193797026, 'provider': 'openrouter',
            'model': 'openrouter/pareto-code', 'responseModel': 'anthropic/claude-fable-5.1',
            'responseId': 'gen-1793193797-x', 'usage': usage, 'stopReason': 'stop',
            'content': [{'type': 'text', 'text': 'Yes.'}]}})
        self.assertEqual(said[0]['model'], 'anthropic/claude-fable-5.1')
        self.assertEqual((said[0]['usage']['generation'], said[0]['usage']['cost']), ('gen-1793193797-x', None))
        ended = t.feed({'type': 'agent_settled'})

        asked = []

        class OpenRouter:
            @staticmethod
            def get(url, params=None, headers=None, timeout=None):
                asked.append(params['id'])
                return type('R', (), {'status_code': 404 if len(asked) == 1 else 200,
                                      'json': lambda self: {'data': {'total_cost': 6.10845}}})()

        poster = EventsPoster('http://ml', KEY, 'docs-tests-qa', COST_SESSION, http=OpenRouter, pause=0,
                              openrouter_key='or-key')
        events = said + ended
        poster.bill(events)
        poster.close()
        self.assertEqual(asked, ['gen-1793193797-x'] * 2)  # not ready at first, then priced
        self.assertEqual((events[0]['usage']['cost'], events[0]['usage']['billed']), (6.10845, True))
        self.assertEqual(events[-1]['cost_usd'], 6.10845)
        self.assertEqual(poster.harness, 'pi · openrouter')  # who billed it, on the rows that follow

        from conversations.services.mood_view import call_usd, model_label
        self.assertEqual(model_label('anthropic/claude-fable-5.1'), 'Fable 5.1')
        self.assertEqual(call_usd('anthropic/claude-fable-5.1', 610065, 156, 0, 0),
                         call_usd('claude-fable-5-1', 610065, 156, 0, 0))

    def test_without_an_openrouter_key_pis_figure_stands(self):
        t = PiTranslator(SESSION, turn='t4')
        said = t.feed({'type': 'message_end', 'message': {
            'role': 'assistant', 'timestamp': 1793193797027, 'provider': 'openrouter', 'model': 'deepseek/deepseek-v4-pro',
            'responseModel': 'deepseek/deepseek-v4-pro', 'responseId': 'gen-y', 'stopReason': 'stop',
            'usage': {'input': 9, 'output': 1, 'cost': {'total': 0.002}}, 'content': [{'type': 'text', 'text': 'k'}]}})
        poster = EventsPoster('http://ml', KEY, 'docs-tests-qa', COST_SESSION, http=None, openrouter_key='')
        poster.bill(said)
        poster.close()
        self.assertEqual(said[0]['usage']['cost'], 0.002)

    def test_a_router_is_neither_offered_nor_run(self):
        """OpenRouter's routers pick any model at its price: pareto-code picked Fable 5.1, $265 (28 Oct)."""
        from poller.pi_harness import is_router
        for model in ('openrouter/auto', 'openrouter/openrouter/pareto-code', 'auto', 'openrouter/openrouter/auto-beta'):
            self.assertTrue(is_router(model), model)
        for model in ('openrouter/deepseek/deepseek-v4-pro', 'anthropic/claude-opus-5-5', 'opus', '',
                      'openrouter/~deepseek/deepseek-pro-latest'):
            self.assertFalse(is_router(model), model)
        waker = PiWaker(pi='pi', session_dir=tempfile.mkdtemp())
        with self.assertRaisesRegex(RuntimeError, 'router'):
            waker.command(None, 's1', model='openrouter/openrouter/pareto-code')
        self.assertIn('--model', waker.command(None, 's1', model='openrouter/deepseek/deepseek-v4-pro'))

    def test_a_wake_that_failed_closes_its_turn(self):
        client, posted = self.client, []

        class Capture:
            @staticmethod
            def post(url, json=None, headers=None, timeout=None):
                posted.append(json)
                return client.post(url.replace('http://ml', ''), data=__import__('json').dumps(json),
                                   content_type='application/json', HTTP_AUTHORIZATION=headers['Authorization'])

        poster = EventsPoster('http://ml', KEY, 'docs-tests-qa', SESSION, http=Capture)
        poster.thread = None  # read the queue here instead
        poster.queue = __import__('queue').Queue()
        poster.answers = ['5f0c1a52-0000-4000-8000-000000000001']  # what woke it: said, as Claude Code's poster says it
        poster.put({'type': 'result', 'subtype': 'error_during_execution', 'is_error': True})
        poster.send([poster.queue.get_nowait()])
        self.assertEqual(posted[0]['events'][0]['type'], 'turn_ended')
        self.assertEqual(posted[0]['answers'], ['5f0c1a52-0000-4000-8000-000000000001'])
        self.assertTrue(Message.objects.filter(session_id=SESSION, content__type='turn-result').exists())
