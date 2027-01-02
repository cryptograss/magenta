"""Voice: memos people speak, and messages read aloud. ElevenLabs does both.

A **memo** is recorded in the browser and posted here (views_auth.api_memo)
the moment it's stopped: its audio is stored like an image (services/media.py)
and Scribe starts on it at once, in the background (hear_later). The box
holds the recording, ready to send; sent, it's posted as soon as its words
are in -- usually already -- with the transcript after the link
(views_auth.api_say, memo_in / with_transcript), so agents read it as text
and a spoken "Magent, ..." wakes as a typed one would.

**Reading aloud** turns one message into speech, on demand: someone presses
▶ (views_auth.api_speak). Agents can direct their own delivery with a block
anywhere in a message, which the page hides and the voice performs:

    ```voice
    voice: George
    stability: 0.4
    speed: 1.05
    ---
    [warmly] Here's where things stand. [pause] Three things shipped today...
    ```

The lines before `---` are settings (all optional); after it, the script,
with Eleven v4's inline tags ([whispers], [sighs], [long pause], ...). With no
`---`, the whole block is the script. A message without a block is read as
it's written, its markdown taken out.

**Each speaker has a voice**, so a Mood heard and not seen still makes
sense: the one they chose, or else one given at their first reading --
unlike the narrator's and everyone else's -- and kept. magent reads in the
house voice unless it has chosen another. **The narrator** has a voice of
its own (the 'narrator_voice' setting; given at its first word, nobody
else's, changeable in the voices list): when messages are read one after
another it says who speaks next ("Justin says:"), when an agent starts
work, that it's thinking, and when a server's redeployed. Reading every
Mood, it names the Mood first, as it's written ("Pound magenta interface.
Magent is thinking.").

**It starts at once.** A message is read in pieces (pieces()): its first
paragraph alone -- cut at a sentence if it runs long -- so it's spoken in a
few seconds and plays while the rest is made, a piece at a time, each asked
for as the one before starts playing. Each piece is made knowing the ones
before it (ElevenLabs' request stitching, previous_request_ids), so the
pieces sound like one reading, not several.

What's spoken is kept: the same words in the same voice and settings are
never paid for twice. Every use is a system row in its Mood (who, what,
roughly what it cost), and the day's total is capped (voice_usd_per_day).
The key comes from settings.ELEVENLABS_API_KEY; unset, there is no voice.
"""

import hashlib
import json
import logging
import re
import statistics
import time

import requests
from django.conf import settings as django_settings

from . import syllables

logger = logging.getLogger(__name__)

API = 'https://api.elevenlabs.io/v1'
TTS_MODEL = 'eleven_v4'
STT_MODEL = 'scribe_v2'
TTS_USD_PER_KCHAR = 0.08   # Eleven v4, list price
STT_USD_PER_HOUR = 0.22    # Scribe v2
MAX_SCRIPT_CHARS = 10_000  # one generation's limit
# A reading waits on ElevenLabs making its first piece: about 0.6 s and 2 s more each 100 characters (Justin's
# voice_log, 11 Dec 2026: 7.69 s for 325, 8.14 s for 380, 0.95 s for 26), so a 400-character first piece was 8 s of
# ticks. Now the first is a sentence or two, about 2 s to make; each after it about twice the one before, made while
# that one plays: heard at his fastest, 2x, a character plays in about 0.043 s and is made in about 0.02 (the same
# log: 28.06 s of audio for 325 characters), so each is ready before the one before it ends.
FIRST_PIECE_MIN = 60       # the first piece read aloud: whole sentences, at least this long,
FIRST_PIECE_CHARS = 160    # and no longer, unless its one sentence is (never cut inside it)
NEXT_PIECE_MIN = 130       # every piece after it: twice the one before, at least this,
PIECE_CHARS = 1500         # and at most this
STITCH_WITHIN = 7000       # seconds a piece's request id may condition the next (ElevenLabs: two hours)
SOURCE = 'voice'           # source_file of the system rows that keep the record
VOICES_FOR = 3600          # seconds the voice list is cached
# The voice when the list can't be read (a key without "Voices: read") and
# none is named by its id: George, ElevenLabs' quickstart voice, offered
# until the end of 2026 -- name another by id with the 'voice' knob.
FALLBACK_VOICE_ID = 'JBFqnCBsd6RMkjVDRZzb'
_VOICE_ID = re.compile(r'^[A-Za-z0-9]{20}$')

# Words a transcription should expect (instruments, the project's names), how a name may be misheard, and how
# a word is said: on PickiPedia, Magenta:Voice (services/voice_words.py). The people, agents and Moods are
# added to the expected words when a memo is transcribed.

_VOICE_BLOCK = re.compile(r'```voice[ \t]*\n(.*?)\n?```[ \t]*\n?', re.S)
SETTING_RANGES = {'stability': (0.0, 1.0), 'similarity': (0.0, 1.0), 'style': (0.0, 1.0), 'speed': (0.7, 1.2)}


class VoiceError(Exception):
    """Something the person should be told: not set up, over budget, or ElevenLabs said no."""

    def __init__(self, message, status=502):
        super().__init__(message)
        self.status = status


def enabled():
    return bool(getattr(django_settings, 'ELEVENLABS_API_KEY', ''))


def _headers():
    if not enabled():
        raise VoiceError("voice isn't set up here (no ElevenLabs key)", status=503)
    return {'xi-api-key': django_settings.ELEVENLABS_API_KEY}


# --- a message's direction ------------------------------------------------------

def split_voice(text):
    """(the text without its voice blocks, the first block's direction or None)."""
    rest, directions = split_voices(text)
    return rest, (directions[0] if directions else None)


def split_voices(text):
    """(the text without its voice blocks, a direction for each, in order).

    A message may carry several -- auditions, a dialogue -- each with its own
    ▶. A direction is {'script': str, 'voice': str, 'settings': {name: float}};
    settings out of range or unknown are dropped, never guessed at."""
    directions = [_direction(m.group(1)) for m in _VOICE_BLOCK.finditer(text or '')]
    if not directions:
        return text, []
    return re.sub(r'\n{3,}', '\n\n', _VOICE_BLOCK.sub('\n\n', text)).strip(), directions


def _direction(body):
    head, sep, script = body.partition('\n---\n') if '\n---\n' in body else ('', '', body)
    if not sep and body.startswith('---\n'):
        head, script = '', body[4:]
    direction = {'script': script.strip(), 'voice': '', 'settings': {}}
    for line in head.splitlines():
        key, _, value = line.partition(':')
        key, value = key.strip().lower(), value.strip()
        if key == 'voice':
            direction['voice'] = value[:100]
        elif key in SETTING_RANGES:
            try:
                number = float(value)
            except ValueError:
                continue
            low, high = SETTING_RANGES[key]
            if low <= number <= high:
                direction['settings'][key] = number
    return direction


# What a person reading aloud would say for the page's own symbols.
SPOKEN_SYMBOLS = {'▶': 'play', '■': 'stop', '✎': 'the pencil', '⚙': 'the gear', '🎙': 'the microphone',
                  '📌': 'the pin', '⌕': 'search', '＋': 'plus', '✓': '', '✗': '', '✦': '', '⟲': '', '→': 'to',
                  '←': 'from', '≥': 'at least', '≤': 'at most', '≈': 'about', '×': 'times', '…': '...'}
_MOOD_LINK = re.compile(r'(?:https?://\S+?)?/moods/([\w.-]+)/#m-[0-9a-f-]{36}', re.I)
_UUID = re.compile(r'(?:#m-)?\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b', re.I)
_HASH = re.compile(r'\b(?=[0-9a-f]*\d)(?=[0-9a-f]*[a-f])[0-9a-f]{7,64}\b', re.I)  # commits, digests
_LONG_TOKEN = re.compile(r'(?<!\S)[^\s]{33,}(?!\S)')  # keys, base64, anything nobody would read out
# A branch named as repo:who/topic (magenta:magent/voice-drive) is read whole, however long: "A branch name is never
# too long to read" (Justin, #ramp, 11 Dec 2026, driving).
_BRANCH = re.compile(r'\b([a-z][\w.-]*):([a-z][\w.-]*)/([\w.-]+(?:/[\w.-]+)*)', re.I)
_PATH = re.compile(r'(?<![\w/.:])(?:~|\.{1,2})?(?:/?[\w.-]+/){1,}([\w.-]+)')  # a path: its last part


