"""A video sent into a Mood: to delivery-kid, then onto PickiPedia as a ReleaseDraft, with its sender as uploader.

Pictures stay in magenta (services/media.py); a video is too big for that and
belongs where the band's videos go: delivery-kid, which transcodes and pins
them, with a ReleaseDraft: page on PickiPedia where it's titled, reviewed and
finalized. This is the wiki's own Special:DeliverVideo, from a Mood, and
fire-and-forget (Justin, 1 Dec: "uploading a video at a show needs to be
fire-and-forget"):

1. **The bytes go from the browser straight to delivery-kid,** never through
   here. What this server does is mint the per-upload token the wiki mints
   (an HMAC of "upload:<PickiPedia name>:<ms>"), so the key never reaches a
   browser. delivery-kid records the upload as wiki:<their PickiPedia name>.
   The key is delivery-kid's *upload-only* key (settings.
   DELIVERY_KID_UPLOAD_KEY; delivery-kid's upload_key), not its API key: it
   signs upload tokens and nothing else, and delivery-kid lets them live a
   day. Finalizing is the wiki's finalize-release right, and magenta holds
   no authority that could exercise it (Justin, 10 Oct).
2. **The ReleaseDraft page is made the moment the upload starts,** by
   magenta's wiki bot (todo_ticks.Bot), from what the file itself says: its
   name and size at first (status: awaiting_upload, as the wiki's own stub),
   then delivery-kid's analysis of it once it's all up (length, picture,
   codecs, when it was shot). No title box, and no "may magenta edit for
   you?": both came between a person at a show and their pocket. Its title is
   the file's until someone gives it a better one on the page. Until 1 Dec the
   page was written as its sender, through PickiPedia's OAuth; Justin let
   that go "as long as that chain is preserved". The chain, kept:
     a person's device here -> their PickiPedia name (the names list, or
     their own PickiPedia sign-in) -> that name on the upload token ->
     delivery-kid's uploaded_by -> the page's `uploader:` and its edit
     summary -> the Mood's 🎬 line.
   Each link is checked against the one before: the page is written only for
   a draft delivery-kid shows to that name (it shows a draft only to its
   uploader), and only if PickiPedia says that name is a person (not in its
   bot group, not blocked).
3. **A line in the Mood** (a 'release-draft' event) links the draft from the
   start, and shows how it's coming along: going up, waiting to be finalized,
   encoding (with delivery-kid's own words and percent), pinned, failed
   (progress()). Anyone reading the Mood sees it; it's read-only, asked of
   delivery-kid as the video's sender, and only for drafts sent from that Mood.

The bot only ever adds what the file says: once a page has its files, or
someone has abandoned it, the bot leaves it be; what a person wrote on it
(the title, the venue, who's playing) is kept through the bot's one update.

Finalizing stays on the ReleaseDraft page, under the wiki's own
finalize-release right; delivery-kid runs it as a job of its own
(maybelle-config#175), so nobody has to keep a tab open.

People only. An agent's device gets no token and no page, and a PickiPedia
account in the wiki's bot group gets no page (Justin, 10 Oct: human
PickiPedians). What the band's videos are is decided by the people in it.

Unset (no DELIVERY_KID_UPLOAD_KEY, or no wiki bot), videos can't be sent and
the composer takes pictures only, as before.
"""

import hashlib
import hmac
import json
import re
import time

import yaml
from django.conf import settings
from django.core.cache import cache

from .wiki_upload import UploadError

SOURCE = 'release-draft'
_DRAFT_ID = re.compile(r'^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$')
_SIGNED_IN_AS = re.compile(r'^PickiPedia sign-in \((.+), [^,]*\)$')
TITLE_MAX = 200


def enabled():
    from . import todo_ticks
    return bool(getattr(settings, 'DELIVERY_KID_UPLOAD_KEY', '') and getattr(settings, 'DELIVERY_KID_URL', '')
                and todo_ticks.enabled())


def base_url():
    return settings.DELIVERY_KID_URL.rstrip('/')


