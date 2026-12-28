"""Jenkins alarms: a check turned red, or green again. One problem is said once, and only when it needs someone.

maybelle's Jenkins jobs (maybelle-config's report-alarm.sh) post to /api/alarms/ with their own key from the vault
(memory_lane_alarm_key), only when a stage changes: red when it starts failing, green when it recovers, and red
again, `urgent`, when it gets worse. Each post is kept as a system row (source 'alarm') that no Mood shows.

Until 26 Dec 2026 each was a line in #ops, and any red of eight minutes woke magent. In the six days before, 21
reds came of about four problems: one full disk went red and green nine times, eight were deploys that cleared
within minutes, and the ask that mattered was lost among them (Justin, #ops, 26 Dec: "having alarm fatigue"; its
"go" to what follows).

- An episode is one problem: a check's reds, each within REPEAT of the last going green. Two hours, not the day it
  was at first: a check that has stayed green that long was mended, so its next red is news.
- A blip says nothing: a red under BLIP is on /alarms/ only, and isn't counted in the bar's badge.
- An episode wakes WAKES's task once: when a red has lasted BLIP, when it's urgent, or at its FLAPS-th red in a day
  (each too short to count alone). Again only if it later turns urgent.
- #ops gets a line (source 'alarm-line') only for: an urgent red, at once; what the woken emergent asks a person
  for (the line of its answer that @mentions one); nobody having answered in LOOKED_BY; a reminder every REMIND while
  it's red; a `known` that ran out with the check still red; and, if any of those was said, that it's green again:
  at once for an urgent one, otherwise when the episode is over, so #ops never says green of a check that's red.
- Silence is an alarm too: cron-health says it's there every five minutes (state 'beat'), and SILENT without a word
  is an urgent red of its own. Jenkins being down used to look exactly like all being well.

Quieter mustn't mean missed (Justin, #ops, 26 Dec: "not having an alarm when needing is a very bad situation").
- `known`: a person says until when a red is expected. Off the badge and silent till then, unless it turns urgent.

Jenkins never touches the Task API: it holds the alarm key, which does nothing else. The task page sets the rest
(its tools, its cap), and runs only once a trusted editor has saved it.
"""

import time
import uuid
from datetime import datetime, timedelta, timezone

SOURCE = 'alarm'
LINES = 'alarm-line'
BEATS = 'alarm-beat'              # one row a watched job, its last word: kept up to date, never shown
ROOM = 'ops'
STATES = ('red', 'green')
WATCHED = ('cron-health',)         # whose silence is an alarm: the others are watched by it (check-jenkins-jobs.py)
SILENT = timedelta(minutes=30)
HEARD = 'has been heard from'      # the stage a watched job's silence is red on
BLIP = timedelta(minutes=15)
REPEAT = timedelta(hours=2)
FLAPS = 6
LOOKED_BY = timedelta(minutes=45)
REMIND = timedelta(hours=24)
KNOWN_DAYS = 30                    # the longest a red can be marked known
LOOK_BACK = timedelta(hours=6)     # a red older than this, never woken (the page unsaved), is let go
WAKES = ('magent', 'Jenkins red')  # (emergent, task): Cryptograss:Emergents/Magent/Tasks/Jenkins red
PERSON = 'justin'                  # whose bell rings when no emergent could look, or nobody was named
READ_DAYS = 21                     # how far back episodes are read: BOARD_DAYS, and what ran into them


def _row(source, content):
    """A system row in #ops, or None when there's no #ops."""
    from django.core.cache import cache
    from conversations.models import ConversationParticipant, Message, Mood
    mood = Mood.by_slug(ROOM)
    if mood is None:
        return None
    system, _ = ConversationParticipant.objects.get_or_create(name='system', defaults={'participant_type': 'system'})
    cache.delete('alarms:red')  # the bar's badge, counted afresh
    return Message.objects.create(id=uuid.uuid4(), sender=system, mood=mood, content=content,
                                  timestamp=int(time.time() * 1000), source_file=source)


