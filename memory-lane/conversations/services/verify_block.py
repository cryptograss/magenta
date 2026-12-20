"""A verify item, one page each, written from a block in what's said (Justin, #ramp, 20 Dec 2026: "when y'all put
verifies in the todo, they need to be one page per todo item, and we need links ... a form that you fill out to
make a verificaiton todo, so that you are forced to provide exactly one link per item").

A verify item ticks itself by the one page its `link` names (todo_types.verified). Written by hand, an item often
named three pages and linked one, or linked Special:VerifyBotEdits: the first page verified ticked it, and the
other two were never asked for again. So whoever wants a page verified writes, anywhere in a message:

    ```verify
    Cryptograss:Moods/Instructions: the to-do bullet names VersionControl:Todo/<slug>
    Show:JustinHolmes-26985417: the Dee's show, block projected for 8 PM Central
    who: justin
    ```

A line per page: its title (as [[it]] or bare), then ": " and what changed. `who:` says whose verify it is
(justin, if not said). Each line becomes its own item on the Mood's list, the link built from the title, so
nobody types one: kind verify, `said` this message. A page with an open verify item on the list already gets
none. The block stays in the message as written: it says which pages were asked for. To show the syntax
without making items, fence it in four backticks (````text ... ````): a block inside one is never read.

Who may: anyone the record knows (a ThinkingEntity: the emergents and the team), never a passer-by. Written by
the to-do bot (todo_ticks.Bot), in the background; with no bot set up, nothing is written.
"""

import json
import logging
import re
import urllib.parse

logger = logging.getLogger(__name__)

_BLOCK = re.compile(r'^```verify[ \t]*\n(.*?)\n?```[ \t]*$', re.S | re.M)
_LINE = re.compile(r'^\s*[-*]?\s*(?:\[\[)?([^\[\]|]+?)(?:\|[^\[\]]*)?(?:\]\])?\s*:\s+(\S.*?)\s*$')
_WHO = re.compile(r'^\s*who\s*:\s*(\S.*?)\s*$', re.I)
_TODO_END = re.compile(r'</(todo|pre)>', re.I)
# A block shown, not meant: inside a fence of four backticks or more (````text ... ````), as when explaining the
# syntax in a Mood (re, #ramp 20 Dec 13:26Z: magent's own example at 13:25Z would have made two items).
_QUOTED = re.compile(r'^(`{4,})[^\n]*\n.*?^\1[ \t]*$', re.S | re.M)
_WIKILINK = re.compile(r'\[\[([^\[\]|]+?)(?:\|([^\[\]]+?))?\]\]')
MAX_PAGES = 20      # in one message
WHAT_MAX = 100      # characters of what changed, in the task (the rest goes to the note)
DEFAULT_WHO = 'justin'


def parse(text):
    """[{'title', 'what', 'who'}] for each page line of each ```verify block in `text`; [] if none. A line
    without ": what changed", or naming a Special: page, is left out (`refused` says which)."""
    return _parse(text)[0]


def refused(text):
    """The lines of a ```verify block that aren't a page and what changed: said back, so they get rewritten."""
    return _parse(text)[1]


def _parse(text):
    pages, bad = [], []
    for block in _BLOCK.finditer(_QUOTED.sub('', text or '')):
        who = DEFAULT_WHO
        lines = [line for line in block.group(1).splitlines() if line.strip()]
        for line in lines:
            found = _WHO.match(line)
            if found:
                who = found.group(1)
        for line in lines:
            if _WHO.match(line):
                continue
            found = _LINE.match(line)
            title = found and ' '.join(found.group(1).replace('_', ' ').split())
            if not found or not title or title.lower().startswith('special:'):
                bad.append(line.strip())
                continue
            title = title[0].upper() + title[1:]
            if not any(p['title'] == title for p in pages):
                pages.append({'title': title, 'what': found.group(2), 'who': who})
    return pages[:MAX_PAGES], bad


def link(title):
    """The page's link, as a verify item's `link` is read (todo_types.wiki_title)."""
    from .mood_view import pickipedia_url
    return f"{pickipedia_url().rstrip('/')}/wiki/{urllib.parse.quote(title.replace(' ', '_'), safe=':/()!,-.~')}"