def person_only(device):
    """UploadError unless the device belongs to a person here."""
    if not getattr(getattr(device, 'entity', None), 'is_biological_human', False):
        raise UploadError('videos are sent by people; agents bring them in through a person', status=403)


def wiki_name_for(device):
    """Their PickiPedia name, as delivery-kid should record the upload, or None.

    Whoever has one in the names list (MOOD_WIKI_NAMES) has it from there;
    someone who signed in with PickiPedia has it in their device's label,
    which said sign-in wrote (views_auth.wiki_signin_return). Either way
    PickiPedia is asked whether it's a person before any page is written
    (write_page()).
    """
    from . import wiki_auth
    known = wiki_auth.names().get(str(device.entity_id).lower())
    if known:
        return known
    if getattr(device, 'tier', None) == 'wiki':
        said = _SIGNED_IN_AS.match(getattr(device, 'label', '') or '')
        if said:
            return said.group(1)
    return None


def token_headers(wiki_name, now_ms=None):
    """An upload token, in the headers delivery-kid checks (its auth.verify_upload_token).

    Upload only: there is no other kind to ask for here, and the key couldn't
    sign one delivery-kid would take.
    """
    stamp = int(now_ms if now_ms is not None else time.time() * 1000)
    signed = hmac.new(settings.DELIVERY_KID_UPLOAD_KEY.encode(), f'upload:{wiki_name}:{stamp}'.encode(),
                      hashlib.sha256).hexdigest()
    return {'X-Upload-Token': signed, 'X-Upload-User': wiki_name, 'X-Upload-Timestamp': str(stamp)}


def ticket(device):
    """Where the browser sends the video, and with what: {'url', 'headers'}."""
    if not enabled():
        raise UploadError("sending videos to delivery-kid isn't set up here", status=503)
    person_only(device)
    wiki_name = wiki_name_for(device)
    if not wiki_name:
        raise UploadError("magenta doesn't know your PickiPedia name, which delivery-kid records uploads under: "
                          "sign in with PickiPedia, or ask an admin to map your account", status=403)
    return {'url': base_url() + '/draft-content', 'headers': token_headers(wiki_name), 'as': wiki_name}


def fetch_draft(draft_id, wiki_name, http=None):
    """What delivery-kid holds for a draft: its files, as it analysed them, and its build."""
    http = http or _requests()
    answer = http.get(f'{base_url()}/draft-content/{draft_id}', headers=token_headers(wiki_name), timeout=20)
    if getattr(answer, 'status_code', 500) == 404:
        raise UploadError('delivery-kid has no such draft', status=404)
    if getattr(answer, 'status_code', 500) == 403:
        # delivery-kid shows a draft only to whoever uploaded it, by PickiPedia
        # name: so asking as the name PickiPedia just vouched for is also the
        # check that this draft is theirs to write a page for.
        raise UploadError("that video was sent by someone else's PickiPedia account, so its page isn't yours "
                          "to make", status=403)
    if getattr(answer, 'status_code', 500) != 200:
        raise UploadError(f'delivery-kid answered {getattr(answer, "status_code", "?")}', status=502)
    try:
        return answer.json()
    except ValueError:
        raise UploadError("delivery-kid's answer wasn't JSON", status=502)


def _q(value):
    """A YAML scalar that can't be misread: JSON's double-quoted string is valid YAML."""
    return json.dumps('' if value is None else str(value), ensure_ascii=False)


def draft_yaml(draft_id, draft, title, uploader, upload_blockheight=None, status=None):
    """The ReleaseDraft page, laid out as Special:DeliverVideo writes it (buildVideoYaml).
    status: 'awaiting_upload' for the stub made before the bytes are up, as the wiki's own is."""
    lines = [f'draft_id: {draft_id}', 'type: video', 'source: magenta']
    if status:
        lines.append(f'status: {_q(status)}')
    lines += [f'commit: {_q(draft.get("commit") or "unknown")}', f'uploader: {_q(uploader)}',
              'blockheight: null', f'upload_blockheight: {int(upload_blockheight) if upload_blockheight else "null"}',
              'content:', f'    title: {_q(title)}', '    description: ""', '    file_type: ""', '    venue: ""',
              '    performers:', 'files:']
    for f in _files(draft):
        lines.append('    -')
        for key, value in f.items():
            lines.append(f'        {key}: {value if isinstance(value, (int, float)) else _q(value)}')
    return '\n'.join(lines) + '\n'


