"""A task's answer, kept off the Mood's stream and shown on /tasks/ (Justin, #ramp, 20 Dec 2026: "it's getting
really hard to keep up with the moods. We need journals and Task results to go somewhere else. Purpose-built pages
for those, with badges and counts to remind us to look").

A task run is a line in its Mood (services/tasks.py, source 'task'), and the agent's turn answering it was ordinary
messages after it: a journal every 3600 blocks, three emergents at once, and the Mood read as their diaries. The
runner knows a turn is a task's (the poller: every turn it owes is via 'task'), and says so while it runs
(`running` with `tasks`, the task lines' ids). When that turn ends, each task line is stamped with its answer's
window: {'answered': {'agent', 'from', 'to'}}, epoch seconds. Nothing else is written, and no message moves.

The stream (mood_view.timeline) leaves out that agent's messages inside the window, a turn still running included,
and the task line says where its answer is. /tasks/ shows each run with what the agent said. A message the importer
brings in late still falls in its window by its own time; GRACE covers the last words of a turn landing just after
it ended.
"""

import time

GRACE = 120        # seconds after a task turn ends that its last words may still be stamped
RECENT = 400       # task lines a Mood's stream looks back over for windows
ANSWER_CHARS = 4000


def stamp(slug, agent, since, until, tasks):
    """Each of `tasks` (task lines' ids) stamped with its answer's window. The ids that were stamped."""
    from conversations.models import Message
    from .tasks import SOURCE
    done = []
    for m in Message.objects.filter(id__in=[t for t in tasks if t], source_file=SOURCE):
        c = m.content if isinstance(m.content, dict) else None
        if c is None or c.get('for') != agent:
            continue
        m.content = {**c, 'answered': {'agent': agent, 'from': float(since), 'to': float(until)}}
        m.save(update_fields=['content'])
        done.append(str(m.id))
    if done:
        from .tasks import forget_board
        forget_board()
    return done


def windows(mood, now=None):
    """[(agent, from, to, task line id)] in this Mood: each stamped answer, and a task turn running now."""
    from conversations.models import Message
    from .mood_view import running_in
    from .tasks import SOURCE
    now = now or time.time()
    found = []
    lines = Message.objects.filter(mood=mood, source_file=SOURCE).order_by('-created_at').only('id', 'content')
    for m in lines[:RECENT]:
        a = (m.content or {}).get('answered') if isinstance(m.content, dict) else None
        if isinstance(a, dict) and a.get('agent'):
            found.append((a['agent'], float(a.get('from') or 0), float(a.get('to') or 0) + GRACE, str(m.id)))
    for agent, r in running_in(mood.slug, now).items():
        if r.get('tasks'):
            found.append((agent, float(r['since']), now + GRACE, str(r['tasks'][0])))
    return found


def answer_of(msg, found):
    """The task line id whose answer `msg` is part of, or None."""
    if not found:
        return None
    at = msg.created_at.timestamp()
    for agent, start, end, task in found:
        if msg.sender_id == agent and start <= at <= end and msg.source_file != 'task':
            return task
    return None


def said(task_line):
    """What the agent said answering a stamped task line: [{'at', 'text'}], oldest first; [] if not answered."""
    from datetime import datetime, timezone
    from .mood_view import prose, quiet_reason
    c = task_line.content if isinstance(task_line.content, dict) else {}
    a = c.get('answered')
    if not isinstance(a, dict):
        return []
    start = datetime.fromtimestamp(float(a['from']), timezone.utc)
    end = datetime.fromtimestamp(float(a['to']) + GRACE, timezone.utc)
    rows = (task_line.mood.messages.filter(sender_id=a['agent'], created_at__gte=start, created_at__lte=end,
                                           is_sidechain=False, tooluse__isnull=True, thought__isnull=True)
            .order_by('created_at'))
    out = []
    for m in rows:
        text = prose(m.content)
        if text and quiet_reason(text) is None:
            out.append({'at': m.created_at, 'text': text[:ANSWER_CHARS]})
    return out


SEEN_KEY = 'tasks:answered'


def latest():
    """Epoch seconds of the newest answered task line anywhere (the bar's badge counts those past a reader's last
    look at /tasks/), and how many in the last week: {'newest', 'times'}."""
    from django.core.cache import cache
    from conversations.models import Message
    from .tasks import SOURCE
    got = cache.get(SEEN_KEY)
    if got is not None:
        return got
    week = time.time() - 7 * 86400
    times = []
    for m in Message.objects.filter(source_file=SOURCE).order_by('-created_at').only('content')[:RECENT]:
        a = (m.content or {}).get('answered') if isinstance(m.content, dict) else None
        if isinstance(a, dict) and float(a.get('to') or 0) >= week:
            times.append(float(a['to']))
    got = {'newest': max(times) if times else 0, 'times': sorted(times, reverse=True)}
    cache.set(SEEN_KEY, got, 60)
    return got


