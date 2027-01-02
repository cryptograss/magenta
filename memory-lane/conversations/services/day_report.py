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
    # "answers"), a person or an emergent (a handoff, a mention); a task's line, "a task". A wake with no "answers"
    # is the poller's own look (at new posts, crosstalk, a quiet stretch, a sign-in): nobody asked, often a whole
    # run of talk prompted it, so it's a "self-awakening" (Justin, 18 Dec). "unknown": answers whose post is gone.
    SELF = 'self-awakening'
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
        prompter = woke_by.get(str(first), 'unknown') if first else SELF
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


# The charts (Justin, #interfaces, 13 Dec 2026, 06:26Z: "It's a wall of text. What graphics can we add?"). Plain
# wikitext and inline styles: the wiki has no chart extension and no TemplateStyles. One series per chart, so one
# hue -- the reference palette's first slot, which clears 3:1 on both the day and the night surface -- and its text
# in the page's own ink, so night mode turns it over. Each bar says its number beside it, and its row has a title
# for hovering; the tables below are the same numbers, for reading and sorting.
BAR = '#2a78d6'
BAR_ROWS = 12   # a chart's longest list; the rest is in the tables


def short(x):
    """2.5M, 892k, 940."""
    for size, unit in ((1e9, 'B'), (1e6, 'M'), (1e3, 'k')):
        if x >= size:
            return f'{x / size:.1f}'.rstrip('0').rstrip('.') + unit
    return f'{x:,}'


# Each chart is a wikitable without its borders, not a <div>: a bot's edit on PickiPedia is wrapped as proposed
# where it adds prose ({{Bot_proposes|...}}), and a <div style="..."> line taken for prose breaks the template on
# its "=" (the first page's tag cloud showed "{{{1}}}", 13 Dec). Table lines are left as they are.
def many(count, word):
    """1 wake, 2 wakes."""
    return f'{count:,} {word}' + ('' if count == 1 else 's')


def tiles(items):
    """A row of headline numbers: [(number as shown, what it is)]."""
    cell = ('| style="padding:.45em .9em; border:1px solid rgba(128,128,128,.35); border-radius:6px; '
            'vertical-align:top; min-width:6.5em" | ')
    return '\n'.join(['{| style="border-collapse:separate; border-spacing:.4em 0; margin-left:-.4em"', '|-',
                      *(f'{cell}<span style="font-size:170%; font-weight:600; line-height:1.15">{big}</span><br>'
                        f'<span style="font-size:85%; opacity:.75">{what}</span>' for big, what in items), '|}'])


def bars(title, rows):
    """A horizontal bar chart: [(label, value, value as shown, hover words)], longest first."""
    rows = [r for r in rows if r[1] > 0][:BAR_ROWS]
    if not rows:
        return ''
    top = max(r[1] for r in rows)
    out = ['{| style="width:100%; max-width:48em; border-collapse:collapse; margin:.4em 0 1.1em"',
           f'|+ style="text-align:left; font-weight:600; padding-bottom:.3em" | {title}']
    for label, value, shown, hover in rows:
        width = max(0.5, 78 * value / top)  # the longest bar leaves room for its number
        out += ['|-',
                f'| style="text-align:right; white-space:nowrap; padding:2px .6em 2px 0; width:1%" | {label}',
                f'| title="{hover}" style="padding:2px 0; white-space:nowrap" | '
                f'<span style="display:inline-block; width:{width:.1f}%; height:14px; background:{BAR}; '
                f'border-radius:0 4px 4px 0; vertical-align:middle"></span> '
                f'<span style="font-size:90%; opacity:.85; vertical-align:middle">{shown}</span>']
    out.append('|}')
    return '\n'.join(out)


def charts(n):
    """The day at a glance: headline numbers, then a chart each for the Moods, the people, the wakes and the models."""
    from .ticker import shown_who
    t, w = n['totals'], n['wakes']
    memos = sum(p['memos'] for p in n['people'].values())
    out = [tiles([
        (f"{t['messages']:,}", 'messages'),
        (f"{t['words_by_people']:,}", 'words from people'),
        (clock(t['memo_seconds']) if memos else '0', f"of voice memos ({memos})"),
        (f"{w['total']:,}", 'wakes'),
        (short(t['output_tokens']), 'tokens written'),
        (f"${t['usd']:,.0f}", 'at list prices'),
    ])]
    out.append(bars('Messages, by Mood', [
        (f"[{_magenta()}/moods/{slug}/ #{slug}]", m['messages'], f"{m['messages']:,}",
         f"#{slug}: {many(m['messages'], 'message')}; most active {', '.join(m['most_active'])}")
        for slug, m in n['moods'].items()]))
    out.append(bars('Words, by person', [
        (f'[[User:{shown_who(who)}|{who}]]', p['words'], f"{p['words']:,}" + (f" · 🎙 {clock(p['memo_seconds'])}" if p['memos'] else ''),
         f"{who}: {many(p['messages'], 'message')}, {many(p['words'], 'word')}" + (f", {many(p['memos'], 'voice memo')}, {clock(p['memo_seconds'])}" if p['memos'] else ''))
        for who, p in n['people'].items()]))
    out.append(bars('Wakes, by who prompted them', [
        (who, count, f'{count:,}', f"{who} prompted {many(count, 'wake')}") for who, count in w['by_prompter'].items()]))
    out.append(bars('Tokens written, by model', [
        (name, m['output'], f"{short(m['output'])} · ${m['usd']:,.0f}",
         f"{name}: {m['calls']:,} calls, {m['output']:,} tokens written, {m['input']:,} read, ${m['usd']:,.2f} at list prices")
        for name, m in n['models'].items()]))
    return '\n'.join(x for x in out if x)


def wikitext(n):
    """The numbers as PickiPedia tables, for the day's page (charts() draws them); the task writes the words around them."""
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
              f"{w['prompted_by_emergents']} by emergents, {w['by_prompter'].get('self-awakening', 0)} self-awakenings.", '{| class="wikitable"', '! Emergent !! Wakes !! Messages']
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
        lines.append(f"|-\n| [https://magenta.pickipedia.xyz/moods/{slug}/ #{slug}] || {m['messages']} || "
                     f"{', '.join(m['most_active'])}")
    lines.append('|}')
    return '\n'.join(lines)


def _magenta():
    """magenta's public address, as people reach it (settings.MAGENTA_PUBLIC_URL)."""
    from django.conf import settings
    return getattr(settings, 'MAGENTA_PUBLIC_URL', 'https://magenta.pickipedia.xyz').rstrip('/')