def record(job, stage, state, url='', note='', urgent=False):
    """What Jenkins said, kept, and said in #ops if it's urgent, or the end of something said there. None when
    there's no #ops."""
    row = _row(SOURCE, {'type': 'alarm', 'job': job[:80], 'stage': stage[:120], 'state': state, 'url': url[:300],
                        'note': note[:300], 'quiet': True, **({'urgent': True} if urgent and state == 'red' else {})})
    if row is None:
        return None
    ep = next((e for e in episodes(row.created_at) if row.id in e['rows']), None)
    if ep is None:
        return row
    kinds = _open_kinds(_said_lines(ep))
    why = f': {note}' if note else ''
    if state == 'red' and urgent and 'urgent' not in kinds:
        _say(ep, 'urgent', f"🚨 {name(ep)} can't wait{why}. {WAKES[0]} is being woken to look", (PERSON,))
    elif state == 'green' and 'urgent' in kinds:
        _say(ep, 'green', f"✓ {name(ep)} is green again{why}")
    return row


def _open_kinds(lines):
    """The kinds #ops has heard since it last heard this was green."""
    kinds = set()
    for c in lines:
        kinds = set() if c['kind'] == 'green' else kinds | {c['kind']}
    return kinds


def beat(job, now=None):
    """A watched job says it's there. True if it's one we watch."""
    from conversations.models import Message
    if job not in WATCHED:
        return False
    at = (now or datetime.now(timezone.utc)).isoformat()
    if not Message.objects.filter(source_file=BEATS, content__job=job).update(content={'type': 'alarm-beat', 'job': job, 'at': at}):
        _row(BEATS, {'type': 'alarm-beat', 'job': job, 'at': at})
    return True


def listen(now=None):
    """Red, urgent, for each watched job not heard from in SILENT; green when it is again. One never heard from
    says nothing: its first word starts the watch. [(job, state)] recorded. Every minute (run_due_tasks)."""
    from conversations.models import Message
    now = now or datetime.now(timezone.utc)
    red = {e['job'] for e in episodes(now) if e['stage'] == HEARD and e['red']}
    done = []
    for row in Message.objects.filter(source_file=BEATS, content__job__in=WATCHED):
        job, quiet = row.content['job'], now - datetime.fromisoformat(row.content['at'])
        if quiet > SILENT and job not in red:
            record(job, HEARD, 'red', urgent=True, note=f'no word for {int(quiet.total_seconds() // 60)} minutes. Jenkins '
                                                        f'may be down, and while it is no other check can go red')
            done.append((job, 'red'))
        elif quiet <= SILENT and job in red:
            record(job, HEARD, 'green')
            done.append((job, 'green'))
    return done


def name(ep):
    return f"{ep['job']} · {ep['stage']}"


def _page():
    from django.conf import settings
    return getattr(settings, 'MAGENTA_PUBLIC_URL', 'https://magenta.pickipedia.xyz').rstrip('/') + '/alarms/'


def line(c):
    """What an alarm line says (mood_view.event_line). Without `words`: a row from before 26 Dec 2026, when each
    red and green was its own line."""
    if c.get('words'):
        return c['words']
    what = f"{c.get('job', 'a job')} · {c.get('stage', 'a stage')}"
    note = f": {c['note']}" if c.get('note') else ''
    if c.get('state') == 'green':
        return f"✓ {what} is green again{note}"
    if c.get('state') == 'known':
        return f"{what} is known{note}"
    return f"🚨 {what} went red{note} · on /alarms/"


def _say(ep, kind, words, people=(), task=''):
    """One line in #ops for this episode; `people`: whose bell it rings (notices)."""
    return _row(LINES, {'type': 'alarm', 'kind': kind, 'job': ep['job'], 'stage': ep['stage'], 'episode': ep['id'],
                        'words': words, 'for': list(people), 'task': task})


def _said_lines(ep):
    """The contents of this episode's lines in #ops, oldest first, each with its time ('at')."""
    from conversations.models import Message
    rows = Message.objects.filter(source_file=LINES, content__episode=ep['id']).order_by('created_at')
    return [{**r.content, 'at': r.created_at} for r in rows]


# --- episodes -----------------------------------------------------------------------------------------

