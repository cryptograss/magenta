"""Tell me when it's deployed: someone waiting on a candidate branch, told once it has merged and every box it goes to
has deployed it.

Justin, #interfaces, 20 Dec 2026: "sometimes somebody is working on something, and then they hit a point where
they're waiting for someone else to merge-and-redeploy. Can we have a system where someone can ask for a
notification when something is merged-and-redeployed? Maybe they click on a pill, or they can do it from the CB
page (even if it's already merged, then they're just waiting for the redeploy part)?"

A watch (models.DeployWatch) is a person, a <repo>:<branch>, and the Mood they asked from. Which boxes the branch
goes to is read when it's made: the boxes that run the repository (deploys.RUNS, and deploys.PINNED's), and in
maybelle-config only those whose paths the branch's own diff touches, as the deploy queue reads it. Each of those
boxes gets a standing branch need (deploy_needs.add_branch), so the deploy queue shows someone is waiting on it,
and the need is what says it has gone out: deploy_needs clears a branch need once the branch has merged and a
deploy of that box carried it. A watch on a branch no box runs is done when it merges.

When it's done -- deployed everywhere it goes, merged where nothing deploys it, or closed without merging -- a line
is said in the Mood they asked from ({'type': 'deployed'}, from 'system'), and that line is their notice: the bell,
and a push with magenta closed (notices: views_moods.notices_for). Settled when a deploy finishes
(servers.record_deploy), when a merge is announced (merge_orders.announce_merged), and when the watch is made or
looked at; a watch on work that has already gone out is told at once.
"""

import logging
import time
import uuid

from django.utils import timezone

log = logging.getLogger(__name__)

SOURCE = 'deploy-watch'   # Message.source_file of the line that tells them
SENDER = 'githouse'       # who the notice is from, as the bell shows it


class Invalid(Exception):
    pass


# --- which boxes a branch goes to ------------------------------------------------------------------------------

def _touched(repo, branch):
    """The top-level paths ('hunter/') the branch changes: its own diff while it's open, its merge's once merged.
    None if git can't say."""
    from . import deploys, githouse
    from .work_pages import _read
    held = githouse.repository(repo)
    if held is None:
        return None
    tip = githouse._sha(held, f'refs/heads/{deploys._deploy_branch(repo)}')
    if not tip:
        return None
    head = githouse._sha(held, f'refs/heads/{branch}')
    if head:
        base = deploys._read_sha(held, 'merge-base', head, tip)
        if not base:
            return None
        if base != head:   # not in yet: its own diff. In already (its name not moved yet): its merge's, below
            return deploys._touched(held, head, base)
    out = _read(held, 'log', '--first-parent', '--format=%H\x1f%P\x1f%s', '-400', tip)
    for line in out.splitlines():
        sha, parents, subject = (line.split('\x1f') + ['', ''])[:3]
        if subject.startswith(f'Merge {repo}:{branch} (') and parents.split():
            return deploys._touched(held, sha, parents.split()[0])
    return None


def servers_for(repo, branch):
    """The boxes this branch goes to once merged, in deploys.RUNS' order; [] if none runs the repository."""
    from . import deploys
    boxes = list(deploys.RUNS.get(repo, ()))
    boxes += [how['server'] for r, how in deploys.PINNED.items() if r == repo and how['server'] not in boxes]
    if repo not in deploys.BY_PATH or not boxes:
        return boxes
    touched = _touched(repo, branch)
    if touched is None:
        return boxes   # can't say: every box, as the queue counts a merge it can't read
    return [s for s in boxes if touched & set(deploys.PATHS.get(s, ()) + deploys.SHARED)]


# --- watching ----------------------------------------------------------------------------------------------

