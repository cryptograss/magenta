"""Which emergents asked for what where (Justin, 28 Oct: a hammer by the Mood's title "so that we know you're
waiting for that"): a look-only turn's reply of <tools to="…"/>, alone or after its words, (also <merge to="…"/>, <deploy to="…"/>,
the same ask, other things -- Justin, 29 Oct) is a line in the Mood and an icon by its name until someone does
it. Each ask stays open until its event lands in that Mood: a full-tools wake answers the tools ask, a merged
event the merge ask, a deploy event the deploy ask. A merge ask naming what it's for ("#408", "maybelle#250",
"magenta:re/foo") is also answered by githouse's copy of the repository (services/githouse.py): the pull request's
head, or the branch's name, is in a deploy branch's history. GitHub is asked only of what githouse doesn't hold.
"""

import re
from datetime import timedelta

from django.core.cache import cache

KEY = 'asks-asked'
KEEP = 15            # seconds: the Moods list asks often
LOOK_BACK = timedelta(days=7)
FULL = 'This turn has your full tools'

# kind -> (the tag the reply starts with, its emoji, the event source that answers it, how its reason reads)
KINDS = {
    'tools': {'tag': '<tools', 'emoji': '🔨', 'source': None},
    'merge': {'tag': '<merge', 'emoji': '🪢', 'source': 'merged'},
    'deploy': {'tag': '<deploy', 'emoji': '🖥️', 'source': 'deploy'},
}
# Each kind's reason, from quiet_reason (mood_view.py), is "requested … for/of …": what comes after those words.
_PREFIX = {'tools': 'requested tools for ', 'merge': 'requested a merge for ', 'deploy': 'requested a redeploy of '}


SCAN_KEY = 'asks-scan-2'   # -2: keys gained a fourth part (each merge ask its own, 10 Nov); the old scan is unread
OVERLAP = timedelta(minutes=10)  # each read starts this far before the last: a row stamped late is still met


def open_requests():
    """{slug: [{'kind', 'emergent', 'for', 'at', 'id'}]}: asks not yet answered by their event there.

    The newest tools and deploy ask by each agent in each Mood is kept between reads; every merge ask is kept,
    each its own, since one names other branches than the last (Justin, 10 Nov: asking to merge the secret check
    hid the asks for happenings-pinned and gitignore-env, still unmerged). Each read looks only at what came since
    the last (Justin, 1 Nov: reading a week of agents' messages afresh took 11 s, every time the Moods list was
    built). An ask once answered stays answered: its event doesn't go away."""
    kept = cache.get(KEY)
    if kept is not None:
        return kept
    from django.db.models import Q, TextField
    from django.db.models.functions import Cast
    from django.utils import timezone
    from conversations.models import Message, ThinkingEntity
    from .mood_view import prose, quiet_reason, trailing_asks
    now = timezone.now()
    scan = cache.get(SCAN_KEY) or {'to': None, 'latest': {}, 'answered': set()}
    since = max(now - LOOK_BACK, scan['to'] - OVERLAP) if scan['to'] else now - LOOK_BACK
    agents = set(ThinkingEntity.objects.filter(is_biological_human=False).values_list('name', flat=True))
    want = Q()
    for kind in KINDS:
        want |= Q(t__contains=KINDS[kind]['tag'])
    latest = scan['latest']  # (slug, agent, kind, the message for a merge ask else '') -> (message id, its time, what it's for)
    for m in (Message.objects.filter(created_at__gt=since, mood__isnull=False, sender_id__in=agents)
              .annotate(t=Cast('content', TextField())).filter(want)
              .select_related('mood').order_by('created_at')):
        text = (prose(m.content) or '').strip()
        said = quiet_reason(text)
        asks = [said] if said else trailing_asks(text)[1]  # alone, or after words (Justin, 31 Oct)
        for kind, reasons in _by_kind(asks).items():
            key = (m.mood.slug, m.sender_id, kind, str(m.id) if kind == 'merge' else '')
            if kind == 'deploy' and (key not in latest or latest[key][0] != m.id):
                _need(m, reasons)   # once, when this scan first meets the ask; the overlap reads it again
            if kind == 'merge' and (key not in latest or latest[key][0] != m.id):
                _need_after_merge(m, reasons)  # the servers its deploy="…" names, waiting on the merge
            if key not in latest or latest[key][1] <= m.created_at:
                latest[key] = (m.id, m.created_at, '; '.join(reasons))
    # Older than the look back: no longer shown, so no longer kept.
    for key in [k for k, v in latest.items() if v[1] < now - LOOK_BACK]:
        del latest[key]
    # Answered, by ask: one reply may ask a merge and a redeploy, each answered by its own event.
    answered = scan['answered'] & {(k, v[0]) for k, v in latest.items()}
    asking = [(k, v) for k, v in latest.items() if (k, v[0]) not in answered]
    requests = Message.objects.filter(id__in=[v[0] for _, v in asking]).select_related('mood').in_bulk()
    found = {}
    for key, (mid, _, purpose) in asking:
        slug, agent, kind, _ = key
        m = requests.get(mid)
        if m is None:
            continue
        if _answered(kind, slug, agent, m, purpose):
            answered.add((key, mid))
        else:
            found.setdefault(slug, []).append({'kind': kind, 'emergent': agent, 'for': purpose,
                                               'at': m.created_at.isoformat(), 'id': str(m.id),
                                               **({'works': unmerged(purpose)} if kind == 'merge' else {})})
    for asks in found.values():
        asks.sort(key=lambda a: a['at'])
    cache.set(SCAN_KEY, {'to': now, 'latest': latest, 'answered': answered}, 2 * LOOK_BACK.total_seconds())
    cache.set(KEY, found, KEEP)
    return found