# What's named rather than read ("a hash", "a link to github.com"): an aside, said by the narrator, not by whoever
# wrote it (Justin, 9 Nov). plain(..., asides=True) marks each; pieces() gives each a piece of its own.
ASIDE_OPEN, ASIDE_CLOSE = '\ue000', '\ue001'
_ASIDE = re.compile(f'{ASIDE_OPEN}([^{ASIDE_CLOSE}]*){ASIDE_CLOSE}')


_TAG = re.compile(r'<(?:merge|deploy|tools|react|wait|take|silent)\b[^<>]*/>', re.I)  # an ask or a gesture


def unmarked(text):
    """`text` with its asides as plain words."""
    return _ASIDE.sub(r'\1', text or '')


def plain(text, asides=False):
    """A message as it would be read out: markdown taken away; code, links, ids,
    hashes and paths named rather than spelled; the page's symbols said in words.
    With `asides`, what's named is marked as the narrator's (ASIDE_OPEN ... ASIDE_CLOSE)."""
    def named(words):
        return f' {ASIDE_OPEN}{words}{ASIDE_CLOSE} ' if asides else f' {words} '

    def _spoken_link(match):
        from urllib.parse import urlparse
        host = urlparse(match.group(0)).netloc.lower().removeprefix('www.')
        return named(f'a link to {host}' if host else 'a link')
    text = re.sub(r'```.*?```', named('(some code)'), text or '', flags=re.S)
    text = re.sub(r'!\[[^\]]*\]\([^)]*\)', ' ', text)               # images
    text = re.sub(r'\[([^\]]+)\]\([^)]*\)', r'\1', text)             # links: their words
    text = _MOOD_LINK.sub(lambda m: named(f'a message in {m.group(1)}'), text)
    text = re.sub(r'https?://[^\s)>\]]+', _spoken_link, text)
    text = _BRANCH.sub(lambda m: f"{m.group(1)}: {m.group(2)} slash {m.group(3).replace('/', ' slash ').replace('-', ' ')}", text)
    text = _UUID.sub(lambda m: named('a message link' if m.group(0).startswith('#m-') else 'an ID'), text)
    text = re.sub(r'`([^`]*)`', lambda m: re.sub(r'(?<!\[)\[([^\[\]\n]+)\](?!\])', r'\1', m.group(1)), text)
    # A hash: its first five characters, spaced, said quickly ("8 5 d 0 9"): enough to tell one from another
    # (Justin, 11 Dec: "really quickly say the first five characters, put like some spaces between them").
    text = _HASH.sub(lambda m: named(' '.join(m.group(0)[:5].lower())), text)
    text = _PATH.sub(lambda m: m.group(1), text)
    text = _LONG_TOKEN.sub(named('a long string'), text)
    text = re.sub(r'(?<![\w&])#(\d+)\b', r'number \1', text)             # #69: "number 69", not "hashtag"
    text = re.sub(r'(?<![\w&/#.])#([A-Za-z][\w-]*(?:\.[A-Za-z0-9][\w-]*)*)', lambda m: f' {said_mood(m.group(1))} ', text)  # a Mood: "pound general"
    for symbol, words in SPOKEN_SYMBOLS.items():
        text = text.replace(symbol, f' {words} ' if words else ' ')
    text = re.sub(r'^\s{0,3}#{1,6}\s*', '', text, flags=re.M)        # headings
    text = re.sub(r'^\s*[-*+]\s+', '', text, flags=re.M)             # bullets
    text = re.sub(r'(\*\*|__|\*|_|~~)(?=\S)(.+?)(?<=\S)\1', r'\2', text)
    text = re.sub(r'\[\[([^\]|]+)(\|([^\]]+))?\]\]', lambda m: m.group(3) or m.group(1), text)
    return re.sub(r'[ \t]+', ' ', re.sub(r'\n{3,}', '\n\n', text)).strip()


# --- the day's budget -------------------------------------------------------------

def spent_today():
    from datetime import datetime, timezone
    from conversations.models import Message
    start = datetime.now(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)
    rows = Message.objects.filter(source_file=SOURCE, created_at__gte=start).values_list('content', flat=True)
    return round(sum(float((c or {}).get('usd') or 0) for c in rows if isinstance(c, dict)), 4)


def check_budget(usd):
    from conversations.services import settings as knobs
    cap = float(knobs.global_value('voice_usd_per_day'))
    if spent_today() + usd > cap:
        raise VoiceError(f'voice has spent its ${cap:.2f} for today; it starts again at midnight UTC', status=429)


def record(mood, kind, by, **details):
    """A system row in the Mood: who used voice, on what, for about how much."""
    from conversations.models import ConversationParticipant, Message
    import uuid
    system, _ = ConversationParticipant.objects.get_or_create(name='system', defaults={'participant_type': 'system'})
    return Message.objects.create(id=uuid.uuid4(), sender=system, mood=mood, source_file=SOURCE,
                                  content={'type': kind, 'by': by, **details}, timestamp=int(time.time() * 1000))


# --- voices -----------------------------------------------------------------------

def voices(http=requests):
    """[{'name', 'voice_id', 'description', 'labels'}], ElevenLabs' list, cached an hour."""
    from django.core.cache import cache
    cached = cache.get('voice:voices')
    if cached is not None:
        return cached
    response = http.get(f'{API}/voices', headers=_headers(), timeout=30)
    refused = None
    if response.status_code in (401, 403):
        # Kept: ElevenLabs' own words for why (a permission, an IP allowlist...).
        refused = f'ElevenLabs answered {response.status_code} for the voice list: {_why(response)}'
        cache.set('voice:refused', refused, VOICES_FOR)
        # Its standard voices are listed to anyone, key or none: names still work.
        response = http.get(f'{API}/voices', timeout=30)
    if response.status_code != 200:
        raise VoiceError(refused or f'ElevenLabs answered {response.status_code} for the voice list: {_why(response)}')
    found = [{'name': v.get('name', ''), 'voice_id': v.get('voice_id', ''),
              'description': v.get('description') or '', 'labels': v.get('labels') or {},
              'preview_url': v.get('preview_url') or ''}  # a sample, free to play: choosing by ear
             for v in response.json().get('voices', [])]
    cache.set('voice:voices', found, VOICES_FOR)
    if not refused:
        cache.delete('voice:refused')
    return found


LIBRARY_PAGE = 20     # voices from ElevenLabs' library, asked at a time
LIBRARY_FOR = 3600    # seconds a search of it is kept


