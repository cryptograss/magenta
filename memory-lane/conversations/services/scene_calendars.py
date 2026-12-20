"""A calendar the Scene Dumb read nothing from wakes blu to tend the Dumb (Justin, #jams-and-events, 20 Dec 2026:
the task is for blu "to look into the Artificial Dumb results for those venues, and build if none exist, and ensure
smoothness if they're built but errors are happening"; blu, the same hour: "a wake when the Dumb's own log shows a
room failing, not only when a tip arrives").

The Scene Dumb (pickipedia's tools/scene_dumb.py) writes each scene's nights to Module:Scene/<Scene>.json, and in
that file's `sources` says of every calendar it was given what read it, how many nights it found, and in words what
went wrong. A tip wakes blu for a room someone names (services/scene_tips.py); nothing woke anyone for a room that
has a page and a calendar the Dumb can't read. On 20 Dec 2026 that was 6 of St. Pete's 11 calendars, 6 of
Asheville's 21 and 15 of Nashville's 26.

So when a scene's file changes (wiki_hooks.yml: scene-calendars), it is read here, and its calendars that gave
nothing start blu's task Cryptograss:Emergents/Blu/Tasks/Scene calendars, one wake a scene, with {scene}, {count}
and {calendars} as its blanks. Nothing is polled: the file changes when the Dumb's reading of the scene does.

    which       a calendar no reader could read, or one that was read and lists nothing. One not asked for yet
                ("not fetched") is neither: nothing is known of it.
    how often   a calendar is named once for the words the Dumb gives it. Named again when those words change, or
                when it still gives nothing AGAIN_MS later. So one blu has said can't be read wakes it once a
                month, not at every build.
    whose word  only a revision the Dumb's own account saved (WRITERS). What the file says goes into a turn with
                full tools, so a file anyone else saved starts nothing; the names and words taken from it are cut
                short and kept to one line each.

Who is woken, where, with which tools and in what words are the task page's, and it runs only once a trusted
editor has saved it (services/tasks.py). Until then nothing starts and nothing is marked named.
"""

import json
import re
import urllib.parse
import urllib.request

AGENT = 'blu'
TASK = 'Scene calendars'
PREFIX = 'Module:Scene/'
WRITERS = ('ConnectomeWalk-bot',)   # the account the Scene Dumb's build saves with (scene_dumb.py publish)
NOT_ASKED = 'not fetched'           # scene_dumb.py read_calendar: the address has not been asked for yet
AGAIN_MS = 30 * 24 * 3600 * 1000    # a calendar still giving nothing this long after it was named is named again
REFUSED_MS = 24 * 3600 * 1000       # a wake refused (over its cap) names its calendars for a day only
MOST = 10                           # calendars named in one wake; the rest at the file's next change
NAME, WHY = 80, 160                 # the most of a page's name, and of the Dumb's words, that reach the prompt
ROOM = 1900                         # the most the {calendars} blank holds: under tasks.MAX_PARAM, or it is refused


def scene_of(title):
    """'St. Pete' from 'Module:Scene/St. Pete.json'; '' for any other page."""
    title = (title or '').replace('_', ' ')
    if not title.startswith(PREFIX) or not title.endswith('.json') or '/' in title[len(PREFIX):]:
        return ''
    return title[len(PREFIX):-len('.json')]


def newest(title):
    """(who saved it, what it holds) for the page's newest revision."""
    from poller.wiki_rules import API, USER_AGENT
    url = API + '?' + urllib.parse.urlencode({
        'action': 'query', 'prop': 'revisions', 'titles': title, 'rvprop': 'user|content', 'rvslots': 'main',
        'rvlimit': 1, 'format': 'json', 'formatversion': '2'})
    with urllib.request.urlopen(urllib.request.Request(url, headers={'User-Agent': USER_AGENT}), timeout=15) as r:
        revision = json.load(r)['query']['pages'][0]['revisions'][0]
    return revision.get('user', ''), json.loads(revision['slots']['main']['content'])


def _line(text, most):
    return re.sub(r'\s+', ' ', str(text or '')).strip()[:most]


def gave_nothing(data):
    """[(page, why)] for the calendars in a scene's file that gave no nights, in the file's order."""
    out = []
    for source in (data or {}).get('sources') or []:
        if not isinstance(source, dict):
            continue
        page, why = _line(source.get('page'), NAME), _line(source.get('notes'), WHY)
        if not page or why == NOT_ASKED:
            continue
        if not source.get('reader'):
            out.append((page, why or 'nothing read it'))
        elif not source.get('found'):
            out.append((page, why or 'it was read, and lists nothing'))
    return list(dict.fromkeys(out))


def named_lately(scene, now_ms):
    """The (page, why) pairs a task line has named for this scene: asked in the past AGAIN_MS, or refused today."""
    from conversations.models import Message
    from . import tasks
    lines = Message.objects.filter(source_file=tasks.SOURCE, content__task=TASK, content__for=AGENT,
                                   timestamp__gte=now_ms - AGAIN_MS)
    named = set()
    for line in lines:
        c = line.content if isinstance(line.content, dict) else {}
        if c.get('scene') != scene:
            continue
        if c.get('state') != 'asked' and line.timestamp < now_ms - REFUSED_MS:
            continue
        named.update(tuple(pair) for pair in c.get('calendars') or [])
    return named


def changed(title, now=None, read=None, get=None):
    """A scene's file changed: wake blu for its calendars that gave nothing and haven't been named. Returns what
    came of it, in words (the wiki hook's log, /wiki-hooks/)."""
    import time
    from . import tasks
    scene = scene_of(title)
    if not scene:
        return 'not a scene file'
    who, data = (read or newest)(title)
    if who not in WRITERS:
        return f"saved by {who or 'nobody'}, not the Scene Dumb ({', '.join(WRITERS)}): not read"
    now_ms = int(now.timestamp() * 1000) if now else int(time.time() * 1000)
    nothing = gave_nothing(data)
    lately = named_lately(scene, now_ms)
    new, said = [], ''
    for page, why in [pair for pair in nothing if pair not in lately][:MOST]:
        longer = (said + '; ' if said else '') + f'{page} ({why})'
        if len(longer) > ROOM:
            break
        new, said = new + [(page, why)], longer
    if not new:
        return f'{scene}: {len(nothing)} calendars gave nothing, none new'
    try:
        task = tasks.read(AGENT, TASK, get=get)
    except tasks.Refused as e:  # no trusted page yet: nothing starts, and nothing is marked named
        return f'{scene}: {len(new)} to name, but {e}'
    offered = {'scene': scene, 'count': str(len(new)), 'calendars': said}
    params = {k: v for k, v in offered.items() if k in task.blanks}
    line = tasks.start(task, 'scene calendars', params=params, now=now)
    line.content = {**line.content, 'scene': scene, 'calendars': [list(pair) for pair in new]}
    line.save(update_fields=['content'])
    return f"{scene}: {len(new)} calendars named to {AGENT}, {line.content['state']} in #{line.mood_slug}"