_FILE_WORDS = ('original_filename', 'media_type', 'format')
_FILE_NUMBERS = ('duration_seconds', 'width', 'height', 'size_bytes')
_FILE_SAID = ('video_codec', 'audio_codec', 'creation_time')
# A page whose upload hasn't finished: the bot may bring it up to date. Anything else is left as it is.
_ON_ITS_WAY = ('awaiting_upload', 'uploading', 'upload_failed')


def _files(draft):
    """Each of a draft's files as the page lists it: what delivery-kid (or, before it's up, the file) says."""
    out = []
    for f in draft.get('files') or []:
        row = {key: str(f.get(key) or '') for key in _FILE_WORDS}
        for key in _FILE_NUMBERS:
            if isinstance(f.get(key), (int, float)) and not isinstance(f.get(key), bool):
                row[key] = f[key]
        for key in _FILE_SAID:
            if f.get(key):
                row[key] = str(f[key])
        out.append(row)
    return out


def draft_page(draft_id):
    from urllib.parse import quote
    from .mood_view import pickipedia_url
    return f'{pickipedia_url()}/wiki/{quote("ReleaseDraft:" + draft_id, safe=":")}'


def _stem(name):
    return re.sub(r'\.[A-Za-z0-9]{1,5}$', '', str(name or '')).strip()[:TITLE_MAX]


def _as_sent(said):
    """What the browser knows of the file before a byte is up: its name, size and kind. Shown as such
    until delivery-kid has looked at the file itself."""
    said = said if isinstance(said, dict) else {}
    name = ' '.join(str(said.get('name') or 'video').split())[:255]
    size = said.get('size')
    ext = re.search(r'\.([A-Za-z0-9]{1,5})$', name)
    row = {'original_filename': name, 'media_type': 'video', 'format': ext.group(1).upper() if ext else ''}
    if isinstance(size, int) and not isinstance(size, bool) and size >= 0:
        row['size_bytes'] = size
    return {'files': [row]}


def _a_person(bot, wiki_name):
    """UploadError unless PickiPedia says the account is a person's: there, not blocked, not in its bot group."""
    found = bot.http.get(bot.api, params={'action': 'query', 'list': 'users', 'ususers': wiki_name,
                                          'usprop': 'groups|blockinfo', 'formatversion': 2, 'format': 'json'},
                         timeout=10).json()
    users = (found.get('query') or {}).get('users') or [{}]
    user = users[0]
    if user.get('missing') or user.get('invalid') or not user.get('name'):
        raise UploadError(f"PickiPedia has no account {wiki_name}, which delivery-kid records your uploads under",
                          status=403)
    if user.get('blockid'):
        raise UploadError(f'{wiki_name} is blocked on PickiPedia', status=403)
    if 'bot' in (user.get('groups') or []):
        # The wiki's own word for an account that isn't a person.
        raise UploadError(f'{wiki_name} is a bot account on PickiPedia; videos are sent as a person', status=403)
    return user['name']