def search_voices(query, http=requests):
    """Voices to choose from for `query` (Justin, 23 Oct: "elevenlabs has like a zillion ... maybe autocomplete"):
    ours first -- those in the account, named or described so -- then ElevenLabs' library, which has thousands.
    [{'name', 'voice_id', 'description', 'preview_url', 'library', 'owner'}]; a library voice is added to the
    account when it's chosen (add_library_voice). Ours alone if the library can't be asked."""
    from django.core.cache import cache
    query = (query or '').strip()
    words = query.lower().split()
    try:
        ours = voices(http)
    except VoiceError:
        ours = []
    def about(v):
        return ' '.join([v['name'], v.get('description') or '', ' '.join(str(x) for x in (v.get('labels') or {}).values())]).lower()
    found = [{**{k: v.get(k, '') for k in ('name', 'voice_id', 'description', 'preview_url')}, 'library': False, 'owner': ''}
             for v in ours if all(w in about(v) for w in words)]
    if not query:
        return found
    have = {v['voice_id'] for v in ours}
    key = 'voice:library:' + hashlib.sha256(query.lower().encode()).hexdigest()[:24]
    library = cache.get(key)
    if library is None:
        try:
            response = http.get(f'{API}/shared-voices', headers=_headers(), timeout=20,
                                params={'search': query, 'page_size': LIBRARY_PAGE})
            listed = response.json().get('voices', []) if response.status_code == 200 else []
        except Exception:  # noqa: BLE001 -- the library away: ours will do
            listed = []
        library = []
        for v in listed:
            if not _VOICE_ID.match(str(v.get('voice_id') or '')) or not v.get('public_owner_id'):
                continue
            said = ', '.join(str(v.get(k)) for k in ('gender', 'age', 'accent', 'use_case') if v.get(k))
            library.append({'name': str(v.get('name') or '')[:80], 'voice_id': v['voice_id'],
                            'description': (said + (' -- ' if said and v.get('description') else '')
                                            + str(v.get('description') or ''))[:200],
                            'preview_url': str(v.get('preview_url') or ''), 'library': True,
                            'owner': str(v['public_owner_id'])})
            if library[-1]['preview_url']:  # its sample, if it's asked for (views_auth.api_voice_sample)
                cache.set(f'voice:library-sample:{v["voice_id"]}', library[-1]['preview_url'], 86400)
        cache.set(key, library, LIBRARY_FOR)
    return found + [v for v in library if v['voice_id'] not in have]


def add_library_voice(owner, voice_id, name, http=requests):
    """Add a voice from ElevenLabs' library to the account -- the only way the API will speak in it -- and
    return its id there. VoiceError if it can't be (a plan's voice slots full, say)."""
    from django.core.cache import cache
    response = http.post(f'{API}/voices/add/{owner}/{voice_id}', headers=_headers(), timeout=30,
                         json={'new_name': (name or voice_id)[:100]})
    if response.status_code != 200:
        raise VoiceError(f'ElevenLabs answered {response.status_code} adding that voice: {_why(response)}')
    cache.delete('voice:voices')  # it's ours now: listed with the rest
    return str(response.json().get('voice_id') or voice_id)


def voice_id_for(name, http=requests):
    """The voice called `name` (or with that id); else the house voice (the
    'voice' knob); else the first there is.

    A voice given by its id is used as it is, list or no list. A key that may
    not read the list (403) still speaks: named voices it can't resolve fall
    back to the house voice's id, or George."""
    from conversations.services import settings as knobs
    house = (knobs.global_value('voice') or '').strip()
    if _VOICE_ID.match((name or '').strip()):
        return name.strip()
    try:
        listed = voices(http)
    except VoiceError as e:
        if 'answered 401' in str(e) or 'answered 403' in str(e):
            return house if _VOICE_ID.match(house) else FALLBACK_VOICE_ID
        raise
    if not listed:
        return house if _VOICE_ID.match(house) else FALLBACK_VOICE_ID
    for wanted in (name, house):
        wanted = (wanted or '').strip().lower()
        for v in listed if wanted else ():
            if wanted in (v['name'].lower(), v['voice_id'].lower()) or v['name'].lower().startswith(wanted + ' '):
                return v['voice_id']
    return listed[0]['voice_id']


# --- who speaks in which voice ------------------------------------------------------

NARRATOR = 'narrator'  # says who speaks next, and who's thinking: in a voice of its own ('narrator_voice')
HOUSE_SPEAKER = 'magent'  # reads in the house voice, unless it has chosen another


def chosen_voices():
    """{name: voice (an id, or a name)}: each speaker's voice, chosen or given (the
    'speaker_voice' setting), and the narrator's ('narrator_voice')."""
    from conversations.models import Setting
    from conversations.services import settings as knobs
    rows = Setting.objects.filter(key='speaker_voice', mood=None, emergent__isnull=False)
    chosen = {agent: row.value for (_, agent, _), row in knobs.latest(rows).items() if row.value}
    if knobs.global_value('narrator_voice'):
        chosen[NARRATOR] = knobs.global_value('narrator_voice')
    return chosen


def voice_of(name, http=requests):
    """The voice id `name`'s messages are read in.

    Theirs, if chosen (or given before). The narrator's is the house voice.
    Anyone else is given one the first time they're read -- one nobody else
    has, if there's one left -- and it's kept as their setting, so they
    sound the same tomorrow and can change it."""
    from conversations.models import ThinkingEntity
    from conversations.services import settings as knobs
    chosen = chosen_voices()
    if chosen.get(name):
        return voice_id_for(chosen[name], http)
    house = voice_id_for('', http)
    if name == HOUSE_SPEAKER:
        return house
    try:
        listed = [v['voice_id'] for v in voices(http) if v.get('voice_id')]
    except VoiceError:
        return house  # no list to choose from: the house voice, and nothing kept
    taken = {house} | {voice_id_for(v, http) for v in chosen.values()}
    free = sorted(set(listed) - taken) or sorted(set(listed) - {house})
    if not free:
        return house
    pick = free[int(hashlib.sha256(name.encode()).hexdigest(), 16) % len(free)]
    if name == NARRATOR:
        knobs.change('narrator_voice', pick, note='given at its first word')
        return pick
    entity = ThinkingEntity.objects.filter(name=name).first()
    if entity is not None:
        knobs.change('speaker_voice', pick, agent=entity, note='given at their first reading aloud')
    return pick


def spoken_name(name):
    return (name or 'someone')[:1].upper() + (name or 'someone')[1:]


def said_mood(slug):
    """A Mood as it's said: #magenta-interface is "pound magenta interface"; #interfaces.threads, "pound interfaces dot threads"."""
    return 'pound ' + (slug or '').replace('.', ' dot ').replace('-', ' ').replace('_', ' ')


def _where(mood):
    """The Mood, said first: "Pound general. "."""
    return said_mood(mood.slug)[:1].upper() + said_mood(mood.slug)[1:] + '. '


def intro(message, by, where=False, http=requests):
    """The URL of the narrator saying who speaks next -- and, with `where`, in
    which Mood, first ("Pound general. Justin says:"); for an agent, how it was woken: "Magent, with
    tools, says:" or "Re, looking only, says:" (Justin, 22 Oct), by the wake before it in its session
    (mood_view.turn_tools) -- nothing said of it when there's none, as for a terminal's turn.
    Made once per wording, and kept."""
    from conversations.models import ThinkingEntity
    from .mood_view import turn_tools
    how = ''
    if ThinkingEntity.objects.filter(name=message.sender_id, is_biological_human=False).exists():
        how = {'full': ', with tools,', 'look': ', looking only,'}.get(turn_tools([message]).get(str(message.id)), '')
    script = (_where(message.mood) if where else '') + f'{spoken_name(message.sender_id)}{how} says:'
    return _spoken(message.mood, by, voice_of(NARRATOR, http), {'text': script, 'model_id': TTS_MODEL}, script,
                   http, intro=message.sender_id)


def narrate_thinking(mood, agent, by, where=False, still=None, waiting='', waiting_to='', http=requests, tools=''):
    """The URL of the narrator saying `agent` has started work ("Magent is
    thinking." -- with `where`, the Mood first: "Pound magenta interface. ..."). With `still`, (blocks, steps):
    that it's still at it, a minute or more on, and how far (Justin, 22 Oct: "are they still thinking?"), in
    blocks since it began (Justin, 17 Nov).
    Made once per wording, and kept."""
    # With its tools, or only looking (`tools`: 'full' or 'look', as its wake said; Justin, #ramp, 11 Dec 2026).
    kit = {'full': ', with tools', 'look': ', look-only'}.get(tools, '')
    if still:
        blocks, steps = still
        how = [f"{blocks} block{'s' if blocks != 1 else ''} in"]
        if steps:
            how.append(f"{steps} step{'s' if steps != 1 else ''} so far")
        script = (_where(mood) if where else '') + f"{spoken_name(agent)} is still thinking{kit}: {', '.join(how)}."
    elif waiting:  # waiting for another agent asked too: said as thinking is (Justin, 24 Oct)
        names = [spoken_name(n.strip()) for n in waiting.split(',') if n.strip()]
        who = names[0] if len(names) == 1 else ', '.join(names[:-1]) + ' and ' + names[-1]
        script = (_where(mood) if where else '') + f'{spoken_name(agent)} is waiting for {who}' + (
            f' to {waiting_to.rstrip(".")}.' if waiting_to else '.')
    else:
        script = (_where(mood) if where else '') + f'{spoken_name(agent)} is thinking{kit}.'
    return _spoken(mood, by, voice_of(NARRATOR, http), {'text': script, 'model_id': TTS_MODEL}, script,
                   http, narrated='thinking', agent=agent)


