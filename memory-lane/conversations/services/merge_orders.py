"""Merge orders by mail (Cryptograss:Moods/ramp/Plan, section 8, 8 Nov 2026).

A person signs a merge order with their SSH key (`magenta.sh merge`, tools/mood_merge.py) and posts it
here; githouse on maybelle fetches what's waiting every few seconds and carries each out itself, checking
the signature, the nonce and the brakes (maybelle-config's shared/githouse/githouse.py). Only Justin has
ssh to maybelle, as root; skyler doesn't, and no phone does, so the orders need a carrier, and memory-lane
is that and nothing more. It does screen them: only an order its claimed signer's key signed (by hunter's
inventory) gets in, so strangers can't fill the mailbox; githouse still checks everything itself. The signature makes the carrier irrelevant (re, 7 Nov): memory-lane can delay or
drop an order, never forge one. What an order claims (repo, branch, by) is kept for showing, unchecked.

What came of an order is read back from githouse's own records, beside the repositories (mounted
read-only): .merges/<nonce>.json for an order that counted as signed, .merges/mailed/<sha256>.json for one
refused before that.
"""

import hashlib
import json
import os
import re
import subprocess
import tempfile
import time

from django.conf import settings

from .githouse import root

NAMESPACE = 'magenta-merge'          # githouse.MERGE_NAMESPACE
HEADER = 'githouse merge order v1'   # githouse.ORDER_HEADER
FIELDS = ('repo', 'branch', 'commit', 'into', 'by', 'nonce', 'expires')
LIFE_MAX = 2 * 3600                  # githouse.ORDER_LIFE_MAX: an order lasts at most this
# A close order (Justin, #ramp, 18 Dec 2026: "yes please do build that Close button"): a candidate branch closed
# without merging, from the merge sheet, with the presser's reason. githouse.CLOSE_HEADER and CLOSE_FIELDS: checked
# there by the same authority as a merge, its name moved to refs/closed/ and its branch deleted on GitHub.
CLOSE_HEADER = 'githouse close order v1'
CLOSE_FIELDS = ('repo', 'branch', 'commit', 'by', 'nonce', 'expires', 'reason')
REASON_MAX = 300                     # githouse.REASON_MAX
AT_ONCE = 20                         # orders githouse is handed in one look
# The merge button (Plan, section 10, 8 Nov): a phone has no key, so memory-lane signs with its own, naming
# whose press it was in a 'for' line (githouse.DEVICE_SIGNER, FOR_FIELD). githouse merges it only for a person
# who may merge in their own right, and asks the brakes about that person.
DEVICE_SIGNER = 'memory-lane'
FOR_FIELD = 'for'
# Where each repository's work goes: the branch its deploys come from (tools/mood_merge.py keeps the same
# table, standard library only). Every repository runs production since 13 Nov (Justin, #radicle: merge to
# production, run it, promote to main); githouse made it where there was none.
DEPLOYS_FROM = {'magenta': 'production', 'maybelle-config': 'production', 'pickipedia': 'production',
                'arthel': 'production', 'rabbithole': 'production', 'pickipedia-mcp': 'production',
                'magentoid': 'production'}
# Promotion (Justin, #ramp, 11 Nov): machines run production; main is the primary branch, never forced, brought
# up to production by a person when things are stable. githouse.PROMOTES: the one deploy branch merged into another,
# into the repository's primary: main, or master where it has no main (pickipedia-mcp).
PROMOTES = {'production': ('main', 'master')}


def _primary(held, branch):
    """The branch `branch` is promoted into in this repository: its main, or its master; None if neither."""
    from .githouse import _sha
    return next((b for b in PROMOTES.get(branch, ()) if held is not None and _sha(held, f'refs/heads/{b}')), None)