def write_page(draft_id, device, mood, said=None, http=None, bot=None):
    """Make the draft's ReleaseDraft page, or bring it up to date: {'page', 'title', 'draft', 'as', 'did'}.

    Asked twice by the browser that sends it: as the upload starts (the page made from the file's
    name and size, awaiting its upload), and once it's all up (delivery-kid's analysis of it added).
    Either call alone does it all, so a delivery-kid that can't make a draft before its bytes, or a
    browser that only manages one of the two, still ends up with the whole page. 'did' is 'made',
    'updated' or 'same'. Written by magenta's wiki bot, naming the sender as uploader (the docstring
    at the top has the chain, and how each link is checked).
    """
    from . import todo_ticks
    if not enabled():
        raise UploadError("sending videos to delivery-kid isn't set up here", status=503)
    draft_id = str(draft_id or '').lower()
    if not _DRAFT_ID.match(draft_id):
        raise UploadError('not a delivery-kid draft id')
    person_only(device)
    wiki_name = wiki_name_for(device)
    if not wiki_name:
        raise UploadError("magenta doesn't know your PickiPedia name", status=403)
    bot = bot or todo_ticks.Bot(http, purpose='video drafts')
    if not bot.login():
        raise UploadError("magenta's wiki bot couldn't sign in to PickiPedia", status=502)
    wiki_name = _a_person(bot, wiki_name)
    try:
        draft = fetch_draft(draft_id, wiki_name, http=http)
    except UploadError as e:
        if e.status != 404:
            raise
        draft = None  # deleted on delivery-kid: cancelled while it went up
    title = f'ReleaseDraft:{draft_id}'
    details = {'page': draft_page(draft_id), 'draft': draft_id, 'as': wiki_name}
    summary = f'Video draft for [[User:{wiki_name}]], sent from magenta (#{mood.slug})'
    for _ in range(3):  # again, if someone edited it meanwhile
        revision = bot.read(title)
        if revision is None:
            if draft is None:
                raise UploadError('delivery-kid has no such draft', status=404)
            up = bool(draft.get('files'))
            shown = draft if up else {**_as_sent(said), 'commit': draft.get('commit')}
            name = _title_from(shown)
            text = draft_yaml(draft_id, shown, name, wiki_name, _block_now(),
                              status=None if up else 'awaiting_upload')
            done = bot.edit(title, text, summary + ('' if up else ': on its way up'))
            if (done.get('edit') or {}).get('result') == 'Success':
                details['title'] = name
                _record(mood, device.entity_id, **details)
                return {**details, 'did': 'made'}
            if (done.get('error') or {}).get('code') != 'articleexists':
                raise UploadError(f"PickiPedia didn't take the page: {(done.get('error') or {}).get('info') or done}",
                                  status=502)
            continue
        try:
            page = yaml.safe_load(revision['slots']['main']['content'])
        except yaml.YAMLError:
            page = None
        if not isinstance(page, dict):
            return {**details, 'title': '', 'did': 'same'}  # not a page the bot can read: a person's to mend
        if str(page.get('uploader') or '').lower() != wiki_name.lower():
            raise UploadError("that draft page names someone else as its uploader", status=403)
        content = page.get('content') if isinstance(page.get('content'), dict) else {}
        details['title'] = str(content.get('title') or '')
        if page.get('abandoned') or page.get('status') not in _ON_ITS_WAY:
            return {**details, 'did': 'same'}
        if draft is None:
            page.update(abandoned=True, abandoned_reason='stopped while it was being sent, from magenta; '
                                                         'delivery-kid deleted what had arrived')
            why = ': stopped, its files deleted'
        elif draft.get('files') and draft.get('status') not in ('awaiting_upload', 'uploading'):
            was = [f.get('original_filename') for f in page.get('files') or [] if isinstance(f, dict)]
            page['files'] = _files(draft)
            page.pop('status', None)
            page['commit'] = draft.get('commit') or page.get('commit') or 'unknown'
            # The file's name stands in as its title until someone gives it one; delivery-kid may have found a better one.
            better = (draft['files'][0].get('detected_title') or '').strip()
            if better and content.get('title') in [_stem(w) for w in was if w] + ['']:
                content['title'] = details['title'] = better[:TITLE_MAX]
                page['content'] = content
            why = ': all of it is up'
        else:
            return {**details, 'did': 'same'}
        text = yaml.safe_dump(page, sort_keys=False, allow_unicode=True, default_flow_style=False, width=1000)
        done = bot.edit(title, text, summary + why, revision)
        if (done.get('edit') or {}).get('result') == 'Success':
            return {**details, 'did': 'updated'}
        if (done.get('error') or {}).get('code') not in ('editconflict', 'missingtitle'):
            raise UploadError(f"PickiPedia didn't take the page: {(done.get('error') or {}).get('info') or done}",
                              status=502)
    raise UploadError('the draft page kept changing under the bot; try again', status=409)


