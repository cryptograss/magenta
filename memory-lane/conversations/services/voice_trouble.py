"""Voice mode's failures, waking magent (Justin, #ramp, 11 Dec 2026, driving: a failure that reports itself wakes
magent in the Mood he's in, with the time, the button pressed and what the app was doing; magent's answer opens
"there was a failure at such and such a time when you tried to press such and such a button. Here's what I found",
or he's "lost about what you're talking about").

The page tells the server (views_auth.api_voice_heard, clip "trouble"); the first in TROUBLE_EVERY from one person
is kept as a voice row of type 'trouble' too, which wakes TROUBLE_FOR there (views_moods.api_mentions), with its
tools if the device that told it was signed in with an SSH key. The rest are heard rows only: one wake in a few
minutes, not one a press.
"""

from datetime import timedelta

TROUBLE_FOR = 'magent'
TROUBLE_EVERY = timedelta(minutes=5)


def report(mood, person, tier, what, why, doing='', button='', at=''):
    """Keep a failure as a wake for TROUBLE_FOR, unless one from `person` is under TROUBLE_EVERY old. The row, or None."""
    from django.utils import timezone
    from conversations.models import Message
    from .voice import SOURCE, record
    recent = Message.objects.filter(source_file=SOURCE, content__type='trouble', content__by=person,
                                    created_at__gt=timezone.now() - TROUBLE_EVERY).exists()
    if recent:
        return None
    return record(mood, 'trouble', person, what=what[:80], why=why[:300], doing=doing[:600], button=button[:20],
                  at=at[:40], tools='full' if tier == 'key' else 'look')


def _while(doing):
    """What it was doing, as a few words for "while ...": the post being read if one was ("reading magent in #ramp")."""
    bits = [b.strip() for b in (doing or '').split(';') if b.strip()]
    return next((b for b in bits if ' in #' in b and b.startswith('reading ')), bits[0] if bits else 'voice mode was running')


def mention(msg, agent):
    """A trouble row as the turn that wakes `agent` (views_moods.api_mentions), or None."""
    c = msg.content if isinstance(msg.content, dict) else {}
    if c.get('type') != 'trouble' or agent != TROUBLE_FOR:
        return None
    when = (c.get('at') or msg.created_at.isoformat())[11:19] + 'Z'
    pressed = f", pressing {c['button']}" if c.get('button') else ', with nothing pressed'
    # Nothing pressed (a piece that didn't come while reading, 22:14Z): opened with what it was doing instead.
    opening = (f"There was a failure at {when} when you pressed {c['button']}. Here's what I found." if c.get('button')
               else f"There was a failure at {when} while {_while(c.get('doing'))}. "
                    "Here's what I found.")
    text = (f"@{agent}: voice mode on {c.get('by')}'s phone reported a failure at {when}{pressed}: "
            f"{c.get('what')} didn't work: {c.get('why')}\n\n"
            f"What the app was doing: {c.get('doing') or 'not said'}\n\n"
            f"Look into it (voice_log reads their heard rows around then), and open your answer with what happened, "
            f"as {c.get('by')} would want to hear it driving: \"{opening}\" They didn't write this; their phone did.")
    return {'id': str(msg.id), 'sender': c.get('by') or 'someone', 'is_human': False,
            'created_at': msg.created_at.isoformat(), 'via': 'trouble', 'tier': None, 'text': text,
            'mentions': [agent], 'reply': None, 'full_tools': c.get('tools') == 'full'}