_BRANCH = re.compile(r'[A-Za-z0-9._-]+(/[A-Za-z0-9._-]+)*')
_FORMS = {'repo': r'[a-z0-9._-]{1,64}', 'branch': r'[A-Za-z0-9._-]+(/[A-Za-z0-9._-]+)*', 'commit': r'[0-9a-f]{40}',
          'into': r'[A-Za-z0-9._/-]{1,100}', 'by': r'[a-z][a-z0-9-]{0,31}', 'nonce': r'[0-9a-f]{32,64}',
          'expires': r'\d{1,12}', 'reason': r'[^\x00-\x1f\x7f-\x9f]{1,%d}' % REASON_MAX}


class Invalid(Exception):
    """Not an order memory-lane will carry, and why."""


class Limited(Exception):
    """Too many orders from one signer this minute."""


def parse(text):
    """{field: value} of an order's text, as githouse reads it, and 'kind': 'merge' or 'close' (by its header);
    Invalid if it isn't one."""
    lines = text.split('\n')
    kinds = {HEADER: ('merge', FIELDS), CLOSE_HEADER: ('close', CLOSE_FIELDS)}
    if lines[0] not in kinds:
        raise Invalid('not a merge order')
    kind, fields = kinds[lines[0]]
    found = {}
    for line in lines[1:]:
        if not line:
            continue
        key, sep, value = line.partition(': ')
        form = _FORMS['by'] if key == FOR_FIELD else _FORMS.get(key) if key in fields else None
        if not sep or form is None or key in found or not re.fullmatch(form, value):
            raise Invalid(f'an order has one line for each of {", ".join(fields)}, each well formed, and nothing else')
        found[key] = value
    if not set(fields) <= set(found):
        raise Invalid(f'missing: {", ".join(sorted(set(fields) - set(found)))}')
    if (found['by'] == DEVICE_SIGNER) != (FOR_FIELD in found):
        raise Invalid(f"only an order by {DEVICE_SIGNER} says whose press it was")
    if kind == 'close' and not found['reason'].strip():
        raise Invalid('a close says why')
    found['expires'] = int(found['expires'])
    found['kind'] = kind
    return found


def is_close(order):
    """Whether a MergeOrder is a close order (the merge sheet's Close), not a merge."""
    return order.order.split('\n', 1)[0] == CLOSE_HEADER


def signed_by(order, signature, by):
    """Whether `by`'s key, as allowed_signers (hunter's inventory) lists it, signed this order in the merge
    namespace. A screen, not the check: githouse checks against its own signers, of only those who may merge.
    It keeps strangers out of the mailbox (re, 8 Nov), so junk can't fill it or use up anyone's turn."""
    from . import mood_auth
    key = mood_auth.public_key_of(by)
    if not key:
        return False
    with tempfile.TemporaryDirectory() as d:
        signers, sig = os.path.join(d, 'signers'), os.path.join(d, 'sig')
        with open(signers, 'w') as f:
            f.write(f'{by} namespaces="{NAMESPACE}" {key}\n')
        with open(sig, 'w') as f:
            f.write(signature)
        try:
            done = subprocess.run(['ssh-keygen', '-Y', 'verify', '-f', signers, '-I', by, '-n', NAMESPACE, '-s', sig],
                                  input=order, capture_output=True, text=True, timeout=10)
        except (OSError, subprocess.SubprocessError):
            return False
    return done.returncode == 0


