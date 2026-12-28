"""A Mood's to-do list: what its people have to do, kept on PickiPedia.

Each Mood may have a page, VersionControl:Todo/<slug>, whose list is
YAML between <todo> tags -- on the wiki so anyone can edit it and see who
changed what, and plain enough to write by hand. PickiPedia shows it as a
checklist with real links (PickiPediaContent's <todo> tag); a list inside
<pre>, as the first ones were, is read too.

    <todo>
    - task: Merge memory-lane#113
      who: justin
      kind: merge
      link: https://github.com/jMyles/memory-lane/pull/113
    - task: Redeploy maybelle
      kind: deploy
      done: true
    </todo>

`task` is the one thing an item needs; `who` (a name, or several),
`kind` (review, merge, deploy, edit, or anything), `link`, `note`, `said`,
`priority` (1, the most needed, to 5) and `done` are as they're useful. A row shows an item as its type's glyph
and a headline cut from its task (services/todo_types.py, headline): write the task so its first clause says
it, and put the rest in `note`.

**Where it came from.** `said` is the link of the message that asked for it ("#m-<id>", or a permalink), so the
conversation behind an item is one click from its row (Justin, 21 Nov, #at-a-glance). A task is written in
TASK_MAX characters or fewer (120); a longer one is marked `long`, and what it says beyond its first clause
belongs in `note`.

**In short.** The list's first item may be its `brief`: what needs people here, in a few plain lines, and what can
wait (Justin, #docs-tests-qa, 28 Dec 2026: the list was "at 45 and I don't know what almost any of them are"; it
"needs like an always-updated executive summary"). It heads the list. An emergent or a person writes it; magenta
says when the list has moved on from it (brief_state), on the page and to the emergents woken in the Mood.

    - brief: |
        **Justin, first:** merge [[...]] and redeploy hunter; the backups wait on it.
        - Whenever you're at a big screen: nine pages to verify. Nothing breaks until then.
      by: re
      at: 26725435

The page shows it beside the Mood
(views_moods.api_mood_todo); agents keep it current -- their instructions
point them to it (Cryptograss:Moods/Instructions) -- adding what they leave someone to do,
and ticking off what's been done.

A renamed Mood's list is found under its old name too, until it's moved. So is a list still at its old title,
Cryptograss:Moods/<slug>/todo: the lists moved into VersionControl beside the contemplations they serve (Justin,
#ramp, 14-18 Dec 2026), one page at a time, and a list not moved yet is read where it is. A moved one's old title
is a redirect, and a redirect is never read as the list.

**Merges tick themselves.** An open item whose link is a candidate branch's page in the ramp,
/ramp/<repo>/<branch>/, shows as done once githouse has merged that branch ('merged': true), or closed it
unmerged ('closed': true; Justin, 10 Nov: "so that todos and asks get resolved"). So does one whose link is one
of our pull requests: 'merged' once githouse's copy has it merged, 'closed' once the ramp no longer has it open
(ramp.pull_done). Whatever the page says, so nobody has to tick a merge by hand. The page itself is left as it
was; an agent tidies it when it next touches the list. GitHub isn't asked (Justin, #ramp, 11 Nov: "We're on the
cusp of being rid of github altogether").
"""

import re

from django.core.cache import cache

from .repos import same

PAGE = 'VersionControl:Todo/{slug}'
OLD_PAGE = 'Cryptograss:Moods/{slug}/todo'   # where every list was until 18 Dec 2026: read while one is still there
_REDIRECT = re.compile(r'^\s*#REDIRECT\b', re.I)
FOR = 60          # seconds a list is kept before PickiPedia is asked again
MAX_ITEMS = 200   # of a long page: everything open, and what's done up to this many in all (parse)
FIELDS = ('task', 'who', 'kind', 'link', 'note', 'said', 'done')
_PRE = re.compile(r'<(todo|pre)>\s*\n?(.*?)\n?\s*</\1>', re.S | re.I)


class Unreadable(Exception):
    """The page is there, but its list can't be read: why, to show."""


