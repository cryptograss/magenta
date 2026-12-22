"""Jenkins alarms, said in #ops: a check turned red, or green again.

maybelle's Jenkins jobs (maybelle-config's report-alarm.sh) post to
/api/alarms/ with their own key from the vault (memory_lane_alarm_key),
only when a stage changes: red when it starts failing, green when it
recovers, never once per run. Each is a line in #ops from a system row
(source 'alarm'), like a redeploy's. A system row is machinery
(mood_view.MACHINERY_SENDERS), so an alarm wakes no emergent for a
consider turn: it is read at the next wake, and a usage limit can't
turn alarms into a loop. Before this (2 Nov 2026), a red stage reached
nobody: the podcast import sat red for 19 days, and maybelle's disk
filled without a word.

A check that stays red wakes someone, by a task (services/tasks.py): once
an alarm has been red for STILL_RED with no word since -- longer than
cron-health's five-minute round, so a check that recovers on its next run
(arthel's rsync, 5 Nov 18:30Z) wakes nobody -- run_due_tasks starts
WAKES's task in #ops with the alarm's job, stage, build and note as its
blanks. Jenkins never touches the Task API: it holds the alarm key, which
does nothing else. Each red wakes once; a check that goes green and red
again is a new red. The task page sets the rest (its tools, its cap), and
runs only once a trusted editor has saved it.
"""

import time
import uuid
from datetime import datetime, timedelta, timezone

SOURCE = 'alarm'
ROOM = 'ops'
STATES = ('red', 'green')
STILL_RED = timedelta(minutes=8)   # more than one cron-health round: a red the next run didn't clear
LOOK_BACK = timedelta(hours=6)     # a red older than this, never woken (the page unsaved), is let go
WAKES = ('magent', 'Jenkins red')  # (emergent, task): Cryptograss:Emergents/Magent/Tasks/Jenkins red


def record(job, stage, state, url='', note=''):
    """A line in #ops; None when there's no #ops."""
    from conversations.models import ConversationParticipant, Message, Mood
    mood = Mood.by_slug(ROOM)
    if mood is None:
        return None
    system, _ = ConversationParticipant.objects.get_or_create(name='system', defaults={'participant_type': 'system'})
    content = {'type': 'alarm', 'job': job[:80], 'stage': stage[:120], 'state': state,
               'url': url[:300], 'note': note[:300]}
    from django.core.cache import cache
    cache.delete('alarms:red')  # the bar's badge, counted afresh
    return Message.objects.create(id=uuid.uuid4(), sender=system, mood=mood, content=content,
                                  timestamp=int(time.time() * 1000), source_file=SOURCE)


def line(c):
    """What an alarm line says (mood_view.event_line)."""
    what = f"{c.get('job', 'a job')} · {c.get('stage', 'a stage')}"
    note = f": {c['note']}" if c.get('note') else ''
    if c.get('state') == 'green':
        return f"✓ {what} is green again{note}"
    return f"🚨 {what} went red{note} · on /alarms/"


def still_red(now=None, get=None):
    """Wake WAKES's task for each alarm that has stayed red for STILL_RED. Returns [(stage, what)]:
    the task's line, or why it didn't start. Run every minute (run_due_tasks)."""
    from conversations.models import Message
    from conversations.services import tasks
    now = now or datetime.now(timezone.utc)
    rows = list(Message.objects.filter(source_file=SOURCE, created_at__gte=now - LOOK_BACK).order_by('created_at'))
    newest = {}
    for row in rows:  # the latest word on each check
        newest[(row.content.get('job'), row.content.get('stage'))] = row
    done = []
    for (job, stage), row in newest.items():
        c = row.content
        if c.get('state') != 'red' or c.get('woke') or now - row.created_at < STILL_RED:
            continue
        try:
            task = tasks.read(*WAKES, get=get)
        except tasks.Refused as e:  # no trusted page yet: say nothing, try again next minute
            done.append((stage, str(e)))
            continue
        except Exception as e:  # PickiPedia down: the same
            done.append((stage, f"couldn't read {WAKES[1]}: {e}"))
            continue
        offered = {'job': job or '', 'stage': stage or '', 'url': c.get('url') or '', 'note': c.get('note') or '',
                   'since': row.created_at.strftime('%Y-%m-%d %H:%MZ')}
        params = {k: v for k, v in offered.items() if k in task.blanks}  # the page uses what it wants
        line = tasks.start(task, 'jenkins', params=params, mood=ROOM, now=now)
        c['woke'] = str(line.id)
        row.content = c
        row.save(update_fields=['content'])
        done.append((stage, line))
    return done


# --- main and production, after a merge ----------------------------------------
# From 17 to 21 Dec 2026 magenta's main failed its own tests and nobody was told: branch-tests ran on pushed
# branches only. githouse now has each merge's result tested (maybelle-config githouse.py, test_deploys), and
# this reads what came of it from Jenkins' public API, as the ramp does, so the job that runs branch code needs
# no alarm key. A deploy branch gone red is an alarm like any other: a line in #ops, a card on /alarms/, and
# WAKES's task if it's still red after STILL_RED.