def receive(order, signature, mood='', now=None, under_limit=None):
    """Keep a signed order for githouse; the MergeOrder. under_limit(bucket, per_minute), if given, is asked
    once the signature checks out, per signer: a stranger can't use up anyone else's turn."""
    from conversations.models import MergeOrder
    now = int(time.time() if now is None else now)
    if not isinstance(order, str) or not isinstance(signature, str) or len(order) > 1000 or len(signature) > 4000:
        raise Invalid('expected an order and its signature, as text')
    if '-----BEGIN SSH SIGNATURE-----' not in signature:
        raise Invalid('the signature is ssh-keygen -Y sign\'s, armored')
    fields = parse(order)
    if not now <= fields['expires'] <= now + LIFE_MAX + 60:
        raise Invalid(f'an order expires within {LIFE_MAX // 3600} hours, and not before it is sent')
    if not signed_by(order, signature, fields['by']):
        raise Invalid(f"not signed by {fields['by']}'s key, in {NAMESPACE}")
    if under_limit and not under_limit(f"merge-order:{fields['by']}", 20):
        raise Limited(f"{fields['by']} has sent 20 orders this minute; wait a minute")
    created = MergeOrder.objects.create(order=order, signature=signature, nonce=fields['nonce'], repo=fields['repo'],
                                        branch=fields['branch'], by=fields['by'], expires=fields['expires'],
                                        mood=str(mood or '')[:100])
    from django.core.cache import cache
    cache.delete('moods-live')  # everyone's bar shows the order on its way
    return created


def mergers():
    """Who may press the merge button: githouse_mergers, as deployed (settings.GITHOUSE_MERGERS)."""
    return tuple(getattr(settings, 'GITHOUSE_MERGERS', ()) or ())


def _key():
    """memory-lane's merge key, as text, or '' if it has none. The vault may hold it base64'd or not."""
    import base64
    path = getattr(settings, 'MERGE_KEY_PATH', '')
    try:
        text = open(path).read().strip() if path else ''
    except OSError:
        return ''
    if text and 'BEGIN OPENSSH PRIVATE KEY' not in text:
        try:
            text = base64.b64decode(text, validate=False).decode().strip()
        except (ValueError, UnicodeDecodeError):
            return ''
    return text if 'BEGIN OPENSSH PRIVATE KEY' in text else ''


def can_press(person):
    """Whether the button is offered to this person: a merger, and memory-lane has its key."""
    return bool(person) and person in mergers() and bool(_key())


def _no_base(held, repo, branch, number, into):
    """Why there's nothing to merge into, in words that say what to do (Justin, 10 Nov: "magenta has no
    magent/candidates here", for a pull request stacked on another that had since merged)."""
    from .githouse import _sha
    work = f'{repo}#{number}' if number else f'{repo}:{branch}'
    if not into:
        return f'{repo} has no branch to merge into here'
    if _sha(held, f'refs/merged/{into}') or _sha(held, f'refs/closed/{into}'):
        gone = 'has merged' if _sha(held, f'refs/merged/{into}') else 'was closed'
        main = DEPLOYS_FROM.get(repo) or next((b for b in ('main', 'master', 'production') if _sha(held, f'refs/heads/{b}')),
                                              'main')
        return (f'{work} is built on {into}, which {gone} since, so there is nothing to merge it into. '
                f'Its author rebases it onto {main} and points its pull request at {main}; then it can merge.')
    return f'{work} is to merge into {into}, and githouse has no {repo}:{into}'


def _no_branch(held, repo, branch):
    """Why there's no such branch to merge, by where githouse keeps its name: merged, closed, or never pushed.
    Justin, #rabbithole, 15 Dec: "githouse has no rabbithole:magent/deliveries-tidy: its author pushes it", pressed
    just after he merged the branch built on it. githouse had it, merged, and there was nothing left to push."""
    from .githouse import _git, _sha
    merged = _sha(held, f'refs/merged/{branch}')
    if merged:
        said = f'{repo}:{branch} ({merged[:8]}) has merged already'
        into = DEPLOYS_FROM.get(repo) or next((b for b in ('production', 'main', 'master')
                                               if _sha(held, f'refs/heads/{b}')), '')
        # The commit on the target's own line that brought it in: its own merge, or the merge of what was built on it.
        # (git gives nothing for --first-parent with --ancestry-path together: the line, then which of it descend.)
        span = f'{merged}..refs/heads/{into}'
        after = set(_git(held, 'rev-list', '--ancestry-path', span).split()) if into else set()
        line = [c for c in _git(held, 'rev-list', '--first-parent', span).split() if c in after]
        subject = _git(held, 'log', '-1', '--format=%s', line[-1]).strip() if line else ''
        return f'{said}: it came into {into} with "{subject}"' if subject else said
    if _sha(held, f'refs/closed/{branch}'):
        return (f'{repo}:{branch} was closed without merging. A name is used once: its author pushes it again '
                'under a new one, then that can merge.')
    return (f'githouse has no {repo}:{branch}: its author pushes it to githouse (the hunter remote), '
            'then it can merge here')