def narrate_switch(mood, by, found=True, already=False, listeners=(), http=requests):
    """The URL of the narrator saying where someone is, having asked by voice to go there ("Now in pound
    jams.") -- already there, or the name not caught, where they still are -- and who else is listening
    there ("Skyler is listening too."). Made once per wording, and kept."""
    where = said_mood(mood.slug)
    script = (f'Already in {where}.' if already else f'Now in {where}.' if found
              else f"I didn't catch which Mood. Still in {where}.")
    names = [spoken_name(n) for n in listeners]
    if names:
        who = names[0] if len(names) == 1 else ', '.join(names[:-1]) + ' and ' + names[-1]
        script += f" {who} {'is' if len(names) == 1 else 'are'} listening too."
    return _spoken(mood, by, voice_of(NARRATOR, http), {'text': script, 'model_id': TTS_MODEL}, script,
                   http, narrated='switch')


def narrate_read(mood, by, back, only, found=True, http=requests, blocks=None, quiet=False):
    """The URL of the narrator saying where reading aloud starts, asked by voice ("Reading from two messages
    back in pound general, then every Mood."; "Reading every Mood from 300 blocks back."), or that the Mood
    wasn't caught. `quiet`: nothing's been said there since. Made once per wording, and kept."""
    where = said_mood(mood.slug)
    if not found:
        script = f"I didn't catch which Mood to read. Still in {where}."
    elif blocks:
        script = (f"Reading {where} from {blocks:,} blocks back, only there." if only
                  else f"Reading every Mood from {blocks:,} blocks back.")
        if quiet:
            script += " Nothing said since; reading as it comes."
    else:
        words = {1: 'the last message', 2: 'two messages back', 3: 'three messages back'}
        start = words.get(back, f'{back} messages back')
        script = f"Reading from {start} in {where}" + (', only there.' if only else ', then every Mood.')
    return _spoken(mood, by, voice_of(NARRATOR, http), {'text': script, 'model_id': TTS_MODEL}, script,
                   http, narrated='read')


def narrate_status(mood, by, http=requests):
    """The URL of the narrator saying who's at work in every Mood, or that no emergents are awake
    (services/voice_status.py; voice mode's status pill). Made once per wording, and kept."""
    from .voice_status import script as status_script
    script = status_script()
    return _spoken(mood, by, voice_of(NARRATOR, http), {'text': script, 'model_id': TTS_MODEL}, script,
                   http, narrated='status'), script


def narrate_from(mood, by, sender, where_slug=None, blocks=None, http=requests):
    """The URL of the narrator saying whose last message comes next, where, and how long ago ("The last from
    Skyler, in pound ramp, 40 blocks back."), or that it wasn't caught (sender None) or there's none
    (where_slug None). Made once per wording, and kept."""
    if not sender:
        script = "I didn't catch whose."
    elif not where_slug:
        script = f"Nothing from {spoken_name(sender)} yet."
    else:
        ago = '' if blocks is None else f", {blocks:,} block{'s' if blocks != 1 else ''} back"
        script = f"The last from {spoken_name(sender)}, in {said_mood(where_slug)}{ago}."
    return _spoken(mood, by, voice_of(NARRATOR, http), {'text': script, 'model_id': TTS_MODEL}, script,
                   http, narrated='from')


def narrate_clip(mood, by, name, http=requests):
    """The narrator saying a clip was posted ("Posted huh.") -- for when its sound can't be played -- or that
    no clip was caught. Made once per wording, and kept."""
    script = f"Posted {name.replace('-', ' ')}." if name else "I didn't catch which clip."
    return _spoken(mood, by, voice_of(NARRATOR, http), {'text': script, 'model_id': TTS_MODEL}, script,
                   http, narrated='clip')


DEPLOY_SAID = {'finished': '{server} redeployed{who}.', 'failed': "{server}'s redeploy failed{who}."}


def narrate_deploy(row, mood, by, http=requests):
    """The URL of the narrator saying a server's redeploy is done ("Maybelle
    redeployed, by Justin.") or failed, from its deploy row (services/servers.py).
    None for a redeploy only started. Made once per wording, and kept."""
    from conversations.services.wiki_auth import local_name_for
    c = row.content if isinstance(row.content, dict) else {}
    if c.get('state') not in DEPLOY_SAID:
        return None
    who = f", by {spoken_name(local_name_for(c['by']))}" if c.get('by') else ''
    script = DEPLOY_SAID[c['state']].format(server=spoken_name(c.get('server') or 'a server'), who=who)
    return _spoken(mood, by, voice_of(NARRATOR, http), {'text': script, 'model_id': TTS_MODEL}, script,
                   http, narrated='deploy', server=c.get('server'))


def merge_words(order):
    """What the narrator says of a merge githouse carried out (a MergeOrder): who pressed it, whose branch and its
    name, read whole, and the repository -- "Merged by Justin: magent's road chimes, in magenta." No Mood: "I guess
    that might be TMI" (Justin, #ramp, 12 Dec 2026, 02:19Z, asking for merges said aloud in voice mode). A close
    is said the same way, with its reason: "Closed by Justin: magent's road chimes, in magenta: superseded."."""
    from conversations.services.wiki_auth import local_name_for
    from . import merge_orders
    raw = order.pressed or order.by or ''
    who = f' by {spoken_name(local_name_for(raw))}' if raw else ''
    try:
        fields = merge_orders.parse(order.order)
    except merge_orders.Invalid:
        fields = {'kind': 'merge', 'into': merge_orders.DEPLOYS_FROM.get(order.repo, 'main')}
    if fields['kind'] == 'merge' and fields['into'] in merge_orders.PROMOTES.get(order.branch, ()):
        return f'Promoted{who}: {order.repo}, {fields["into"]} up to production.'
    owner, _, topic = order.branch.partition('/')
    named = (f"{spoken_name(owner)}'s {topic.replace('/', ' slash ').replace('-', ' ')}" if topic
             else order.branch.replace('-', ' '))
    if fields['kind'] == 'close':  # the merge sheet's Close (Justin, #ramp, 18 Dec 2026): who, whose, and why
        reason = fields['reason'].strip().rstrip('.')
        return f'Closed{who}: {named}, in {order.repo}: {reason}.'
    return f'Merged{who}: {named}, in {order.repo}.'


def narrate_merge(order, mood, by, http=requests):
    """The URL of the narrator saying a merge is done (merge_words), for reading aloud as a redeploy's is. Made
    once per wording, and kept."""
    script = merge_words(order)
    return _spoken(mood, by, voice_of(NARRATOR, http), {'text': script, 'model_id': TTS_MODEL}, script,
                   http, narrated='merge', repo=order.repo)


# --- reading a message aloud --------------------------------------------------------

