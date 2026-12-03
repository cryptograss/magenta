"""A picture from a Mood, onto PickiPedia: by anyone here, as themselves, credited to whoever shared it.

Pictures sent into Moods stay in memory-lane (services/media.py), under the
license their sharer gave them there: CC BY-SA 4.0 unless they made it CC0.
One worth keeping -- a photo from a jam, a flyer -- its sharer can put on
PickiPedia from the "→ PickiPedia" button under it, as a File: with a name
and a description, under that license, linking back to the message.

Every picture shared here is under a free license its sharer gave it (CC
BY-SA 4.0, or CC0 if they chose), so anyone here may put it on PickiPedia,
as that license allows: under it, unchanged -- only its sharer may change it
-- and its file page saying who shared it, as its author. Pictures an agent
brought in carry no such license from a person, and don't go.

It goes up from magenta's wiki bot (todo_ticks.Bot), the moment the button's
form is sent: no PickiPedia round trip (Justin, 3 Dec: "magenta bot it is, at
least for now"). Until then it went up from the presser's own account through
PickiPedia's "may magenta upload for you?", asked every time, because magenta
kept no permission to act as anyone. The bot keeps that true: nothing kept
here can act as a person on the wiki. Who put it there is said instead, the
way a video's draft says it (services/delivery_kid.py): the file page says
who shared it (its author) and who sent it up, and the upload's summary names
them, so the file's history reads "for [[User:Name]]". Whoever sends it up
needs a PickiPedia name (the names list, or their own PickiPedia sign-in) that
PickiPedia says is a person's.

First PickiPedia is asked, as anyone may ask,
whether it has the very same picture already -- then that File: is linked
to, never uploaded twice -- and whether the name is taken: then they choose
another, never overwriting. What happened is kept in the Mood (a
'wiki-upload' event), so the picture shows where it went, and a second press
finds it there.
"""

import hashlib
import re

from django.conf import settings
from django.core.cache import cache

SOURCE = 'wiki-upload'
EXTENSIONS = {'image/png': 'png', 'image/jpeg': 'jpg', 'image/gif': 'gif', 'image/webp': 'webp'}
LICENSE_TEXT = {
    'cc-by-sa-4.0': 'Released by its author under [https://creativecommons.org/licenses/by-sa/4.0/ CC BY-SA 4.0].',
    'cc0': 'Dedicated by its author to the public domain ([https://creativecommons.org/publicdomain/zero/1.0/ CC0]).',
}
_UNSAFE = re.compile(r'[#<>\[\]|{}/:\\\x00-\x1f]+')


class UploadError(Exception):
    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status


def enabled():
    from . import todo_ticks
    return todo_ticks.enabled()


def file_name(wanted, mime):
    """A File: name PickiPedia will take: no characters it forbids, the picture's own extension."""
    ext = EXTENSIONS.get(mime)
    if not ext:
        raise UploadError('only pictures go to PickiPedia from here')
    stem = _UNSAFE.sub(' ', (wanted or '').strip())
    stem = re.sub(r'\.(png|jpe?g|gif|webp)$', '', stem, flags=re.I)
    stem = re.sub(r'\s+', ' ', stem).strip(' .')[:180]
    if not stem:
        raise UploadError('give it a name')
    return f'{stem[:1].upper()}{stem[1:]}.{ext}'


def already(sha):
    """Where this picture went before, as {'file', 'page'}, or None."""
    from conversations.models import Message
    row = (Message.objects.filter(source_file=SOURCE, content__sha=sha).values_list('content', flat=True).first())
    return {'file': row['file'], 'page': row['page']} if row else None


def page_text(description, license, link, author=None, depicts=(), sent_by=None):
    """A file page: what it is, who's in it (as named in magenta, services/faces.py), who made it
    (whoever shared it in magenta), who sent it up (their PickiPedia name), where, and its license."""
    from .wiki_auth import names
    credit = ''
    if author:
        wiki = names().get(author.lower())
        credit = f'Author: {"[[User:" + wiki + "|" + wiki + "]]" if wiki else author}, who shared it in magenta.\n\n'
    if sent_by:
        credit += f'Put on PickiPedia from magenta by [[User:{sent_by}|{sent_by}]].\n\n'
    shows = f'{{{{Depicts|{"|".join(depicts)}}}}}\n\n' if depicts else ''
    return (f'== Summary ==\n{description.strip() or "(no description)"}\n\n'
            f'{shows}{credit}Shared in magenta: {link}\n\n'
            f'== Licensing ==\n{LICENSE_TEXT.get(license, LICENSE_TEXT["cc-by-sa-4.0"])}\n\n'
            '[[Category:From magenta]]\n')


def file_page(name):
    from urllib.parse import quote
    from .mood_view import pickipedia_url
    return f"{pickipedia_url()}/wiki/File:{quote(name.replace(' ', '_'))}"