def preview(repo, branch='', number=None):
    """What merging this work would bring, from githouse's copy: {'repo', 'branch', 'commit', 'into', 'tip',
    'log', 'stat'}. The commit is the branch's head here, or its pull request's head (a branch pushed only to
    GitHub). What's shown is memory-lane's word: the trade Justin chose for merging from a phone (7 Nov)."""
    from .githouse import _git, _sha, repository
    held = repository(repo)
    if held is None:
        raise Invalid(f'githouse holds no repository {repo}')
    base = ''
    if number:  # a pull request: its branch and base as its card has them (ramp.board, cached)
        from . import ramp
        card = next((i for i in ramp.board(stale_ok=True).get('open', []) if i.get('repo') == repo and i.get('number') == int(number)),
                    None)
        if card is None:
            raise Invalid(f'{repo}#{number} is not an open pull request here')
        branch, base = branch or card.get('branch', ''), card.get('base', '')
    if branch in PROMOTES and not number:
        return _promotion(held, repo, branch)
    if not _BRANCH.fullmatch(branch or '') or branch in ('main', 'master', 'production'):
        raise Invalid('which branch? (not one that is merged into)')
    if not number and not _sha(held, f'refs/heads/{branch}'):
        # Named repo:branch, but pushed only to GitHub, with a pull request (Justin, 10 Nov: "githouse has no
        # maybelle-config:magent/resdtp-releases"; 18 open then): githouse holds its head as refs/pull/<n>/head, and
        # merges it by reading GitHub's head (githouse.merge). Its card says which pull request it is.
        from . import ramp
        card = next((i for i in ramp.board(stale_ok=True).get('open', [])
                     if i.get('repo') == repo and i.get('branch') == branch and i.get('number')), None)
        if card is not None:
            number, base = int(card['number']), card.get('base', '')
    commit = _sha(held, f'refs/heads/{branch}') or (_sha(held, f'refs/pull/{int(number)}/head') if number else None)
    if not commit:
        raise Invalid(_no_branch(held, repo, branch))
    into = base or DEPLOYS_FROM.get(repo) or next((b for b in ('production', 'main', 'master')
                                                   if _sha(held, f'refs/heads/{b}')), '')
    tip = _sha(held, f'refs/heads/{into}') if into else None
    if not tip:
        raise Invalid(_no_base(held, repo, branch, number, into))
    if _git(held, 'rev-list', '--count', f'{tip}..{commit}').strip() == '0':  # nothing it has that the target hasn't
        raise Invalid(f'{repo}:{branch} ({commit[:8]}) is in {into} already')
    return {'repo': repo, 'branch': branch, 'number': int(number) if number else None, 'commit': commit,
            'into': into, 'tip': tip,
            'log': _git(held, 'log', '--no-decorate', '--format=%h %an: %s', f'{tip}..{commit}'),
            'stat': _git(held, 'diff', '--stat', f'{tip}...{commit}'),
            'conflicts': _conflicts(held, tip, commit)}


def _conflicts(held, tip, commit):
    """The files merging commit into tip conflicts in, as githouse would find it: [] if clean, None if git can't say.
    Asked of the sheet, so a press githouse would refuse is never offered (Justin, 13 Nov: clips-page-row was
    refused for a conflict the ramp showed but the sheet didn't)."""
    import tempfile
    from . import ramp
    with tempfile.TemporaryDirectory(prefix='merge-sheet-') as scratch:
        return ramp._merge_tree(held, tip, commit, scratch)