def item_text(page, said):
    """The page's item, as YAML lines. Every value JSON-quoted: a quote in what changed can't break the list
    (gospels-and-project-30m was unreadable for eight days, Dec 2026, over two double quotes)."""
    # Links in what changed are read as words: a second [[page]] in the task would mark the item as naming two
    # (todo_types.verify_problem; re, #ramp 20 Dec 13:26Z).
    what = _WIKILINK.sub(lambda m: (m.group(2) or m.group(1)).strip(), page['what'])
    task = f"Verify [[{page['title']}]]: {what if len(what) <= WHAT_MAX else what[:WHAT_MAX - 1].rstrip() + '…'}"
    q = lambda s: json.dumps(s, ensure_ascii=False)  # noqa: E731 -- a JSON string is a YAML double-quoted one
    lines = [f'- task: {q(task)}', f"  who: {q(page['who'])}", '  kind: verify', f"  link: {q(link(page['title']))}"]
    if len(what) > WHAT_MAX:
        lines.append(f'  note: {q(what)}')
    if said:
        lines.append(f'  said: {q(said)}')
    return '\n'.join(lines) + '\n'


def with_items(text, pages, said):
    """The list page's text with an item for each page not already open there, and the pages added. Text None:
    no page yet."""
    from .todo import parse as parse_list
    from .todo_types import wiki_title
    open_titles = set()
    if text:
        try:
            open_titles = {wiki_title(i['link']) for i in parse_list(text)
                           if not i['done'] and (i['kind'] or '').lower() == 'verify'}
        except Exception:  # noqa: BLE001 -- an unreadable list: added to all the same, at its end
            pass
    new = [p for p in pages if p['title'] not in open_titles]
    if not new:
        return text, []
    added = ''.join(item_text(p, said) for p in new)
    if not text:
        return f'<todo>\n{added}</todo>\n', new
    end = _TODO_END.search(text)
    if not end:
        return f'{text.rstrip()}\n\n<todo>\n{added}</todo>\n', new
    before = text[:end.start()]
    return f"{before if before.endswith(chr(10)) else before + chr(10)}{added}{text[end.start():]}", new


def add(mood, pages, said, http=None):
    """The pages' items written to the Mood's list on PickiPedia: the pages added ([] if none needed adding, the
    bot isn't set up, or the wiki refused)."""
    from . import todo, todo_ticks
    if not pages or not todo_ticks.enabled():
        return []
    bot = todo_ticks.Bot(http, purpose='verify items')
    if not bot.login():
        return []
    title = todo.page_title(mood.slug)
    for _ in range(3):  # again, if someone edited it meanwhile
        revision = bot.read(title)
        text = revision['slots']['main']['content'] if revision else None
        if text and todo._REDIRECT.match(text):
            logger.warning('verify items for %s: its list %s is a redirect', mood.slug, title)
            return []
        new_text, added = with_items(text, pages, said)
        if not added:
            return []
        done = bot.edit(title, new_text, 'Verify, a page an item: ' + ', '.join(p['title'] for p in added), revision)
        if (done.get('edit') or {}).get('result') == 'Success':
            todo.forget(mood)
            return added
        if (done.get('error') or {}).get('code') not in ('editconflict', 'articleexists', 'missingtitle'):
            logger.warning('verify items for %s refused: %s', mood.slug, done.get('error'))
            return []
    return []


def from_message(message, background=True):
    """The verify items a message's ```verify blocks ask for, put on its Mood's list. Once: a page already open
    on the list isn't added again, so a message seen twice adds nothing."""
    from conversations.models import ThinkingEntity
    from .mood_view import prose
    if not message.mood_id:
        return
    text = prose(message.content)
    if '```verify' not in (text or ''):
        return
    if not ThinkingEntity.objects.filter(name=message.sender_id).exists():
        return  # a passer-by's words: nobody's to-do
    pages = parse(text)
    if not pages:
        return
    said = f'#m-{message.id}'
    if background:
        from .todo import _in_background
        _in_background(add, message.mood, pages, said)
    else:
        return add(message.mood, pages, said)
