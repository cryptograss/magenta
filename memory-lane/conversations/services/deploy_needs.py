"""The standing list of deploys: for each server, every reason it wants one, until a deploy clears it.

Justin, #ramp, 10 Dec 2026: "Instead of writing to a message, I think that there needs to be some kind of
discrete facility for the state of deploy requests. Basically a standing dict, where the keys are server and the
values are tuples of branch names or other reasons why a deploy is needed. And then, when a deploy occurs, it
systemically clears that list."

That evening the queue showed twelve asks for eight hand-written deploy items, four of them done for weeks and
unable to say so, because each was a sentence on a Mood's to-do page ("after blu/search-bacon merges") and the
only way a sentence clears is a person reading it. Here each need is a row (models.DeployNeed), and what clears
it is the deploy itself.

Three kinds, one rule each for what a finished deploy clears (clear_for_deploy):

* **merged** -- a merge that landed on something the server runs, written from deploys.owed whenever the queue
  is read. Cleared when the deploy carries it: it is no longer owed.
* **branch** -- a candidate branch someone said the server will want. Not owed until it merges, so a deploy
  *before* the merge leaves it standing (clearing everything at every deploy would drop "after caddy-pq-tls
  merges" the first time the box went out for something else). Cleared once it has merged and a deploy carried
  it, or when its owner closed it unmerged.
* **reason** -- anything else, in words ("the Jenkins image needs node"). Cleared by the first deploy of that
  server to *start* after the need arose. Started, not finished: the pickipedia box clones mid-playbook, so a
  deploy already running when a need arose may not carry it (re, 26 Nov).

Needs come from githouse (merges), from a <deploy to="…"/> ask in any Mood (from_ask: the servers it names, and
the branches, or its words as a reason), from a person on /deploys/, and -- while any are left -- from the
deploy items still open on the Moods' to-do pages (from_todo), which is how those finally clear too.

A row is cleared, never deleted, and says what cleared it: the standing list is the uncleared rows, and the rest
is its history.
"""

import hashlib
import logging
import re
from datetime import datetime, timezone as tz

log = logging.getLogger(__name__)

# A branch named without its repository ("after blu/search-bacon merges"): an owner, a slash, a topic. Read as a
# branch only when exactly one repository githouse holds has a ref by that name, so "hunter/Dockerfile" and a
# URL's path name nothing. Not after a colon (repo:branch, read already) or a slash (inside a path or URL).
_BARE_BRANCH = re.compile(r'(?<![\w:/.-])([a-z][a-z0-9-]{0,31}/[A-Za-z0-9._-]*[A-Za-z0-9_-])')


def _now():
    from django.utils import timezone
    return timezone.now()


def _at(ts):
    """A unix time as an aware datetime, or now if there's none."""
    if not ts:
        return _now()
    return datetime.fromtimestamp(float(ts), tz=tz.utc)


def _key(*parts):
    """A need's key: short and stable, whatever its words."""
    text = '\x1f'.join(str(p) for p in parts)
    if len(text) <= 200:
        return text
    return text[:150] + '#' + hashlib.sha1(text.encode()).hexdigest()[:16]


# --- what text names ---------------------------------------------------------------------------------------

def _bare_branches(text):
    """[(repo, branch)] for each owner/topic the text names without a repository, where exactly one repository
    githouse holds has that branch (open, merged or closed)."""
    from . import githouse
    found = []
    repos = githouse.repositories()
    for name in dict.fromkeys(_BARE_BRANCH.findall(text or '')):
        holders = [r for r in repos if _has_branch(r, name)]
        if len(holders) == 1:
            found.append((holders[0], name))
    return found


def _has_branch(repo, branch):
    from . import githouse
    held = githouse.repository(repo)
    if held is None:
        return False
    return any(githouse._sha(held, f'{where}/{branch}') for where in ('refs/heads', 'refs/merged', 'refs/closed'))


def branches_named(text):
    """[(repo, branch)] a line of writing names: repo:branch, and owner/topic where only one repository has it."""
    from .tools_ask import named_branches
    found = list(dict.fromkeys(named_branches(text or '') or []))
    named = {b for _, b in found}
    for repo, branch in _bare_branches(text):
        if branch not in named:
            found.append((repo, branch))
    return found


def _runs(server, repo):
    """Whether the server runs anything of this repository (deploys.RUNS; pickipedia-mcp reaches hunter by pin)."""
    from . import deploys
    if server in deploys.RUNS.get(repo, ()):
        return True
    return any(how['server'] == server for r, how in deploys.PINNED.items() if r == repo)


# --- writing needs -----------------------------------------------------------------------------------------