def script_for(text, part=0):
    """(what to say, voice name, settings) for a message's text: its `part`th
    voice block, or, with none, the message as written."""
    from .handoff import split as split_handoffs
    from .mood_view import trailing_asks
    rest, directions = split_voices(text)
    rest, _ = split_handoffs(rest)  # what went to another Mood isn't read out here
    if directions:
        direction = directions[min(max(part, 0), len(directions) - 1)]
        if direction['script']:
            return direction['script'][:MAX_SCRIPT_CHARS], direction['voice'], direction['settings']
    # Its asks (<merge to="..."/>), as the page shows them: "requested a merge for ...", the narrator's. Read as a
    # tag, ElevenLabs said none of it but its words were counted, so the page took the piece for a fast one and
    # slowed it (Justin, 9 Nov: "the message after that read slowly"; heard at 0.92x, its pace taken as 240).
    rest, asks = trailing_asks(rest)
    said = _TAG.sub(' ', rest)  # any other, mid-message: not read
    for ask in asks:
        reason = re.sub(r'(\w)#(\d+)', r'\1 number \2', ask['reason'])  # magenta#455: "magenta number 455"
        said += f"\n\n{ASIDE_OPEN}{plain(reason)}{ASIDE_CLOSE}"
    # A clip played in it ('/clips huh <link>' on a line of its own) is heard, not read as "slash clips huh, a link
    # to yarn.co": a piece of its own that is the clip's sound (speak_piece; Justin, 10 Dec 2026, clips by voice).
    out = []
    for i, chunk in enumerate(_CLIP_LINE.split(said)):
        if i % 3 == 0:
            out.append(plain(chunk, asides=True))
        elif i % 3 == 1:
            name = chunk
        else:
            out.append(f'{CLIP_OPEN}{name} {chunk}{CLIP_CLOSE}')
    return '\n\n'.join(p for p in out if p)[:MAX_SCRIPT_CHARS], '', {}


CLIP_OPEN, CLIP_CLOSE = '⟪clip ', '⟫'
_CLIP_LINE = re.compile(r'^[ \t]*(?:/clips|/yarn|🎬) ([a-z0-9][a-z0-9_-]{0,79}) '
                        r'(https://www\.yarn\.co/yarn-clip/[0-9a-f-]{36}|https?://[a-z0-9.-]+(?::\d+)?/clips/[0-9a-f-]{36}/?)[ \t]*$',
                        re.M)


def clip_piece(piece):
    """(name, link) if `piece` is a clip to be heard (script_for), else None."""
    if piece.startswith(CLIP_OPEN) and piece.endswith(CLIP_CLOSE):
        name, _, link = piece[len(CLIP_OPEN):-len(CLIP_CLOSE)].partition(' ')
        return name, link
    return None


def _cut(text, limit):
    """(the start of `text`, up to `limit` characters, ending where a sentence does; the rest)."""
    if len(text) <= limit:
        return text, ''
    window = text[:limit]
    ends = [m.end() for m in re.finditer(r'[.!?…][\'")\]]*\s', window)]
    if ends and ends[-1] > limit // 3:
        at = ends[-1]
    else:  # no sentence ends early enough: at a word
        at = window.rfind(' ') if window.rfind(' ') > limit // 3 else limit
    return text[:at].strip(), text[at:].strip()


def _first_sentences(text, least, most):
    """(the fewest whole sentences of `text` at least `least` characters long, even past `most` if one sentence
    is; the rest). With no sentence ending there, as _cut would."""
    for m in re.finditer(r'[.!?…][\'")\]]*(?=\s|$)', text):
        if m.end() >= max(least, 1):
            return text[:m.end()].strip(), text[m.end():].strip()
    return _cut(text, most)


def pieces(script):
    """`script` in the pieces it's read in, paragraphs kept together where they fit:
    a short first one of whole sentences, to start at once (FIRST_PIECE_MIN to FIRST_PIECE_CHARS); then each
    twice the one before (NEXT_PIECE_MIN at least), up to PIECE_CHARS, made while the one before it plays.
    A paragraph too long for its piece is cut where a sentence ends."""
    paragraphs = [p.strip() for p in re.split(r'\n\s*\n', script or '') if p.strip()]
    out, current = [], ''

    def limit():
        if not out:
            return FIRST_PIECE_CHARS
        return min(PIECE_CHARS, max(NEXT_PIECE_MIN, 2 * len(out[-1])))
    while paragraphs:
        paragraph = paragraphs.pop(0)
        if clip_piece(paragraph):  # a clip: heard as itself, between what's read either side
            if current:
                out.append(current)
                current = ''
            out.append(paragraph)
            continue
        if not out:
            # The first piece: the fewest whole sentences that make it FIRST_PIECE_MIN long, gathered across short
            # paragraphs ("Shipped." alone is too short to cover the making of the next), never a sentence cut.
            head, rest = _first_sentences(paragraph, FIRST_PIECE_MIN - (len(current) + 2 if current else 0), FIRST_PIECE_CHARS)
            joined = f'{current}\n\n{head}' if current else head
            if len(joined) >= FIRST_PIECE_MIN or rest:
                out.append(joined)
                current = ''
                if rest:
                    paragraphs.insert(0, rest)
            else:
                current = joined
            continue
        joined = f'{current}\n\n{paragraph}' if current else paragraph
        if len(joined) <= limit():
            current = joined
            continue
        if current:
            out.append(current)  # what's gathered is a piece; this paragraph starts the next
            current = ''
            paragraphs.insert(0, paragraph)
            continue
        # Too long for what's left of this piece: as much of it as fits, at a sentence.
        room = limit() - (len(current) + 2 if current else 0)
        head, rest = _cut(paragraph, room)
        out.append(f'{current}\n\n{head}' if current else head)
        current = ''
        if rest:
            paragraphs.insert(0, rest)
    if current:
        out.append(current)
    return [p for piece in out for p in _with_asides(piece)]


def _with_asides(piece):
    """A piece, its asides each a piece of their own (the narrator's: aside()); what's between them that has no
    words to say -- a comma, a full stop -- goes. Asides side by side are one."""
    if clip_piece(piece):
        return [piece]
    out = []
    for i, chunk in enumerate(_ASIDE.split(piece)):
        if i % 2:
            if out and aside(out[-1]):
                out[-1] = out[-1][:-1] + ', ' + chunk + ASIDE_CLOSE
            else:
                out.append(ASIDE_OPEN + chunk + ASIDE_CLOSE)
        elif re.search(r'\w', chunk):  # an aside a cut split in two (_cut) is read as their words, unmarked
            out.append(re.sub(r'^[\s,;:.]+', '', chunk.replace(ASIDE_OPEN, '').replace(ASIDE_CLOSE, '')).strip())
    return out


def aside(piece):
    """True if `piece` is an aside, said by the narrator."""
    return piece.startswith(ASIDE_OPEN) and piece.endswith(ASIDE_CLOSE)


def speak(message, by, http=requests, part=0, piece=0):
    """The URL of `message` (its `part`th voice block) read aloud -- its `piece`th
    piece (speak_piece). VoiceError if it can't be."""
    return speak_piece(message, by, http=http, part=part, piece=piece)['url']


def _clip_sound(link):
    """The URL here of a clip's video (its sound is what's heard), fetched from Yarn now if it isn't kept yet;
    None if it can't be had."""
    from .mood_view import own_clip, yarn_clip
    from . import yarn_kept
    yarn, own = yarn_clip(link), own_clip(link)
    try:
        if yarn:
            return yarn_kept.kept(yarn) or yarn_kept.keep(yarn)
        if own:
            return yarn_kept.kept(own)
    except Exception:
        return None
    return None


def _whose(name):
    """'person' or 'agent': whose words a clip says, for the speed it's heard at."""
    from conversations.models import ThinkingEntity
    return 'agent' if ThinkingEntity.objects.filter(name=name, is_biological_human=False).exists() else 'person'


# A tag the voice performs rather than says ([sighs], [whispers]): a script of nothing else says nothing.
AUDIO_TAG = re.compile(r'\[[^\]\n]*\]')


NOTHING_TO_SAY = 'nothing in that message to read aloud'


