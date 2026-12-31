"""What is said in a dig, kept in a thread of #connectome.

Justin, #connectome, 31 Dec 2026, 22:29Z: "I think "dig together" needs a chat function - maybe each rabbithole gets a
thread in #connectome which gets activated when someone puts the first message there? And maybe if more than one
rabbithole happens to be on the same song (ie, they are crossing paths), everyone sees messages from both?"

Rabbithole's relay (rabbithole: server/together.py, on pickipedia-vps) carries what is said to those listening, live;
then it says it here (views_runner.api_dig_say), and this keeps it. Who said it is the PickiPedia account the relay
asked the wiki about, so a post here is a PickiPedia sign-in's post: it can mention people, and wakes no emergent.

One conversation, one thread. A dig's first message opens its thread. While digs cross, what any of them says goes in
whichever thread among them was opened first, so a hello and its answer stand together; once they part, each goes back
to its own.
"""

import re
import time

from django.db import transaction

PARENT = 'connectome'
MOST = 1000                    # characters in one message: a word over the music, not a letter
PER_MINUTE = 20
CLIENT = 'rabbithole/wiki'     # '/wiki': as a PickiPedia sign-in's post (mood_view.from_wiki_tier)
DIG = re.compile(r'^[a-z0-9]{6,40}$')      # the relay's name for a dig (together.py dig_of, key_of): no way into it
NOTE = '♪ '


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


def _open(dig, wiki_name, song, by):
    """This dig's thread, named for who spoke first and what was on. Emergents there answer to their names only."""
    from conversations.models import Message, Mood, ThinkingEntity
    from conversations.services import settings as knobs
    from conversations.services.mood_view import NEW_MOOD_SOURCE
    from conversations.views_auth import make_mood
    parent = Mood.by_slug(PARENT)
    title = f'{wiki_name} digging {song}' if song else f"{wiki_name}'s dig"
    mood = make_mood(title[:120], 'What was said in a dig, over the music. The player has it live.', parent, False, by)
    row = Message.objects.get(mood=mood, source_file=NEW_MOOD_SOURCE, content__type='created')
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
        text, _ = redact(text)
        if song and song != _song_there(mood):
            text = f'{text}\n\n{NOTE}{song}'
        message = Message.objects.create(id=id, sender=entity, content=text, mood=mood, source_file=WEB_SOURCE,
                                         timestamp=int(time.time() * 1000), client_version=CLIENT)
    return message, mood
