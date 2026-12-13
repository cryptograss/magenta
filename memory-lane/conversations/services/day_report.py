"""A day on magenta, in numbers (Justin, #interfaces, 12 Dec 2026, 05:03Z, by voice): "an overall summary of
magenta ... which humans spoke and how many words they spoke, which humans recorded voice memos and the total
... minutes and seconds that they recorded, how many total wakes there were for emergents, and who prompted
those ... how many tokens were used, input and output, which models were used", and, for each Mood, who was
most active there. Published once a day, at midnight Eastern, for the day just finished.

Everything here is counted from the record (Artificial Dumb): no model's judgement. The words about each Mood
-- a sentence or a few, and a tag cloud of topics -- are written by an emergent's daily task
(Cryptograss:Emergents/Magent/Tasks/Daily summary), which reads these numbers at /api/day/<date>/.

A day is a calendar day in America/New_York, midnight to midnight.
"""

import re
from collections import Counter, defaultdict
from datetime import date as Date, datetime, time as Time, timedelta
from zoneinfo import ZoneInfo

DAY_ZONE = ZoneInfo('America/New_York')
BUSY = 100  # a Mood with more messages than this gets a tag cloud of its own (Justin: "more than a hundred")
_MEMO = re.compile(r'🎙 \[voice memo · (\d+):(\d\d)\]\([^)]*\)')
_WORD = re.compile(r"[\w'’-]+")


def window(day):
    """(start, end) of `day` (a date, or 'YYYY-MM-DD') in DAY_ZONE, as aware datetimes."""
    if isinstance(day, str):
        day = Date.fromisoformat(day)
    start = datetime.combine(day, Time(0), DAY_ZONE)
    return start, datetime.combine(day + timedelta(days=1), Time(0), DAY_ZONE)


def yesterday(now=None):
    """The day that most recently ended, in DAY_ZONE."""
    now = now or datetime.now(DAY_ZONE)
    return (now.astimezone(DAY_ZONE) - timedelta(days=1)).date()


def _words(text):
    return len(_WORD.findall(text or ''))


def numbers(day):
    """The day's numbers: {"day", "from", "until", "people", "emergents", "wakes", "models", "moods", "totals"}."""
    from conversations.models import Message, ThinkingEntity
    from .mood_view import MACHINERY_SENDERS, is_compaction, is_wrapper, prose
    from .usage import calls
    start, end = window(day)
    humans = set(ThinkingEntity.objects.filter(is_biological_human=True).values_list('name', flat=True))
    agents = set(ThinkingEntity.objects.filter(is_biological_human=False).values_list('name', flat=True))

    people = defaultdict(lambda: {'messages': 0, 'words': 0, 'memos': 0, 'memo_seconds': 0})
    emergents = defaultdict(lambda: {'messages': 0, 'words': 0})
    moods = defaultdict(lambda: {'messages': 0, 'by': Counter()})
    said = (Message.objects.filter(created_at__gte=start, created_at__lt=end, mood__isnull=False, is_sidechain=False,
                                   thought__isnull=True, tooluse__isnull=True, toolresult__isnull=True)
            .exclude(sender_id__in=MACHINERY_SENDERS)
            .exclude(is_continuation_message=True)
            .values('sender_id', 'content', 'stop_reason', 'mood__slug', 'source_file'))
    for row in said.iterator(chunk_size=2000):
        who = row['sender_id']
        if who not in humans and who not in agents:
            continue
        text = prose(row['content'])
        if not text or is_wrapper(text) or is_compaction(text):
            continue
        mood = moods[row['mood__slug']]
        mood['messages'] += 1
        mood['by'][who] += 1
        if who in humans:
            p = people[who]
            p['messages'] += 1
            for m in _MEMO.finditer(text):
                p['memos'] += 1
                p['memo_seconds'] += int(m.group(1)) * 60 + int(m.group(2))
            p['words'] += _words(_MEMO.sub(' ', text))
        else:
            e = emergents[who]
            e['messages'] += 1
            e['words'] += _words(text)

    # Wakes: one turn-result each (views_runner.finish_turn). Who prompted it: whoever wrote what woke it (its
    # "answers"), a person or an emergent (a handoff, a mention); a task's line, "a task"; none known, "unknown".
    wakes = {'total': 0, 'by_emergent': Counter(), 'by_prompter': Counter(), 'prompted_by_people': 0,
             'prompted_by_emergents': 0}
    results = list(Message.objects.filter(created_at__gte=start, created_at__lt=end, sender_id='system',
                                          content__type='turn-result').values_list('content', flat=True))
    woke_by = {}
    asked = {a for c in results for a in (c.get('answers') or [])[:1]}
    if asked:
        import uuid as _uuid
        ids = []
        for a in asked:
            try:
                ids.append(_uuid.UUID(str(a)))
            except ValueError:
                pass
        for mid, sender, source in Message.objects.filter(id__in=ids).values_list('id', 'sender_id', 'source_file'):
            woke_by[str(mid)] = 'a task' if source == 'task' else sender
    for c in results:
        wakes['total'] += 1
        wakes['by_emergent'][c.get('agent') or 'unknown'] += 1
        first = (c.get('answers') or [None])[0]
        prompter = woke_by.get(str(first), 'unknown') if first else 'unknown'
        if prompter == 'system':
            prompter = 'magenta'
        wakes['by_prompter'][prompter] += 1
        if prompter in humans:
            wakes['prompted_by_people'] += 1
        elif prompter in agents:
            wakes['prompted_by_emergents'] += 1

    # Tokens, by model: each response once (usage.calls). ctx is everything read (fresh + cached + written).
    models = defaultdict(lambda: {'calls': 0, 'input': 0, 'cached': 0, 'output': 0, 'usd': 0.0, 'emergents': Counter()})
    for call in calls(start, end):
        m = models[call['model'] or 'unknown']
        m['calls'] += 1
        m['input'] += call['ctx']
        m['cached'] += call['cached']
        m['output'] += call['out']
        m['usd'] += call['usd'] or 0
        m['emergents'][call['emergent']] += 1

    def plain(counter):
        return dict(counter.most_common())

    out_moods = {slug: {'messages': m['messages'], 'most_active': [w for w, _ in m['by'].most_common(3)],
                        'by': plain(m['by']), 'busy': m['messages'] > BUSY}
                 for slug, m in sorted(moods.items(), key=lambda kv: -kv[1]['messages'])}
    out_models = {name: {**{k: v for k, v in m.items() if k != 'emergents'}, 'usd': round(m['usd'], 2),
                         'emergents': plain(m['emergents'])}
                  for name, m in sorted(models.items(), key=lambda kv: -kv[1]['output'])}
    return {
        'day': start.date().isoformat(), 'zone': str(DAY_ZONE), 'from': start.isoformat(), 'until': end.isoformat(),
        'people': dict(sorted(people.items(), key=lambda kv: -kv[1]['words'])),
        'emergents': dict(sorted(emergents.items(), key=lambda kv: -kv[1]['messages'])),
        'wakes': {**wakes, 'by_emergent': plain(wakes['by_emergent']), 'by_prompter': plain(wakes['by_prompter'])},
        'models': out_models,
        'moods': out_moods,
        'totals': {'messages': sum(m['messages'] for m in moods.values()),
                   'words_by_people': sum(p['words'] for p in people.values()),
                   'memo_seconds': sum(p['memo_seconds'] for p in people.values()),
                   'input_tokens': sum(m['input'] for m in models.values()),
                   'output_tokens': sum(m['output'] for m in models.values()),
                   'usd': round(sum(m['usd'] for m in models.values()), 2)},
    }