def episodes(now=None):
    """Each problem of the last READ_DAYS, oldest first. An episode: job, stage, id (its first red's), since,
    runs ([start, end or None] of each red), red (now), note and url (the newest red's), urgent (the newest urgent
    red's time, or None), known ({'until', 'by', 'note', 'at', 'id'} or None), woke ([(row time, task line id)]),
    rows (its rows' ids), last (its newest red row)."""
    from conversations.models import Message
    now = now or datetime.now(timezone.utc)
    rows = (Message.objects.filter(source_file=SOURCE, created_at__gte=now - timedelta(days=READ_DAYS),
                                   created_at__lte=now).order_by('created_at'))
    out, newest = [], {}
    for row in rows:
        c = row.content if isinstance(row.content, dict) else {}
        key = (c.get('job') or '', c.get('stage') or '')
        ep, state, at = newest.get(key), c.get('state'), row.created_at
        if state == 'red':
            if ep is None or (not ep['red'] and at - ep['runs'][-1][1] > REPEAT):
                ep = newest[key] = {'job': key[0], 'stage': key[1], 'id': str(row.id), 'since': at, 'runs': [],
                                    'red': False, 'urgent': None, 'known': None, 'woke': [], 'rows': set()}
                out.append(ep)
            if not ep['red']:
                ep['runs'].append([at, None])
                ep['red'] = True
            ep.update(note=c.get('note') or '', url=c.get('url') or '', last=row)
            if c.get('urgent'):
                ep['urgent'] = at
            if c.get('woke'):
                ep['woke'].append((at, c['woke']))
        elif ep is None:
            continue
        elif state == 'green' and ep['red']:
            ep['runs'][-1][1], ep['red'] = at, False
        elif state == 'known':
            ep['known'] = {'until': datetime.fromisoformat(c['until']), 'by': c.get('by') or '',
                           'note': c.get('note') or '', 'at': at, 'id': str(row.id)}
        ep['rows'].add(row.id)
    return out


def is_known(ep, now):
    """Marked known, not yet run out, and no worse since."""
    k = ep['known']
    return bool(k and k['until'] > now and not (ep['urgent'] and ep['urgent'] > k['at']))


def _needy_from(ep, now):
    """Since when it has wanted a look: this red's start, when it got worse, or when a known ran out."""
    k = ep['known']
    return max([ep['runs'][-1][0]] + ([ep['urgent']] if ep['urgent'] else []) + ([k['until']] if k and k['until'] <= now else []))


def is_blip(ep, now):
    """Red now, but too short yet to count."""
    return (not ep['woke'] and not ep['urgent'] and now - ep['runs'][-1][0] < BLIP
            and sum(1 for start, _ in ep['runs'] if now - start < timedelta(days=1)) < FLAPS)


def mark_known(episode, until, by, note='', now=None):
    """A person says a red is expected until then (a past time: no longer). The row, or None: no such red."""
    now = now or datetime.now(timezone.utc)
    ep = next((e for e in episodes(now) if e['id'] == episode and e['red']), None)
    if ep is None:
        return None
    return _row(SOURCE, {'type': 'alarm', 'job': ep['job'], 'stage': ep['stage'], 'state': 'known', 'quiet': True,
                         'until': until.isoformat(), 'by': by, 'note': note[:200]})


# --- waking, and what #ops hears: both every minute (run_due_tasks) --------------------------------------

def still_red(now=None, get=None):
    """Wake WAKES's task for each episode that needs a look and hasn't had one. Returns [(stage, what)]: the
    task's line, or why it didn't start."""
    from conversations.services import tasks
    now = now or datetime.now(timezone.utc)
    done = []
    for ep in episodes(now):
        looked = any(ep['urgent'] is None or at >= ep['urgent'] for at, _ in ep['woke'])
        if (not ep['red'] or looked or is_known(ep, now) or is_blip(ep, now)
                or now - _needy_from(ep, now) > LOOK_BACK):
            continue
        stage = ep['stage']
        try:
            task = tasks.read(*WAKES, get=get)
        except tasks.Refused as e:  # no trusted page yet: say nothing, try again next minute
            done.append((stage, str(e)))
            continue
        except Exception as e:  # PickiPedia down: the same
            done.append((stage, f"couldn't read {WAKES[1]}: {e}"))
            continue
        offered = {'job': ep['job'], 'stage': stage, 'url': ep['url'], 'note': ep['note'],
                   'since': ep['runs'][-1][0].strftime('%Y-%m-%d %H:%MZ')}
        params = {k: v for k, v in offered.items() if k in task.blanks}  # the page uses what it wants
        started = tasks.start(task, 'jenkins', params=params, mood=ROOM, now=now)
        started.content = {**started.content, 'quiet': True}  # on /alarms/ and /tasks/, not a line in #ops
        started.save(update_fields=['content'])
        ep['last'].content = {**ep['last'].content, 'woke': str(started.id)}
        ep['last'].save(update_fields=['content'])
        done.append((stage, started))
    return done