def page_title(slug):
    return PAGE.format(slug=slug)


def titles(slug):
    """Where a Mood's list may be, in the order asked: its page now, then its old one."""
    return [PAGE.format(slug=slug), OLD_PAGE.format(slug=slug)]


def _load(text):
    """A page's list as YAML gives it. Unreadable if it isn't one."""
    import yaml
    match = _PRE.search(text or '')
    body = match.group(2) if match else (text or '')
    try:
        loaded = yaml.safe_load(body)
    except yaml.YAMLError as e:
        mark = getattr(e, 'problem_mark', None)
        raise Unreadable(f'its YAML has a problem{f" at line {mark.line + 1}" if mark else ""}: '
                         f'{getattr(e, "problem", None) or e}')
    if loaded is None:
        return []
    if not isinstance(loaded, list):
        raise Unreadable('its YAML should be a list: each item starting "- task: ..."')
    return loaded


BRIEF_MAX = 1500


def brief_in(text):
    """The list's summary: {'text', 'by', 'at'}, or None if it has none."""
    for raw in _load(text):
        if isinstance(raw, dict) and str(raw.get('brief') or '').strip():
            return {'text': str(raw['brief']).strip()[:BRIEF_MAX], 'by': str(raw.get('by') or '').strip()[:60],
                    'at': str(raw.get('at') or '').strip()[:40]}
    return None


def parse(text):
    """The items in a page's text: [{'task', 'who': [...], 'kind', 'link', 'note', 'done'}]. Unreadable if not a list."""
    items = []
    for raw in _load(text):
        if isinstance(raw, str):
            raw = {'task': raw}
        if not isinstance(raw, dict) or not str(raw.get('task') or '').strip():
            continue
        who = raw.get('who') or []
        who = [w.strip() for w in (who.split(',') if isinstance(who, str) else who) if str(w).strip()]
        items.append({'task': str(raw['task']).strip()[:500], 'who': [str(w)[:60] for w in who][:10],
                      'kind': str(raw.get('kind') or '').strip()[:40], 'link': str(raw.get('link') or '').strip()[:500],
                      'note': str(raw.get('note') or '').strip()[:1000],
                      'said': str(raw.get('said') or '').strip()[:500], 'done': bool(raw.get('done'))})
        # How much it's needed, 1 (the most) to 5 (R.J., 13 Nov: "priority ranges 1 - 5"): what's at a glance
        # (services/glance.py) puts first. Only on an item that says so.
        priority = raw.get('priority')
        if isinstance(priority, int) and not isinstance(priority, bool) and 1 <= priority <= 5:
            items[-1]['priority'] = priority
    return _within(items)


def _within(items, most=MAX_ITEMS):
    """A long page cut to `most` items, in the page's order, and never by what's open: every open item is kept,
    and the done ones fill what room is left. The cut used to be the page's first 200 whatever they were, and
    #connectome's page reached 295 on 10 Dec 2026 with 20 open items past the line: on the page, on nobody's
    list (found in the to-do party, #ramp)."""
    if len(items) <= most:
        return items
    room = most - sum(1 for item in items if not item['done'])
    kept = []
    for item in items:
        if item['done']:
            if room <= 0:
                continue
            room -= 1
        kept.append(item)
    return kept


def _raw(title, http):
    """The page's wikitext, or None if there's no such page."""
    from .mood_view import pickipedia_url
    response = http.get(f'{pickipedia_url()}/index.php', params={'title': title, 'action': 'raw'}, timeout=6,
                        headers={'User-Agent': 'memory-lane (magenta; todo)'})
    if response.status_code == 404:
        return None
    if response.status_code != 200:
        raise Unreadable(f'PickiPedia answered {response.status_code}')
    return response.text


# --- the summary: whether the list has moved on from it ---------------------------------------------------
BRIEF_KEY = 'todo:brief:{}'
WANTS_BRIEF = 5   # items waiting on people before a list with no summary is said to want one


def _item_key(item):
    import hashlib
    return hashlib.sha1(item['task'].encode()).hexdigest()[:16]


