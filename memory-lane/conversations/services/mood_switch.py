"""Going to a Mood by voice (Justin, 22 Oct: switching Moods while moving, without looking).

One tap, then "go to jams": the words are heard (voice.hear), matched here against the Moods' names,
and the narrator says where they are before the page goes there -- "Now in pound jams." Nothing is
ever posted, so a Mood misheard sends no one's words to the wrong place; a name not caught leaves
them where they were, and says so.
"""

import difflib
import re

# What's said around a Mood's name: "okay, go to the jams mood please", "switch over to pound general".
_LEAD = re.compile(r'^(?:(?:ok|okay|hey|um|uh|so|and|now)\s+)*(?:please\s+)?'
                   r'(?:(?:go|switch|change|move|jump|take\s+me|open|get\s+me)\s+)?(?:over\s+|back\s+)?'
                   r'(?:to\s+|into\s+)?(?:the\s+)?(?:mood\s+)?(?:pound|hash|hashtag|number)?\s*')
_TAIL = re.compile(r'\s*(?:mood|please|thanks|thank\s+you|now)\s*$')
CLOSE_ENOUGH = 0.78   # how alike the words and a name must be
CLEAR_BY = 0.08       # and how much more alike than the next best


def _plain(text):
    return ' '.join(re.sub(r'[^a-z0-9 ]+', ' ', (text or '').lower().replace('-', ' ').replace('_', ' ')).split())


def asked_for(heard):
    """The words naming the Mood, with what's said around them left off."""
    words = _plain(heard)
    for _ in range(2):
        words = _TAIL.sub('', _LEAD.sub('', words)).strip()
    return words


def names_of(mood):
    """How a Mood may be said: its title, its slug, and (for #interfaces.threads) 'interfaces dot threads'."""
    dotted = (mood.slug or '').replace('.', ' dot ')
    return {name for name in (_plain(mood.title), _plain(mood.slug), _plain(dotted)) if name}


def match(heard, moods):
    """The slug of the Mood `heard` names, or None when no name is clearly it."""
    asked = asked_for(heard)
    if not asked:
        return None
    scored = []
    for mood in moods:
        best = max((1.0 if asked == name else difflib.SequenceMatcher(None, asked, name).ratio()
                    for name in names_of(mood)), default=0)
        scored.append((best, mood.slug))
    scored.sort(reverse=True)
    if not scored or scored[0][0] < CLOSE_ENOUGH:
        return None
    if len(scored) > 1 and scored[0][0] - scored[1][0] < CLEAR_BY:
        return None  # two names about as alike (or two threads with one title): rather ask again than guess
    return scored[0][1]


# --- Reading back by voice (Justin, #interfaces, 9 Dec 2026) -------------------------------------------
# The same 🧭 tap, and "start read back two messages ago in general": reading aloud starts from there, in
# every Mood unless they say only that one ("only in general", "just general"), and goes on as things are
# said. Heard by rules, as "go to" is: no model, so it's quick, free, and says plainly when it didn't catch it.

_NUMBERS = {'one': 1, 'a': 1, 'an': 1, 'two': 2, 'couple': 2, 'three': 3, 'few': 3, 'four': 4, 'five': 5,
            'six': 6, 'seven': 7, 'eight': 8, 'nine': 9, 'ten': 10, 'eleven': 11, 'twelve': 12, 'thirteen': 13,
            'fourteen': 14, 'fifteen': 15, 'sixteen': 16, 'seventeen': 17, 'eighteen': 18, 'nineteen': 19,
            'twenty': 20, 'thirty': 30, 'forty': 40, 'fifty': 50}
MOST_BACK = 50  # what /api/moods/recent/ pages through comfortably; more is a scroll, not a listen

# "read", "readback", "read back", "read aloud", "start reading", "play back", "catch me up"
_READ = re.compile(r'\b(?:read(?:ing)?\s*back|readback|read(?:ing)?(?:\s+aloud|\s+out)?|play(?:ing)?\s+back|catch\s+me\s+up)\b')
_COUNT = re.compile(r'\b(?:the\s+)?(?:last\s+)?(?:a\s+)?(\d+|' + '|'.join(sorted(_NUMBERS, key=len, reverse=True))
                    + r')(?:\s+of)?\s+(?:messages?|posts?|things?|back)\b')
_LAST_ONE = re.compile(r'\b(?:the\s+)?last\s+(?:message|post|one)\b')
_ONLY = re.compile(r'\b(?:only|just|alone|nothing\s+else|not\s+(?:every|all|everywhere))\b')
_EVERYWHERE = re.compile(r'\b(?:every\s*(?:mood|where|thing)|all\s+(?:the\s+)?moods|all\s+of\s+them)\b')
# What's said around the Mood's name, once the asking, the counting and "only" are taken out.
_FILLER = set('''start starting begin please now okay ok hey um uh so then ago back before earlier from in on of at
    to the a an mood moods pound hash hashtag number n messages message posts post here this there me up with
    over go'''.split())


def read_request(heard):
    """What someone asked of reading aloud, or None if they didn't ask to read: {"back": how many messages
    back to start from (1, the last, if they didn't say), "only": that one Mood and no other, "where": the
    words naming the Mood, '' for where they are}."""
    words = _plain(heard)
    if not _READ.search(words):
        return None
    back = 1
    m = _COUNT.search(words)
    if m:
        n = m.group(1)
        back = int(n) if n.isdigit() else _NUMBERS.get(n, 1)
    elif _LAST_ONE.search(words):
        back = 1
    back = max(1, min(back, MOST_BACK))
    only = bool(_ONLY.search(words)) and not _EVERYWHERE.search(words)
    rest = words
    for pattern in (_READ, _COUNT, _LAST_ONE, _ONLY, _EVERYWHERE):
        rest = pattern.sub(' ', rest)
    # "and" stays inside a name ("Gospels and Project 30M"), not at its ends ("in general and every Mood").
    where = re.sub(r'^(?:and\s+)+|(?:\s+and)+$', '', ' '.join(w for w in rest.split() if w not in _FILLER))
    return {'back': back, 'only': only, 'where': where}


def nth_back(mood, back):
    """The message `back` from the newest in `mood` that reading aloud would read (said by a person, or an
    emergent's finished answer: as /api/moods/recent/ lists them), or its oldest if there are fewer."""
    from conversations.models import Message, ThinkingEntity
    from conversations.services.mood_view import (MACHINERY_SENDERS, is_summary, is_wrapper, known_names,
                                                  prose, quiet_reason)
    names = known_names()
    agents = set(ThinkingEntity.objects.filter(is_biological_human=False).values_list('name', flat=True))
    found = None
    rows = (Message.objects.filter(mood=mood, is_sidechain=False, thought__isnull=True, tooluse__isnull=True,
                                   toolresult__isnull=True)
            .exclude(sender_id__in=MACHINERY_SENDERS).order_by('-created_at')[:400])
    seen = 0
    for msg in rows:
        if msg.sender_id not in names:
            continue
        text = prose(msg.content)
        if not text or is_wrapper(text) or is_summary(msg) or quiet_reason(text) is not None:
            continue
        if msg.sender_id in agents and msg.stop_reason != 'end_turn':
            continue  # an emergent's words mid-turn: its answer is the message
        found = msg
        seen += 1
        if seen >= back:
            break
    return found
