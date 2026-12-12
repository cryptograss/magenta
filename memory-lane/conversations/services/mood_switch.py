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


# "Read aloud starting three hundred blocks ago", "...only in general" (Justin, #interfaces, 9 Dec 2026): a
# stretch of time, in blocks, in place of a count of messages. Said in digits or in words.
_UNITS = {'a': 1, 'an': 1, 'one': 1, 'two': 2, 'three': 3, 'four': 4, 'five': 5, 'six': 6, 'seven': 7, 'eight': 8,
          'nine': 9, 'ten': 10, 'eleven': 11, 'twelve': 12, 'thirteen': 13, 'fourteen': 14, 'fifteen': 15,
          'sixteen': 16, 'seventeen': 17, 'eighteen': 18, 'nineteen': 19}
_TENS = {'twenty': 20, 'thirty': 30, 'forty': 40, 'fifty': 50, 'sixty': 60, 'seventy': 70, 'eighty': 80, 'ninety': 90}
_NUMBER_WORD = '|'.join(sorted([*_UNITS, *_TENS, 'hundred', 'thousand'], key=len, reverse=True))
_SPOKEN = (r'(\d{1,3}(?:\s\d{3})+|\d+|(?:' + _NUMBER_WORD + r')(?:\s+(?:and\s+)?(?:' + _NUMBER_WORD + r'))*)')
_BLOCKS = re.compile(r'\b(?:the\s+)?(?:(?:last|past)\s+)?' + _SPOKEN + r'\s+(?:blocks?|blox)\b(?:\s+(?:ago|back|before))?')
MOST_BLOCKS = 7200  # a day: chain_head keeps a day of blocks, and more is a day's reading, not a catch-up


def _number(said):
    """'three hundred' -> 300, 'fifteen hundred' -> 1500, '1 200' (from "1,200") -> 1200."""
    words = [w for w in said.split() if w != 'and']
    if words[0].isdigit():
        return int(''.join(words))
    total = part = 0
    for w in words:
        if w in _UNITS:
            part += _UNITS[w]
        elif w in _TENS:
            part += _TENS[w]
        elif w == 'hundred':
            part = (part or 1) * 100
        elif w == 'thousand':
            total, part = total + (part or 1) * 1000, 0
    return total + part


def read_request(heard):
    """What someone asked of reading aloud, or None if they didn't ask to read: {"back": how many messages
    back to start from (1, the last, if they didn't say; None when they said blocks), "blocks": how many
    blocks back to start from (None unless they said so), "only": that one Mood and no other, "where": the
    words naming the Mood, '' for where they are}."""
    words = _plain(heard)
    if not _READ.search(words):
        return None
    blocks = None
    m = _BLOCKS.search(words)
    if m:
        blocks = max(1, min(_number(m.group(1)), MOST_BLOCKS))
        words = _BLOCKS.sub(' ', words)
    back = None if blocks else 1
    m = _COUNT.search(words)
    if m and not blocks:
        n = m.group(1)
        back = int(n) if n.isdigit() else _NUMBERS.get(n, 1)
    if back:
        back = max(1, min(back, MOST_BACK))
    only = bool(_ONLY.search(words)) and not _EVERYWHERE.search(words)
    rest = words
    for pattern in (_READ, _COUNT, _LAST_ONE, _ONLY, _EVERYWHERE):
        rest = pattern.sub(' ', rest)
    # "and" stays inside a name ("Gospels and Project 30M"), not at its ends ("in general and every Mood").
    where = re.sub(r'^(?:and\s+)+|(?:\s+and)+$', '', ' '.join(w for w in rest.split() if w not in _FILLER))
    return {'back': back, 'blocks': blocks, 'only': only, 'where': where}


def _spoken_rows(mood=None):
    from conversations.models import Message
    from conversations.services.mood_view import MACHINERY_SENDERS
    rows = Message.objects.filter(is_sidechain=False, thought__isnull=True, tooluse__isnull=True,
                                  toolresult__isnull=True).exclude(sender_id__in=MACHINERY_SENDERS)
    return rows.filter(mood=mood) if mood is not None else rows.filter(mood__isnull=False)


def _readable(rows):
    """Of `rows`, those reading aloud reads: said by a person, or an emergent's finished answer (as
    /api/moods/recent/ lists them)."""
    from conversations.models import ThinkingEntity
    from conversations.services.mood_view import is_summary, is_wrapper, known_names, prose, quiet_reason
    names = known_names()
    agents = set(ThinkingEntity.objects.filter(is_biological_human=False).values_list('name', flat=True))
    for msg in rows:
        if msg.sender_id not in names:
            continue
        text = prose(msg.content)
        if not text or is_wrapper(text) or is_summary(msg) or quiet_reason(text) is not None:
            continue
        if msg.sender_id in agents and msg.stop_reason != 'end_turn':
            continue  # an emergent's words mid-turn: its answer is the message
        yield msg


def nth_back(mood, back):
    """The message `back` from the newest in `mood` that reading aloud would read, or its oldest if there
    are fewer."""
    found = None
    for seen, msg in enumerate(_readable(_spoken_rows(mood).order_by('-created_at')[:400]), 1):
        found = msg
        if seen >= back:
            break
    return found