def _check(repo, branch):
    from . import githouse
    if not isinstance(repo, str) or not isinstance(branch, str) or not githouse._BRANCH.fullmatch(branch or ''):
        raise Invalid('expected {"repo", "branch"}')
    if githouse.repository(repo) is None:
        raise Invalid(f'githouse holds no repository called {repo}')
    if githouse.branch_gone(repo, branch):
        raise Invalid(f'githouse has no {repo}:{branch}')


def watch(person, repo, branch, mood=''):
    """Watch it for `person`, told in `mood`: the open watch (made now, or theirs already). Settled at once, so work
    already out is told now."""
    from conversations.models import DeployWatch
    from . import deploy_needs
    _check(repo, branch)
    found = DeployWatch.objects.filter(person=person, repo=repo, branch=branch, done_at__isnull=True).first()
    if found is not None:
        return found
    boxes = servers_for(repo, branch)
    found = DeployWatch.objects.create(person=person[:64], repo=repo[:64], branch=branch[:200], mood=(mood or '')[:120],
                                       servers=boxes)
    for server in boxes:
        deploy_needs.add_branch(server, repo, branch, who=person, mood=mood or '', source=f'watch:{person}'[:80],
                                reason=f'{person} asked to be told when it is deployed')
    settle([found])
    found.refresh_from_db()
    return found


def unwatch(person, repo, branch):
    """Stop waiting: their open watch on it, gone. Its deploy needs stand: someone asked for those boxes."""
    from conversations.models import DeployWatch
    return DeployWatch.objects.filter(person=person, repo=repo, branch=branch, done_at__isnull=True).delete()[0] > 0


def state(person, repo, branch):
    """{'watching', 'servers', 'done'?: the newest finished one's {'outcome', 'at', 'servers'}} for this person's
    page: whether they're waiting on it now, and what the last watch of theirs on it came to."""
    from conversations.models import DeployWatch
    mine = DeployWatch.objects.filter(person=person, repo=repo, branch=branch)
    open_ = mine.filter(done_at__isnull=True).first()
    if open_ is not None:
        settle([open_])
        open_ = mine.filter(done_at__isnull=True).first()
    out = {'watching': open_ is not None, 'servers': open_.servers if open_ else servers_for(repo, branch)}
    last = mine.filter(done_at__isnull=False).order_by('-done_at').first()
    if last is not None and open_ is None:
        out['done'] = {'outcome': last.outcome, 'at': last.done_at.isoformat(), 'servers': last.servers}
    return out


def watching(person):
    """[{'repo', 'branch', 'servers'}]: what this person is waiting on now."""
    from conversations.models import DeployWatch
    return [{'repo': w.repo, 'branch': w.branch, 'servers': w.servers}
            for w in DeployWatch.objects.filter(person=person, done_at__isnull=True).order_by('created_at')]


def with_waiting(works):
    """The works ({'repo', 'branch', ...}), each someone waits on given 'waiting': [{'by', 'at'}], first to ask first.
    Shown on its pill, on the ramp and on its page, so whoever merges sees where a person is held up (Justin,
    #interfaces, 23 Dec 2026: "those are often going to be where I want to lend my attention first")."""
    from conversations.models import DeployWatch
    branches = {(w.get('repo'), w['branch']) for w in works if w.get('branch')}
    found = {}
    if branches:
        for row in DeployWatch.objects.filter(done_at__isnull=True, repo__in={r for r, _ in branches},
                                              branch__in={b for _, b in branches}).order_by('created_at'):
            found.setdefault((row.repo, row.branch), []).append({'by': row.person, 'at': row.created_at.isoformat()})
    for w in works:
        if waiting := found.get((w.get('repo'), w.get('branch'))):
            w['waiting'] = waiting
    return works


# --- settling ----------------------------------------------------------------------------------------------