def _promotion(held, repo, branch):
    """The sheet for a promotion: main brought up to production (githouse.promote). What main gains is
    production's tree, so the stat is main's files against production's (two dots), not since they parted."""
    from .githouse import _git, _sha
    into = _primary(held, branch) or PROMOTES[branch][0]
    if DEPLOYS_FROM.get(repo) != branch:
        raise Invalid(f'{repo} deploys from {DEPLOYS_FROM.get(repo) or "elsewhere"}, not {branch}: nothing to promote')
    commit, tip = _sha(held, f'refs/heads/{branch}'), _sha(held, f'refs/heads/{into}')
    if not commit or not tip:
        raise Invalid(f'{repo} has no {branch if not commit else into} here')
    if _git(held, 'rev-list', '--count', f'{tip}..{commit}').strip() == '0':
        raise Invalid(f'{repo}: {into} has {branch} already ({commit[:8]})')
    return {'repo': repo, 'branch': branch, 'number': None, 'commit': commit, 'into': into, 'tip': tip,
            'promote': True, **promotion_of(held, branch, into, commit, tip),
            'log': _git(held, 'log', '--no-decorate', '--first-parent', '-n', '40', '--format=%h %an: %s', f'{tip}..{commit}'),
            'stat': _git(held, 'diff', '--shortstat', tip, commit)}


def promotion_of(held, branch, into, commit, tip):
    """{'behind': commits production has that main hasn't, 'own': main's that production hasn't, 'how'}."""
    from .githouse import _git
    behind = int(_git(held, 'rev-list', '--count', f'{tip}..{commit}').strip() or 0)
    own = int(_git(held, 'rev-list', '--count', f'{commit}..{tip}').strip() or 0)
    return {'behind': behind, 'own': own, 'how': 'merge' if own else 'fast-forward'}


def promotions():
    """For the ramp: each repository that deploys from production, its main against it. [{'repo', 'main', 'production',
    'behind', 'own', 'how', 'main_at'}], those behind first."""
    from .githouse import _git, _sha, repository
    found = []
    for repo, branch in sorted(DEPLOYS_FROM.items()):
        held = repository(repo) if branch in PROMOTES else None
        into = _primary(held, branch)
        commit, tip = (_sha(held, f'refs/heads/{branch}'), _sha(held, f'refs/heads/{into}')) if held else (None, None)
        if not commit or not tip:
            continue
        from datetime import datetime
        at = _git(held, 'log', '-1', '--format=%cI', tip).strip()
        at = datetime.fromisoformat(at) if at else None
        found.append({'repo': repo, 'production': commit, 'main': tip, 'main_at': at,
                      **promotion_of(held, branch, into, commit, tip)})
    return sorted(found, key=lambda p: (not p['behind'], p['repo']))


def press(person, repo, branch, commit, into, mood='', now=None):
    """The merge button, pressed: an order signed with memory-lane's key for this person, in the mailbox.
    The MergeOrder. githouse checks it all again: the signature, that the person may merge, the brakes."""
    return _pressed(person, HEADER, FIELDS, {'repo': repo, 'branch': branch, 'commit': commit, 'into': into},
                    mood, now)


def press_close(person, repo, branch, commit, reason, mood='', now=None):
    """The merge sheet's Close, pressed: a close order signed with memory-lane's key for this person, with their
    reason, in the mailbox. The MergeOrder. githouse checks it as it checks a merge, by the same authority, then
    closes the branch without merging it."""
    reason = ' '.join(str(reason or '').split())
    if not reason:
        raise Invalid('say why it closes')
    if len(reason) > REASON_MAX:
        raise Invalid(f'the reason is {REASON_MAX} characters at most')
    return _pressed(person, CLOSE_HEADER, CLOSE_FIELDS, {'repo': repo, 'branch': branch, 'commit': commit,
                                                         'reason': reason}, mood, now)