def clock(seconds):
    """1:02:05, or 4:07."""
    h, rest = divmod(int(seconds), 3600)
    m, s = divmod(rest, 60)
    return f'{h}:{m:02d}:{s:02d}' if h else f'{m}:{s:02d}'


def wikitext(n):
    """The numbers as PickiPedia tables, for the day's page; the task writes the words around them."""
    def n_(x):
        return f'{x:,}'
    lines = ['=== People ===', '{| class="wikitable sortable"', '! Who !! Messages !! Words !! Voice memos !! Recorded']
    from .ticker import shown_who  # their PickiPedia name: justin is User:JMyles
    for who, p in n['people'].items():
        lines.append(f"|-\n| [[User:{shown_who(who)}|{who}]] || {p['messages']} || {n_(p['words'])} || {p['memos']} || "
                     f"{clock(p['memo_seconds']) if p['memos'] else '—'}")
    lines.append('|}')
    w = n['wakes']
    lines += ['=== Wakes ===', f"{n_(w['total'])} wakes: {w['prompted_by_people']} prompted by people, "
              f"{w['prompted_by_emergents']} by emergents.", '{| class="wikitable"', '! Emergent !! Wakes !! Messages']
    for who, count in w['by_emergent'].items():
        lines.append(f"|-\n| {who} || {count} || {n['emergents'].get(who, {}).get('messages', 0)}")
    lines += ['|}', '{| class="wikitable"', '! Prompted by !! Wakes']
    for who, count in w['by_prompter'].items():
        lines.append(f'|-\n| {who} || {count}')
    lines += ['|}', '=== Models ===', '{| class="wikitable sortable"',
              '! Model !! Calls !! Input tokens !! of them cached !! Output tokens !! Cost (list) !! Used by']
    for name, m in n['models'].items():
        used = ', '.join(f'{e} ({c})' for e, c in m['emergents'].items())
        lines.append(f"|-\n| {name} || {n_(m['calls'])} || {n_(m['input'])} || {n_(m['cached'])} || "
                     f"{n_(m['output'])} || ${m['usd']:,.2f} || {used}")
    lines += ['|}', '=== Moods ===', '{| class="wikitable sortable"', '! Mood !! Messages !! Most active']
    for slug, m in n['moods'].items():
        lines.append(f"|-\n| [https://magenta.cryptograss.live/moods/{slug}/ #{slug}] || {m['messages']} || "
                     f"{', '.join(m['most_active'])}")
    lines.append('|}')
    return '\n'.join(lines)