def _outcome(w):
    """('deployed' | 'merged' | 'closed', {server: what cleared it}) once the watch is done; None while it waits."""
    from conversations.models import DeployNeed
    from . import deploy_needs, githouse
    if githouse.branch_closed(w.repo, w.branch):
        return 'closed', {}
    if not githouse.branch_merged(w.repo, w.branch):
        return None
    if not w.servers:
        return 'merged', {}
    key = deploy_needs._key('branch', w.repo, w.branch)
    needs = DeployNeed.objects.filter(server__in=w.servers, key=key)
    if needs.filter(cleared_at__isnull=True).exists():
        return None
    carried = {}
    for need in needs.order_by('cleared_at'):
        carried[need.server] = need.cleared_by
    if set(carried) != set(w.servers):
        return None   # a box with no need at all: not ours to call deployed
    return 'deployed', carried


def settle(watches=None):
    """Tell each of these open watches (every open one, if none given) that's done. How many were told."""
    from conversations.models import DeployWatch
    rows = list(watches) if watches is not None else list(DeployWatch.objects.filter(done_at__isnull=True))
    told = 0
    for w in rows:
        if w.done_at:
            continue
        try:
            found = _outcome(w)
        except Exception as e:  # noqa: BLE001 -- a deploy's report or a merge's word must land whatever this does
            log.warning('deploy watches: %s:%s for %s: %s', w.repo, w.branch, w.person, e)
            continue
        if found and _tell(w, *found):
            told += 1
    return told


def settle_quietly():
    """settle(), never raising: for the deploy and merge paths that call it."""
    try:
        return settle()
    except Exception as e:  # noqa: BLE001
        log.warning('deploy watches: %s', e)
        return 0


def _tell(w, outcome, carried):
    """Mark it done, claimed in the database so one worker says it, and say it in its Mood."""
    from conversations.models import ConversationParticipant, DeployWatch, Message, Mood
    now = timezone.now()
    if not DeployWatch.objects.filter(id=w.id, done_at__isnull=True).update(done_at=now, outcome=outcome):
        return False
    w.done_at, w.outcome = now, outcome
    mood = Mood.by_slug(w.mood) if w.mood else None
    if mood is None:
        mood = Mood.by_slug('ramp')
    if mood is None:
        return True
    system, _ = ConversationParticipant.objects.get_or_create(name='system', defaults={'participant_type': 'system'})
    said = Message.objects.create(
        id=uuid.uuid4(), sender=system, mood=mood, source_file=SOURCE, timestamp=int(time.time() * 1000),
        content={'type': 'deployed', 'outcome': outcome, 'repo': w.repo, 'branch': w.branch,
                 'servers': list(w.servers or []), 'carried': carried, 'for': [w.person]})
    DeployWatch.objects.filter(id=w.id).update(said=said.id)
    return True


# --- the notice --------------------------------------------------------------------------------------------

def words(content):
    """What the line says, in words: the notice's text, and the push's body."""
    ref = f"{content.get('repo')}:{content.get('branch')}"
    outcome = content.get('outcome')
    if outcome == 'closed':
        return f'{ref} was closed without merging'
    if outcome == 'merged':
        return f"{ref} is merged; no server runs {content.get('repo')}, so that's all of it"
    boxes = list(content.get('servers') or [])
    where = ' and '.join([', '.join(boxes[:-1]), boxes[-1]] if len(boxes) > 1 else boxes)
    return f'{ref} is merged and deployed to {where}'


def notices(name, since):
    """'deployed' notices for `name` since a moment: each watch of theirs that's done, from its line in the Mood."""
    from conversations.models import Message
    out = []
    for msg in Message.objects.filter(source_file=SOURCE, created_at__gt=since).select_related('mood').order_by('-created_at')[:50]:
        c = msg.content if isinstance(msg.content, dict) else {}
        if name not in (c.get('for') or []) or msg.mood is None:
            continue
        out.append({'kind': 'deployed', 'from': 'person', 'mood': msg.mood.slug, 'turn': {
            'id': str(msg.id), 'sender': SENDER, 'created_at': msg.created_at.isoformat(), 'text': words(c),
            'repo': c.get('repo'), 'branch': c.get('branch')}})
    return out
