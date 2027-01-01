"""What is said in a dig, kept in a thread of #connectome.

Justin, #connectome, 31 Dec 2026, 22:29Z: "I think "dig together" needs a chat function - maybe each rabbithole gets a
thread in #connectome which gets activated when someone puts the first message there? And maybe if more than one
rabbithole happens to be on the same song (ie, they are crossing paths), everyone sees messages from both?"

Rabbithole's relay (rabbithole: server/together.py, on pickipedia-vps) carries what is said to those listening, live;
then it says it here (views_runner.api_dig_say), and this keeps it. Who said it is the PickiPedia account the relay
asked the wiki about, so a post here is a PickiPedia sign-in's post: it can mention people, and wakes no emergent.

And what is written in the thread, here, is said back to the relay, for whoever is in the dig (Justin, 1 Jan 2027, 18:17Z:
"messages in the thread need to go to the UI on rabbithole"): send_on, as the message is saved (signals.py).

One conversation, one thread. A dig's first message opens its thread. While digs cross, what any of them says goes in
whichever thread among them was opened first, so a hello and its answer stand together; once they part, each goes back
to its own.
"""

import logging
import random
import re
import threading
import time

import requests
from django.conf import settings
from django.db import transaction

logger = logging.getLogger(__name__)

PARENT = 'connectome'
MOST = 1000                    # characters in one message: a word over the music, not a letter
PER_MINUTE = 20
CLIENT = 'rabbithole/wiki'     # '/wiki': as a PickiPedia sign-in's post (mood_view.from_wiki_tier)
DIG = re.compile(r'^[a-z0-9]{6,40}$')      # the relay's name for a dig (together.py dig_of, key_of): no way into it
NOTE = '♪ '
TALKS = 600                    # seconds: a dig whose path crossed this one's talks in its thread, and hears it, this long
MOST_DIGS = 20                 # digs remembered of one thread
LONGEST = 700                  # characters of a message from here that are said over the music; the thread has the rest
TRIES = (0, 2, 10)             # seconds before each try at the relay, which is down for a moment while it is deployed
_TAG = re.compile(r'<(?:tools|merge|deploy|wait|take|react|silent)\b[^<>]*/>', re.I)       # an emergent's asks of the page

# A thread's name, two words of these and nothing of who or what (Justin, 1 Jan 2027, 18:05Z: "this naming scheme is too
# unwieldy - better to just have something random"; it was connectome.auntrhonda-digging-the-morning-of-the-bank-run).
# Who opened it, and over what, its description says.
HOW = ('barefoot', 'blue', 'briar', 'copper', 'crooked', 'dusty', 'early', 'foggy', 'gravel', 'hickory', 'high', 'hollow',
       'honey', 'laurel', 'lonesome', 'long', 'lost', 'midnight', 'mossy', 'muddy', 'old', 'quiet', 'rainy', 'ramblin',
       'rocky', 'rusty', 'salty', 'shady', 'silver', 'sleepy', 'sly', 'snowy', 'sorghum', 'sweet', 'tall', 'velvet',
       'wandering', 'wild', 'windy', 'woodsmoke')
WHAT = ('acorn', 'badger', 'barn', 'bramble', 'burrow', 'cabin', 'clover', 'creek', 'crow', 'fern', 'fiddle', 'firefly',
        'ford', 'gap', 'gourd', 'hare', 'heron', 'holler', 'kettle', 'lantern', 'meadow', 'mule', 'orchard', 'owl', 'pine',
        'porch', 'possum', 'quail', 'raven', 'ridge', 'root', 'shovel', 'sparrow', 'spring', 'stump', 'thistle', 'trout',
        'wagon', 'warren', 'willow')


class Refused(Exception):
    """Not kept; says why, and the HTTP status that goes with it."""

    def __init__(self, why, status=400):
        super().__init__(why)
        self.status = status


def _opened():
    from conversations.models import Message
    from conversations.services.mood_view import NEW_MOOD_SOURCE
    return Message.objects.filter(source_file=NEW_MOOD_SOURCE, content__type='created', content__dig__isnull=False)