# --- each answer, a page on PickiPedia ------------------------------------------------------------------
# Justin, #ramp, 21 Dec 2026: "Can we have the link to the task output actually be a wiki page? Maybe task output
# just goes there?" Once a task turn has ended (and GRACE has passed, so its last words are in), the to-do bot
# writes what the emergent said to Cryptograss:Task runs/<Emergent>/<Task>/<block>: what ran, where, who started it
# and why, and the answer. The task line keeps the page's title ('page'), and /tasks/ links it. A journal task
# writes its own page (Emergent:<Name>/Journal/<block>), so it gets none here. Kept outside the task pages' own
# tree (Cryptograss:Emergents/<Name>/Tasks/), which tasks.listed reads as the list of tasks.

RUNS = 'Cryptograss:Task runs/{agent}/{task}/{block}'
PUBLISH_TRIES = 3


def is_journal(task, shared=''):
    """A journal task: its own page is its output (services/journals.py), so it has no run page and no row on
    /tasks/'s newest runs (Justin, #ramp, 21 Dec 2026: "we don't need journal entries to appear there")."""
    return (task or '').strip().lower() == 'journal' or (shared or '').replace('_', ' ').endswith('/Tasks/Journal')


def run_title(line):
    """The run page's title for a task line."""
    from . import chain_head
    c = line.content if isinstance(line.content, dict) else {}
    block = line.eth_blockheight or chain_head.height_at(line.created_at) or int(line.created_at.timestamp())
    return RUNS.format(agent=c.get('for', 'someone').capitalize(), task=c.get('task', 'a task'), block=f'{block:,}')


def run_text(line, said_):
    """The run page: what ran and why, then each message the emergent said answering it."""
    from .mood_view import pickipedia_url
    c = line.content if isinstance(line.content, dict) else {}
    agent, task = c.get('for', 'someone'), c.get('task', 'a task')
    how = 'its schedule' if c.get('by') == 'schedule' else ('a red Jenkins check' if c.get('by') == 'jenkins'
                                                             else c.get('by') or 'someone')
    page = f"Cryptograss:Emergents/{agent.capitalize()}/Tasks/{task}"
    head = (f"{agent}'s task [[{page}|{task}]], run in #{line.mood_slug} at {line.created_at:%Y-%m-%d %H:%M}Z, started by "
            f"{how}. [https://magenta.cryptograss.live/moods/{line.mood_slug}/#m-{line.id} Its line in the Mood]; "
            f"[https://magenta.cryptograss.live/tasks/ every task's runs].\n\n"
            f"Written by magenta's to-do bot from the record (memory-lane services/task_answers.py): the words are "
            f"{agent}'s, as said in the Mood.\n")
    body = '\n'.join(f"\n== {s['at']:%H:%M}Z ==\n{s['text']}\n" for s in said_)
    return f"{head}{body}\n[[Category:Task runs]]\n"


def publish_due(now=None, http=None):
    """Write each stamped task answer whose turn ended GRACE ago to its run page; [(title, outcome)]. Run every
    minute (run_due_tasks)."""
    from conversations.models import Message
    from . import todo_ticks
    from .tasks import SOURCE
    if not todo_ticks.enabled():
        return []
    now = now or time.time()
    done, bot = [], None
    for line in Message.objects.filter(source_file=SOURCE).order_by('-created_at')[:RECENT]:
        c = line.content if isinstance(line.content, dict) else {}
        a = c.get('answered')
        if (not isinstance(a, dict) or c.get('page') or c.get('page_tries', 0) >= PUBLISH_TRIES
                or float(a.get('to') or 0) + GRACE > now or is_journal(c.get('task'))):
            continue
        said_ = said(line)
        if not said_:
            continue
        if bot is None:
            bot = todo_ticks.Bot(http, purpose='task runs')
            if not bot.login():
                return done
        title = run_title(line)
        outcome = bot.write(title, run_text(line, said_), f"{c.get('for')}'s task {c.get('task')}: what it answered")
        if outcome in ('written', 'same'):
            c['page'] = title
        else:
            c['page_tries'] = c.get('page_tries', 0) + 1
        line.content = c
        line.save(update_fields=['content'])
        done.append((title, outcome))
    if done:
        from .tasks import forget_board
        forget_board()
    return done