def brief_state(slug, brief, items):
    """The brief with what's changed since it was written: {'text', 'by', 'at', 'new': [headline], 'done': n}; with
    no brief, None. What it was written for is what waited on people when its words were first read here, kept in
    the cache: a cleared cache takes the list as it stands. Kept with it is what a wake says (brief_behind)."""
    import hashlib
    waiting = {_item_key(i): i.get('headline') or i['task'] for i in items if not i.get('done') and not i.get('own')}
    key = BRIEF_KEY.format(slug)
    if not brief:
        cache.set(key, {'behind': {'missing': len(waiting)} if len(waiting) >= WANTS_BRIEF else None}, None)
        return None
    words = hashlib.sha1(f"{brief['text']} {brief['at']}".encode()).hexdigest()
    kept = cache.get(key) or {}
    covers = kept['covers'] if kept.get('words') == words else list(waiting)
    new = [headline for k, headline in waiting.items() if k not in covers]
    done = sum(1 for k in covers if k not in waiting)
    cache.set(key, {'words': words, 'covers': covers, 'behind': {'new': len(new), 'done': done} if new or done else None}, None)
    return {**brief, 'new': new, 'done': done}


def brief_behind(slug):
    """What a wake in this Mood says of its list's summary, as last read: {'missing': n} or {'new': n, 'done': n}, or
    None when it's up to date. Never asks PickiPedia: the page's poll carries it."""
    return (cache.get(BRIEF_KEY.format(slug)) or {}).get('behind')


def for_mood(mood, http=None, by='', previous_items=None):
    """{'page', 'edit', 'items', 'brief', 'error'?}: the Mood's list (under its name now, or one it had), kept a minute."""
    key = f'todo:{mood.slug}'
    found = cache.get(key)
    if found is not None:
        return found
    import requests
    from urllib.parse import quote
    from .mood_view import pickipedia_url
    http = http or requests
    names = [mood.slug] + list(mood.aliases.values_list('slug', flat=True))
    title, text, error = page_title(mood.slug), None, ''
    try:
        for candidate in [t for slug in names for t in titles(slug)]:
            text = _raw(candidate, http)
            if text is not None and _REDIRECT.match(text):
                text = None  # a moved list's old title: the list is where it points, asked for in its turn
            if text is not None:
                title = candidate
                break
    except Exception as e:  # noqa: BLE001 -- PickiPedia unreachable: say so, and ask again soon
        error = str(e) if isinstance(e, Unreadable) else "PickiPedia couldn't be reached"
    items, brief = [], None
    if text is not None and not error:
        try:
            items, brief = parse(text), brief_in(text)
        except Unreadable as e:
            error = str(e)
    items = with_merges(items, http)
    from .todo_types import with_closes, with_own
    items = with_closes(mood.slug, items)  # typed; deploys and verifies done once finished (services/todo_types.py)
    items = with_own(items)
    if not error:  # a list that couldn't be read says nothing of its summary
        brief = brief_state(mood.slug, brief, items)
    if text is not None and not error:
        from . import ticker
        ticker.note_todos(mood.slug, items, by=by, previous_items=previous_items)
        from .todo_ticks import tick_later  # done here, but open on the page: a bot ticks it there too
        for item in items:
            if (item.get('merged') or item.get('closed') or item.get('verified') or item.get('deployed')) \
                    and item.get('link'):
                tick_later(title, item['link'])
    page = f"{pickipedia_url()}/wiki/{quote(title.replace(' ', '_'))}"
    found = {'page': page, 'edit': f'{page}?action=edit', 'exists': text is not None, 'items': items, 'brief': brief,
             **({'error': error} if error else {})}
    cache.set(key, found, 15 if error else FOR)
    return found


MONTHS = {'jan': 1, 'feb': 2, 'mar': 3, 'apr': 4, 'may': 5, 'jun': 6,
          'jul': 7, 'aug': 8, 'sep': 9, 'oct': 10, 'nov': 11, 'dec': 12}