def ask_in(said):
    """(people, line): the first line of an emergent's answer that @mentions a person; ([], '') if none does."""
    from conversations.models import ThinkingEntity
    from .mood_view import mentions_in
    people = set(ThinkingEntity.objects.filter(is_biological_human=True).values_list('name', flat=True))
    for s in reversed(said):  # its last message first: the answer, after any progress lines
        for text in s['text'].splitlines():
            named = mentions_in(text, people)
            if named:
                text = text.strip().lstrip('-*# ').strip() if not text.strip().startswith('**') else text.strip()
                return named, text if len(text) <= 400 else text[:400].rsplit(' ', 1)[0] + '…'
    return [], ''


def speak(now=None):
    """Say in #ops what each episode has come to need: [(stage, kind)] said now. Each kind once an episode (an ask,
    once per wake; a known that ran out, once per known), but a reminder, which comes every REMIND."""
    from conversations.models import Message
    from .task_answers import GRACE, said
    now = now or datetime.now(timezone.utc)
    done = []

    def say(ep, kind, words, people=(PERSON,), task=''):
        _say(ep, kind, words, people, task)
        done.append((ep['stage'], kind))

    for ep in episodes(now):
        if not ep['red'] and now - ep['runs'][-1][1] > REPEAT and _open_kinds(_said_lines(ep)):
            say(ep, 'green', f"✓ {name(ep)} is green again, since {ep['runs'][-1][1]:%-d %b %H:%M}Z", ())
            continue
        # A red from before this (no 'quiet') had its lines then.
        if not ep['red'] or not ep['last'].content.get('quiet') or is_known(ep, now) or is_blip(ep, now):
            continue
        lines, what = _said_lines(ep), name(ep)
        kinds = _open_kinds(lines)
        k = ep['known']
        if k and k['until'] <= now and not (ep['urgent'] and ep['urgent'] > k['at']):
            if k['until'] > k['at'] and k['id'] not in {c.get('task') for c in lines}:  # not one a person took back
                note = f" ({k['note']})" if k['note'] else ''
                say(ep, 'known-over', f"🚨 {what} is still red, and was only expected to be until "
                                      f"{k['until']:%-d %b %H:%M}Z{note}. [What was found]({_page()})", task=k['id'])
                continue
        woke = Message.objects.filter(id=ep['woke'][-1][1]).select_related('mood').first() if ep['woke'] else None
        answer = (woke.content or {}).get('answered') if woke is not None else None
        if answer:
            if now.timestamp() < float(answer.get('to') or 0) + GRACE:
                continue  # its last words may still be landing
            people, text = ask_in(said(woke))
            if text and str(woke.id) not in {c.get('task') for c in lines}:
                # Its bell has rung: the answer itself mentions them (views_moods.notices_for).
                say(ep, 'ask', f"🚨 {what} needs a person. {WAKES[0]}: {text} · [the rest]({_page()})", (), str(woke.id))
                continue
        elif 'unlooked' not in kinds:
            refused = woke is not None and (woke.content or {}).get('state') == 'refused'
            since = max([_needy_from(ep, now)] + ([woke.created_at] if woke is not None else []))
            if refused or now - since >= LOOKED_BY:
                why = f": {woke.content.get('reason', '')}" if refused else ''
                say(ep, 'unlooked', f"🚨 {what} has been red since {ep['runs'][-1][0]:%-d %b %H:%M}Z and nobody has "
                                    f"looked{why}. [The alarm]({_page()})")
                continue
        times = [c['at'] for c in lines] or ([woke.created_at] if woke is not None else [])
        if times and now - max(times) >= REMIND:
            asked = [c for c in lines if c['kind'] == 'ask']
            people, text = ask_in(said(woke)) if asked else ([], '')
            say(ep, 'reminder', f"🚨 {what} is still red, since {ep['runs'][-1][0]:%-d %b %H:%M}Z. "
                                + (f"{WAKES[0]} asked: {text}" if text else 'Nothing was asked of anyone')
                                + f' · [the alarm]({_page()})', people or (PERSON,))
    return done


