"""Who's at work, said aloud: voice mode's status (Justin, #ramp, 11 Dec 2026, driving: "a button to get a status
report ... which emergents are active in any mood ... Or if no emergent is awake, just say no emergents are awake").

Each emergent at work in any Mood, what it's at, with its tools or only looking, and for how long in blocks and
steps, as the narrator's "still thinking" line says it; one waiting for another, who for.
"""

from datetime import timedelta

AROUND_BLOCKS = 100  # as the Moods list: only a Mood with words this recent can have work under way
SECONDS_PER_BLOCK = 12


def at_work(now=None):
    """[{'mood', 'emergent', 'doing', 'since', 'tools', 'waiting'}], longest at it first."""
    from django.utils import timezone
    from conversations.models import Message, Mood, ThinkingEntity
    from conversations.services.mood_view import activities
    now = now or timezone.now()
    agents = set(ThinkingEntity.objects.filter(is_biological_human=False).values_list('name', flat=True))
    slugs = set(Message.objects.filter(mood__isnull=False, is_sidechain=False, sender_id__in=agents,
                                       created_at__gte=now - timedelta(seconds=AROUND_BLOCKS * SECONDS_PER_BLOCK))
                .values_list('mood__slug', flat=True))
    found = []
    for mood in Mood.objects.filter(slug__in=slugs):
        for a in activities(mood):
            why = str(a.get('why') or '')
            waiting = why[len('waiting for '):].split(' to ', 1)[0] if a.get('doing') == 'held' and why.startswith('waiting for ') else ''
            if a.get('doing') == 'held' and not waiting and 'a turn is under way' not in why:
                continue
            found.append({'mood': mood, 'emergent': a['emergent'], 'doing': a.get('doing') or 'thinking',
                          'since': a['since'], 'tools': a.get('tools', ''), 'waiting': waiting})
    return sorted(found, key=lambda a: a['since'])


def _how_long(a, now):
    from conversations.models import ToolUse
    from conversations.services import chain_head
    blocks = chain_head.blocks_since(a['since'])
    if blocks is None:
        blocks = int((now.timestamp() - a['since']) // SECONDS_PER_BLOCK)
    blocks = max(1, blocks)
    steps = ToolUse.objects.filter(mood=a['mood'], sender_id=a['emergent'], is_sidechain=False,
                                   timestamp__gte=int(a['since'] * 1000)).count()
    return f"{blocks} block{'s' if blocks != 1 else ''} in" + (f", {steps} step{'s' if steps != 1 else ''}" if steps else '')


def script(now=None):
    """What the narrator says: each one at work, or that nobody is."""
    from django.utils import timezone
    from .voice import said_mood, spoken_name
    now = now or timezone.now()
    working = at_work(now)
    if not working:
        return 'No emergents are awake.'
    lines = []
    for a in working:
        name, where = spoken_name(a['emergent']), said_mood(a['mood'].slug)
        if a['waiting']:
            lines.append(f"{name} is waiting for {a['waiting']} in {where}.")
            continue
        doing = 'at work' if a['doing'] == 'held' else a['doing']  # held, but its turn under way
        kit = {'full': ', with tools', 'look': ', look-only'}.get(a['tools'], '')
        lines.append(f"{name} is {doing} in {where}{kit}: {_how_long(a, now)}.")
    head = 'One emergent is awake.' if len(working) == 1 else f'{len(working)} emergents are awake.'
    return ' '.join([head, *lines])