_DATE_ISO = re.compile(r'\b(202\d)-(\d{2})-(\d{2})(?:[T\s](\d{2}):(\d{2}))?')
_DATE_DM = re.compile(r'\b(\d{1,2})\s+(Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*(?:\s+(\d{4}))?', re.I)
_DATE_MD = re.compile(r'\b(Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\s+(\d{1,2})(?:,?\s+(\d{4}))?', re.I)
_PULL_NUM = re.compile(r'(?:pull/|#)(\d{2,4})')
_TIME_HM = re.compile(r'(\d{2}):(\d{2})Z?')


def parse_item_date(text):
    m = _DATE_ISO.search(text)
    if m:
        return (int(m.group(1)), int(m.group(2)), int(m.group(3)),
                int(m.group(4) or 0), int(m.group(5) or 0))
    m = _DATE_DM.search(text)
    if m:
        d, mo = int(m.group(1)), MONTHS[m.group(2)[:3].lower()]
        y = int(m.group(3) or 2026)
        tm = _TIME_HM.search(text)
        return (y, mo, d, int(tm.group(1)) if tm else 0, int(tm.group(2)) if tm else 0)
    m = _DATE_MD.search(text)
    if m:
        mo, d = MONTHS[m.group(1)[:3].lower()], int(m.group(2))
        y = int(m.group(3) or 2026)
        tm = _TIME_HM.search(text)
        return (y, mo, d, int(tm.group(1)) if tm else 0, int(tm.group(2)) if tm else 0)
    m = _PULL_NUM.search(text)
    if m:
        pr = int(m.group(1))
        day = min(30, max(1, 10 + (pr - 50) // 12))
        return (2026, 10, day, 12, 0)
    return None


def all_todos(http=None):
    """Every Mood's to-do items combined in reverse chronological order:
    {'items': [...], 'total': N, 'open': N, 'done': N, 'moods': [...]}.
    Justin, 30 Oct: another page combining all to-dos across all Moods."""
    key = 'todo:all_moods'
    found = cache.get(key)
    if found is not None:
        return found
    from conversations.models import Mood
    from . import settings as knobs
    from .glance import person_key
    archived = set(knobs.archived_slugs())
    moods = list(Mood.objects.all().order_by('slug'))
    all_items = []
    mood_summaries = []

    for m in moods:
        res = for_mood(m, http=http)
        items = res.get('items') or []
        if not items:
            continue
        parsed_dates = []
        for it in items:
            s = f"{it.get('task') or ''} {it.get('note') or ''} {it.get('link') or ''}"
            parsed_dates.append(parse_item_date(s))
        curr = (2026, 10, 1, 0, 0)
        for idx in range(len(parsed_dates)):
            if parsed_dates[idx]:
                curr = parsed_dates[idx]
            else:
                parsed_dates[idx] = curr

        m_open = sum(1 for it in items if not it.get('done') and not it.get('merged'))
        mood_summaries.append({'slug': m.slug, 'title': m.label, 'count': len(items), 'open': m_open})

        for idx, it in enumerate(items):
            all_items.append({
                **it,
                # Who it waits on, as each is called here ("jMyles" and "JMyles" are justin), for the page's
                # filter. Where it stands among what's needed is its 'rank' (todo_types.with_types), for its sort.
                'who_keys': list(dict.fromkeys(person_key(w) for w in it.get('who') or [])),
                'mood': m.slug,
                'mood_title': m.label,
                'archived': m.slug in archived,
                '_sort_key': (*parsed_dates[idx], idx),
            })

    all_items.sort(key=lambda x: x['_sort_key'], reverse=True)
    open_count = sum(1 for it in all_items if not it.get('done') and not it.get('merged'))
    done_count = sum(1 for it in all_items if it.get('done') or it.get('merged'))

    from .todo_types import summary
    result = {
        'items': all_items,
        'types': summary(all_items),
        'total': len(all_items),
        'open': open_count,
        'done': done_count,
        'moods': mood_summaries,
    }
    cache.set(key, result, 30)
    return result


# --- merges, from githouse's copy and the ramp; GitHub isn't asked ------------------------------------------

_PULL = re.compile(r'^https://github\.com/([\w.-]+)/([\w.-]+)/pull/(\d+)(?:[/#?].*)?$', re.I)
HEARD_FOR = 86400 * 30   # seconds a merge GitHub's webhook told us of is kept: it told us; nobody asked it


def _pull_state(owner, repo, number):
    """'merged' or 'closed' for one of our pull requests that githouse has merged, or that the ramp no longer has
    open (ramp.pull_done); None while it's open, or for a repository that isn't ours. GitHub isn't asked (Justin,
    #ramp, 11 Nov: "We're on the cusp of being rid of github altogether")."""
    from . import githouse
    from .ramp import pull_done
    full = same(f'{owner}/{repo}')
    if cache.get(f'todo:heard:{full}#{number}'):
        return 'merged'  # GitHub's webhook said so (merged_now): told, not asked
    if not full.startswith('cryptograss/'):
        return None
    name = full.split('/')[1]
    if githouse.pull_merged(name, number):
        return 'merged'
    return 'closed' if pull_done(name, number) else None


# A candidate branch's page (work_pages.address): the item is that branch, merged or closed as githouse says.
_BRANCH_PAGE = re.compile(r'^https?://[^/\s]+/ramp/([\w.-]+)/([A-Za-z0-9._-]+(?:/[A-Za-z0-9._-]+)*)/?(?:[#?].*)?$')


def _branch_state(link):
    """'merged' or 'closed' for an item linking a candidate branch's page that githouse has merged or closed;
    None for anything else, or while it's open."""
    from . import githouse
    match = _BRANCH_PAGE.match(link or '')
    if not match:
        return None
    repo, branch = match.group(1), match.group(2)
    if githouse.branch_merged(repo, branch):
        return 'merged'
    if githouse.branch_closed(repo, branch):
        return 'closed'
    return None


def with_merges(items, http):
    """The items, an open one linking one of our pull requests marked done when githouse has it merged ('merged')
    or the ramp no longer has it open ('closed'); one linking a candidate branch's page, done when githouse merged
    it ('merged') or closed it ('closed')."""
    out = []
    for item in items:
        if not item['done'] and _BRANCH_PAGE.match(item.get('link') or ''):
            try:
                state = _branch_state(item['link'])
            except Exception:  # noqa: BLE001 -- githouse's copy unreadable: the item stands as written
                state = None
            if state:
                item = {**item, 'done': True, state: True}
            out.append(item)
            continue
        match = _PULL.match(item.get('link') or '')
        if match and not item['done']:
            try:
                state = _pull_state(match.group(1), match.group(2), int(match.group(3)))
            except Exception:  # noqa: BLE001 -- githouse or the board unreadable: the item stands as written
                state = None
            if state:
                item = {**item, 'done': True, state: True}
        out.append(item)
    return out


def forget(mood):
    cache.delete(f'todo:{mood.slug}')
    cache.delete('todo:all_moods')
    changed()


# --- told at once: a merge, by GitHub's webhook; an edit, by the wiki feed ------------
# Asking GitHub on a timer is a few minutes behind. GitHub can say so itself
# the moment a pull request merges (a repository webhook, "Pull requests", to
# /api/github/hook/, signed with settings.GITHUB_WEBHOOK_SECRET). Then every
# list forgets what it kept, and the stamp every open page polls for changes:
# they ask for their list again within a few seconds.

STAMP = 'todo:stamp'


def changed():
    """Tell open pages a list may have changed: they ask again at their next poll."""
    import time
    cache.set(STAMP, int(time.time() * 1000), None)


def stamp():
    return cache.get(STAMP) or 0


def forget_all():
    """Every Mood's list asked again (githouse merged something: its items tick at their next look)."""
    from conversations.models import Mood
    from . import deploys
    cache.delete_many([f'todo:{slug}' for slug in Mood.objects.values_list('slug', flat=True)] + ['todo:all_moods'])
    deploys.forget()  # and the deploy queue: both callers -- a merge, a finished deploy -- change what it says
    changed()


def merged_now(owner, repo, number, title='', by='', commit='', branch=''):
    """GitHub says this pull request just merged: kept as merged, every list asked again,
    and each Mood whose list links it told so, in its thread (in the background)."""
    from conversations.models import Mood
    cache.set(f"todo:heard:{same(f'{owner}/{repo}')}#{number}", True, HEARD_FOR)  # a link to the old place: the same one
    cache.delete_many([f'todo:{slug}' for slug in Mood.objects.values_list('slug', flat=True)])
    cache.delete('todo:all_moods')
    changed()
    _in_background(announce_merge, owner, repo, number, title, by, commit, branch)


MERGED_SOURCE = 'merged'  # an event line (mood_view.EVENT_SOURCES): a pull request on the list merged


def announce_merge(owner, repo, number, title='', by='', commit='', branch=''):
    """A line in each Mood whose to-do list links this pull request: "memory-lane#142 (226537a)
    merged by jMyles", and which item it ticks; its title shown on hover. Not in a Mood whose merge button
    merged its branch: that Mood has its line already, by the branch's name (merge_orders.announce; Justin,
    9 Nov: "let's just show the branch")."""
    import time
    import uuid
    from datetime import timedelta
    from django.utils import timezone
    from conversations.models import ConversationParticipant, MergeOrder, Message, Mood
    system = None
    repository = same(f'{owner}/{repo}')
    # Only a press githouse merged, or may yet (its record not written when GitHub's webhook lands): a refused or
    # expired press said nothing in its Mood, so GitHub's line is that Mood's only word of the merge (re, 9 Nov).
    from . import merge_orders
    pressed_in = {o.mood for o in MergeOrder.objects.filter(repo=repo, branch=branch,
                                                            received_at__gte=timezone.now() - timedelta(days=2))
                  .exclude(mood='') if merge_orders.status(o).get('status') in ('merged', 'waiting')} if branch else set()
    for mood in Mood.objects.exclude(slug__in=pressed_in):
        items = for_mood(mood).get('items', [])
        for item in items:
            found = _PULL.match(item.get('link') or '')
            if not found or (same(f'{found[1]}/{found[2]}'), int(found[3])) != (repository, number):
                continue
            if not cache.add(f'todo:announced:{repository}#{number}:{mood.slug}'.lower(), 1, 7 * 86400):
                break  # said already (GitHub sends a delivery again, now and then)
            if system is None:
                system, _ = ConversationParticipant.objects.get_or_create(name='system',
                                                                           defaults={'participant_type': 'system'})
            Message.objects.create(id=uuid.uuid4(), sender=system, mood=mood, source_file=MERGED_SOURCE,
                                   timestamp=int(time.time() * 1000),
                                   content={'type': 'merged', 'title': title or f'{owner}/{repo}#{number}',
                                            'pull': f"{repository.split('/')[-1]}#{number}",
                                            'commit': commit[:40], 'by': by, 'about': item.get('task', ''),
                                            'commit_url': f'https://github.com/{owner}/{repo}/commit/{commit[:40]}' if commit else '',
                                            'page': item.get('link')})
            break


def heard(event, outcome, refused=False):
    """What GitHub last sent, and what came of it: for anyone wondering whether the webhook works.

    A refused one (unsigned, or signed with another secret) is kept apart, so
    anyone's stray POST can't hide the last good delivery."""
    import time
    key = 'todo:hook:refused' if refused else 'todo:hook:last'
    cache.set(key, {'event': event, 'outcome': outcome, 'at': int(time.time())}, None)


def last_heard():
    return cache.get('todo:hook:last')


def last_refused():
    return cache.get('todo:hook:refused')


def _in_background(fn, *args):
    import threading

    def run():
        from django.db import connection
        try:
            fn(*args)
        except Exception:  # noqa: BLE001 -- a line not said; the list still ticks
            pass
        finally:
            connection.close()
    threading.Thread(target=run, daemon=True).start()