def _title_from(draft):
    files = draft.get('files') or []
    return _stem(files[0].get('detected_title') or files[0].get('original_filename') or '') if files else ''


def _block_now():
    """The Ethereum block as the draft is made (upload_blockheight), or None: never worth failing over.
    The watcher's head (services/chain_head); a node asked only when the watcher isn't feeding us."""
    try:
        from . import chain_head, eth_blocks
        live = chain_head.height_at()
        if live is not None:
            return live
        return eth_blocks.fetch_head(eth_blocks.rpc_url())[0]
    except Exception:
        return None


def _requests():
    import requests
    return requests


def _record(mood, by, **details):
    """A line in the Mood (an event, mood_view.EVENT_SOURCES): who sent which video, and where its draft is."""
    import uuid
    from conversations.models import ConversationParticipant, Message
    system, _ = ConversationParticipant.objects.get_or_create(name='system', defaults={'participant_type': 'system'})
    return Message.objects.create(id=uuid.uuid4(), sender=system, mood=mood, source_file=SOURCE,
                                  content={'type': 'release-draft', 'by': by, **details},
                                  timestamp=int(time.time() * 1000))


PROGRESS_PREFIX = 'video-progress:'
PROGRESS_FOR = 8  # seconds: however many are watching, delivery-kid is asked once in this long


def _sender_of(mood, draft_id):
    """The PickiPedia name a draft sent from this Mood went up as, or None if it wasn't sent from here."""
    from conversations.models import Message
    from . import wiki_auth
    line = (Message.objects.filter(mood=mood, source_file=SOURCE, content__draft=draft_id)
            .order_by('-timestamp').first())
    if line is None:
        return None
    # Lines from before 'as' was recorded: the names list has it, as ticket() found it.
    return line.content.get('as') or wiki_auth.names().get(str(line.content.get('by', '')).lower())


def progress(mood, draft_id, http=None):
    """How a video sent from this Mood is coming along, as delivery-kid tells it:
    {'status', 'stage', 'message', 'progress', 'queue_ahead', 'release'}.

    'status' is delivery-kid's (uploaded, finalizing, finalized, finalize_failed, ...),
    or 'gone' once its files are deleted (abandoned). Viewing only: nothing here can start or stop anything.
    """
    if not enabled():
        raise UploadError("delivery-kid isn't set up here", status=503)
    draft_id = str(draft_id or '').lower()
    if not _DRAFT_ID.match(draft_id):
        raise UploadError('not a delivery-kid draft id')
    key = f'{PROGRESS_PREFIX}{mood.slug}:{draft_id}'
    known = cache.get(key)
    if known is not None:
        return known
    sender = _sender_of(mood, draft_id)
    if not sender:
        raise UploadError('no video by that id was sent from this Mood', status=404)
    try:
        draft = fetch_draft(draft_id, sender, http=http)
    except UploadError as e:
        if e.status != 404:
            raise
        draft = {'status': 'gone'}
    last = (draft.get('finalize_log') or [{}])[-1]
    cid = draft.get('final_cid')
    from .mood_view import pickipedia_url
    answer = {
        'status': draft.get('status') or 'unknown',
        'stage': last.get('stage'),
        'message': last.get('error') or last.get('message'),
        'progress': last.get('progress') if isinstance(last.get('progress'), (int, float)) else None,
        'queue_ahead': draft.get('queue_ahead') or 0,
        'release': f'{pickipedia_url()}/wiki/Release:{cid}' if cid else None,
    }
    cache.set(key, answer, PROGRESS_FOR)
    return answer