def _need(message, reasons):
    """A deploy ask goes on the standing list too (services/deploy_needs.py): the line in the Mood is what was
    said, the list is what's owed, and the deploy clears it. Read again with every overlapping scan, and kept once."""
    from . import deploy_needs
    for reason in reasons:
        try:
            deploy_needs.from_ask(message, reason)
        except Exception as e:  # noqa: BLE001 -- the ask still shows in its Mood
            import logging
            logging.getLogger(__name__).warning('asks: deploy need from %s: %s', message.id, e)


def _need_after_merge(message, reasons):
    """A merge ask's deploy="…" on the standing list of deploys (services/deploy_needs.py): a need for each server
    it names, for the branches it merges, cleared once they're merged and a deploy carries them. The merge and its
    redeploy asked for at once, in one ask (Justin, #ramp, 21 Dec 2026)."""
    from . import deploy_needs
    from .deploys import servers_named
    from .mood_view import THEN
    for reason in reasons:
        merge, sep, servers = reason.partition(THEN)
        if not sep or not servers_named(servers):
            continue
        try:
            mood = getattr(message.mood, 'slug', '') if getattr(message, 'mood', None) else ''
            deploy_needs.from_words(f'after {merge}', who=str(message.sender_id or ''), mood=mood,
                                    source=f'ask:{message.id}', at=message.created_at,
                                    key=f'ask:{message.id}:merge', servers=servers_named(servers), reread=True)
        except Exception as e:  # noqa: BLE001 -- the ask still shows in its Mood
            import logging
            logging.getLogger(__name__).warning('asks: deploy need from merge ask %s: %s', message.id, e)


def _by_kind(asks):
    """{kind: [what each is for]}, in order: a reply may ask two merges, one line in the Mood for both."""
    found = {}
    for ask in asks:
        kind = ask.get('type')
        if kind in KINDS:
            found.setdefault(kind, []).append(ask['reason'][len(_PREFIX[kind]):])
    return found


# A pull request a merge ask names: "#316", "PR #295", "magenta#295", "maybelle-config#231", "rabbithole #29".
# A repository's name with a space before the # counts only if it is one ("merge #316" is magenta's); a bare number
# after one is that repository's ("rabbithole #7, #8, #9"); bare before any, magenta's. Justin, 11 Nov: #rabbithole
# showed "rabbithole #5" ... "#33" as magenta's pull requests, which don't belong there.
_NAMED_PULL = re.compile(r'(?:\b([A-Za-z][\w.-]*)( ?))?#(\d+)\b')
# A mergeable it names, <repo>:<branch> (Cryptograss:Moods/ramp/Plan, section 1): "magenta:re/foo". The branch
# has a slash, its owner's prefix, so "note: this" and a URL's "https://" name nothing.
# A branch never ends in a dot (git refuses such a ref), so a sentence's full stop is not part of its name:
# "After maybelle-config:magent/mood-preview-servers." named magent/mood-preview-servers. -- no such branch, which
# githouse reads as gone, which reads as nothing left to wait for (magent, #ramp, 27 Nov).
_NAMED_BRANCH = re.compile(r'\b([A-Za-z][\w.-]*):([A-Za-z0-9._-]+(?:/[A-Za-z0-9._-]*[A-Za-z0-9_-])+)')
_REPOS = {'magenta': 'magenta', 'pr': 'magenta', 'maybelle': 'maybelle-config', 'maybelle-config': 'maybelle-config',
          'pickipedia': 'pickipedia', 'pickipedia-mcp': 'pickipedia-mcp', 'arthel': 'arthel', 'rabbithole': 'rabbithole'}