def _pressed(person, header, keys, given, mood, now):
    from conversations.models import MergeOrder
    from . import settings as knobs
    now = int(time.time() if now is None else now)
    if person not in mergers():
        raise Invalid(f'{person} may not merge')
    if knobs.banned(person):
        raise Invalid(f'{person} is banned')
    key = _key()
    if not key:
        raise Invalid('memory-lane has no merge key here')
    fields = {**given, 'by': DEVICE_SIGNER, 'nonce': os.urandom(16).hex(), 'expires': str(now + 3600),
              FOR_FIELD: person}
    text = header + '\n' + ''.join(f'{k}: {fields[k]}\n' for k in keys + (FOR_FIELD,))
    parsed = parse(text)
    repo, branch = given['repo'], given['branch']
    with tempfile.TemporaryDirectory() as d:
        key_file, order_file = os.path.join(d, 'key'), os.path.join(d, 'order')
        with open(os.open(key_file, os.O_WRONLY | os.O_CREAT, 0o600), 'w') as f:
            f.write(key + '\n')
        with open(order_file, 'w') as f:
            f.write(text)
        done = subprocess.run(['ssh-keygen', '-Y', 'sign', '-q', '-f', key_file, '-n', NAMESPACE, order_file],
                              capture_output=True, text=True, timeout=10)
        if done.returncode != 0:
            raise Invalid(f'signing failed: {done.stderr.strip()[:200]}')
        with open(order_file + '.sig') as f:
            signature = f.read()
    created = MergeOrder.objects.create(order=text, signature=signature, nonce=parsed['nonce'], repo=repo,
                                        branch=branch, by=DEVICE_SIGNER, pressed=person, expires=parsed['expires'],
                                        mood=str(mood or '')[:100])
    from django.core.cache import cache
    cache.delete('moods-live')  # everyone's bar shows the press on its way
    return created


def _record(path):
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError):
        return None


def outcome(order):
    """What githouse made of this order, from its records: {'status', 'why'?, 'merge'?}, or None if nothing yet."""
    merges = root() / '.merges'
    kept = _record(merges / f'{order.nonce}.json')
    if kept is not None:
        if kept.get('order') == order.order and kept.get('signature') == order.signature:
            return {'status': kept.get('outcome'), 'why': kept.get('why'), 'merge': kept.get('merge'),
                    'closed': kept.get('closed'), 'at': kept.get('at')}
        return {'status': 'refused', 'why': 'another order with the same nonce was carried out first'}
    seen = hashlib.sha256(f'{order.order}\0{order.signature}'.encode()).hexdigest()
    mailed = _record(merges / 'mailed' / f'{seen}.json')
    if mailed is not None:
        return {'status': mailed.get('outcome'), 'why': mailed.get('why')}
    return None


def status(order, now=None):
    """outcome(), or 'waiting' while it can still be carried out, or 'expired'."""
    now = int(time.time() if now is None else now)
    found = outcome(order)
    if found:
        return {k: v for k, v in found.items() if v is not None}
    if order.expires < now:
        return {'status': 'expired', 'why': "githouse didn't carry it out before it expired"}
    return {'status': 'waiting'}


def pending(now=None):
    """The orders githouse hasn't carried out and can still: oldest first, AT_ONCE at most."""
    from conversations.models import MergeOrder
    now = int(time.time() if now is None else now)
    waiting = []
    # Every unexpired order, not the oldest 200: ones githouse has answered stay unexpired for up to two hours,
    # and 200 of them ahead of a real order hid it from githouse until they expired (re, 8 Nov).
    for order in MergeOrder.objects.filter(expires__gte=now).order_by('received_at').iterator():
        if outcome(order) is None:
            waiting.append(order)
        if len(waiting) == AT_ONCE:
            break
    return waiting


