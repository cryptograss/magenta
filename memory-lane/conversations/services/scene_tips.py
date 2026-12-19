"""A tip left on a scene's page wakes blu to read it (Justin, #jams-and-events, 19 Dec 2026: "makes sense for it to
be blu, and full tools").

Form:Scene tip, at the foot of every scene page, files a tip as a page, Scene tip/<n>, in Category:Scene tips to
read, and it waits on its scene's page until it is read. Until now nothing woke anyone to read one: seven sat there
from 18 Dec. Each minute (run_due_tasks) the category is read, and a tip in it that no task line has named lately
starts blu's Scene tip task -- Cryptograss:Emergents/Blu/Tasks/Scene tip -- with the tips as its {tips} blank. One
wake for every tip that is new, not one each, so a burst of tips is one reading.

As for the ramp's conflicts (services/ramp_conflicts.py) and Jenkins' alarms (services/alarms.py): who is woken,
where, with which tools and in what words are the task page's, and it runs only once a trusted editor has saved
it. Until then nothing starts, and the tips wait on their scenes' pages as before.

Once a day per tip: reading a tip takes it out of the category, as the task page says to. One still there a day
after it was named is named again, so a reading that failed, or was refused over its cap, is not the end of it.
Only the wiki can file a tip, and only a signed-in editor can save the form: an account needs an invitation
(PickiPediaInvitations).
"""

import json
import urllib.parse
import urllib.request

AGENT = 'blu'
TASK = 'Scene tip'
CATEGORY = 'Category:Scene tips to read'
AGAIN_MS = 24 * 3600 * 1000  # a tip still unread a day after it was named is named again
MOST = 20                    # tips named in one wake; the rest wait for the next minute's


def waiting(get=None):
    """The titles in the category, oldest first by page id: [] where the wiki can't be read."""
    from poller.wiki_rules import API, USER_AGENT

    def _get(params):
        url = API + '?' + urllib.parse.urlencode({**params, 'format': 'json', 'formatversion': '2'})
        with urllib.request.urlopen(urllib.request.Request(url, headers={'User-Agent': USER_AGENT}), timeout=10) as r:
            return json.load(r)

    got = (get or _get)({'action': 'query', 'list': 'categorymembers', 'cmtitle': CATEGORY, 'cmlimit': 200,
                         'cmprop': 'ids|title', 'cmtype': 'page'})
    members = (got.get('query') or {}).get('categorymembers') or []
    return [m['title'] for m in sorted(members, key=lambda m: m.get('pageid', 0))]


def named_lately(now_ms):
    """The tips a task line has named in the past day, asked or refused."""
    from conversations.models import Message
    from . import tasks
    lines = Message.objects.filter(source_file=tasks.SOURCE, content__task=TASK, content__for=AGENT,
                                   timestamp__gte=now_ms - AGAIN_MS)
    return {t for line in lines for t in (line.content or {}).get('tips') or []}


def due(now=None, get=None, members=None):
    """Wake blu for the tips nobody has been told of lately. Returns [(tips, the task's line or why not)]."""
    import time
    from . import tasks
    now_ms = int(now.timestamp() * 1000) if now else int(time.time() * 1000)
    try:
        found = waiting() if members is None else members()
    except Exception as e:  # noqa: BLE001 -- PickiPedia down: tried again next minute
        return [([], f"couldn't read {CATEGORY}: {e}")]
    new = [t for t in found if t not in named_lately(now_ms)][:MOST]
    if not new:
        return []
    try:
        task = tasks.read(AGENT, TASK, get=get)
    except tasks.Refused as e:  # no trusted page yet: nothing starts, and nothing is marked told
        return [(new, str(e))]
    except Exception as e:  # noqa: BLE001
        return [(new, f"couldn't read {AGENT}'s {TASK}: {e}")]
    offered = {'tips': ', '.join(new), 'count': str(len(new)), 'category': CATEGORY}
    params = {k: v for k, v in offered.items() if k in task.blanks}
    line = tasks.start(task, 'scene tips', params=params, now=now)
    line.content = {**line.content, 'tips': new}  # so these aren't named again for a day
    line.save(update_fields=['content'])
    return [(new, line)]