class Wiki:
    """PickiPedia's action API: as anyone, as the session it's handed (the bot's), or with an OAuth token."""

    def __init__(self, http=None, token=None):
        import requests
        from .mood_view import pickipedia_url
        self.api = f'{pickipedia_url()}/api.php'
        self.http = http or requests.Session()
        self.http.headers['User-Agent'] = 'memory-lane (magenta; uploads)'
        if token:
            self.http.headers['Authorization'] = f'Bearer {token}'

    def call(self, post=False, files=None, **params):
        params['format'] = 'json'
        answer = (self.http.post(self.api, data=params, files=files, timeout=60) if post
                  else self.http.get(self.api, params=params, timeout=20))
        try:
            body = answer.json()
        except ValueError:
            raise UploadError(f'PickiPedia answered {getattr(answer, "status_code", "?")}', status=502)
        if 'error' in body:
            raise UploadError(f"PickiPedia: {body['error'].get('info') or body['error'].get('code')}", status=502)
        return body

    def holding(self, sha1):
        """The File: name PickiPedia keeps these very bytes under, or None."""
        found = self.call(action='query', list='allimages', aisha1=sha1, ailimit=1)
        images = found.get('query', {}).get('allimages') or []
        return images[0]['name'].replace('_', ' ') if images else None

    def taken(self, name):
        pages = self.call(action='query', titles=f'File:{name}').get('query', {}).get('pages', {})
        return any('missing' not in page and 'invalid' not in page for page in pages.values())

    def upload(self, name, data, mime, text, comment):
        token = self.call(action='query', meta='tokens')['query']['tokens']['csrftoken']
        return self.call(post=True, files={'file': (name, data, mime)}, action='upload', filename=name,
                         text=text, comment=comment, token=token)['upload']


def send(media, wanted, description, license, device, mood, message_id, http=None, bot=None):
    """Put a picture on PickiPedia now, by magenta's wiki bot, for whoever pressed the button:
    {'file', 'page', 'new'}. UploadError if it can't go."""
    from . import delivery_kid, faces, todo_ticks
    from . import media as media_service
    if not enabled():
        raise UploadError("putting pictures on PickiPedia isn't set up here", status=503)
    entity = getattr(device, 'entity', None)
    name_here = getattr(device, 'entity_id', None)
    if not getattr(entity, 'is_biological_human', False):
        raise UploadError('pictures go to PickiPedia from people; agents bring them in through a person', status=403)
    author = media.added_by_id
    if not author or not getattr(media.added_by, 'is_biological_human', False):
        raise UploadError("this picture wasn't shared by a person here, so it carries no license from one to "
                          "pass on", status=403)
    if license not in media_service.LICENSES:
        raise UploadError('CC BY-SA 4.0 or CC0')
    if author != name_here:
        license = media.license  # its sharer's to choose; anyone else passes it on as it is
    gone = already(media.sha256)
    if gone:
        return {**gone, 'new': False}
    name = file_name(wanted, media.mime)
    wiki_name = delivery_kid.wiki_name_for(device)
    if not wiki_name:
        raise UploadError("magenta doesn't know your PickiPedia name, which the picture goes up for: sign in with "
                          "PickiPedia, or ask an admin to map your account", status=403)
    bot = bot or todo_ticks.Bot(http, purpose='pictures')
    if not bot.login():
        raise UploadError("magenta's wiki bot couldn't sign in to PickiPedia", status=502)
    wiki_name = delivery_kid._a_person(bot, wiki_name)
    wiki = Wiki(bot.http)
    there = wiki.holding(hashlib.sha1(bytes(media.data)).hexdigest())
    if there:
        _record(mood, name_here, file=there, page=file_page(there), sha=media.sha256,
                message=str(message_id or ''), author=author, already=True)
        return {'file': there, 'page': file_page(there), 'new': False}
    if wiki.taken(name):
        raise UploadError(f'PickiPedia already has a File:{name}: choose another name', status=409)
    if author == name_here:
        media_service.relicense(media, license, name_here)
    link = 'https://magenta.cryptograss.live' + place_of(mood.slug, str(message_id or ''))
    said = wiki.upload(name, bytes(media.data), media.mime,
                       page_text(description, media.license, link, author=author, depicts=faces.people_in(media),
                                 sent_by=wiki_name),
                       f'From magenta, for [[User:{wiki_name}]] (#{mood.slug})')
    warnings = said.get('warnings') or {}
    new = True
    if said.get('result') == 'Warning' and warnings.get('duplicate'):
        name, new = warnings['duplicate'][0], False  # the very same picture is there already: that one
    elif said.get('result') == 'Warning' and ('exists' in warnings or 'page-exists' in warnings):
        raise UploadError(f'PickiPedia already has a File:{name}: choose another name', status=409)
    elif said.get('result') != 'Success':
        raise UploadError(f'PickiPedia said {said.get("result")}: {", ".join(warnings) or "no reason"}', status=502)
    else:
        name = said.get('filename') or name
    name = name.replace('_', ' ')  # as the wiki titles it; the API answers with underscores
    details = {'file': name, 'page': file_page(name), 'sha': media.sha256, 'message': str(message_id or ''),
               'author': author, 'as': wiki_name}
    _record(mood, name_here, **details, **({} if new else {'already': True}))
    return {'file': name, 'page': details['page'], 'new': new}


def place_of(slug, message):
    return f'/moods/{slug}/' + (f'#m-{message}' if message else '')


def _requests():
    import requests
    return requests


def _record(mood, by, **details):
    """A line in the Mood (an event, mood_view.EVENT_SOURCES): who put which picture where."""
    import time
    import uuid
    from conversations.models import ConversationParticipant, Message
    from .tiding_links import forget_uploaded
    system, _ = ConversationParticipant.objects.get_or_create(name='system', defaults={'participant_type': 'system'})
    made = Message.objects.create(id=uuid.uuid4(), sender=system, mood=mood, source_file=SOURCE,
                                  content={'type': 'wiki-upload', 'by': by, **details}, timestamp=int(time.time() * 1000))
    forget_uploaded()  # its picture's message can be promoted as its file page now
    return made