def named_pulls(purpose):
    """[(owner, repo, number)] a merge ask's words name; None if any of them is in a repository not known
    here (the ask stands: whether it merged can't be said), [] if nothing is named."""
    found, last = [], 'magenta'
    for word, space, number in _NAMED_PULL.findall(purpose or ''):
        if word and space and word.lower() not in _REPOS:
            word = ''  # a word, then " #12": not a repository's name ("merge #316", "then #26")
        if word:
            last = _REPOS.get(word.lower())
            if last is None:
                return None
        found.append(('cryptograss', last, int(number)))
    return found


def named_branches(purpose):
    """[(repo, branch)] the mergeables a merge ask's words name; None if any of them is in a repository githouse
    doesn't hold (the alias table, or the mount itself: the ask stands), [] if nothing is named."""
    from . import githouse
    found = []
    for repo, branch in _NAMED_BRANCH.findall(purpose or ''):
        repo = _REPOS.get(repo.lower(), repo if githouse.repository(repo) else None)
        if repo is None:
            return None
        found.append((repo, branch))
    return found


def _merged_elsewhere(purpose):
    """Whether everything the ask names is merged: each pull request by githouse's copy, else GitHub (Justin,
    31 Oct: "a dumb way to resolve a merge request"; the same check the to-do lists tick themselves by), each
    mergeable by its name having moved to refs/merged/. Naming nothing, only the Mood's merged event answers."""
    from . import githouse
    from .ramp import pull_done
    pulls, branches = named_pulls(purpose), named_branches(purpose)
    if pulls is None or branches is None or not (pulls or branches):
        # None: a name in a repository we can't say about (re, 7 Nov: never clear on the known half alone);
        # both []: nothing named. Either way the ask stands until its event lands.
        return False
    try:
        # A branch or a pull request closed unmerged answers it too: there's nothing left to merge (Justin, 10 Nov).
        return (all(pull_done(repo, number) for _, repo, number in pulls)
                and all(githouse.branch_merged(repo, branch) or githouse.branch_closed(repo, branch)
                        for repo, branch in branches))
    except Exception:  # noqa: BLE001 -- githouse or the board unreadable: the ask stands until its event lands
        return False


def unmerged(purpose):
    """The candidate branches and pull requests a merge ask names that haven't merged yet (nor been closed): [{'repo', 'number',
    'branch'} or {'repo', 'branch'}], in the order named, each once. The page draws one line for each, with every
    emergent asking for it (Justin, 9 Nov: an ask naming #451 and #449 kept a Merge for #449 after #449 merged);
    the Mood list shows each by its branch's name (Justin, 9 Nov), a pull request's as the ramp last had it (''
    if it hasn't). One it can't say about counts as not merged."""
    from . import deploy_watches, githouse
    from .ramp import branch_of, pull_done
    out, seen = [], set()
    for _, repo, number in named_pulls(purpose) or []:
        if (repo, number) in seen:
            continue
        seen.add((repo, number))
        try:
            done = pull_done(repo, number)
        except Exception:  # noqa: BLE001 -- githouse or the board unreadable: shown as still wanted
            done = False
        if not done:
            out.append({'repo': repo, 'number': number, 'branch': branch_of(repo, number)})
    for repo, branch in named_branches(purpose) or []:
        if (repo, branch) in seen:
            continue
        seen.add((repo, branch))
        if not (githouse.branch_merged(repo, branch) or githouse.branch_closed(repo, branch)
                or githouse.branch_gone(repo, branch)):
            out.append({'repo': repo, 'branch': branch})
    return deploy_watches.with_waiting(with_thumbs(out))