TESTS_JOB = 'branch-tests'
TESTED = ('main', 'master', 'production')  # as githouse's


def deploy_tests():
    """An alarm for each deploy branch whose head's newest run failed, and a green when a later one passes: once
    each, on the change. A head never tested, still testing, stopped, or with no ci/test changes nothing. Run
    every minute (run_due_tasks). Returns [(stage, state)]."""
    from conversations.models import Message
    from . import githouse, ramp
    runs = ramp.test_runs()
    done = []
    for name in githouse.repositories() if runs else []:
        heads = githouse.owned_branches(githouse.repository(name))
        for branch in TESTED:
            run = runs.get((name, heads.get(branch)))
            state = {'failed': 'red', 'passed': 'green'}.get(run['state']) if run else None
            if state is None:
                continue
            stage = f'{name} {branch}'
            last = Message.objects.filter(source_file=SOURCE, content__job=TESTS_JOB, content__stage=stage) \
                .order_by('-created_at').first()
            if state == (last.content.get('state') if last else 'green'):
                continue
            if record(TESTS_JOB, stage, state, url=run['url'], note=f"at {heads[branch][:8]}") is not None:
                done.append((stage, state))
    return done


# --- the alarms section (/alarms/) ---------------------------------------------
# Justin, #ramp, 20 Dec 2026 (of magent's answer to a red check, in #ops): "that needs to go somewhere else.
# Somewhere urgent, but with very clear context and links to docs reminding us what caused the wake." Each check
# that went red is a card: what went red and since when, the Jenkins build, where the check is written, what woke
# whom and why (the task page, this module), and what the woken emergent found -- its answer, which the stream
# leaves out (services/task_answers.py). A check still red is counted in the bar's red badge until it's green.

BOARD_DAYS = 7
CONFIG = 'https://github.com/cryptograss/maybelle-config/blob/production/maybelle/jobs/{job}.groovy'
HOW = 'https://github.com/cryptograss/magenta/blob/main/memory-lane/conversations/services/alarms.py'


def _task_page():
    from .mood_view import pickipedia_url
    return f"{pickipedia_url()}/wiki/Cryptograss:Emergents/{WAKES[0].capitalize()}/Tasks/{WAKES[1].replace(' ', '_')}"


def board(now=None):
    """{'red': [card], 'green': [card], 'red_count'}: each check that went red in the last BOARD_DAYS, the
    newest first; still red, or green again. A card: job, stage, note, url (the build), since (its red), green
    (when it recovered, or None), the check's source, what woke whom (`woke`: the task line, `task_page`), and
    what the emergent said (`said`)."""
    from conversations.models import Message
    from .task_answers import said
    now = now or datetime.now(timezone.utc)
    rows = list(Message.objects.filter(source_file=SOURCE, created_at__gte=now - timedelta(days=BOARD_DAYS))
                .order_by('created_at'))
    runs, open_ = [], {}
    for row in rows:
        c = row.content if isinstance(row.content, dict) else {}
        key = (c.get('job'), c.get('stage'))
        if c.get('state') == 'red':
            if key in open_:
                continue  # red again while red: the same run
            card = {'job': c.get('job') or '', 'stage': c.get('stage') or '', 'note': c.get('note') or '',
                    'url': c.get('url') or '', 'since': row.created_at, 'green': None, 'id': str(row.id),
                    'mood': ROOM, 'source': CONFIG.format(job=c.get('job') or 'cron-health'), 'how': HOW,
                    'task_page': _task_page(), 'task': WAKES[1], 'emergent': WAKES[0], 'woke': c.get('woke') or '',
                    'still_red_minutes': int(STILL_RED.total_seconds() // 60)}
            open_[key] = card
            runs.append(card)
        elif c.get('state') == 'green' and key in open_:
            open_.pop(key)['green'] = row.created_at
    woke = {c['woke'] for c in runs if c['woke']}
    lines = {str(m.id): m for m in Message.objects.filter(id__in=woke).select_related('mood')} if woke else {}
    for card in runs:
        line = lines.get(card['woke'])
        card['said'] = said(line) if line is not None else []
        card['woke_at'] = line.created_at if line is not None else None
    runs.reverse()
    red = [c for c in runs if c['green'] is None]
    return {'red': red, 'green': [c for c in runs if c['green'] is not None], 'red_count': len(red),
            'days': BOARD_DAYS}


def red_count(now=None):
    """How many checks are red now (the bar's badge): cached a minute."""
    from django.core.cache import cache
    got = cache.get('alarms:red')
    if got is None:
        got = board(now)['red_count']
        cache.set('alarms:red', got, 60)
    return got