def has_words(message, part=0):
    """Whether `message` (its `part`th voice block) has anything to say aloud. A picture alone, or words
    only inside [brackets], has none: asked for, the narrator said "Magent, with tools, says:" and then
    nothing, again on every retry (Justin, 8 Nov)."""
    from conversations.services.mood_view import prose
    script, _, _ = script_for(prose(message.content), part)
    return any(AUDIO_TAG.sub('', p).strip() for p in pieces(script))


def speak_piece(message, by, http=requests, part=0, piece=0):
    """{'url', 'pieces'}: the `piece`th piece of `message` read aloud, and how many
    there are. Made once and kept; made knowing the pieces before it, if they
    were made lately. VoiceError if it can't be."""
    from conversations.services.mood_view import prose
    script, voice_name, voice_settings = script_for(prose(message.content), part)
    parts = pieces(script)
    if not any(AUDIO_TAG.sub('', p).strip() for p in parts):
        raise VoiceError(NOTHING_TO_SAY, status=400)
    piece = min(max(piece, 0), len(parts) - 1)
    clip = clip_piece(parts[piece])
    if clip:  # a clip played in it: its own sound, kept here (services/yarn_kept), or else the narrator naming it
        url = _clip_sound(clip[1])
        if url:
            return {'url': url, 'pieces': len(parts)}
        words = f'a clip: {clip[0].replace("-", " ")}'
        return {'url': _spoken(message.mood, by, voice_of(NARRATOR, http), {'text': words, 'model_id': TTS_MODEL},
                               words, http, message=str(message.id), piece=piece, narrated='aside'),
                'pieces': len(parts)}
    # A voice its writer named; else the writer's own.
    voice_id = voice_id_for(voice_name, http) if voice_name else voice_of(message.sender_id, http)

    def body_for(text):
        body = {'text': text, 'model_id': TTS_MODEL}
        if voice_settings:
            names = {'similarity': 'similarity_boost'}
            body['voice_settings'] = {names.get(k, k): v for k, v in voice_settings.items()}
        return body
    if aside(parts[piece]):  # "a hash", "a link to github.com": the narrator's, as an intro is (Justin, 9 Nov)
        words = unmarked(parts[piece])
        url = _spoken(message.mood, by, voice_of(NARRATOR, http), {'text': words, 'model_id': TTS_MODEL}, words,
                      http, message=str(message.id), piece=piece, narrated='aside')
        return {'url': url, 'pieces': len(parts)}
    theirs = [text for text in parts[:piece] if not aside(text) and not clip_piece(text)][-3:]  # stitched onto their own voice's pieces
    before = [_request_id(_key(voice_id, _said(body_for(text)))) for text in theirs]
    stitch = {'previous_request_ids': [r for r in before if r]} if any(before) else {}
    url = _spoken(message.mood, by, voice_id, body_for(parts[piece]), parts[piece], http, extra=stitch,
                  who=_whose(message.sender_id), message=str(message.id), **({'piece': piece} if piece else {}))
    return {'url': url, 'pieces': len(parts)}


def _key(voice_id, body):
    return hashlib.sha256(json.dumps([voice_id, body], sort_keys=True).encode()).hexdigest()


def _request_id(key):
    """ElevenLabs' id for the making of what `key` names, if it was made lately enough to stitch onto."""
    from datetime import timedelta
    from django.utils import timezone
    from conversations.models import Message
    row = (Message.objects.filter(source_file=SOURCE, content__type='spoken', content__key=key,
                                  created_at__gte=timezone.now() - timedelta(seconds=STITCH_WITHIN))
           .order_by('-created_at').values_list('content', flat=True).first())
    return (row or {}).get('request_id') or None


def _said(body):
    """`body` with its words as the voice should say them (Magenta:Voice's Said as: services/voice_words.py)."""
    from .voice_words import said
    text = body.get('text') or ''
    return {**body, 'text': said(text)} if text else body


def _spoken(mood, by, voice_id, body, script, http, extra=None, who='agent', **details):
    """The URL of `body` spoken in `voice_id`: the kept one if it's been made, else made now (sent with
    `extra` too: what it's stitched onto, not part of what it is). Its fragment says how many words it
    says, counted by syllables (syllables.words), whose they are (`who`: 'agent', the narrator's too, or
    'person'), and the voice's own pace, once known (`own`): the page plays each clip at the listener's own
    words a minute for one or the other, whatever the voice's own pace (Justin, 22 Oct). A fragment never
    reaches the server, so the file and its caching are the same."""
    said = _said(body)
    url = _spoken_file(mood, by, voice_id, said, script, http, extra, **details)
    own = own_pace(voice_id)
    return (f"{url}#words={syllables.words(said.get('text')):g}&who={'person' if who == 'person' else 'agent'}"
            + (f'&own={own}' if own else ''))


OWN_FROM, OWN_LEAST, OWN_WORDS = 30, 4, 12   # its newest clips, the fewest that say, and a clip long enough to


def own_pace(voice_id):
    """How fast a voice reads, in words a minute: the middle one of its latest clips; None till a few are made.

    One pace for the voice, not one for each clip: measured in syllables and pauses, a voice keeps within 5 to 7%
    of itself from clip to clip, about what the count itself is out by. Each piece of a message brought to
    the listener's pace by its own word count went from 0.81 to 1.35 times in one message, and that was the
    variation heard (Justin, #interfaces, 24 Dec 2026)."""
    from django.core.cache import cache
    from conversations.models import Message
    kept = cache.get(f'voice:own:{voice_id}')
    if kept:
        return kept
    rows = (Message.objects.filter(source_file=SOURCE, content__type='spoken', content__voice=voice_id,
                                   content__words__gte=OWN_WORDS)
            .order_by('-created_at').values_list('content', flat=True)[:OWN_FROM])
    paces = [row['words'] * 60 / (row['seconds'] - 0.35) for row in rows if (row.get('seconds') or 0) > 2]  # its ends' quiet
    if len(paces) < OWN_LEAST:
        return None
    own = round(min(260, max(90, statistics.median(paces))))
    cache.set(f'voice:own:{voice_id}', own, 3600)
    return own


def _spoken_file(mood, by, voice_id, body, script, http, extra=None, **details):
    from conversations.models import Media, Message
    key = _key(voice_id, body)

    def made():
        done = (Message.objects.filter(source_file=SOURCE, content__type='spoken', content__key=key)
                .values_list('content', flat=True).first())
        if done and Media.objects.filter(sha256=done.get('media')).exists():
            return Media.objects.get(sha256=done['media']).url
        return None
    if made():
        return made()
    # One making at a time per message and voice: a second press (or another
    # person's) while it's being made waits for that one, never pays twice.
    from django.core.cache import cache
    if not cache.add(f'voice:making:{key}', 1, 120):
        for _ in range(110):
            time.sleep(1)
            if made():
                return made()
            if cache.get(f'voice:making:{key}') is None:
                break
        raise VoiceError('it is still being read aloud for someone else; try again in a moment', status=409)
    try:
        return made() or _make(mood, by, key, voice_id, {**body, **(extra or {})}, script, http, details)
    finally:
        cache.delete(f'voice:making:{key}')


# Speech is made at 64 kbps, half what it was (mp3_44100_128 until 12 Dec 2026): a listener at 1.3x on the road
# needed about 170 kbps just to keep up, and the first piece of a reading waited on its download (Justin, #ramp,
# 12 Dec 2026). Half what each spoken word adds to the database too. Kept files stay as they were made; a clip's
# key doesn't name its format, so a line once made at 128 is still that file.
OUTPUT_FORMAT = 'mp3_44100_64'
BYTES_A_SECOND = 64000 // 8