def announce_merged(now=None):
    """A line in the Mood each merge was pressed or ordered from, once githouse says it merged: "✓
    magenta:re/foo · 1a2b3c4d merged by justin" (todo.MERGED_SOURCE, the line GitHub's webhook writes for a
    pull request on a Mood's list). Asked every time githouse looks at the mailbox, so it lands within seconds,
    whether or not anyone kept the sheet open. Each order said once. The number of lines written.
    A close (the merge sheet's Close) is said the same way, once githouse says it closed: "Closed by justin:
    re's foo, in magenta: superseded by re/bar" (Justin, #ramp, 18 Dec 2026)."""
    import uuid
    from django.utils import timezone
    from conversations.models import ConversationParticipant, Message, MergeOrder, Mood
    from .todo import MERGED_SOURCE
    now = int(time.time() if now is None else now)
    from django.core.cache import cache
    said, merged_any, settled_any = 0, False, False
    for order in MergeOrder.objects.filter(expires__gte=now - LIFE_MAX, announced_at__isnull=True).iterator():
        found = outcome(order)
        if not found:
            continue
        if found.get('status') not in ('merged', 'closed'):
            if cache.add(f'ticker:settled:{order.id}:{found.get("status")}', 1, LIFE_MAX):
                settled_any = True
            continue
        mood = Mood.objects.filter(slug=order.mood).first() if order.mood else None
        if order.mood and mood is None:
            continue
        # Claimed in the database, so of memory-lane's workers asked at once, one says it.
        if not MergeOrder.objects.filter(id=order.id, announced_at__isnull=True) \
                .update(announced_at=timezone.now()):
            continue
        merged_any = True
        cache.delete_many([f'githouse:branch:{order.repo}:{order.branch}', f'githouse:closed:{order.repo}:{order.branch}'])
        if mood is None:
            continue
        system, _ = ConversationParticipant.objects.get_or_create(name='system', defaults={'participant_type': 'system'})
        fields = parse(order.order)
        if is_close(order):
            Message.objects.create(id=uuid.uuid4(), sender=system, mood=mood, source_file=MERGED_SOURCE,
                                   timestamp=int(time.time() * 1000),
                                   content={'type': 'closed', 'pull': f'{order.repo}:{order.branch}',
                                            'repo': order.repo, 'branch': order.branch,
                                            'commit': str(found.get('closed') or fields['commit'])[:40],
                                            'by': order.pressed or order.by, 'reason': fields['reason']})
            said += 1
            continue
        merge = str(found.get('merge') or '')
        Message.objects.create(id=uuid.uuid4(), sender=system, mood=mood, source_file=MERGED_SOURCE,
                               timestamp=int(time.time() * 1000),
                               content={'type': 'merged', 'pull': f'{order.repo}:{order.branch}',
                                        'title': f"{order.repo}:{order.branch} into {fields['into']}",
                                        'commit': merge[:40], 'by': order.pressed or order.by,
                                        'commit_url': f'https://github.com/cryptograss/{order.repo}/commit/{merge}'
                                        if merge else ''})
        said += 1
    if merged_any:
        from . import ramp, todo, tools_ask
        ramp.changed()  # the ramp drops what merged
        todo.forget_all()  # and a to-do item linking its page ticks now, not in a minute
        # And its 🪢 pill goes at the next live poll, not when the asks' 15 s and the poll's 3 s run out (Justin,
        # 12 Nov: a merged pill stayed until he did something else).
        cache.delete_many([tools_ask.KEY, 'moods-live'])
        # Work no box runs is done when it merges, and closed work is done too: whoever waited on it is told.
        from . import deploy_watches
        deploy_watches.settle_quietly()
    elif settled_any:
        cache.delete('moods-live')  # everyone's bar shows the refusal now
    return said