def blocks_ago(blocks, now=None):
    """When the block `blocks` before the head landed: its own time where chain_head has kept it, else
    12 s a slot back from now (the watcher not feeding us, or further back than the day kept)."""
    from datetime import datetime, timedelta, timezone as tz
    from django.utils import timezone
    from conversations.models import ChainHead
    from conversations.services import chain_head
    now = now or timezone.now()
    height = chain_head.height_at(now)
    if height is not None:
        ts = ChainHead.objects.filter(number=height - blocks).values_list('timestamp', flat=True).first()
        if ts:
            return datetime.fromtimestamp(ts, tz.utc)
    return now - timedelta(seconds=blocks * chain_head.SECONDS_PER_SLOT)


def first_since(when, mood=None):
    """The first message since `when` that reading aloud would read, in `mood` or (None) any Mood; None if
    nothing's been said since."""
    return next(_readable(_spoken_rows(mood).filter(created_at__gte=when).order_by('created_at')[:400]), None)


# --- A clip by voice (Justin, #interfaces, 10 Dec 2026) ---------------------------------------------------------
# The same 🧭 tap, and "clip huh", "play the Tony Clifton clip", "huh clip": the clip is posted where they are,
# as "/clips huh" in the composer would (services/clips.heard_clip finds which).
_CLIP = re.compile(r'\b(?:slash\s+)?clips?\b')
_CLIP_LEAD = set('ok okay hey um uh so please play do post drop hit give gimme me us the a an that slash called '
                 'named lets let s our'.split())
_CLIP_TAIL = set('please now one here again thanks thank you clip clips'.split())


def clip_request(heard):
    """The words naming a clip, if they asked for one ("clip huh" -> 'huh', "play the Tony Clifton clip" ->
    'tony clifton'), else None."""
    words = _plain(heard)
    m = _CLIP.search(words)
    if not m:
        return None
    rest = (words[:m.start()] + ' ' + words[m.end():]).split()
    while rest and rest[0] in _CLIP_LEAD:
        rest.pop(0)
    while rest and rest[-1] in _CLIP_TAIL:
        rest.pop()
    return ' '.join(rest) or None


# --- The last message from someone (Justin, #ramp, 11 Dec 2026, 23:04Z) ---------------------------------------
# The same 🧭 tap, and "read me the last message from Skyler": that person's (or emergent's) newest message reading
# aloud would read, in any Mood; the narrator says whose, where and how long ago, then it's read.
_FROM = re.compile(r'\b(?:last|latest|newest|most\s+recent)\s+(?:message|post|thing|one|word)\s+(?:from|by)\s+(.+)$')
_PLAY = re.compile(r'\b(?:play|hear|tell\s+me)\b')
_FROM_FILLER = set('please now the a in any mood moods anywhere everywhere again for me said'.split())


def from_request(heard):
    """The words naming whose last message they asked to hear ("read me the last message from Skyler" ->
    'skyler'), or None."""
    words = _plain(heard)
    if not (_READ.search(words) or _PLAY.search(words)):
        return None
    m = _FROM.search(words)
    if not m:
        return None
    name = ' '.join(w for w in m.group(1).split() if w not in _FROM_FILLER)
    return name or None


def who_named(said, names):
    """Which of `names` (people and emergents) `said` names: by the whole name, or near enough and clearly nearer
    than the next; None if none is."""
    said = _plain(said).replace(' ', '')
    if not said:
        return None
    scored = sorted(((1.0 if said == _plain(n).replace(' ', '') else
                      difflib.SequenceMatcher(None, said, _plain(n).replace(' ', '')).ratio(), n) for n in names),
                    reverse=True)
    if not scored or scored[0][0] < CLOSE_ENOUGH:
        return None
    if len(scored) > 1 and scored[0][0] - scored[1][0] < CLEAR_BY:
        return None
    return scored[0][1]


def last_people(viewer, archived=(), n=2):
    """The last `n` people (not emergents, not `viewer`) to say something reading aloud would read, in any Mood not
    archived, newest first: [{"who", "mood", "at"}] -- voice mode's pills for people (Justin, #ramp, 11 Dec 2026,
    23:04Z: "the last two people maybe that had a message"; yes at 12 Dec, 01:36Z)."""
    from conversations.models import ThinkingEntity
    people = set(ThinkingEntity.objects.filter(is_biological_human=True).exclude(name=viewer).values_list('name', flat=True))
    rows = (_spoken_rows(None).filter(sender_id__in=people).exclude(mood__slug__in=list(archived))
            .order_by('-created_at')[:200])
    out, seen = [], set()
    for msg in _readable(rows):
        if msg.sender_id in seen:
            continue
        seen.add(msg.sender_id)
        out.append({'who': msg.sender_id, 'mood': msg.mood_slug, 'at': msg.created_at.isoformat()})
        if len(out) == n:
            break
    return out


def last_from(sender, archived=()):
    """`sender`'s newest message that reading aloud would read, in any Mood not archived; None if there's none."""
    rows = _spoken_rows(None).filter(sender_id=sender).exclude(mood__slug__in=list(archived)).order_by('-created_at')[:60]
    return next(_readable(rows), None)