def notices(who, since):
    """The lines that ring `who`'s bell (views_moods.notices_for): a red that can't wait, one nobody looked at, a
    reminder, a known that ran out."""
    from conversations.models import Message
    out = []
    for m in (Message.objects.filter(source_file=LINES, created_at__gt=since).select_related('mood')
              .order_by('-created_at')[:50]):
        if m.mood is not None and who in (m.content.get('for') or []):
            out.append({'kind': 'mention', 'from': 'agent', 'mood': m.mood.slug, 'turn': {
                'id': str(m.id), 'sender': WAKES[0], 'created_at': m.created_at.isoformat(), 'text': line(m.content)}})
    return out


# --- the alarms section (/alarms/) ---------------------------------------------
# Justin, #ramp, 20 Dec 2026 (of magent's answer to a red check, in #ops): "that needs to go somewhere else.
# Somewhere urgent, but with very clear context and links to docs reminding us what caused the wake." Each episode
# is a card: what went red, since when and how often, the Jenkins build, where the check is written, what woke whom
# and why (the task page, this module), and what the woken emergent found -- its answer, which the stream leaves out
# (services/task_answers.py). One that counts is in the bar's red badge until it's green, or marked known.

BOARD_DAYS = 7
CONFIG = 'https://github.com/cryptograss/maybelle-config/blob/production/maybelle/jobs/{job}.groovy'
HOW = 'https://github.com/cryptograss/magenta/blob/main/memory-lane/conversations/services/alarms.py'


def _task_page():
    from .mood_view import pickipedia_url
    return f"{pickipedia_url()}/wiki/Cryptograss:Emergents/{WAKES[0].capitalize()}/Tasks/{WAKES[1].replace(' ', '_')}"


def board(now=None):
    """{'red', 'known', 'settling', 'green': [card], 'red_count'}: the episodes red in the last BOARD_DAYS, newest
    first. red: counted in the badge; known: expected, a person said; settling: red, under BLIP."""
    from conversations.models import Message
    from .task_answers import said
    now = now or datetime.now(timezone.utc)
    shown = [e for e in episodes(now) if e['red'] or e['runs'][-1][1] >= now - timedelta(days=BOARD_DAYS)]
    woke = {i for e in shown for _, i in e['woke']}
    lines = {str(m.id): m for m in Message.objects.filter(id__in=woke).select_related('mood')} if woke else {}
    in_ops = {}
    for m in Message.objects.filter(source_file=LINES, content__episode__in=[e['id'] for e in shown]).order_by('created_at'):
        in_ops[m.content['episode']] = str(m.id)
    out = {'red': [], 'known': [], 'settling': [], 'green': []}
    for e in reversed(shown):
        wakes = [lines[i] for _, i in e['woke'] if i in lines]
        card = {k: e[k] for k in ('job', 'stage', 'note', 'url', 'since', 'id', 'urgent')}
        card.update(green=None if e['red'] else e['runs'][-1][1], times=len(e['runs']), red_from=e['runs'][-1][0],
                    known=e['known'] if e['red'] and is_known(e, now) else None, mood=ROOM, line=in_ops.get(e['id'], ''),
                    source=CONFIG.format(job=e['job'] or 'cron-health'), how=HOW, task_page=_task_page(), task=WAKES[1],
                    emergent=WAKES[0], woke=e['woke'][-1][1] if e['woke'] else '',
                    woke_at=wakes[-1].created_at if wakes else None, said=[s for w in wakes for s in said(w)],
                    blip_minutes=int(BLIP.total_seconds() // 60))
        out['green' if not e['red'] else 'known' if card['known'] else 'settling' if is_blip(e, now) else 'red'].append(card)
    return {**out, 'red_count': len(out['red']), 'days': BOARD_DAYS, 'blip_minutes': int(BLIP.total_seconds() // 60),
            'known_days': KNOWN_DAYS, 'known_default': (now + timedelta(days=3)).date().isoformat(),
            'today': now.date().isoformat(), 'known_last': (now + timedelta(days=KNOWN_DAYS)).date().isoformat()}


def red_count(now=None):
    """How many alarms count now (the bar's badge): cached a minute."""
    from django.core.cache import cache
    got = cache.get('alarms:red')
    if got is None:
        now = now or datetime.now(timezone.utc)
        got = sum(1 for e in episodes(now) if e['red'] and not is_known(e, now) and not is_blip(e, now))
        cache.set('alarms:red', got, 60)
    return got
