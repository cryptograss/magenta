"""A merged pull request's item, ticked on the wiki itself: done: true, by a bot.

magenta shows a to-do item linking a pull request as done the moment GitHub
says it merged (services/todo.py, with_merges). The list on PickiPedia said
nothing of it until someone edited it -- so whoever read the page there saw
the item open, and someone had to tidy after. Now, seeing it merged, magenta
has a bot put "  done: true" under that item on the page, and nothing else:
not a character of the rest moves (the YAML isn't read and written back, only
that one line added, or "done: false" turned true). Once per item a day,
whichever way the merge was learned (the webhook, or asking GitHub).

A merge finishes every item that links it: the work, and its merge. The two
other things that finish an item by themselves finish only the items that
asked for them: a page being verified ticks the verify items linking it, and a
deploy the deploy items (services/todo_types.py, with_closes). Either used
to tick every item linking the same place, whatever its kind: on 15 Dec 2026
Skyler verified a show's page, and the bot ticked a question of Justin's that
linked it ("Decide which is the night once an arthel show has a Show page",
VersionControl:Todo/connectome, revision 21616). Nobody had answered it, and
it was found closed twelve days later. Every Mood list's history, read back
that day: eight items had been closed that way, in seven of the bot's edits
since 14 Nov 2026, and four of them had not been done.

The bot: settings.PICKIPEDIA_TODO_BOT_USER / _PASSWORD, a bot password
(Special:BotPasswords) with "Edit existing pages" and "High-volume (bot)
access", so its edits are marked a bot's -- the wiki feed and Recent changes
leave them out by default. Unset, lists are ticked in magenta only, as before.
It also writes the Moods' link ledgers (wiki_ledger), which needs "Create,
edit, and move pages" too: each month's ledger is a new page.
"""

import re
import threading

from django.conf import settings
from django.core.cache import cache

_BLOCK = re.compile(r'(<(todo|pre)>)(.*?)(</\2>)', re.S | re.I)
_ITEM = re.compile(r'^- ', re.M)
_DONE = re.compile(r'^(\s+)done:\s*(\S.*)?$')


def enabled():
    return bool(getattr(settings, 'PICKIPEDIA_TODO_BOT_USER', '') and getattr(settings, 'PICKIPEDIA_TODO_BOT_PASSWORD', ''))


def ticked(text, link, only=''):
    """The page's text with every item linking `link` marked done; the text unchanged if there's none, or they are.
    With `only`, a type (services/todo_types.py: 'verify', 'deploy'), just the items of that type: what finished
    was what they asked for, and anything else linking the same place is left as it is."""
    def tick_item(item):
        lines = item.split('\n')
        if not any(re.fullmatch(r'\s+link:\s*["\']?' + re.escape(link) + r'["\']?\s*', line) for line in lines):
            return item
        if only and _type(item) != only:
            return item
        for i, line in enumerate(lines):
            done = _DONE.match(line)
            if done:
                if _says_done(done.group(2)):
                    return item  # done already, perhaps in words ("done: built by re"): left as said
                lines[i] = f'{done.group(1)}done: true'
                break
        else:
            # After its last line with words (an item may end in a blank line before the next).
            last = max(i for i, line in enumerate(lines) if line.strip())
            indent = re.match(r'\s+', lines[1]).group(0) if len(lines) > 1 and re.match(r'\s+\S', lines[1]) else '  '
            lines.insert(last + 1, f'{indent}done: true')
        return '\n'.join(lines)

    def tick_block(block):
        body = block.group(3)
        starts = [m.start() for m in _ITEM.finditer(body)] + [len(body)]
        # Every item: two can link one pull request (the work, and its merge), both done when it merges.
        items = [tick_item(body[a:b]) for a, b in zip(starts, starts[1:])]
        return block.group(1) + body[:starts[0]] + ''.join(items) + block.group(4)
    return _BLOCK.sub(tick_block, text, count=1)


def _type(item):
    """One item's type, from its own lines, as magenta reads it (todo_types.type_of); '' for lines that can't be
    read alone, so they are never taken for the type that was asked for."""
    import yaml
    from .todo_types import type_of
    try:
        read = yaml.safe_load(item)
    except yaml.YAMLError:
        return ''
    if not (isinstance(read, list) and len(read) == 1 and isinstance(read[0], dict)):
        return ''
    return type_of({'kind': str(read[0].get('kind') or ''), 'link': str(read[0].get('link') or '')})


def _says_done(value):
    """Whether a done: line's value says done, as the list's readers take it (services/todo.parse,
    the wiki's Todo.php): anything but false, no, off, 0 or nothing."""
    import yaml
    try:
        return bool(yaml.safe_load(value or ''))
    except yaml.YAMLError:
        return True  # words YAML can't read are still words


# Ticks for one page, gathered and made in one edit. Several merges are often
# seen in the same look at a list, and MediaWiki tells edits apart by the
# second: three bots' edits in one second each passed as current, and the last
# put back an item the one before had ticked (2026-10-09). So: one edit for
# all a page's waiting ticks, and the page read again after, edited again if
# any didn't stay.
GATHER = 2          # seconds a page's first tick waits for others from the same look
_waiting = {}       # title -> {(link, only)}: only, the type of item to tick, or '' for every item linking it
_lock = threading.Lock()

# What an edit's summary says finished the items, by `only`.
WHY = {'': 'Merged or closed, says githouse or GitHub', 'verify': 'Verified on the wiki', 'deploy': 'Deployed'}