def _make(mood, by, key, voice_id, body, script, http, details):
    from conversations.services import media as media_store
    usd = round(len(script) / 1000 * TTS_USD_PER_KCHAR, 4)
    check_budget(usd)
    def ask(body):
        return http.post(f'{API}/text-to-speech/{voice_id}', params={'output_format': OUTPUT_FORMAT},
                         headers=_headers(), json=body, timeout=110)
    asked_at = time.monotonic()
    response = ask(body)
    speed = (body.get('voice_settings') or {}).get('speed')
    if response.status_code in (400, 422) and speed is not None:
        # A speed (a voice block's) the model won't take: never a reading lost to it. Asked without.
        logger.warning(f'ElevenLabs refused speed {speed}: {_why(response)}')
        body = {**body, 'voice_settings': {k: v for k, v in body['voice_settings'].items() if k != 'speed'}}
        if not body['voice_settings']:
            del body['voice_settings']
        speed, response = None, ask(body)
    if response.status_code != 200:
        raise VoiceError(f'ElevenLabs answered {response.status_code}: {_why(response)}')
    stored = media_store.store(response.content, audio=True)
    if stored is None:
        raise VoiceError('ElevenLabs sent back something that is not audio')
    request_id = (getattr(response, 'headers', None) or {}).get('request-id')
    # How long it runs (OUTPUT_FORMAT's bytes a second) and any speed it was asked at: a voice's pace, read
    # from the record. (Eleven v4 takes a speed and ignores it -- 23 Oct, the same words at 0.8, 1.0 and 1.2
    # ran within 1% -- so a Mood's speed is gone; each listener's words a minute, in the browser, is the pace.)
    # took: how long ElevenLabs was making it, in seconds -- what a listener waits for, the first time a line's said.
    record(mood, 'spoken', by, **details, key=key, media=stored.sha256, voice=voice_id, chars=len(script), usd=usd,
           words=syllables.words(body.get('text')),
           seconds=round(len(response.content) / BYTES_A_SECOND, 2), took=round(time.monotonic() - asked_at, 2), **({'speed': speed} if speed is not None else {}),
           **({'request_id': request_id} if request_id else {}))
    return stored.url


# --- a memo, transcribed --------------------------------------------------------------

def keyterms():
    from conversations.models import Mood, ThinkingEntity
    names = list(ThinkingEntity.objects.values_list('name', flat=True))
    agents = ThinkingEntity.objects.filter(is_biological_human=False).values_list('name', flat=True)
    names += [f'{colour} {kind}' for colour in COLOURS for agent in agents if colour[:-1] == agent.lower()
              for kind in ('emergent', 'agent')]  # either, as people say it (emergent since 25 Oct)
    moods = [t for t in Mood.objects.values_list('title', flat=True) if t and len(t) <= 50]
    seen, out = set(), []
    from . import voice_aliases
    from .voice_words import words
    for term in words()['keyterms'] + voice_aliases.keyterms() + names + moods:
        if term and term.lower() not in seen and len(term) <= 50:
            seen.add(term.lower())
            out.append(term)
    return out[:1000]


def transcribe(media, mood, by, http=requests):
    """{'text', 'seconds', 'language'} for a stored memo; VoiceError if it can't be."""
    return hear(bytes(media.data), media.mime, mood, by, http=http, sha=media.sha256)


def hear(data, mime, mood, by, http=requests, sha='', budget_minutes=10):
    """{'text', 'seconds', 'language'} for some audio, kept or not (a memo; "go to jams", heard and let go).
    VoiceError if it can't be."""
    from conversations.models import Media
    check_budget(STT_USD_PER_HOUR * budget_minutes / 60)  # room for that long, at least
    ext = Media.EXTENSIONS.get(mime, 'webm')

    def ask(terms):
        form = {'model_id': STT_MODEL, 'tag_audio_events': 'true', **({'keyterms': terms} if terms else {})}
        return http.post(f'{API}/speech-to-text', headers=_headers(), timeout=110, data=form,
                         files={'file': (f'memo.{ext}', data, mime)})
    response = ask(keyterms())
    if response.status_code in (400, 422):  # the words it should expect, refused: ask plainly
        response = ask(None)
    if response.status_code != 200:
        raise VoiceError(f'ElevenLabs answered {response.status_code}: {_why(response)}')
    result = response.json()
    seconds = float(result.get('audio_duration_secs') or 0)
    usd = round(seconds / 3600 * STT_USD_PER_HOUR, 4)
    record(mood, 'transcribed', by, media=sha, seconds=seconds, usd=usd)
    return {'text': (result.get('text') or '').strip(), 'seconds': seconds,
            'language': result.get('language_code') or ''}


# --- a memo, heard while it's being sent -----------------------------------------------

HEARD_FOR = 86400       # seconds a memo's words are kept, waiting for it to be sent
HEARING_FOR = 300       # seconds one transcription may take before another may try
WAIT_TO_POST = 240      # seconds a sent memo waits for its words before going without
# 🎙 [voice memo · 0:12](...) as recorded here, or 🎙 [audio · take-3.mp3](...) as uploaded and asked to be heard.
_MEMO = re.compile(r'🎙 \[(?:voice memo|audio)[^\]]*\]\(/(?:moods|motions)/media/([0-9a-f]{64})\.[a-z0-9]+\)')


def _in_background(fn, *args):
    """Run fn(*args) in a thread of its own, with its own database connection. (Tests run it inline.)"""
    import threading

    def run():
        from django.db import connection
        try:
            fn(*args)
        finally:
            connection.close()
    threading.Thread(target=run, daemon=True).start()


def hear_later(media, mood, by, mentionable, aliases=None):
    """Start transcribing a memo now, in the background, so its words are in
    by the time it's sent. Once per recording. `mentionable`: the names a
    spoken name may become an @mention of (not agents', for a wiki sign-in)."""
    from django.core.cache import cache
    if cache.get(f'memo:heard:{media.sha256}') is not None or not cache.add(f'memo:hearing:{media.sha256}', 1, HEARING_FOR):
        return
    _in_background(_hear, media.sha256, mood.pk, by, sorted(mentionable), aliases or {})


def _hear(sha, mood_pk, by, mentionable, aliases):
    from django.core.cache import cache
    from conversations.models import Media, Mood
    try:
        heard = transcribe(Media.objects.get(sha256=sha), Mood.objects.get(pk=mood_pk), by)
        heard['text'] = spoken_mentions(heard['text'], set(mentionable), aliases)
    except VoiceError as e:
        heard = {'error': str(e)}
    except Exception:  # noqa: BLE001 -- whatever it was, the memo still goes, saying so
        heard = {'error': 'transcribing failed'}
    cache.set(f'memo:heard:{sha}', heard, HEARD_FOR)
    cache.delete(f'memo:hearing:{sha}')


def memo_in(text):
    """The sha of a memo in `text` still waiting for its words (one recorded
    here since hear_later), or None."""
    from django.core.cache import cache
    match = _MEMO.search(text or '')
    if not match:
        return None
    sha = match.group(1)
    heard = cache.get(f'memo:heard:{sha}')
    if heard is None and cache.get(f'memo:hearing:{sha}') is None:
        return None  # not one being heard: posted as written
    if heard and heard.get('text') and heard['text'] in text:
        return None  # its words are there already
    return sha


def heard(sha):
    """A memo's words, if they're in: {'text', ...} or {'error'}; None while still being heard."""
    from django.core.cache import cache
    return cache.get(f'memo:heard:{sha}')


def with_transcript(text, heard_as):
    """`text` with the memo's words after its link (or why there are none)."""
    match = _MEMO.search(text)
    words = (heard_as or {}).get('text') or f"(not transcribed: {(heard_as or {}).get('error') or 'no words heard'})"
    if (heard_as or {}).get('text'):
        # "Slash clip huh": the clip, where it was said (services/clips.spoken_clips; Justin, 10 Dec 2026).
        try:
            from .clips import spoken_clips
            words = spoken_clips(words)
        except Exception:
            pass
    rest = text[match.end():].lstrip('\n')
    return text[:match.end()] + '\n\n' + words + ('\n\n' + rest if rest else '')


def post_when_heard(sha, text, post):
    """In the background: wait for the memo's words (hearing it here if nobody
    is), then post(text with them)."""
    _in_background(_post_when_heard, sha, text, post)