def _write(server, key, settle=True, reread=False, **fields):
    """The need for this server and key, made unless one stands already; settled against the server's last
    deploy, so a need read late (an ask from yesterday, a deploy since) is born cleared rather than standing a day.

    Only a standing need is matched, so the same words asked again after a deploy cleared them are a new need
    (re, #ramp, 10 Dec). reread is for what's read again on every pass (an ask, a to-do item, a merge): it
    matches its own row from that same source in any state, or a cleared one would come back each pass."""
    from conversations.models import DeployNeed
    if reread:
        mine = DeployNeed.objects.filter(server=server, key=key, source=fields.get('source', '')).first()
        if mine is not None:
            return mine, False
    need, made = DeployNeed.objects.get_or_create(server=server, key=key, cleared_at=None, defaults=fields)
    if made and settle:
        _settle([need], server)
    return need, made


def add_reason(server, reason, who='', mood='', source='person', at=None, key=None, reread=False):
    """A need in words: cleared by the server's first deploy to start after it arose."""
    reason = (reason or '').strip()[:2000]
    return _write(server, key or _key('reason', source, reason), reread=reread, kind='reason', reason=reason,
                  who=who[:64],
                  mood=mood[:120], source=source[:80], arose_at=at or _now())


def add_branch(server, repo, branch, who='', mood='', source='person', at=None, reason='', reread=False):
    """A need for a branch: standing until it has merged and a deploy has carried it."""
    return _write(server, _key('branch', repo, branch), reread=reread, kind='branch', repo=repo[:64], branch=branch[:200],
                  reason=(reason or '')[:2000], who=who[:64], mood=mood[:120], source=source[:80],
                  arose_at=at or _now())


def from_words(text, who='', mood='', source='person', at=None, key='', servers=None, reread=False):
    """Needs from one line of writing (an ask, a to-do item, a person on /deploys/): for each server it names (or
    the servers given), each branch it names that the server runs, or else the words themselves as a reason. []
    if it names no server. key keeps the same words, written again, from being two needs while one stands; reread
    (an ask, a to-do item: read again on every pass) keeps them from coming back once cleared."""
    from .deploys import servers_named
    servers = list(servers) if servers else servers_named(text)
    if not servers:
        return []
    named = branches_named(text)
    made = []
    for server in servers:
        mine = [(repo, branch) for repo, branch in named if _runs(server, repo)]
        if mine:
            for repo, branch in mine:
                made.append(add_branch(server, repo, branch, who=who, mood=mood, source=source, at=at,
                                       reason=text, reread=reread)[0])
        else:
            made.append(add_reason(server, text, who=who, mood=mood, source=source, at=at,
                                   key=_key('reason', key or source, text), reread=reread)[0])
    return made


def from_ask(message, purpose):
    """A <deploy to="…"/> ask an emergent made in a Mood (services/tools_ask.py reads them): its needs."""
    mood = getattr(message.mood, 'slug', '') if getattr(message, 'mood', None) else ''
    return from_words(purpose, who=str(message.sender_id or ''), mood=mood, source=f'ask:{message.id}',
                      at=message.created_at, key=f'ask:{message.id}', reread=True)


def from_todo(items):
    """The deploy items still open on the Moods' to-do pages, folded in: the old way of asking, read once each.
    Their own dates aren't kept, so each counts from when it was first read here."""
    made = []
    for item in items or []:
        if item.get('type') != 'deploy' or item.get('done') or item.get('merged'):
            continue
        text = f"{item.get('task') or ''} {item.get('note') or ''}".strip()
        who = ', '.join(item.get('who') or [])[:64]
        mood = item.get('mood') or ''
        made += from_words(text, who=who, mood=mood, source=f'todo:{mood}'[:80],
                           key=_key('todo', mood, item.get('task') or ''), reread=True)
    return made


def sync_merged(server, owed):
    """A merged need for each merge deploys.owed finds waiting for this server. Written when the queue is read,
    so every merge counts however it was made: the merge button, githouse's own, or GitHub's."""
    made = []
    for merge in owed or []:
        need, new = _write(server, _key('merged', merge['repo'], merge['commit']), settle=False, reread=True, kind='merged',
                           repo=merge['repo'][:64], branch=(merge.get('branch') or '')[:200],
                           commit=merge['commit'][:40], reason=(merge.get('subject') or '')[:2000],
                           who=(merge.get('who') or '')[:64], source='githouse', arose_at=_at(merge.get('at')))
        if new:
            made.append(need)
    return made


# --- clearing them -----------------------------------------------------------------------------------------