def tick_later(title, link, only=''):
    """Tick `link`'s items on `title` (of the type `only`, if it names one: see ticked), with any others for the
    page, in the background; at most once a day each."""
    if not enabled() or not cache.add(f'todo:tick:{title}:{link}{":" + only if only else ""}'.lower(), 1, 86400):
        return
    with _lock:
        first = title not in _waiting
        _waiting.setdefault(title, set()).add((link, only))
    if first:
        from .todo import _in_background
        _in_background(_tick_waiting, title)


def _tick_waiting(title):
    import time
    time.sleep(GATHER)
    with _lock:
        links = sorted(_waiting.pop(title, set()))
    if links:
        tick(title, links)


class Bot:
    """The bot, signed in to PickiPedia's API: for ticks here, and the Moods' link ledger (wiki_ledger)."""

    def __init__(self, http=None, purpose='to-do ticks'):
        import requests
        from .mood_view import pickipedia_url
        self.http = http or requests.Session()
        self.http.headers['User-Agent'] = f'memory-lane (magenta; {purpose})'
        self.api = f'{pickipedia_url()}/api.php'

    def login(self):
        token = self.http.get(self.api, params={'action': 'query', 'meta': 'tokens', 'type': 'login', 'format': 'json'},
                              timeout=10).json()['query']['tokens']['logintoken']
        login = self.http.post(self.api, data={'action': 'login', 'lgname': settings.PICKIPEDIA_TODO_BOT_USER,
                                               'lgpassword': settings.PICKIPEDIA_TODO_BOT_PASSWORD, 'lgtoken': token,
                                               'format': 'json'}, timeout=10).json()
        return (login.get('login') or {}).get('result') == 'Success'

    def read(self, title):
        """The page's current revision ({'revid', 'timestamp', 'slots'}), or None if there's no page."""
        page = self.http.get(self.api, params={'action': 'query', 'prop': 'revisions', 'titles': title, 'rvslots': 'main',
                                               'rvprop': 'content|ids|timestamp', 'formatversion': 2, 'format': 'json'},
                             timeout=10).json()['query']['pages'][0]
        return None if page.get('missing') else page['revisions'][0]

    def starting_with(self, prefix):
        """The titles of the pages (main namespace) whose titles begin with `prefix`, redirects left out; the
        first 500."""
        found = self.http.get(self.api, params={'action': 'query', 'list': 'allpages', 'apprefix': prefix,
                                                'apnamespace': 0, 'apfilterredir': 'nonredirects', 'aplimit': 500,
                                                'formatversion': 2, 'format': 'json'}, timeout=10).json()
        return [page['title'] for page in found['query']['allpages']]

    def edit(self, title, text, summary, revision=None, minor=False):
        """Save `text` as the page, flagged a bot's: the API's answer. `revision` (as read()
        gave it) makes a change since then a conflict; without one, the page must be new."""
        csrf = self.http.get(self.api, params={'action': 'query', 'meta': 'tokens', 'format': 'json'},
                             timeout=10).json()['query']['tokens']['csrftoken']
        data = {'action': 'edit', 'title': title, 'text': text, 'token': csrf, 'bot': 1, 'summary': summary,
                'format': 'json'}
        if minor:
            data['minor'] = 1
        if revision:
            data.update(nocreate=1, baserevid=revision['revid'], basetimestamp=revision['timestamp'])
        else:
            data['createonly'] = 1
        return self.http.post(self.api, data=data, timeout=15).json()

    def write(self, title, text, summary, create=True):
        """Make the page say `text`: 'written', 'same' (it does already, or there's no page and
        `create` is false), or 'refused'."""
        for _ in range(3):  # again, if someone edited it meanwhile
            revision = self.read(title)
            if revision is None and not create:
                return 'same'
            if revision is not None and revision['slots']['main']['content'].strip() == text.strip():
                return 'same'
            done = self.edit(title, text, summary, revision)
            if (done.get('edit') or {}).get('result') == 'Success':
                return 'written'
            if (done.get('error') or {}).get('code') not in ('editconflict', 'articleexists', 'missingtitle'):
                return 'refused'
        return 'refused'


def why(links):
    """An edit's summary: what finished the items it ticks, and which links, said once for each reason."""
    reasons = sorted({only for _, only in links})
    return '; '.join(f"{WHY.get(only, 'Done')}: {', '.join(link for link, o in links if o == only)}" for only in reasons)


def tick(title, links, http=None, settle=1.5):
    """Mark the items linking `links` done on the wiki, in one edit; True if an edit was made and stayed. Each of
    `links` is a link, for every item linking it, or (link, only) for its items of one type (ticked)."""
    import time
    links = [links] if isinstance(links, str) else list(links)
    links = [(link, '') if isinstance(link, str) else tuple(link) for link in links]
    bot = Bot(http)
    if not bot.login():
        return False

    edited = False
    for _ in range(3):  # again, if someone edited it meanwhile, or a tick didn't stay
        revision = bot.read(title)
        if revision is None:
            return False
        text = revision['slots']['main']['content']
        new = text
        for link, only in links:
            new = ticked(new, link, only)
        if new == text:
            return edited  # all done, there
        done = bot.edit(title, new, why(links), revision, minor=True)
        if (done.get('edit') or {}).get('result') == 'Success':
            edited = True
            time.sleep(settle)  # then read it again: did every tick stay?
            continue
        if (done.get('error') or {}).get('code') != 'editconflict':
            return False
    return edited