def thread_of(digs):
    """The thread, among these digs', that was opened first; None where none has one."""
    row = _opened().filter(content__dig__in=list(digs)).select_related('mood').order_by('created_at').first()
    return row.mood if row else None


def digs_of(mood):
    """The digs that have talked in this thread, by the relay's names for them: {dig: when it last did}, the one that
    opened it always among them; {} where it is no dig's thread."""
    from conversations.models import Message
    from conversations.services.mood_view import NEW_MOOD_SOURCE
    content = (Message.objects.filter(mood=mood, source_file=NEW_MOOD_SOURCE, content__type='created', content__dig__isnull=False)
               .values_list('content', flat=True).first())
    return {content['dig']: 0, **(content.get('digs') or {})} if content else {}


def _talked(mood, dig):
    """This dig has talked in this thread just now. A minute is near enough, and most messages write nothing."""
    now, row = int(time.time()), _opened().filter(mood=mood).first()
    digs = {row.content['dig']: 0, **(row.content.get('digs') or {})}
    if now - digs.get(dig, 0) > 60:
        digs[dig] = now
        newest = sorted(digs, key=lambda d: (d == row.content['dig'], digs[d]), reverse=True)[:MOST_DIGS]
        row.content = {**row.content, 'digs': {d: digs[d] for d in newest}}
        row.save(update_fields=['content'])


def name_for(parent):
    """Two words nobody's thread there has."""
    from conversations.models import Mood
    for _ in range(50):
        name = f'{random.choice(HOW)} {random.choice(WHAT)}'
        if Mood.holder(name, thread_of=parent) is None:
            return name
    return name                                                       # make_mood numbers it


def _open(dig, wiki_name, song, by):
    """This dig's thread. Emergents there answer to their names only."""
    from conversations.models import Message, Mood, ThinkingEntity
    from conversations.services import settings as knobs
    from conversations.services.mood_view import NEW_MOOD_SOURCE
    from conversations.views_auth import make_mood
    parent = Mood.by_slug(PARENT)
    opened = f'{wiki_name}, over {song}' if song else wiki_name
    mood = make_mood(name_for(parent), f'What was said in a dig, over the music, and what is written here is heard there. Opened by {opened}.',
                     parent, False, by)
    for row in (Message.objects.get(mood=mood, source_file=NEW_MOOD_SOURCE, content__type='created'),
                Message.objects.get(mood=parent, source_file=NEW_MOOD_SOURCE, content__type='thread', content__to_mood=mood.slug)):
        row.content = {**row.content, 'dig': dig}
        row.save(update_fields=['content'])
    for agent in ThinkingEntity.objects.filter(is_biological_human=False):
        knobs.change('listening', {'mode': 'mentions', 'until': None}, mood=mood, agent=agent, by=by,
                     note='a dig’s thread: people talking over the music')
    return mood


def _song_there(mood):
    """The song the newest message of the thread that names one was said over. Looked for among its last hundred:
    further back than that, it can be said again."""
    from conversations.models import Message
    for said in (Message.objects.filter(mood=mood, client_version=CLIENT).order_by('-created_at')
                 .values_list('content', flat=True)[:100]):
        last = str(said).splitlines()[-1:]
        if last and last[0].startswith(NOTE):
            return last[0][len(NOTE):]
    return None