def _settle(needs, server, last=None, owed=None):
    """Clear each of these needs the server's last finished deploy carried. [] cleared if it has none."""
    from . import deploys, githouse, servers as srv
    from .todo_types import _started
    last = srv.last_finished(server) if last is None else last
    if not last:
        return []
    started = _started(last)
    if not started:
        return []
    if owed is None:
        owed = deploys.owed(server, finished=last, limit=None)
    still = {(m['repo'], m['commit']) for m in owed}
    still_branches = {(m['repo'], m['branch']) for m in owed if m.get('branch')}
    by = f"the {server} deploy of {last.get('at', '')[:16].replace('T', ' ')}Z" + (
        f" by {last['by']}" if last.get('by') else '')
    cleared = []
    for need in needs:
        if need.cleared_at:
            continue
        why = ''
        if need.kind == 'merged':
            if (need.repo, need.commit) not in still:
                why = by
        elif need.kind == 'branch':
            if githouse.branch_merged(need.repo, need.branch):
                if (need.repo, need.branch) not in still_branches and _merged_before(need, started):
                    why = by
            elif githouse.branch_closed(need.repo, need.branch) or githouse.branch_gone(need.repo, need.branch):
                why = f'{need.repo}:{need.branch} closed without merging'
        elif need.arose_at.timestamp() < started:
            why = by
        if why:
            need.cleared_at, need.cleared_by = _now(), why[:200]
            need.save(update_fields=['cleared_at', 'cleared_by'])
            cleared.append(need)
    return cleared


def _merged_before(need, started):
    """Whether this branch's merge landed before the deploy started: a merge during a deploy isn't in it."""
    from . import deploys, githouse
    from .work_pages import _read
    held = githouse.repository(need.repo)
    if held is None:
        return True
    tip = f'refs/heads/{deploys._deploy_branch(need.repo)}'
    out = _read(held, 'log', '--first-parent', '--format=%ct\x1f%s', '-400', tip)
    for line in out.splitlines():
        at, _, subject = line.partition('\x1f')
        if subject.startswith(f'Merge {need.repo}:{need.branch} ('):
            return int(at or 0) < started
    return True   # merged, but not by githouse's own words: what it carried is read from owed alone


def clear_for_deploy(server):
    """A finished deploy of this server (servers.record_deploy): clear every standing need it carried.
    Returns the needs it cleared."""
    from conversations.models import DeployNeed
    from . import deploys
    try:
        standing_ = list(DeployNeed.objects.filter(server=server, cleared_at__isnull=True))
        if not standing_:
            return []
        cleared = _settle(standing_, server, owed=deploys.owed(server, limit=None))
    except Exception as e:  # noqa: BLE001 -- a deploy's report must land whatever this makes of it
        log.warning('deploy needs: clearing %s: %s', server, e)
        return []
    if cleared:
        log.info('deploy needs: %s cleared %d', server, len(cleared))
    return cleared


def clear_by_hand(need_id, who):
    """A person clears one need ("not needed after all"): it says who."""
    from conversations.models import DeployNeed
    need = DeployNeed.objects.filter(id=need_id, cleared_at__isnull=True).first()
    if need is None:
        return None
    need.cleared_at, need.cleared_by = _now(), f'cleared by hand by {who}'[:200]
    need.save(update_fields=['cleared_at', 'cleared_by'])
    return need


# --- reading them ------------------------------------------------------------------------------------------

def _as_dict(need):
    from .work_pages import address
    state = ''
    if need.kind == 'branch':
        from . import githouse
        state = 'merged' if githouse.branch_merged(need.repo, need.branch) else 'waiting on its merge'
    return {'id': need.id, 'kind': need.kind, 'repo': need.repo, 'branch': need.branch, 'commit': need.commit,
            'reason': need.reason, 'who': need.who, 'mood': need.mood, 'source': need.source, 'state': state,
            'at': need.arose_at.isoformat(), 'at_ts': need.arose_at.timestamp(),
            'link': address(need.repo, need.branch) if need.branch else '',
            'cleared_at': need.cleared_at.isoformat() if need.cleared_at else None, 'cleared_by': need.cleared_by}


def standing(server=None):
    """{server: [need]}: the standing dict, every server a key even when its list is empty. A need that waits on
    a merge is listed, and says so, but doesn't make the server ready."""
    from conversations.models import DeployNeed
    from . import servers as srv
    names = [server] if server else list(srv.NAMES)
    found = {name: [] for name in names}
    for need in DeployNeed.objects.filter(server__in=names, cleared_at__isnull=True).order_by('arose_at'):
        found[need.server].append(_as_dict(need))
    return found


def cleared(server, limit=10):
    """The newest needs a deploy (or a person) cleared for this server: what the last deploys did."""
    from conversations.models import DeployNeed
    return [_as_dict(n) for n in
            DeployNeed.objects.filter(server=server, cleared_at__isnull=False).order_by('-cleared_at')[:limit]]


def ready(needs):
    """Whether these needs want a deploy now: anything but a branch still waiting to merge."""
    return any(n['kind'] != 'branch' or n['state'] == 'merged' for n in needs)