def _post_when_heard(sha, text, post):
    from django.core.cache import cache
    for _ in range(WAIT_TO_POST):
        if heard(sha) is not None:
            break
        if cache.get(f'memo:hearing:{sha}') is None:
            break  # nobody's hearing it (a restart, an eviction): it goes without, saying so
        time.sleep(1)
    post(with_transcript(text, heard(sha) or {'error': 'it took too long'}))


# --- a memo heard again ------------------------------------------------------------

_NOT_HEARD = re.compile(r'\n\n\(not transcribed: [^\n]*\)')


def not_heard(text):
    """The sha of the memo in `text` whose words never came ("(not transcribed: ...)"), or None."""
    match = _MEMO.search(text or '')
    return match.group(1) if match and _NOT_HEARD.match(text, match.end()) else None


def untranscribed(text):
    """The sha of audio in `text` that has no words under it, or None (Justin, #interfaces, 28 Nov
    2026: "put it on all audio that hasn't yet been transcribed"). Two kinds have none: a memo whose
    words were asked for and refused ("(not transcribed: ...)"), and audio posted as it was, which is
    what an uploaded file is (api_memo?hear=no) unless its sender asked for words before sending.

    Audio posted with words beside it is left alone: a transcript is prose under the link, and so is
    anything its sender typed there, and nothing in the text tells one from the other. One link to a
    message, too -- the words go under the link they are of, and with two there is no saying which.
    """
    text = text or ''
    sha = not_heard(text)
    if sha:
        return sha
    found = _MEMO.findall(text)
    return found[0] if len(found) == 1 and not _MEMO.sub('', text).strip() else None


def hear_again(message, by, mentionable, aliases=None):
    """Audio posted without its words, transcribed in the background; when its words come they go
    under the link, in the place of the "(not transcribed: ...)" where there is one, as an edit by its
    author (services/retract.edit). An edit wakes nobody: a name said in it is an @mention on the
    page, but an agent it names isn't woken by it.

    For a memo whose words were refused (ElevenLabs out of credit: Justin, 20 Oct) and, since 28 Nov
    2026, for a file posted as it was (untranscribed): "I uploaded audio ... I don't see Write in its
    words" -- that button is under the box, and goes with the send."""
    from django.core.cache import cache
    from conversations.models import Media
    from .mood_view import prose
    sha = untranscribed(prose(message.content))
    if sha is None:
        raise VoiceError('this has no audio waiting for its words', status=400)
    if not Media.objects.filter(sha256=sha).exists():
        raise VoiceError('the recording itself is gone', status=404)
    if not cache.add(f'memo:again:{message.id}', 1, HEARING_FOR):
        raise VoiceError('it is being heard again already', status=409)
    cache.delete(f'memo:again-said:{message.id}')
    _in_background(_hear_again, str(message.id), sha, by, sorted(mentionable), aliases or {})


def _hear_again(message_id, sha, by, mentionable, aliases):
    from django.core.cache import cache
    from conversations.models import Media, Message
    from . import retract
    from .mood_view import prose
    try:
        message = Message.objects.get(id=message_id)
        heard = transcribe(Media.objects.get(sha256=sha), message.mood, by)
        words = spoken_mentions(heard['text'], set(mentionable), aliases)
        if not words:
            raise VoiceError('no words heard')
        text = prose(message.content)
        if untranscribed(text) != sha:
            raise VoiceError('the message changed meanwhile')
        if _NOT_HEARD.search(text):
            said_now = _NOT_HEARD.sub(lambda _: '\n\n' + words, text, count=1)
        else:                                   # posted as it was: the words go under its link
            at = _MEMO.search(text).end()
            said_now = text[:at] + '\n\n' + words + text[at:]
        retract.edit(message, said_now, by)
        said = {'done': True}
    except (VoiceError, retract.Refused) as e:
        said = {'error': str(e)}
    except Exception:  # noqa: BLE001 -- whatever it was, say so where it was asked
        said = {'error': 'transcribing failed'}
    cache.set(f'memo:again-said:{message_id}', said, HEARD_FOR)
    cache.delete(f'memo:again:{message_id}')


def heard_again(message_id):
    """How hearing a memo again went: {'working': True}, {'done': True}, {'error'}; None if never asked."""
    from django.core.cache import cache
    if cache.get(f'memo:again:{message_id}') is not None:
        return {'working': True}
    return cache.get(f'memo:again-said:{message_id}')


# --- a mention, spoken ------------------------------------------------------------

GREETINGS = r'(?:hey|hi|hello|ok|okay|yo)'
# How a transcription may write a name it heard (Magenta:Voice's Heard as): only ever read as that name
# where a name is plainly being said to someone.
# An agent is named for its colour less the last letter -- re(d), magent(a), blu(e) -- and "re" is hard to
# say so it's heard as meant: "the red agent" is said for it (Justin, 20 Oct). Any colour here works for
# whichever agent comes to be named that way.
COLOURS = ('red', 'orange', 'yellow', 'green', 'blue', 'purple', 'violet', 'magenta', 'cyan', 'teal', 'pink',
           'brown', 'black', 'white', 'gray', 'grey', 'gold', 'silver', 'indigo', 'amber', 'olive', 'maroon',
           'navy', 'crimson', 'scarlet', 'lime', 'rose', 'coral', 'lavender', 'turquoise', 'azure', 'ochre')


def spoken_mentions(text, mentionable, aliases=None):
    """A memo's words with its spoken addresses made @mentions, for the person
    to look over before sending: a name it opens with ("Magent, can you...",
    "Hey Justin ..."), and "at <name>" anywhere ("at skyler what do you think").

    `aliases`: {lowercased other name (a PickiPedia name): name here}."""
    names = {n.lower(): n.lower() for n in mentionable}
    names.update({k.lower(): v.lower() for k, v in (aliases or {}).items() if v.lower() in names})
    from . import voice_aliases
    from .voice_words import words
    for k, v in voice_aliases.aliases().items():
        if v.lower() in names and k.lower() not in names:
            names[k.lower()] = v.lower()
    names.update({k: v for k, v in words()['heard_as'].items() if v in names and k not in names})
    colour_stems = {c[:-1] for c in COLOURS}
    for k, v in list(names.items()):
        if k not in colour_stems:
            for variant in voice_aliases.initial_variants(k):
                names.setdefault(variant, v)
    if not names or not text:
        return text
    # "the red emergent" or "the red agent" (or without "the") is re: said by its colour. Then "at the red agent" is "at re", which
    # the rule below makes @re; "Red agent, ..." opens with its name, as a name said to someone does.
    by_colour = {colour: names[colour[:-1]] for colour in COLOURS if colour[:-1] in names}
    if by_colour:
        said = re.compile(rf'\b(?:the\s+)?({"|".join(by_colour)})\s+(?:emergent|agent)\b', re.I)
        text = said.sub(lambda m: by_colour[m.group(1).lower()], text)
    alternatives = '|'.join(re.escape(n) for n in sorted(names, key=len, reverse=True))
    name = rf'(?P<name>{alternatives})(?![\w@-])'

    def at(match):
        return '@' + names[match.group('name').lower()]
    # Opening: after a greeting, or followed by a comma, colon or the like.
    opening = re.compile(rf'^(?P<lead>\s*(?:{GREETINGS}[,!]?\s+)?){name}', re.I)
    found = opening.match(text)
    if found and (found.group('lead').strip() or re.match(r'\s*[,:!—–-]', text[found.end():])):
        text = text[:found.start('name')] + at(found) + text[found.end('name'):]
    return re.sub(rf'(?<![\w@])at\s+{name}', at, text, flags=re.I)


def _why(response):
    try:
        detail = response.json().get('detail')
    except ValueError:
        return response.text[:200]
    if isinstance(detail, dict):
        return str(detail.get('message') or detail.get('status') or detail)[:200]
    return str(detail)[:200]