def keep(id, dig, wiki_name, text, song='', crossing=()):
    """One message, kept: (the Message, its thread). `id`: the relay's, a UUID, so one it sends twice is kept once.
    `song`: what was on, written under the first message said over it. `crossing`: the other digs that heard it."""
    from datetime import timedelta
    from django.utils import timezone
    from conversations.models import Message, Mood
    from conversations.services import settings as knobs, wiki_auth
    from conversations.services.redaction import redact
    from conversations.views_auth import WEB_SOURCE
    text = text.replace('\x00', '').strip()
    song = ' '.join(song.split())[:120]
    if not text:
        raise Refused('nothing to say')
    if len(text) > MOST:
        raise Refused(f'longer than {MOST} characters')
    try:
        entity = wiki_auth.entity_for(wiki_name)
    except wiki_auth.SignInRefused as e:
        raise Refused(str(e), 403)
    if knobs.banned(entity.name):
        raise Refused('barred here; ask an admin', 403)
    with transaction.atomic():
        # One at a time: two first messages at once would open two threads for one dig.
        if not Mood.objects.select_for_update().filter(slug=PARENT).first():
            raise Refused(f'no #{PARENT} to keep it in', 503)
        had = Message.objects.filter(pk=id).select_related('mood').first()
        if had is not None:
            if had.sender_id != entity.pk or had.client_version != CLIENT:
                raise Refused('that id is another message’s', 409)
            return had, had.mood
        if Message.objects.filter(sender=entity, client_version=CLIENT,
                                  created_at__gt=timezone.now() - timedelta(minutes=1)).count() >= PER_MINUTE:
            raise Refused('slow down', 429)
        mood = thread_of([dig, *crossing]) or _open(dig, wiki_name, song, entity)
        _talked(mood, dig)
        text, _ = redact(text)
        if song and song != _song_there(mood):
            text = f'{text}\n\n{NOTE}{song}'
        message = Message.objects.create(id=id, sender=entity, content=text, mood=mood, source_file=WEB_SOURCE,
                                         timestamp=int(time.time() * 1000), client_version=CLIENT)
    return message, mood


def heard_as(message):
    """What of a message in a dig's thread is said over the music, and by whom: (name, text), or None where it is not
    for saying: what came from there, and what the page shows as no message (a silence, a turn's machinery)."""
    from conversations.models import ThinkingEntity
    from conversations.services import mood_view, wiki_auth
    if message.client_version == CLIENT or message.is_sidechain or message.sender_id in mood_view.MACHINERY_SENDERS:
        return None
    text = mood_view.prose(message.content)
    if (not text or mood_view.is_wrapper(text) or mood_view.is_summary(message, text) or mood_view.quiet_reason(text) is not None
            or not ThinkingEntity.objects.filter(name=message.sender_id).exists()):
        return None
    text = _TAG.sub('', text).strip()
    name = message.sender_id
    return (wiki_auth.names().get(name) or name[0].upper() + name[1:], text if len(text) <= LONGEST else text[:LONGEST - 1].rstrip() + '…') if text else None


def send_on(message):
    """A message saved in a dig's thread, said to the relay once it is kept. Nobody posting waits for it."""
    key = getattr(settings, 'DIG_KEY', '')
    if not key or not message.mood_id or not message.mood.thread_of_id:
        return
    digs = digs_of(message.mood)
    said = digs and heard_as(message)
    if not said:
        return
    now, first = time.time(), next(iter(digs))
    body = {'id': str(message.id), 'name': said[0], 'text': said[1],
            'digs': [first] + [d for d, at in digs.items() if d != first and now - at < TALKS],
            'url': f"{settings.MAGENTA_PUBLIC_URL.rstrip('/')}/moods/{message.mood.slug}/#m-{message.id}"}
    transaction.on_commit(lambda: threading.Thread(target=_tell, args=(body, key), daemon=True).start())


def _tell(body, key, http=requests, wait=time.sleep):
    """To the relay; tried again where it doesn't answer. Never sent on to another address, the key with it."""
    from conversations.services.mood_view import pickipedia_url
    came = None
    for pause in TRIES:
        wait(pause)
        try:
            came = http.post(f'{pickipedia_url()}/together/here/thread', json=body, timeout=10, allow_redirects=False,
                             headers={'Authorization': f'Bearer {key}', 'User-Agent': 'magenta/1'}).status_code
        except requests.RequestException as e:
            came = type(e).__name__
        if isinstance(came, int) and came < 500:
            break
    if came != 200:
        logger.warning('a message in a dig’s thread was not heard there: %s', came)
    return came