def with_thumbs(works):
    """Each work with 'thumbs': [{'by', 'at', 'current'}], each person's newest 👍 on its branch, oldest first;
    'current' if on its head as githouse has it. Shown in the Mood beside the asking emergents' dots (Justin, 10
    Nov: "any 👍's on CB's show right in the mood, next to the emergent color dots")."""
    from conversations.models import Thumb
    from . import githouse
    from .thumbs import _newest
    branches = {(w['repo'], w['branch']) for w in works if w.get('branch')}
    found = {}
    if branches:
        for t in Thumb.objects.filter(repo__in={r for r, _ in branches}, branch__in={b for _, b in branches}):
            found.setdefault((t.repo, t.branch), []).append(t)
    for w in works:
        rows = found.get((w['repo'], w.get('branch')), [])
        head = None
        if rows:
            held = githouse.repository(w['repo'])
            head = githouse._sha(held, f"refs/heads/{w['branch']}") if held is not None else None
        w['thumbs'] = [{'by': t['by'], 'at': t['at'].isoformat(), 'current': t['current']} for t in _newest(rows, head)]
    return works


# What a redeploy ask calls a box, beyond its own name. The pickipedia box's deploy logic lives in
# maybelle-config's pickipedia-vps/, and that is what the Moods' lists call it: three open items on 25 Nov 2026
# said "Redeploy pickipedia-vps", named no server by this function, and so could never tick themselves.
SERVER_ALIASES = {'pickipedia-vps': 'pickipedia', 'pickipedia_vps': 'pickipedia', 'pickipedia-box': 'pickipedia',
                  'delivery_kid': 'delivery-kid', 'deliverykid': 'delivery-kid'}


def named_servers(purpose):
    """The servers (services/servers.py) a redeploy ask names, in order: "hunter and maybelle" -> both, and
    "pickipedia-vps" -> pickipedia (SERVER_ALIASES)."""
    from .servers import SERVERS
    words = {SERVER_ALIASES.get(w, w) for w in re.findall(r'[\w-]+', (purpose or '').lower())}
    return [s['name'] for s in SERVERS if s['name'] in words]


def _redeployed(request, purpose):
    """Whether every server the ask names has finished a deploy since it (Justin, 31 Oct: before, any deploy event
    answered it -- pickipedia's for a hunter ask, or one only started). One naming no server: any finished deploy."""
    from conversations.models import Message
    wanted = set(named_servers(purpose))
    done = set()
    for content in Message.objects.filter(mood=request.mood, source_file=KINDS['deploy']['source'],
                                          created_at__gt=request.created_at).values_list('content', flat=True):
        if isinstance(content, dict) and content.get('state') == 'finished':
            if not wanted:
                return True
            done.add(content.get('server'))
    return bool(wanted) and wanted <= done


def _answered(kind, slug, agent, request, purpose=''):
    """Whether an ask's event has landed: a full-tools wake of the asker there; a merged or deploy event.
    The tools ask is answered the moment the turn starts, not when it ends: its wake names the bundle the runner
    made for it (BundleRecord), which the record has before the agent has said a word (Justin, 29 Oct)."""
    from django.db.models import TextField
    from django.db.models.functions import Cast
    from conversations.models import BundleRecord, Message
    from .mood_view import BUNDLE_SAID
    source = KINDS[kind]['source']
    if kind == 'deploy':
        return _redeployed(request, purpose)
    pulls, branches = (named_pulls(purpose), named_branches(purpose)) if kind == 'merge' else (None, None)
    if pulls is not None and branches is not None and (pulls or branches):
        # It names what it's for, all of it known: answered when that has merged (or closed), never by another
        # branch's merge landing in the Mood (Justin, 10 Nov 20:28Z: rabbithole's form-keeps-draft, merged from
        # #ramp, cleared the ask there for maybelle-config's secret check).
        return _merged_elsewhere(purpose)
    if source:
        if Message.objects.filter(mood=request.mood, source_file=source, created_at__gt=request.created_at).exists():
            return True
        return kind == 'merge' and _merged_elsewhere(purpose)
    wakes = (Message.objects.filter(mood=request.mood, sender_id='mood-poller', created_at__gt=request.created_at)
             .annotate(t=Cast('content', TextField())).filter(t__contains=FULL))
    bundles = {str(b) for b in BundleRecord.objects.filter(emergent=agent, mood=slug, requested_at__gt=request.created_at)
               .values_list('id', flat=True)}
    if bundles and any(bundles & set(BUNDLE_SAID.findall(t)) for t in wakes.values_list('t', flat=True)):
        return True
    # An older runner, no bundle: a wake in a session the agent has spoken in since the ask.
    sessions = set(Message.objects.filter(mood=request.mood, sender_id=agent).values_list('session_id', flat=True))
    return wakes.filter(session_id__in=sessions).exists()