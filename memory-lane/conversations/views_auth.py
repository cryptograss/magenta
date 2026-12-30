"""Writing into Moods: device enrollment by SSH key, and the say endpoint.

See services/mood_auth.py for the design. Everything here that changes
anything is a POST: enrollment is authenticated by an SSH signature, the
rest by a device cookie plus Django's CSRF check.
"""

import json
import re
import time
import uuid
from datetime import timedelta

from django.conf import settings
from django.http import HttpResponseRedirect, JsonResponse
from django.shortcuts import get_object_or_404, render
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt, ensure_csrf_cookie
from django.views.decorators.http import require_GET, require_http_methods, require_POST

from .models import Message, Mood, ThinkingEntity
from .services import mood_auth
from .services.redaction import redact

MAX_CHARS = 20_000
# A page loaded before the emergent rename names one as "agent": refused, so it can't be read as naming none.
OLD_PAGE = 'this page is from before "agent" became "emergent": reload it'
PER_MINUTE = 20
WEB_SOURCE = 'mood-web'
ENROLL_MAX_BYTES = 64 * 1024
# For everyone together: behind the proxy every client has the same address.
ENROLL_PER_MINUTE = 30


def _under_limit(bucket, per_minute):
    """Count one more attempt in this minute; False once there are too many."""
    from django.core.cache import cache
    key = f'limit:{bucket}:{int(time.time() // 60)}'
    cache.add(key, 0, 120)
    return cache.incr(key) <= per_minute


@require_GET
def api_challenge(request):
    return JsonResponse({'challenge': mood_auth.new_challenge(), 'namespace': mood_auth.NAMESPACE})


@csrf_exempt  # authenticated by the SSH signature, not a browser session
@require_POST
def api_enroll(request):
    """Trade a signed challenge for a one-time login link."""
    # Each attempt runs ssh-keygen twice; keep strangers from making that a load.
    if len(request.body) > ENROLL_MAX_BYTES:
        return JsonResponse({'error': 'too large'}, status=413)
    if not _under_limit('enroll', ENROLL_PER_MINUTE):
        return JsonResponse({'error': 'too many sign-in attempts; wait a minute'}, status=429)
    try:
        body = json.loads(request.body)
        challenge, signature = body['challenge'], body['signature']
        name = (body.get('name') or '').lower()
    except (ValueError, KeyError, AttributeError):
        return JsonResponse({'error': 'expected challenge and signature'}, status=400)

    if not mood_auth.challenge_is_fresh(challenge):
        return JsonResponse({'error': 'challenge expired; fetch a new one'}, status=400)
    message = mood_auth.signed_message(challenge, mood_auth.origin_of(request))
    if name:
        name = name if mood_auth.signature_is_valid(name, message, signature) else ''
    else:
        name = mood_auth.signer_of(message, signature) or ''  # the key says who you are
    entity = ThinkingEntity.objects.filter(name=name).first() if name else None
    if entity is None:
        return JsonResponse({'error': 'signature not accepted'}, status=403)
    from .views_admin import locked_response
    from .services import settings as knobs
    if locked_response():
        return locked_response()
    if knobs.banned(name):
        return JsonResponse({'error': 'signing in is barred for this name; ask an admin'}, status=403)

    code = mood_auth.issue_login_code(entity)
    url = request.build_absolute_uri(f'/moods/login/{code}/')
    return JsonResponse({'url': url, 'name': name, 'expires_in': int(mood_auth.CODE_LIFETIME.total_seconds())})


@ensure_csrf_cookie
@require_http_methods(['GET', 'POST'])
def login_page(request, code):
    """GET asks; POST enrolls this browser. A link preview only ever GETs.

    A link that can't be used says why: spent (when, for which device, and
    whether this very browser is the one it signed in), expired, or unknown.
    """
    if request.method == 'GET':
        state, detail = mood_auth.code_state(code)
        here = mood_auth.device_for(request)
        context = {'state': state, 'name': detail.entity_id if state == 'live' else None,
                   'used': detail if state == 'used' else None,
                   'signed_in_here': here.entity_id if here else None}
        return render(request, 'conversations/mood_login.html', context, status=200 if state == 'live' else 410)

    from .views_admin import locked_response
    if locked_response():
        return locked_response()
    label = getattr(settings, 'DEVICE_LABEL_PREFIX', '') + request.POST.get('label', '')
    device, token = mood_auth.redeem_login_code(code, label=label)
    if device is None:
        state, detail = mood_auth.code_state(code)
        return render(request, 'conversations/mood_login.html',
                      {'state': state, 'used': detail if state == 'used' else None}, status=410)
    from .services import access
    access.signed_in(device)  # said in #general: who, and with what
    response = HttpResponseRedirect('/moods/')
    response.set_cookie(mood_auth.COOKIE, token, max_age=mood_auth.COOKIE_AGE,
                        httponly=True, secure=not settings.DEBUG, samesite='Lax')
    return response


MEDIA_PER_MINUTE = 30


@require_POST
def api_media(request, slug):
    """Store an image, or a PDF, this device's person is putting into a Mood.

    The body is the image itself; what it is comes from its bytes, not the
    Content-Type. Answers with the markdown to put in a message. ?keep=location
    stores a JPEG or PNG with its metadata, where it was taken included; by
    default that's cut out (media.without_metadata).

    A picture larger than media.MAX_BYTES is shrunk to fit rather than refused
    (media.fit_bytes); the answer says what it was sent as and what was kept, so
    whoever shared it is told. A PDF is kept as sent, up to media.MAX_PDF_BYTES, and
    linked by ?name=, its file's name.
    """
    from .services import media
    from .views_admin import locked_response

    if locked_response():
        return locked_response()
    device = mood_auth.device_for(request)
    if device is None:
        return JsonResponse({'error': 'sign in to write'}, status=401)
    Mood.by_slug_or_404(slug)
    if len(request.body) > media.MAX_SENT_BYTES:
        return JsonResponse({'error': f'larger than {media.MAX_SENT_BYTES // (1024 * 1024)} MB'}, status=413)
    if not _under_limit(f'media:{device.pk}', MEDIA_PER_MINUTE):
        return JsonResponse({'error': 'slow down'}, status=429)
    sent = len(request.body)
    if media.is_pdf(request.body):
        stored = media.store_pdf(request.body, added_by=device.entity)
        if stored is None:
            return JsonResponse({'error': f'larger than {media.MAX_PDF_BYTES // (1024 * 1024)} MB'}, status=413)
        # Not 'mine': the composer's license line is for pictures. A PDF is as often someone else's
        # (a contract, a chart, a poster proof), so nothing is said for them about reusing it.
        return JsonResponse({'url': stored.url, 'markdown': media.pdf_markdown(stored, request.GET.get('name', '')),
                             'sha': stored.sha256, 'mine': False, 'sent': sent, 'size': stored.size, 'shrunk': False},
                            status=201)
    stored = media.store(request.body, added_by=device.entity, strip=request.GET.get('keep') != 'location')
    if stored is None:
        if sent > media.MAX_BYTES and media.sniff(request.body):
            return JsonResponse({'error': f'larger than {media.MAX_BYTES // (1024 * 1024)} MB and it '
                                          "couldn't be shrunk (a moving picture is kept as it is)"}, status=413)
        return JsonResponse({'error': 'not a PNG, JPEG, GIF, WebP or HEIC image, or a PDF'}, status=400)
    # Their own: told it's CC BY-SA 4.0, with CC0 a press away (api_media_license).
    return JsonResponse({'url': stored.url, 'markdown': media.markdown(stored), 'sha': stored.sha256,
                         'license': stored.license, 'mine': stored.added_by_id == device.entity_id,
                         # Shrunk on the way in: the sizes, so the composer can say so.
                         'sent': sent, 'size': stored.size, 'shrunk': stored.size < sent and sent > media.MAX_BYTES},
                        status=201)


@require_GET
def api_me(request):
    device = mood_auth.device_for(request)
    return JsonResponse({'name': device.entity_id if device else None})


@require_POST
def api_logout(request):
    device = mood_auth.device_for(request)
    if device:
        type(device).objects.filter(pk=device.pk).update(revoked_at=timezone.now())
    response = JsonResponse({'ok': True})
    response.delete_cookie(mood_auth.COOKIE)
    return response


# The placeholder upload() puts in the box until a picture is stored: ![uploading name…]()
UPLOADING = re.compile(r'!\[uploading [^\]\n]*…\]\(\)\n?')


def _say_checks(text, device, slug=None):
    """What a text can't be posted as, by this device -- refused with the reason -- or None. The same
    checks wherever the device speaks: in a Mood (api_say) or on a link's Tidings page, which posts
    its comments into the Mood."""
    # A PickiPedia sign-in's @emergent goes through as plain text: it wakes nobody (views_moods.api_mentions)
    # and isn't drawn as a mention (mood_view.turn_payload). The page says so to the poster, in words from
    # Magenta:System Messages (Justin, 3 Nov: no refusal, no modal in their way).

    # /compact, /context, /usage, /cost for agents (services/emergent_commands): in its one
    # form, or refused here with the form it should take -- never posted as if it ran.
    from .services import emergent_commands
    from .services.mood_view import agent_names, reply_to as _reply_to
    try:
        command = emergent_commands.parse(_reply_to(text)[1], agent_names())
    except emergent_commands.Invalid as e:
        return JsonResponse({'error': str(e)}, status=400)
    if command and command[0] == 'incorporate':
        ref = command[2].split()[0].lstrip('#')
        here = Mood.by_slug(slug) if slug else None
        thread = (Mood.by_slug(f'{here.slug}.{ref}') if '.' not in ref and here else None) or Mood.by_slug(ref)
        if here and (thread is None or thread.thread_of_id is None or thread.thread_of_id != here.pk):
            return JsonResponse({'error': f'{command[2].split()[0]} is not a thread of this Mood. '
                                          f'{emergent_commands.INCORPORATE_FORM}'}, status=400)
        return None
    if command and command[0] == 'handoff':
        to = command[2].split()[0]
        ref = to.lstrip('#')
        here = Mood.by_slug(slug) if slug else None
        dest = Mood.by_slug(ref) or (Mood.by_slug(f'{here.slug}.{ref}') if '.' not in ref and here else None)
        if here and (dest is None or dest.pk == here.pk):
            return JsonResponse({'error': f'{to}: no other Mood by that name. {emergent_commands.HANDOFF_FORM}'}, status=400)
        return None
    if command:
        # They're Claude Code's; an agent on Pi has /compact too (its runner asks Pi's RPC
        # mode, poller/pi_harness.py), and none of the others yet.
        from .models import HarnessModels
        elsewhere = {a: h for a, h in HarnessModels.objects.filter(emergent_id__in=command[1])
                     .values_list('emergent_id', 'harness')
                     if not (command[0] == 'compact' and h.split()[:1] == ['pi'])}
        if elsewhere:
            who = ', '.join(f'{a} ({h})' for a, h in sorted(elsewhere.items()))
            return JsonResponse({'error': f'/{command[0]} is Claude Code\'s; not for {who}'}, status=400)
    return None


@require_POST
def api_say(request, slug):
    """Post a turn into a Mood as the device's person."""
    from .views_admin import locked_response
    if locked_response():
        return locked_response()
    device = mood_auth.device_for(request)
    if device is None:
        return JsonResponse({'error': 'sign in to write'}, status=401)
    mood = Mood.by_slug_or_404(slug)

    try:
        text = json.loads(request.body).get('text', '')
    except (ValueError, AttributeError):
        return JsonResponse({'error': 'expected {"text": ...}'}, status=400)
    if not isinstance(text, str):
        return JsonResponse({'error': 'expected {"text": ...}'}, status=400)
    text = text.replace('\x00', '').strip()  # Postgres text can't hold NUL
    # A picture's placeholder while it uploads (the page's upload()) is never a message:
    # sent before the picture was up, it's dropped, and alone it's refused.
    unsent = UPLOADING.search(text)
    text = UPLOADING.sub('', text).strip()
    if not text:
        return JsonResponse({'error': "the picture hadn't finished uploading: send it again once it's in the box"
                             if unsent else 'nothing to say'}, status=400)
    if len(text) > MAX_CHARS:
        return JsonResponse({'error': f'longer than {MAX_CHARS} characters'}, status=400)

    refused = _say_checks(text, device, slug)
    if refused:
        return refused

    # /clips: the team's saved clips (services/clips.py). A command either
    # becomes what's posted, or -- listing them -- posts nothing at all. Sent
    # as a reply, it's the words after the reply's '↩ #m-…' that are the command.
    from .services import clips
    from .services.mood_view import reply_to
    answering, said = reply_to(text)
    try:
        posted, note = clips.command(said, device.entity_id)
    except clips.Refused as e:
        return JsonResponse({'error': str(e)}, status=400)
    if posted is None:
        return JsonResponse({'note': note})
    if posted != said:
        text = f'↩ #m-{answering}\n{posted}' if answering else posted
    # /poll: refused, saying why, if it can't be a poll (services/polls.py).
    from .services import polls
    try:
        polls.parse(text)
    except polls.Refused as e:
        return JsonResponse({'error': str(e)}, status=400)

    # /announce: posted here, marked, and told quietly to every other Mood's emergents (services/announce.py).
    from .services import announce
    try:
        announced = announce.parse(said)
    except announce.Refused as e:
        return JsonResponse({'error': str(e)}, status=400)
    if announced is not None:
        text = (f'↩ #m-{answering}\n' if answering else '') + announce.MARK + announced

    recent = Message.objects.filter(sender=device.entity, source_file=WEB_SOURCE,
                                    created_at__gt=timezone.now() - timedelta(minutes=1)).count()
    if recent >= PER_MINUTE:
        return JsonResponse({'error': 'slow down'}, status=429)

    # /lend <name> [hours] | off: an SSH-key sign-in lends waking to a PickiPedia sign-in, a day at most
    # (services/wake_loans.py; Justin, #ops, 14 Dec 2026). Posted as written, so the Mood shows it, with what it
    # did on a line under it, so it's plain it worked (Justin, #interfaces, 20 Dec 2026).
    from .services import wake_loans
    try:
        lent_note = wake_loans.command(said, device)
    except wake_loans.Refused as e:
        return JsonResponse({'error': str(e)}, status=400)
    if lent_note:
        note = lent_note
        text = f'{text}\n{wake_loans.DONE_MARK}{lent_note}'

    def post(text, client_version=web_client(request, device)):
        text, _ = redact(text)
        return Message.objects.create(
            id=uuid.uuid4(), sender=device.entity, content=text[:MAX_CHARS], mood=mood,
            timestamp=int(time.time() * 1000), source_file=WEB_SOURCE, client_version=client_version,
        )

    # A memo still being heard (voice.hear_later) goes when its words are in:
    # now if they are, else in the background -- the page says it's on its way.
    from .services import voice
    memo = voice.memo_in(text)
    if memo and voice.heard(memo) is None:
        voice.post_when_heard(memo, text, post)
        return JsonResponse({'pending': memo}, status=202)
    if memo:
        text = voice.with_transcript(text, voice.heard(memo))
    message = post(text)
    polls.note_posted(message)
    if announced is not None:
        note = f'announced in {announce.spread(message, device.entity_id, announced)} other Moods'
    if text.startswith('/clips '):
        clips.forget_cached()  # the library has a new save, or one fewer
        clips.page_later(text, device.entity_id)  # and Magenta:Clips has its row, or not
    from .services import yarn_kept
    yarn_kept.keep_later(text)  # a Yarn clip said here is fetched once, now, and played from here
    return JsonResponse({'id': str(message.id), **({'note': note} if note else {})}, status=201)


@require_http_methods(['GET', 'POST'])
def api_wake_pins(request, slug):
    """Voice mode's pills (services/wake_pins.py): GET {"pinned": [emergents]}, those whose pills this person has
    pressed in this Mood; POST {"emergent", "on"} presses one, and answers the same; POST {"all": false}, as voice
    mode is left, lets go of every pin this person has, in every Mood."""
    from .services import wake_pins
    device = mood_auth.device_for(request)
    if device is None:
        return JsonResponse({'error': 'sign in to pin an emergent'}, status=401)
    mood = Mood.by_slug_or_404(slug)
    if request.method == 'POST':
        if not may_wake(device):  # as when posting: a PickiPedia sign-in's @emergent wakes nobody, unless lent
            return JsonResponse({'error': 'signed in with PickiPedia, a pin would wake nobody'}, status=403)
        try:
            body = json.loads(request.body or b'{}')
        except ValueError:
            return JsonResponse({'error': 'expected {"emergent", "on"}'}, status=400)
        if body.get('all') is False:
            wake_pins.unpin_all(device.entity_id)
            return JsonResponse({'pinned': wake_pins.pinned(device.entity_id, mood.slug)})
        agent = ThinkingEntity.objects.filter(name=str(body.get('emergent') or ''), is_biological_human=False).first()
        if agent is None:
            return JsonResponse({'error': 'no such emergent'}, status=404)
        wake_pins.pin(device.entity_id, mood.slug, agent.name, bool(body.get('on')))
    return JsonResponse({'pinned': wake_pins.pinned(device.entity_id, mood.slug)})


@require_POST
def api_message_edit(request, slug, message_id):
    """{"text"}: replace what you said (services/retract.py). Yours, from the web; never a signed statement."""
    return _retract(request, slug, message_id, edit=True)


@require_POST
def api_message_bloom_note(request, slug, message_id):
    """Add a message to your own notes for the current bloom, on PickiPedia (services/bloom_notes.py). A person's."""
    from .models import MessageChange
    from .services import bloom_notes
    from .views_admin import locked_response
    if locked_response():
        return locked_response()
    device = mood_auth.device_for(request)
    if device is None or not device.entity.is_biological_human:
        return JsonResponse({'error': 'sign in first'}, status=401)
    message = Message.objects.filter(id=_uuid_or_none(message_id), mood=Mood.by_slug(slug)).first()
    if message is None:
        return JsonResponse({'error': 'no such message in this Mood'}, status=404)
    if MessageChange.objects.filter(message_id=message.id, kind='deleted').exists():
        return JsonResponse({'error': 'that message was deleted'}, status=410)
    if not _under_limit(f'bloom-note:{device.pk}', 10):
        return JsonResponse({'error': 'slow down'}, status=429)
    try:
        return JsonResponse(bloom_notes.add(message, device.entity_id))
    except bloom_notes.Refused as e:
        return JsonResponse({'error': str(e)}, status=e.status)


@require_POST
def api_message_promote(request, slug, message_id):
    """{"urls": [...]}: put those of a message's links on Tidings, each once; or {"url"?, "title"?} for one
    (its first, if no url). Anyone signed in (services/tiding_links.py)."""
    from .services import tiding_links
    from .views_admin import locked_response
    if locked_response():
        return locked_response()
    device = mood_auth.device_for(request)
    if device is None:
        return JsonResponse({'error': 'sign in first'}, status=401)
    message = Message.objects.filter(id=_uuid_or_none(message_id), mood=Mood.by_slug(slug)).first()
    if message is None:
        return JsonResponse({'error': 'no such message in this Mood'}, status=404)
    if not _under_limit(f'promote:{device.pk}', 10):
        return JsonResponse({'error': 'slow down'}, status=429)
    try:
        body = json.loads(request.body or b'{}')
    except ValueError:
        return JsonResponse({'error': 'expected {"url": ..., "title": ...}'}, status=400)
    urls = body.get('urls')
    title = body.get('title') or None
    tags = body.get('tags') or None
    try:
        if isinstance(urls, list) and urls:
            done = tiding_links.promote_many(message, device.entity, [str(u) for u in urls[:20]], title=title, tags=tags)
        else:
            done = [tiding_links.promote(message, device.entity, url=body.get('url') or None,
                                         title=title, tags=tags, with_news=True)]
    except tiding_links.Refused as e:
        return JsonResponse({'error': str(e)}, status=e.status)
    tidings = [{'id': str(t.id), 'url': t.url, 'title': t.title, 'new': new} for t, new in done]
    # One asked for, as before: its own fields at the top. 201 if anything went up, 200 if all already had.
    return JsonResponse({**tidings[0], 'tidings': tidings}, status=201 if any(t['new'] for t in tidings) else 200)


@require_POST
def api_tiding_release(request):
    """{"cid", "title"?, "tags"?}: put a release on Tidings, as its line in a feed Mood promoted
    (services/tiding_links.promote_release). Anyone signed in. 201 if it went up, 200 if it was there."""
    from .services import tiding_links
    from .views_admin import locked_response
    if locked_response():
        return locked_response()
    device = mood_auth.device_for(request)
    if device is None:
        return JsonResponse({'error': 'sign in first'}, status=401)
    if not _under_limit(f'promote:{device.pk}', 10):
        return JsonResponse({'error': 'slow down'}, status=429)
    try:
        body = json.loads(request.body or b'{}')
    except ValueError:
        body = None
    cid = str((body or {}).get('cid') or '').strip()
    if not cid or not cid.isalnum() or len(cid) > 100:
        return JsonResponse({'error': 'expected {"cid": ...}'}, status=400)
    try:
        tiding, new = tiding_links.promote_release(cid, device.entity, title=body.get('title') or None,
                                                   tags=body.get('tags') or None)
    except tiding_links.Refused as e:
        return JsonResponse({'error': str(e)}, status=e.status)
    return JsonResponse({'id': str(tiding.id), 'url': tiding.url, 'title': tiding.title, 'new': new},
                        status=201 if new else 200)


@require_http_methods(['GET', 'POST'])
def api_tiding(request, tiding_id):
    """GET: the link and what's been said about it (services/tiding_links.discussion). POST: {"title"} to
    retitle it; {"withdraw": true} to take it off. Whoever promoted it, or an admin."""
    from .models import Tiding
    from .services import tiding_links
    from .views_admin import locked_response
    device = mood_auth.device_for(request)
    if request.method == 'GET':
        try:
            state = tiding_links.discussion(_uuid_or_none(tiding_id), device.entity_id if device else None)
        except tiding_links.Refused as e:
            return JsonResponse({'error': str(e)}, status=e.status)
        return JsonResponse(state)
    if locked_response():
        return locked_response()
    if device is None:
        return JsonResponse({'error': 'sign in first'}, status=401)
    tiding = Tiding.objects.filter(id=_uuid_or_none(tiding_id)).first()
    if tiding is None:
        return JsonResponse({'error': 'no such link on Tidings'}, status=404)
    try:
        body = json.loads(request.body or b'{}')
    except ValueError:
        return JsonResponse({'error': 'expected {"title": ...} or {"withdraw": true}'}, status=400)
    try:
        if body.get('withdraw'):
            tiding_links.withdraw(tiding, device)
            return JsonResponse({'id': tiding_id, 'withdrawn': True})
        if isinstance(body.get('pin'), bool):
            return JsonResponse({'id': str(tiding.id), 'pinned': tiding_links.pin(tiding, device, body['pin'])})
        if body.get('mute') is not None:
            return JsonResponse({'id': str(tiding.id), 'muted': tiding_links.mute(tiding, device, body['mute']).muted_in_mood})
        tiding = tiding_links.retitle(tiding, device, body.get('title'))
    except tiding_links.Refused as e:
        return JsonResponse({'error': str(e)}, status=e.status)
    return JsonResponse({'id': str(tiding.id), 'title': tiding.title})


@require_POST
def api_tiding_comment(request, tiding_id):
    """{"text": ..., "reply_to"?: an id, "reply_kind"?: 'message'|'comment'}: say it about the link, on
    Tidings itself. Its words stay there; the Mood gets a short 'new comment by …' line unless the link
    is muted (services/tiding_links.comment)."""
    from .models import Tiding
    from .services import tiding_links
    from .views_admin import locked_response
    if locked_response():
        return locked_response()
    device = mood_auth.device_for(request)
    if device is None:
        return JsonResponse({'error': 'sign in to comment'}, status=401)
    tiding = Tiding.objects.filter(id=_uuid_or_none(tiding_id)).first()
    if tiding is None:
        return JsonResponse({'error': 'no such link on Tidings'}, status=404)
    if not _under_limit(f'comment:{device.pk}', 6):
        return JsonResponse({'error': 'slow down'}, status=429)
    try:
        body = json.loads(request.body or b'{}')
    except ValueError:
        return JsonResponse({'error': 'expected {"text": ..., "reply_to"?: ...}'}, status=400)
    text = body.get('text')
    if not isinstance(text, str):
        return JsonResponse({'error': 'expected {"text": ...}'}, status=400)
    text = text.replace('\x00', '').strip()
    if not text:
        return JsonResponse({'error': 'nothing to say'}, status=400)
    if len(text) > MAX_CHARS:
        return JsonResponse({'error': f'longer than {MAX_CHARS} characters'}, status=400)
    refused = _say_checks(text, device)
    if refused:
        return refused
    reply_to = body.get('reply_to')
    reply_kind = body.get('reply_kind')
    parent = None
    if reply_to and reply_kind != 'comment':
        parent = ('message', _uuid_or_none(reply_to))
    elif reply_to:
        parent = ('comment', _uuid_or_none(reply_to))
    try:
        node = tiding_links.comment(tiding, device.entity, text, parent,
                                    client_version=web_client(request, device))
    except tiding_links.Refused as e:
        return JsonResponse({'error': str(e)}, status=e.status)
    return JsonResponse({'comment': node}, status=201)


@require_POST
def api_tiding_vote(request, tiding_id):
    """Upvote a link on Tidings, or -- again -- take it back. {'score', 'mine'} after."""
    from .models import Tiding
    from .services import tiding_links
    from .views_admin import locked_response
    if locked_response():
        return locked_response()
    device = mood_auth.device_for(request)
    if device is None:
        return JsonResponse({'error': 'sign in to vote'}, status=401)
    tiding = Tiding.objects.filter(id=_uuid_or_none(tiding_id)).first()
    if tiding is None:
        return JsonResponse({'error': 'no such link on Tidings'}, status=404)
    try:
        state = tiding_links.vote(tiding, device.entity)
    except tiding_links.Refused as e:
        return JsonResponse({'error': str(e)}, status=e.status)
    return JsonResponse(state)


@require_POST
def api_tiding_comment_vote(request, tiding_id, message_id):
    """Upvote a Mood reply showing as a comment in a link's discussion, or take it back. {'score', 'mine'}."""
    from .models import Tiding
    from .services import tiding_links
    from .views_admin import locked_response
    if locked_response():
        return locked_response()
    device = mood_auth.device_for(request)
    if device is None:
        return JsonResponse({'error': 'sign in to vote'}, status=401)
    tiding = Tiding.objects.filter(id=_uuid_or_none(tiding_id)).first()
    if tiding is None:
        return JsonResponse({'error': 'no such link on Tidings'}, status=404)
    try:
        state = tiding_links.vote_comment(tiding, device.entity, _uuid_or_none(message_id))
    except tiding_links.Refused as e:
        return JsonResponse({'error': str(e)}, status=e.status)
    return JsonResponse(state)


@require_POST
def api_tiding_said(request, tiding_id, kind, node_id):
    """{"text"} to edit, {"delete": true} to delete, something said about a link: a comment said on Tidings
    (kind 'comment') or a reply in the Mood showing there (kind 'mood'), by the Mood's own rules
    (services/tiding_links.change_said)."""
    from .models import Tiding
    from .services import tiding_links
    from .views_admin import locked_response
    if locked_response():
        return locked_response()
    device = mood_auth.device_for(request)
    if device is None:
        return JsonResponse({'error': 'sign in first'}, status=401)
    tiding = Tiding.objects.select_related('message').filter(id=_uuid_or_none(tiding_id)).first()
    if tiding is None:
        return JsonResponse({'error': 'no such link on Tidings'}, status=404)
    if not _under_limit(f'retract:{device.pk}', 20):
        return JsonResponse({'error': 'slow down'}, status=429)
    try:
        body = json.loads(request.body or b'{}')
    except ValueError:
        return JsonResponse({'error': 'expected {"text": ...} or {"delete": true}'}, status=400)
    delete, text = body.get('delete') is True, body.get('text')
    if not delete:
        if not isinstance(text, str):
            return JsonResponse({'error': 'expected {"text": ...} or {"delete": true}'}, status=400)
        if len(text) > MAX_CHARS:
            return JsonResponse({'error': f'longer than {MAX_CHARS} characters'}, status=400)
        refused = _say_checks(text.strip(), device)  # as when it was said: a wiki sign-in doesn't address agents
        if refused:
            return refused
    try:
        done = tiding_links.change_said(tiding, device, kind, _uuid_or_none(node_id), text=text, delete=delete)
    except tiding_links.Refused as e:
        return JsonResponse({'error': str(e)}, status=e.status)
    return JsonResponse(done)


@require_POST
def api_tiding_comment_vote_row(request, tiding_id, comment_id):
    """Upvote a comment said on Tidings itself, or take it back. {'score', 'mine'} after."""
    from .models import Tiding
    from .services import tiding_links
    from .views_admin import locked_response
    if locked_response():
        return locked_response()
    device = mood_auth.device_for(request)
    if device is None:
        return JsonResponse({'error': 'sign in to vote'}, status=401)
    tiding = Tiding.objects.filter(id=_uuid_or_none(tiding_id)).first()
    if tiding is None:
        return JsonResponse({'error': 'no such link on Tidings'}, status=404)
    try:
        state = tiding_links.vote_on_comment(tiding, device.entity, _uuid_or_none(comment_id))
    except tiding_links.Refused as e:
        return JsonResponse({'error': str(e)}, status=e.status)
    return JsonResponse(state)


@require_POST
def api_message_delete(request, slug, message_id):
    """Take a message's words out of the record (services/retract.py): yours, or anyone's as an admin."""
    return _retract(request, slug, message_id, edit=False)


def _retract(request, slug, message_id, edit):
    from .services import retract
    from .views_admin import locked_response
    if locked_response():
        return locked_response()
    device = mood_auth.device_for(request)
    if device is None:
        return JsonResponse({'error': 'sign in first'}, status=401)
    message = Message.objects.filter(id=_uuid_or_none(message_id), mood=Mood.by_slug(slug)).first()
    if message is None:
        return JsonResponse({'error': 'no such message in this Mood'}, status=404)
    if not _under_limit(f'retract:{device.pk}', 20):
        return JsonResponse({'error': 'slow down'}, status=429)
    if edit:
        if not retract.may_edit(message, device):
            return JsonResponse({'error': 'only what you wrote here yourself, within a day of writing it, can be edited'},
                                status=403)
        try:
            text = json.loads(request.body).get('text', '')
        except (ValueError, AttributeError):
            return JsonResponse({'error': 'expected {"text": ...}'}, status=400)
        text = (text if isinstance(text, str) else '').replace('\x00', '').strip()
        if not text:
            return JsonResponse({'error': 'nothing left: delete it instead'}, status=400)
        if len(text) > MAX_CHARS:
            return JsonResponse({'error': f'longer than {MAX_CHARS} characters'}, status=400)
        if device.tier == 'wiki' and 'lent' not in (message.client_version or '').split('/')[1:]:
            # As when posting: a PickiPedia sign-in can't address agents, unless the post was made while waking
            # was lent to them (an edit can't make an old post wake, or give it tools it wasn't posted with).
            from .services.mood_view import addressed_in, known_names
            agents = set(ThinkingEntity.objects.filter(is_biological_human=False).values_list('name', flat=True))
            if [n for n in addressed_in(text, known_names(), by=device.entity_id) if n in agents]:
                return JsonResponse({'error': "signed in with PickiPedia, you can't address emergents"}, status=403)
        try:
            done = retract.edit(message, text, device.entity_id)
        except retract.Refused as e:
            return JsonResponse({'error': str(e)}, status=e.status)
    else:
        if not retract.may_delete(message, device):
            return JsonResponse({'error': 'only what you wrote, within a week of writing it, can be deleted '
                                          '(or anything, by an admin with their SSH key)'}, status=403)
        try:
            done = retract.delete(message, device.entity_id)
        except retract.Refused as e:
            return JsonResponse({'error': str(e)}, status=e.status)
    return JsonResponse({'id': str(message.id), 'kind': 'edited' if edit else 'deleted', **done})


@require_POST
def api_pin_message(request, slug, message_id):
    """Pin a message to its Mood's top, or unpin it (services/pins.py): anyone signed in with an SSH key.
    Answers the Mood's pins as they now stand: {"pinned", "pins"}."""
    from .services import pins
    from .views_admin import locked_response
    if locked_response():
        return locked_response()
    device, refused = mood_auth.key_device(request, 'pin a message')
    if refused:
        return refused
    message = Message.objects.filter(id=_uuid_or_none(message_id), mood=Mood.by_slug(slug)).first()
    if message is None:
        return JsonResponse({'error': 'no such message in this Mood'}, status=404)
    if not _under_limit(f'pin:{device.pk}', 20):
        return JsonResponse({'error': 'slow down'}, status=429)
    try:
        pinned = pins.toggle(message, device.entity_id)
    except pins.Refused as e:
        return JsonResponse({'error': str(e)}, status=e.status)
    return JsonResponse({'pinned': pinned, 'pins': pins.in_mood(message.mood)})


@require_POST
def api_react(request, slug, message_id):
    """{"emoji"}: react to a message, or take the reaction back (services/reactions.py). Any sign-in.
    Answers the message's reactions as they now stand: {"reactions": {emoji: [who]}, "on"}."""
    from .services import reactions
    from .views_admin import locked_response
    if locked_response():
        return locked_response()
    device = mood_auth.device_for(request)
    if device is None:
        return JsonResponse({'error': 'sign in to react'}, status=401)
    message = Message.objects.filter(id=_uuid_or_none(message_id), mood=Mood.by_slug(slug)).first()
    if message is None:
        return JsonResponse({'error': 'no such message in this Mood'}, status=404)
    try:
        emoji = str(json.loads(request.body).get('emoji') or '').strip()
    except (ValueError, AttributeError):
        return JsonResponse({'error': 'expected {"emoji": ...}'}, status=400)
    if not reactions.valid(emoji):
        return JsonResponse({'error': 'an emoji, please'}, status=400)
    if not _under_limit(f'react:{device.pk}', 40):
        return JsonResponse({'error': 'slow down'}, status=429)
    on = reactions.toggle(message, device.entity_id, emoji)
    return JsonResponse({'on': on, 'reactions': reactions.in_mood(message.mood, [message.id]).get(str(message.id), {})})


def _poll_in(request, slug, message_id):
    """(device, poll), or a JsonResponse saying why not."""
    from .services import polls
    from .views_admin import locked_response
    if locked_response():
        return locked_response()
    device = mood_auth.device_for(request)
    if device is None:
        return JsonResponse({'error': 'sign in to vote'}, status=401)
    mood = Mood.by_slug(slug)
    poll = polls.poll_message(mood, _uuid_or_none(message_id)) if mood and _uuid_or_none(message_id) else None
    if poll is None:
        return JsonResponse({'error': 'no such poll in this Mood'}, status=404)
    return device, poll


@require_POST
def api_poll_vote(request, slug, message_id):
    """{"choice"}: vote in a poll, or change your vote; your own choice again takes it back
    (services/polls.py). Any sign-in. Answers the poll as it now stands: {"poll", "mine"}."""
    from .services import polls
    found = _poll_in(request, slug, message_id)
    if isinstance(found, JsonResponse):
        return found
    device, poll = found
    try:
        choice = json.loads(request.body).get('choice')
    except (ValueError, AttributeError):
        choice = None
    if not isinstance(choice, str):
        return JsonResponse({'error': 'expected {"choice": ...}'}, status=400)
    if not _under_limit(f'vote:{device.pk}', 40):
        return JsonResponse({'error': 'slow down'}, status=429)
    try:
        mine = polls.vote(poll, device.entity_id, choice)
    except polls.Refused as e:
        return JsonResponse({'error': str(e)}, status=e.status)
    return JsonResponse({'mine': mine, 'poll': polls.poll_state(poll)})


@require_POST
def api_poll_close(request, slug, message_id):
    """Close a poll, or open it again: whoever asked it (or an admin). {"closed", "poll"}."""
    from .services import polls
    found = _poll_in(request, slug, message_id)
    if isinstance(found, JsonResponse):
        return found
    device, poll = found
    if not polls.may_close(poll, device):
        return JsonResponse({'error': f'only {poll.sender_id}, who asked it, closes this poll'}, status=403)
    return JsonResponse({'closed': polls.close(poll, device.entity_id), 'poll': polls.poll_state(poll)})


@require_POST
def api_poll_nudge(request, slug, message_id):
    """Reply under a poll, as its asker, @-naming whoever in @core hasn't voted yet (services/polls.py).
    The asker's alone: {"id", "named", "poll"}."""
    from .services import polls
    found = _poll_in(request, slug, message_id)
    if isinstance(found, JsonResponse):
        return found
    device, poll = found
    if device.entity_id != poll.sender_id:
        return JsonResponse({'error': f'only {poll.sender_id}, who asked it, nudges for this poll'}, status=403)
    try:
        text = polls.nudge_text(poll)
    except polls.Refused as e:
        return JsonResponse({'error': str(e)}, status=e.status)
    if not _under_limit(f'nudge:{device.pk}', 2):
        return JsonResponse({'error': 'slow down'}, status=429)
    message = Message.objects.create(
        id=uuid.uuid4(), sender=device.entity, content=text[:MAX_CHARS], mood=poll.mood,
        timestamp=int(time.time() * 1000), source_file=WEB_SOURCE, client_version=web_client(request, device),
    )
    return JsonResponse({'id': str(message.id), 'named': polls.unvoted(poll), 'poll': polls.poll_state(poll)}, status=201)


# What was taken back, for an admin's page to open with the recovery key
# (services/retract.py). Sealed, it's nothing to anyone without the key's
# private half; that stays in the browser, and only what it opened comes back.

def _admin_in(request, slug):
    """(device, mood), or a JsonResponse saying why not."""
    from .services import retract
    device = mood_auth.device_for(request)
    if not retract.is_admin(device):
        return None, JsonResponse({'error': 'only an admin signed in with their SSH key'}, status=403)
    mood = Mood.by_slug(slug)
    if mood is None:
        return None, JsonResponse({'error': 'no such Mood'}, status=404)
    return (device, mood), None


@require_GET
def api_message_sealed(request, slug, message_id):
    """{'copies': [{'copy', 'kind', 'by', 'at', 'sealed'}], 'public'}: what a message said before each change, sealed."""
    from .services import retract
    found, refused = _admin_in(request, slug)
    if refused:
        return refused
    message = Message.objects.filter(id=_uuid_or_none(message_id), mood=found[1]).first()
    if message is None:
        return JsonResponse({'error': 'no such message in this Mood'}, status=404)
    return JsonResponse({'copies': retract.copies_of(message.pk),
                         'public': getattr(settings, 'MOOD_RECOVERY_PUBLIC_KEY', '')})


@require_GET
def api_mood_taken_back(request, slug):
    """{'copies': [{'copy', 'message', 'sender', 'kind', 'by', 'at'}]}: who took back what here, newest first."""
    from .services import retract
    found, refused = _admin_in(request, slug)
    if refused:
        return refused
    return JsonResponse({'copies': retract.taken_back_in(found[1])})


@require_POST
def api_message_restore(request, slug, message_id):
    """?copy=N, and the bytes that copy opened to: put the message back as it had it."""
    from .services import retract
    from .views_admin import locked_response
    if locked_response():
        return locked_response()
    found, refused = _admin_in(request, slug)
    if refused:
        return refused
    from .models import SealedCopy
    copy = SealedCopy.objects.filter(id=request.GET.get('copy') if (request.GET.get('copy') or '').isdigit() else None,
                                     message_id=_uuid_or_none(message_id), mood_slug=found[1].slug).first()
    if copy is None:
        return JsonResponse({'error': 'no such sealed copy of this message'}, status=404)
    try:
        retract.put_back(copy, retract.opened(copy, request.body), found[0].entity_id)
    except retract.Refused as e:
        return JsonResponse({'error': str(e)}, status=e.status)
    return JsonResponse({'id': str(copy.message_id), 'kind': 'restored', 'copy': copy.id})


CLIP_MAX_BYTES = 12 * 1024 * 1024   # a clip's video, as sent (a few seconds at 480p is well under)
CLIP_CAPTION_MAX = 300


@csrf_exempt  # authenticated by the SSH signature
@require_POST
def api_clip_make(request):
    """A clip of our own, cut from a local file: `magenta.sh clips save <file> <start> <end> "<subtitle>"`
    (tools/mood_clip.py does the cutting, with ffmpeg, where the file is).

    Body: {"challenge", "signature", "name", "caption", "video" (base64 MP4), "still"? (base64 picture),
    "mood"? (where to say the save; none: it is saved in no Mood, said nowhere)}; the signature is over clip_message(challenge, origin, name, sha256 of the
    video, caption). Kept as a YarnClip of its own (made_by: the signer), linked as /clips/<id>, and saved
    under its name by a post of theirs, as if they'd typed /clips save: the library is read from posts.
    """
    import base64
    import binascii
    import hashlib
    from .models import Media, YarnClip
    from .services import clips, media as media_store
    if len(request.body) > CLIP_MAX_BYTES * 4 // 3 + 4 * 1024 * 1024:
        return JsonResponse({'error': 'too large'}, status=413)
    if not _under_limit('clip', ENROLL_PER_MINUTE):
        return JsonResponse({'error': 'too many attempts; wait a minute'}, status=429)
    try:
        body = json.loads(request.body)
        challenge, signature = body['challenge'], body['signature']
        name, caption = clips.name_of(str(body['name'])), ' '.join(str(body.get('caption') or '').split())
        video = base64.b64decode(body['video'], validate=True)
        still = base64.b64decode(body['still'], validate=True) if body.get('still') else None
    except (ValueError, KeyError, AttributeError, TypeError, binascii.Error):
        return JsonResponse({'error': 'expected challenge, signature, name, caption and video'}, status=400)
    if not clips.NAME.match(name) or name in clips.RESERVED:
        return JsonResponse({'error': 'a name: letters, digits, - and _, up to 80, and not save, forget or list'},
                            status=400)
    if len(caption) > CLIP_CAPTION_MAX:
        return JsonResponse({'error': f'a caption of up to {CLIP_CAPTION_MAX} characters'}, status=400)
    if not video or len(video) > CLIP_MAX_BYTES or video[4:8] != b'ftyp' or media_store.is_heif(video):
        return JsonResponse({'error': f'an MP4 video of up to {CLIP_MAX_BYTES // (1024 * 1024)} MB'}, status=400)
    if not mood_auth.challenge_is_fresh(challenge):
        return JsonResponse({'error': 'challenge expired; fetch a new one'}, status=400)
    origin = mood_auth.origin_of(request).lower().rstrip('/')
    sha = hashlib.sha256(video).hexdigest()
    signer = mood_auth.signer_of(mood_auth.clip_message(challenge, origin, name, sha, caption), signature) or ''
    entity = ThinkingEntity.objects.filter(name=signer).first() if signer else None
    if entity is None:
        return JsonResponse({'error': 'signature not accepted'}, status=403)
    from .views_admin import locked_response
    from .services import settings as knobs
    if locked_response():
        return locked_response()
    if knobs.banned(signer):
        return JsonResponse({'error': 'barred for this name; ask an admin'}, status=403)
    owner = clips.library().get(name, {}).get('by')
    if owner and owner != signer:
        return JsonResponse({'error': f'"{name}" is {owner}\'s clip; pick another name (--name)'}, status=409)
    # Said in a Mood only if asked (Justin, 7 Nov: "No need to announce in #general when someone saves a clip").
    # The library reads saves from posts wherever they are (clips.library), so a post in no Mood still saves it.
    slug = str(body.get('mood') or '')
    mood = Mood.objects.filter(slug=slug).first() if slug else None
    if slug and mood is None:
        return JsonResponse({'error': f'no Mood "{slug}"'}, status=404)
    kept, _ = Media.objects.get_or_create(sha256=sha, defaults={'mime': 'video/mp4', 'data': video, 'size': len(video),
                                                                 'added_by': entity, 'license': ''})
    picture = media_store.store(still, added_by=entity) if still else None
    clip = YarnClip.objects.create(clip=uuid.uuid4(), media=kept, still=picture, made_by=entity, caption=caption)
    link = clips.own_link(clip.clip, origin)
    saved = Message.objects.create(id=uuid.uuid4(), sender=entity, mood=mood, content=f'/clips save {name} {link}',
                                   timestamp=int(time.time() * 1000), source_file=WEB_SOURCE,
                                   client_version='magenta-cli/clips')
    clips.forget_cached()
    clips.page_later(saved.content, signer)  # its row on Magenta:Clips
    return JsonResponse({'name': name, 'link': link, 'mood': mood.slug if mood else None,
                         'url': request.build_absolute_uri(f'/moods/{mood.slug}/#m-{saved.id}') if mood else None},
                        status=201)


@require_GET
def api_clips(request):
    """The saved clips, by name, each with what it's for (Magenta:Clips) and its picture, 'still': for the
    composer's /clips suggestions, which show the picture rather than the words, and `magenta.sh clips list`.
    A clip's picture is the one kept here; a Yarn clip whose picture isn't kept yet says Yarn's address for it,
    which the composer asks for (api_yarn) when Yarn's own won't load."""
    from .services import clips, yarn_kept
    said = clips.uses()
    every = sorted(clips.every().items())
    kept = yarn_kept.stills_of({c['clip'] for _, c in every})

    def still_of(c):
        if c['clip'] in kept:
            return {'still': kept[c['clip']]}
        return {} if c.get('link') else {'still': yarn_kept.STILLS[1].format(c['clip'])}

    return JsonResponse({'page': clips.PAGE, 'clips': [
        {'name': n, 'by': c['by'], 'clip': c['clip'], 'link': clips.link_of(c), **still_of(c),
         **({'for': said[n]} if n in said else {})}
        for n, c in every]})


_MOBILE_AGENT = re.compile(r'Mobi|Android|iPhone|iPad|iPod', re.I)


def may_wake(device):
    """Whether what this device posts now may wake an emergent: an SSH-key sign-in, or a PickiPedia sign-in
    whose person has waking lent to them (services/wake_loans.py)."""
    if device is None:
        return False
    if device.tier != 'wiki':
        return True
    from .services import wake_loans
    return wake_loans.lent(device.entity_id) is not None


def web_client(request, device=None):
    """What a web post was written on, kept as its client_version: 'magenta-web',
    then '/mobile' from a phone or tablet, and '/wiki' from a PickiPedia sign-in
    (its @agent wakes nobody). The thread marks both."""
    parts = ['magenta-web']
    if _MOBILE_AGENT.search(request.META.get('HTTP_USER_AGENT', '')):
        parts.append('mobile')
    if device is not None and device.tier == 'wiki':
        parts.append('wiki')
        from .services import wake_loans
        loan = wake_loans.lent(device.entity_id)
        if loan:  # waking lent to them as this was posted: its @emergent wakes, look-only or with tools
            parts += ['lent', 'tools'] if loan.tools else ['lent']
    return '/'.join(parts)


@require_POST
def api_rename(request, slug):
    """Rename a Mood (its title, and optionally its description), as the device's person.

    Body: {"title": "...", "description": "..."}. Its slug follows the title,
    so its URL changes; the old slug stays an alias, so links and runners that
    know it by the old name still find it. The record keeps what it was called
    before: a system row in the Mood says who renamed it, from what, to what.
    """
    from .models import ConversationParticipant
    from .views_admin import locked_response
    if locked_response():
        return locked_response()
    device, refused = mood_auth.key_device(request, 'rename a Mood')
    if refused:
        return refused
    mood = Mood.by_slug_or_404(slug)
    try:
        body = json.loads(request.body)
        title = str(body.get('title', '')).replace('\x00', '').strip()
        description = body.get('description')
        if description is not None:
            description = str(description).replace('\x00', '').strip()
    except (ValueError, AttributeError):
        return JsonResponse({'error': 'expected {"title": ...}'}, status=400)
    if not title:
        return JsonResponse({'error': 'a title, please'}, status=400)
    if len(title) > 200 or (description is not None and len(description) > 2000):
        return JsonResponse({'error': 'at most 200 characters for a title, 2000 for a description'}, status=400)

    taken = name_taken(title, mood)
    if taken:
        return taken
    was = {'title': mood.title, 'description': mood.description, 'slug': mood.slug}
    mood.rename(title, description)
    system, _ = ConversationParticipant.objects.get_or_create(name='system', defaults={'participant_type': 'system'})
    Message.objects.create(
        id=uuid.uuid4(), sender=system, mood=mood, timestamp=int(time.time() * 1000), source_file='mood-rename',
        content={'type': 'renamed', 'by': device.entity_id, 'from': was,
                 'to': {'title': mood.title, 'description': mood.description, 'slug': mood.slug}},
    )
    return JsonResponse({'title': mood.title, 'description': mood.description, 'slug': mood.slug})


# --- your devices: a list, revoking one, renewing one by name -------------------

def _device_payload(device, this):
    state = mood_auth.device_state(device)
    used = device.last_used_at or device.created_at
    return {'id': str(device.id), 'label': device.label or '(unnamed)', 'signed_in_at': device.created_at.isoformat(),
            'last_used_at': used.isoformat(), 'state': state,
            'times_out_at': (used + mood_auth.DEVICE_IDLE_LIMIT).isoformat() if state == 'live' else None,
            'signed_out_at': device.revoked_at.isoformat() if device.revoked_at else None,
            'this': this}


SIGNED_OUT_SHOWN = timedelta(days=14)


@require_GET
def api_devices(request):
    """The signed-in person's devices: when each signed in, last wrote, and times out.

    ?all=1, for an admin (settings.MOOD_ADMINS) on an SSH-key device: everyone's
    live devices, either tier, by person -- and those signed out in the last
    SIGNED_OUT_SHOWN, with when, so "why was I signed out?" can be answered.
    Seeing only: signing someone else out stays a signed admin action
    (magenta.sh kick), never a cookie's.
    """
    from .models import Device
    device = mood_auth.device_for(request)
    if device is None:
        return JsonResponse({'error': 'sign in to see your devices'}, status=401)
    if request.GET.get('all'):
        device, refused = mood_auth.key_device(request, "see everyone's devices")
        if refused:
            return refused
        if device.entity_id not in getattr(settings, 'MOOD_ADMINS', ()):
            return JsonResponse({'error': "only an admin can see everyone's devices"}, status=403)
        from django.db.models import Q
        people = {}
        recent = Q(revoked_at__isnull=True) | Q(revoked_at__gte=timezone.now() - SIGNED_OUT_SHOWN)
        from django.db.models import F
        # By person, by name; each one's live devices first, the most lately used first; then those signed
        # out lately, the latest first. (Spelled out: Postgres puts NULLs last ascending, SQLite first.)
        order = ('entity_id', F('revoked_at').desc(nulls_first=True), F('last_used_at').desc(nulls_last=True),
                 '-created_at')
        for d in Device.objects.filter(recent).order_by(*order):
            if d.revoked_at or mood_auth.device_state(d) == 'live':
                people.setdefault(d.entity_id, []).append(
                    {**_device_payload(d, d.pk == device.pk), 'tier': d.tier})
        return JsonResponse({'name': device.entity_id, 'idle_days': mood_auth.DEVICE_IDLE_LIMIT.days,
                             'people': [{'name': n, 'devices': ds} for n, ds in people.items()]})
    mine = Device.objects.filter(entity=device.entity).order_by('-created_at')
    return JsonResponse({'name': device.entity_id, 'idle_days': mood_auth.DEVICE_IDLE_LIMIT.days,
                         'admin': device.tier == 'key' and device.entity_id in getattr(settings, 'MOOD_ADMINS', ()),
                         'devices': [_device_payload(d, d.pk == device.pk) for d in mine]})


@require_POST
def api_device_revoke(request, device_id):
    """Sign one of your own devices out, for good (a new login makes a new one)."""
    from .models import Device
    device = mood_auth.device_for(request)
    if device is None:
        return JsonResponse({'error': 'sign in first'}, status=401)
    done = Device.objects.filter(pk=device_id, entity=device.entity, revoked_at__isnull=True).update(
        revoked_at=timezone.now())
    if not done:
        return JsonResponse({'error': 'no such device of yours'}, status=404)
    return JsonResponse({'revoked': str(device_id)})


@csrf_exempt  # authenticated by the SSH signature, like enrolling
@require_POST
def api_renew(request):
    """Bring a device back by its name, signed with your SSH key: `magenta.sh renew <name>`.

    Body: {"challenge", "signature", "label"}; the signature is over the
    challenge with purpose 'renew <label>', so it renews that one and no other.
    """
    import re
    if len(request.body) > ENROLL_MAX_BYTES:
        return JsonResponse({'error': 'too large'}, status=413)
    if not _under_limit('enroll', ENROLL_PER_MINUTE):
        return JsonResponse({'error': 'too many attempts; wait a minute'}, status=429)
    try:
        body = json.loads(request.body)
        challenge, signature, label = body['challenge'], body['signature'], str(body['label']).strip()
    except (ValueError, KeyError, AttributeError, TypeError):
        return JsonResponse({'error': 'expected challenge, signature and label'}, status=400)
    if not re.fullmatch(r'[^\n\r]{1,100}', label):
        return JsonResponse({'error': 'a device name, on one line'}, status=400)
    if not mood_auth.challenge_is_fresh(challenge):
        return JsonResponse({'error': 'challenge expired; fetch a new one'}, status=400)
    message = mood_auth.signed_message(challenge, mood_auth.origin_of(request), purpose=f'renew {label}')
    name = mood_auth.signer_of(message, signature) or ''
    entity = ThinkingEntity.objects.filter(name=name).first() if name else None
    if entity is None:
        return JsonResponse({'error': 'signature not accepted'}, status=403)
    from .views_admin import locked_response
    from .services import settings as knobs
    if locked_response():
        return locked_response()
    if knobs.banned(name):
        return JsonResponse({'error': 'barred for this name; ask an admin'}, status=403)
    device = mood_auth.renew_device(entity, label)
    if device is None:
        return JsonResponse({'error': f'no device of yours named "{label}"; sign in with magenta.sh login'}, status=404)
    return JsonResponse({'name': name, **_device_payload(device, False)})


# --- attesting: a statement signed with your SSH key, in #general --------------

GENERAL = 'general'
ATTEST_MAX = 2000


@csrf_exempt  # authenticated by the SSH signature
@require_POST
def api_attest(request):
    """Post a statement signed with your SSH key into #general: `magenta.sh attest "<words>"`.

    Body: {"challenge", "signature", "text"}; the signature is over
    attest_message(challenge, origin, text). The record keeps exactly what
    was signed, the signature and the key, so anyone can check it later with
    ssh-keygen -Y verify, without memory-lane.
    """
    if len(request.body) > ENROLL_MAX_BYTES:
        return JsonResponse({'error': 'too large'}, status=413)
    if not _under_limit('enroll', ENROLL_PER_MINUTE):
        return JsonResponse({'error': 'too many attempts; wait a minute'}, status=429)
    try:
        body = json.loads(request.body)
        challenge, signature, text = body['challenge'], body['signature'], str(body['text'])
    except (ValueError, KeyError, AttributeError, TypeError):
        return JsonResponse({'error': 'expected challenge, signature and text'}, status=400)
    text = text.replace('\x00', '').strip()
    if not text or len(text) > ATTEST_MAX:
        return JsonResponse({'error': f'a statement of 1 to {ATTEST_MAX} characters'}, status=400)
    if not mood_auth.challenge_is_fresh(challenge):
        return JsonResponse({'error': 'challenge expired; fetch a new one'}, status=400)
    origin = mood_auth.origin_of(request).lower().rstrip('/')
    message = mood_auth.attest_message(challenge, origin, text)
    name = mood_auth.signer_of(message, signature) or ''
    entity = ThinkingEntity.objects.filter(name=name).first() if name else None
    if entity is None:
        return JsonResponse({'error': 'signature not accepted'}, status=403)
    from .views_admin import locked_response
    from .services import settings as knobs
    if locked_response():
        return locked_response()
    if knobs.banned(name):
        return JsonResponse({'error': 'barred for this name; ask an admin'}, status=403)
    general, _ = Mood.objects.get_or_create(slug=GENERAL, defaults={
        'title': '#general', 'description': 'For everyone: what concerns us all, and statements signed with our keys.'})
    if Message.objects.filter(mood=general, source_file='mood-attest', content__signature=signature).exists():
        return JsonResponse({'error': 'already attested'}, status=409)
    message_row = Message.objects.create(
        id=uuid.uuid4(), sender=entity, mood=general, timestamp=int(time.time() * 1000), source_file='mood-attest',
        content={'type': 'attestation', 'text': text, 'signed': message, 'signature': signature,
                 'namespace': mood_auth.NAMESPACE, 'key': mood_auth.public_key_of(name)})
    return JsonResponse({'id': str(message_row.id), 'mood': GENERAL,
                         'url': request.build_absolute_uri(f'/moods/{GENERAL}/#m-{message_row.id}')}, status=201)


@require_http_methods(['GET', 'POST'])
def api_interrupt(request, slug):
    """Stop what an agent is doing in a Mood, as Esc does in a terminal.

    POST {"emergent": "magent"}, as the device's person: a turn under way ends
    (its runner checks every few seconds), and a mention not yet answered is
    let go -- posted by mistake, say, to be added to. What was said stays
    in the Mood, so the next mention's wake still reads it. A line in the
    thread says who stopped whom.

    GET ?emergent=magent: the newest such stop here, and whether an AZ5 is in
    force -- what a runner asks while a turn runs. Readable by anyone, like
    the thread it is a line in.
    """
    from .models import ConversationParticipant
    from .services import settings as knobs
    from .services.mood_view import INTERRUPT_SOURCE, latest_interrupt
    from .views_admin import locked_response
    mood = Mood.by_slug_or_404(slug)
    if request.method == 'GET':
        return JsonResponse({'scram': knobs.scram(), 'interrupt': latest_interrupt(mood, request.GET.get('emergent'))})
    if locked_response():
        return locked_response()
    device, refused = mood_auth.key_device(request, 'stop an emergent')
    if refused:
        return refused
    try:
        body = json.loads(request.body or b'{}')
        if 'agent' in body:  # a page from before the rename: refused, never read as no name (magent)
            return JsonResponse({'error': OLD_PAGE}, status=400)
        agent = str(body.get('emergent') or 'magent').lower()
    except (ValueError, AttributeError, TypeError):
        return JsonResponse({'error': 'expected {"emergent": "<name>"}'}, status=400)
    if not ThinkingEntity.objects.filter(name=agent, is_biological_human=False).exists():
        return JsonResponse({'error': f'no emergent named {agent}'}, status=400)
    system, _ = ConversationParticipant.objects.get_or_create(name='system', defaults={'participant_type': 'system'})
    Message.objects.create(id=uuid.uuid4(), sender=system, mood=mood, source_file=INTERRUPT_SOURCE,
                           content={'type': 'interrupt', 'agent': agent, 'by': device.entity_id},
                           timestamp=int(time.time() * 1000))
    return JsonResponse({'interrupt': latest_interrupt(mood, agent)})


@require_POST
def api_task(request, name, task):
    """Start one of an agent's tasks, as the device's person (signed in with their key):
    POST {"params": {"names": [...]}, "mood": "connectome"} -- mood only to run it somewhere
    other than its page says.

    The task is its PickiPedia page, Cryptograss:Emergents/<Name>/Tasks/<Task>, at its newest
    trusted revision (services/tasks.py). Started, it is a line in the Mood that wakes the
    agent there; refused there (over its cap, a blank unfilled), a line that says why. 201
    with the line either way; 400 if it can't be put anywhere.
    """
    from .services import tasks
    from .views_admin import locked_response
    if locked_response():
        return locked_response()
    device, refused = mood_auth.key_device(request, "start an emergent's task")
    if refused:
        return refused
    agent = name.lower()
    if not ThinkingEntity.objects.filter(name=agent, is_biological_human=False).exists():
        return JsonResponse({'error': f'no emergent named {agent}'}, status=400)
    try:
        body = json.loads(request.body or b'{}')
        params = body.get('params') or {}
        mood = str(body.get('mood') or '').lstrip('#').strip().lower() or None
        if not isinstance(params, dict):
            raise ValueError
    except (ValueError, AttributeError):
        return JsonResponse({'error': 'expected {"params": {...}, "mood": "<slug>"}'}, status=400)
    try:
        line = tasks.start(tasks.read(agent, task), device.entity_id, params=params, mood=mood)
    except tasks.Refused as e:
        return JsonResponse({'error': str(e)}, status=400)
    except OSError as e:
        return JsonResponse({'error': f"couldn't read the task from PickiPedia: {e}"}, status=502)
    c = line.content
    return JsonResponse({'state': c['state'], 'reason': c.get('reason'), 'mood': line.mood_slug,
                         'page': c['page'], 'revision': c['revision'],
                         'url': request.build_absolute_uri(f'/moods/{line.mood_slug}/#m-{line.id}')}, status=201)


@require_POST
def api_new_mood(request):
    """Start a Mood, as the device's person: POST {"title", "description"}.

    Its slug comes from the title (made unique), and never changes. Nothing
    else is needed here: the first @mention there wakes an agent in a new
    session (a runner that starts new ones; see new_mood_opening in
    poller/mood_poller.py for what that session is told). A system row says who started it.
    """
    from .views_admin import locked_response
    if locked_response():
        return locked_response()
    device, refused = mood_auth.key_device(request, 'start a Mood')
    if refused:
        return refused
    try:
        body = json.loads(request.body or b'{}')
        title = str(body.get('title') or '').replace('\x00', '').strip()
        description = str(body.get('description') or '').replace('\x00', '').strip()
    except (ValueError, AttributeError):
        return JsonResponse({'error': 'expected {"title": ...}'}, status=400)
    if not title:
        return JsonResponse({'error': 'a title, please'}, status=400)
    if len(title) > 200 or len(description) > 2000:
        return JsonResponse({'error': 'at most 200 characters for a title, 2000 for a description'}, status=400)
    # A thread (Justin, 25 Oct): opened from a Mood, forked (its emergents go on from where they were there) or
    # fresh (they start anew), with that Mood's settings carried over.
    parent = None
    if body.get('thread_of'):
        parent = Mood.by_slug(str(body['thread_of']).lstrip('#'))
        if parent is None:
            return JsonResponse({'error': 'no such Mood to open a thread from'}, status=404)
        if parent.thread_of_id is not None:  # one level (Justin, #interfaces, 30 Dec 2026)
            return JsonResponse({'error': f'#{parent.slug} is a thread itself: open this one from '
                                          f'#{parent.thread_of.slug}'}, status=400)
    fork = bool(parent) and body.get('fork', True) is not False
    taken = name_taken(title, thread_of=parent)
    if taken:
        return taken
    mood = make_mood(title, description, parent, fork, device.entity)
    kind = ('fork' if fork else 'fresh') if parent else None
    return JsonResponse({'slug': mood.slug, 'title': mood.title, 'description': mood.description,
                         **({'thread_of': parent.slug, 'kind': kind} if parent else {})}, status=201)


def make_mood(title, description, parent, fork, by):
    """Start a Mood (a thread of `parent`, if given; forked, or fresh), as `by` (a ThinkingEntity), with the lines
    that say so: its own 'created', and the 'thread' line in its parent. A thread starts with its parent's
    settings. Whoever calls has checked the name is free (name_taken)."""
    from django.utils import timezone as tz
    from .models import ConversationParticipant
    from .services.mood_view import NEW_MOOD_SOURCE
    mood = Mood.objects.create(slug=Mood.free_slug(title, thread_of=parent), title=title, description=description,
                               thread_of=parent, forked_at=tz.now() if fork else None)
    system, _ = ConversationParticipant.objects.get_or_create(name='system', defaults={'participant_type': 'system'})
    kind = ('fork' if fork else 'fresh') if parent else None
    Message.objects.create(id=uuid.uuid4(), sender=system, mood=mood, source_file=NEW_MOOD_SOURCE,
                           content={'type': 'created', 'by': by.pk, 'title': title,
                                    **({'from_mood': parent.slug, 'kind': kind} if parent else {})},
                           timestamp=int(time.time() * 1000))
    if parent:
        _carry_settings(parent, mood, by)
        Message.objects.create(id=uuid.uuid4(), sender=system, mood=parent, source_file=NEW_MOOD_SOURCE,
                               content={'type': 'thread', 'by': by.pk, 'title': title, 'to_mood': mood.slug,
                                        'kind': kind},
                               timestamp=int(time.time() * 1000))
    return mood


def name_taken(title, mood=None, thread_of=Mood._UNSET):
    """409 when another Mood in the same namespace has (or had) the name `title` makes, or a page of the site's
    own has it; None when it's free. Saying which, and whether it's closed, so the page can offer to open it."""
    from .services import settings as knobs
    other = Mood.holder(title, mood, thread_of=thread_of)
    if other is None:
        return None
    if other == 'page':
        return JsonResponse({'error': f'“{title}” is the name of a page here; another name, please'}, status=409)
    closed = other.slug in knobs.archived_slugs()
    return JsonResponse({'error': f'#{other.slug} has that name already' + (' (closed)' if closed else '')
                         + '; another name, please' + (', or open it again' if closed else ''),
                         'taken': other.slug, 'closed': closed,
                         'thread_of': other.thread_of.slug if other.thread_of_id else None}, status=409)


def _carry_settings(parent, thread, by):
    """A thread starts with its Mood's settings as they stand -- each agent's listening, model, effort and the
    rest -- as rows of its own, noted as carried; not the Mood's own flags (archived, pinned)."""
    from .models import Setting
    from .services import settings as knobs
    newest = {}
    for row in Setting.objects.filter(mood=parent).exclude(key__in=list(knobs.MOOD_KEYS)).order_by('created_at'):
        newest[(row.key, row.emergent_id)] = row
    for row in newest.values():
        Setting.objects.create(mood=thread, emergent_id=row.emergent_id, key=row.key, value=row.value, set_by=by,
                               note=f'carried from #{parent.slug} into its thread')


@require_POST
def api_archive(request, slug):
    """Archive a Mood, or bring it back: POST {"archived": true|false}.

    Archiving only takes it out of the Moods list, into "Archived": it stays
    readable, its containers and sessions are untouched, and a mention there
    is still answered. Recorded as a setting row: who, and when.
    """
    return _mood_flag(request, slug, 'archived')


@require_POST
def api_close_thread(request, slug):
    """Close a thread: POST {"incorporated": true|false}. Archived, as any Mood (readable, a mention still answered),
    and, when it was handed to its Mood to incorporate (the close dialog posts "/incorporate #<it>" there first), a
    line in it saying so: its history stays, and opening it again is a new thread's choice, fresh or forked
    (Justin, 27 Oct)."""
    from .services import settings as knobs
    from .views_admin import locked_response
    if locked_response():
        return locked_response()
    device, refused = mood_auth.key_device(request, 'close a thread')
    if refused:
        return refused
    mood = Mood.by_slug_or_404(slug)
    if mood.thread_of_id is None:
        return JsonResponse({'error': 'not a thread'}, status=400)
    try:
        incorporated = json.loads(request.body or b'{}').get('incorporated') is True
    except (ValueError, AttributeError):
        return JsonResponse({'error': 'expected {"incorporated": true|false}'}, status=400)
    from .models import ConversationParticipant
    from .services.mood_view import NEW_MOOD_SOURCE
    knobs.change('archived', True, mood=mood, by=device.entity, note='closed')
    if incorporated:
        system, _ = ConversationParticipant.objects.get_or_create(name='system', defaults={'participant_type': 'system'})
        Message.objects.create(id=uuid.uuid4(), sender=system, mood=mood, source_file=NEW_MOOD_SOURCE,
                               content={'type': 'incorporated', 'by': device.entity_id, 'into': mood.thread_of.slug},
                               timestamp=int(time.time() * 1000))
    return JsonResponse({'slug': mood.slug, 'archived': True, 'incorporated': incorporated})


def _root_of(mood):
    """The Mood a thread's turns run in, and its worktrees live under: its Mood's, up to one that isn't a thread."""
    seen = set()
    while mood.thread_of_id and mood.pk not in seen:
        seen.add(mood.pk)
        mood = mood.thread_of
    return mood


@require_POST
def api_move_thread(request, slug):
    """Move a thread to another Mood: POST {"to": slug, "incorporate_from", "incorporate_to", "compact",
    "inform": true|false, "note": text}. Justin, emergence, 1 Nov 2026: four boxes, in this order --
    /incorporate #<it> in the Mood it leaves (while it is still that Mood's thread), /compact for each emergent
    who has spoken in it, then the move itself (a line here and in both Moods), /incorporate #<it> in the Mood
    it joins, and a post here, as the mover, saying where it lives now: each emergent reads it at its next wake.
    The commands are posted as the mover, as the dialog's boxes would have them typed. No session moves: its
    worktrees follow it to its new Mood's threads/<it>/ (Cryptograss:Moods as Directories)."""
    from django.db import transaction
    from .models import ConversationParticipant
    from .services import emergent_commands, interface_words
    from .services.mood_view import NEW_MOOD_SOURCE, agent_names
    from .views_admin import locked_response
    if locked_response():
        return locked_response()
    device, refused = mood_auth.key_device(request, 'move a thread')
    if refused:
        return refused
    thread = Mood.by_slug_or_404(slug)
    if thread.thread_of_id is None:
        return JsonResponse({'error': 'not a thread'}, status=400)
    try:
        body = json.loads(request.body or b'{}')
        to_slug = str(body.get('to') or '').lstrip('#').strip()
        note = str(body.get('note') or '').replace('\x00', '').strip()[:2000]
        ask = {k: body.get(k) is True for k in ('incorporate_from', 'incorporate_to', 'compact', 'inform')}
    except (ValueError, AttributeError):
        return JsonResponse({'error': 'expected {"to": "<mood>", ...}'}, status=400)
    to = Mood.by_slug(to_slug)
    if to is None:
        return JsonResponse({'error': f'#{to_slug}: no Mood by that name'}, status=400)
    old = thread.thread_of
    if to.pk == old.pk:
        return JsonResponse({'error': f'it is already a thread of #{to.slug}'}, status=400)
    walk, seen = to, set()
    while walk is not None and walk.pk not in seen:
        if walk.pk == thread.pk:
            return JsonResponse({'error': f"#{to.slug} is this thread or one of its own: it can't go under itself"},
                                status=400)
        seen.add(walk.pk)
        walk = walk.thread_of
    if to.thread_of_id is not None:  # one level (Justin, #interfaces, 30 Dec 2026)
        return JsonResponse({'error': f'#{to.slug} is a thread itself: a thread goes under a Mood'}, status=400)
    from .services import settings as knobs
    if to.slug in knobs.archived_slugs():
        return JsonResponse({'error': f'#{to.slug} is archived: open it again first'}, status=400)
    taken = name_taken(thread.title or thread.local_slug, thread, thread_of=to)
    if taken:
        return taken

    old_slug = thread.slug
    next_slug = Mood.free_slug(thread.title or thread.local_slug, thread, thread_of=to)
    tail = f' {note}' if note else ''
    asked_from = f'/incorporate #{old_slug}{tail}' if ask['incorporate_from'] else None
    asked_to = f'/incorporate #{next_slug}{tail}' if ask['incorporate_to'] else None
    compact = None
    if ask['compact']:
        spoke = sorted(set(Message.objects.filter(mood=thread, sender_id__in=agent_names())
                           .values_list('sender_id', flat=True)))
        if spoke:
            compact = f"/compact {','.join(spoke)}{tail}"
    # Refused before anything is done, as each would be if typed: the move is all or nothing.
    for text, where in ((asked_from, old.slug), (compact, old_slug)):
        if text:
            refused = _say_checks(text, device, where)
            if refused:
                return refused
    root = _root_of(to)
    inform = None
    if ask['inform']:  # Magenta:Interface's words, its {from}, {to} and {dir} filled in (any other braces left be)
        inform = interface_words.words().get('move-inform') or interface_words.DEFAULTS['move-inform']
        for field, value in (('from', f'#{old.slug}'), ('to', f'#{to.slug}'),
                             ('dir', f'/moods/{root.slug}/threads/{thread.local_slug}/')):
            inform = inform.replace('{' + field + '}', value)

    client = web_client(request, device)
    system, _ = ConversationParticipant.objects.get_or_create(name='system', defaults={'participant_type': 'system'})

    def say(mood, text):
        text, _ = redact(text)
        return Message.objects.create(id=uuid.uuid4(), sender=device.entity, content=text[:MAX_CHARS], mood=mood,
                                      timestamp=int(time.time() * 1000), source_file=WEB_SOURCE, client_version=client)

    def line(mood):
        Message.objects.create(id=uuid.uuid4(), sender=system, mood=mood, source_file=NEW_MOOD_SOURCE,
                               content={'type': 'moved', 'by': device.entity_id, 'thread': thread.slug,
                                        'was': old_slug, 'from_mood': old.slug, 'to_mood': to.slug},
                               timestamp=int(time.time() * 1000))

    posted = []
    with transaction.atomic():
        if asked_from:
            posted.append(str(say(old, asked_from).id))
        if compact:
            posted.append(str(say(thread, compact).id))
        thread.move_to(to)
        for mood in (thread, old, to):
            line(mood)
        if asked_to:
            posted.append(str(say(to, asked_to).id))
        if inform:
            posted.append(str(say(thread, inform).id))
    return JsonResponse({'slug': thread.slug, 'was': old_slug, 'thread_of': to.slug, 'from': old.slug,
                         'posted': posted, 'compacted': compact is not None})


@require_POST
def api_refork(request, slug):
    """Fork a thread again from its Mood (Justin, 29 Oct: "re-copy the mood's contexts into the thread"): each
    emergent's next wake here goes on from where it is in that Mood now, as a new fork does. What was said here
    stays on the page, and leaves their context. A line here says who, and when; a fresh thread becomes a fork."""
    from .views_admin import locked_response
    if locked_response():
        return locked_response()
    device, refused = mood_auth.key_device(request, 'fork a thread again')
    if refused:
        return refused
    mood = Mood.by_slug_or_404(slug)
    if mood.thread_of_id is None:
        return JsonResponse({'error': 'not a thread'}, status=400)
    from django.utils import timezone as tz
    from .models import ConversationParticipant
    from .services.mood_view import NEW_MOOD_SOURCE
    was = 'fork' if mood.forked_at else 'fresh'
    mood.forked_at = tz.now()
    mood.save(update_fields=['forked_at'])
    system, _ = ConversationParticipant.objects.get_or_create(name='system', defaults={'participant_type': 'system'})
    Message.objects.create(id=uuid.uuid4(), sender=system, mood=mood, source_file=NEW_MOOD_SOURCE,
                           content={'type': 'reforked', 'by': device.entity_id, 'from_mood': mood.thread_of.slug,
                                    'was': was},
                           timestamp=int(time.time() * 1000))
    return JsonResponse({'slug': mood.slug, 'forked_at': mood.forked_at.isoformat()})


@require_POST
def api_pin(request, slug):
    """Pin a Mood to the top of the list, or unpin it: POST {"pinned": true|false}. For everyone."""
    return _mood_flag(request, slug, 'pinned')


def _mood_flag(request, slug, key):
    from .services import settings as knobs
    from .views_admin import locked_response
    if locked_response():
        return locked_response()
    device, refused = mood_auth.key_device(request, f'change what is {key}')
    if refused:
        return refused
    mood = Mood.by_slug_or_404(slug)
    try:
        value = json.loads(request.body or b'{}').get(key, True)
        knobs.change(key, value, mood=mood, by=device.entity, note='from the Mood')
    except (ValueError, AttributeError, knobs.Invalid) as e:
        return JsonResponse({'error': str(e) or f'expected {{"{key}": true|false}}'}, status=400)
    return JsonResponse({'slug': mood.slug, key: value})


VOICE_PER_MINUTE = 6


def _mentionable_for(device):
    """The names a name said aloud may become an @mention of -- an agent's only
    from an SSH-key sign-in, as typing one would be (api_say)."""
    from .services.mood_view import known_names
    names = set(known_names())
    if not may_wake(device):
        names -= set(ThinkingEntity.objects.filter(is_biological_human=False).values_list('name', flat=True))
    return names


@require_POST
def api_memo(request, slug):
    """A voice memo, as the device's person: the body is the recording.

    Stored like an image (by its bytes' hash), and answered at once with its
    URL, to go in the box ready to send. Scribe starts on it now, in the
    background (voice.hear_later): sent, it's posted when its words are in.

    ?hear=no stores it and no more: a recording uploaded rather than recorded
    is as often music as speech, so its words are written in only if asked
    for (api_hear). Voice needn't be set up here for that.
    """
    from .services import media, voice
    from .views_admin import locked_response
    if locked_response():
        return locked_response()
    device = mood_auth.device_for(request)
    if device is None:
        return JsonResponse({'error': 'sign in to write'}, status=401)
    mood = Mood.by_slug_or_404(slug)
    hear = request.GET.get('hear', 'yes') not in ('no', '0', 'false')
    if hear and not voice.enabled():
        return JsonResponse({'error': "voice isn't set up here (no ElevenLabs key)"}, status=503)
    if len(request.body) > media.MAX_AUDIO_BYTES:
        return JsonResponse({'error': f'larger than {media.MAX_AUDIO_BYTES // (1024 * 1024)} MB'}, status=413)
    if not _under_limit(f'voice:{device.pk}', VOICE_PER_MINUTE):
        return JsonResponse({'error': 'slow down'}, status=429)
    data = request.body
    try:  # how long it is, as the page that recorded it knows: written into a WebM, which doesn't say
        seconds = float(request.GET.get('seconds', ''))
    except ValueError:
        seconds = None
    if seconds and 0 < seconds < 4 * 3600:
        data = media.webm_with_duration(data, seconds)
    stored = media.store(data, added_by=device.entity, audio=True)
    if stored is None:
        return JsonResponse({'error': 'not a recording this understands (WebM, Ogg, MP4, MP3 or WAV)'}, status=400)
    if not hear:
        return JsonResponse({'url': stored.url, 'sha': stored.sha256, 'mime': stored.mime}, status=201)
    try:
        voice.check_budget(voice.STT_USD_PER_HOUR * 10 / 60)  # refused now, not after it's sent
    except voice.VoiceError as e:
        return JsonResponse({'error': str(e), 'url': stored.url, 'sha': stored.sha256}, status=e.status)
    # "Magent, ..." or "at Skyler" said aloud becomes an @mention.
    from .services import wiki_auth
    voice.hear_later(stored, mood, device.entity_id, _mentionable_for(device), wiki_auth.aliases())
    return JsonResponse({'url': stored.url, 'sha': stored.sha256, 'mime': stored.mime}, status=201)


@require_POST
def api_hear(request, slug, sha):
    """A recording already stored here, transcribed now: its words go into the
    message when it's sent, as a memo's do (voice.hear_later, api_say).

    This is the Mood's "write in its words", for audio uploaded rather than
    recorded (api_memo?hear=no). Once per recording: asked again while it's
    being heard, or after it has been, it answers the same.
    """
    from .models import Media
    from .services import voice, wiki_auth
    from .views_admin import locked_response
    if locked_response():
        return locked_response()
    device = mood_auth.device_for(request)
    if device is None:
        return JsonResponse({'error': 'sign in to write'}, status=401)
    mood = Mood.by_slug_or_404(slug)
    if not voice.enabled():
        return JsonResponse({'error': "voice isn't set up here (no ElevenLabs key)"}, status=503)
    stored = Media.objects.filter(sha256=sha, mime__startswith='audio/').first()
    if stored is None:
        return JsonResponse({'error': 'no recording here by that name'}, status=404)
    if not _under_limit(f'voice:{device.pk}', VOICE_PER_MINUTE):
        return JsonResponse({'error': 'slow down'}, status=429)
    heard = voice.heard(sha)
    if heard is not None:
        return JsonResponse({'heard': True, 'error': heard.get('error', '')}, status=200)
    try:
        voice.check_budget(voice.STT_USD_PER_HOUR * 10 / 60)  # refused now, not after it's sent
    except voice.VoiceError as e:
        return JsonResponse({'error': str(e)}, status=e.status)
    voice.hear_later(stored, mood, device.entity_id, _mentionable_for(device), wiki_auth.aliases())
    return JsonResponse({'hearing': True}, status=202)


@require_http_methods(['GET', 'POST'])
def api_memo_again(request, slug, message_id):
    """Audio posted without its words, transcribed (services/voice.hear_again): POST to start, by
    whoever sent it; GET for how it's going: {'working'}, {'done'} or {'error'}. The page's button
    says "transcribe" (Justin, #interfaces, 28 Nov 2026); it stands on any audio of one's own that
    has no words under it, a memo refused and a file posted as it was alike."""
    from .services import voice
    from .services.mood_view import POSTED
    message = Message.objects.filter(id=_uuid_or_none(message_id), mood=Mood.by_slug(slug)).first()
    if message is None:
        return JsonResponse({'error': 'no such message in this Mood'}, status=404)
    if request.method == 'GET':
        return JsonResponse(voice.heard_again(message.id) or {})
    from .views_admin import locked_response
    if locked_response():
        return locked_response()
    device = mood_auth.device_for(request)
    if device is None:
        return JsonResponse({'error': 'sign in first'}, status=401)
    if message.sender_id != device.entity_id or message.source_file not in POSTED:
        return JsonResponse({'error': 'only whoever posted audio can have it transcribed'}, status=403)
    if not voice.enabled():
        return JsonResponse({'error': "voice isn't set up here (no ElevenLabs key)"}, status=503)
    if not _under_limit(f'voice:{device.pk}', VOICE_PER_MINUTE):
        return JsonResponse({'error': 'slow down'}, status=429)
    from .services import wiki_auth
    mentionable = _mentionable_for(device)  # as when it was recorded: a PickiPedia sign-in can't address agents
    try:
        voice.check_budget(voice.STT_USD_PER_HOUR * 10 / 60)
        voice.hear_again(message, device.entity_id, mentionable, wiki_auth.aliases())
    except voice.VoiceError as e:
        return JsonResponse({'error': str(e)}, status=e.status)
    return JsonResponse({'working': True}, status=202)


@require_POST
def api_speak(request, slug, message_id):
    """One message read aloud, for the device's person: {"url"} of the audio.

    Made the first time anyone asks and kept, so a message is paid for once
    per voice and direction. See services/voice.py for how agents direct it.

    ?intro=1 adds {"intro"}: the narrator saying who speaks ("Justin says:");
    ?intro=where, and in which Mood. ?only=intro: that alone (a voice memo is
    heard as recorded, so only its speaker needs saying).

    It comes in pieces (voice.pieces), so it starts at once: {"url"} is the
    first, and {"pieces"} how many; ?piece=N asks for the Nth, as the one
    before it starts playing.
    """
    from .services import voice
    from .views_admin import locked_response
    if locked_response():
        return locked_response()
    device = mood_auth.device_for(request)
    if device is None:
        return JsonResponse({'error': 'sign in to hear messages read aloud'}, status=401)
    message = Message.objects.filter(id=_uuid_or_none(message_id), mood=Mood.by_slug(slug)).first()
    if message is None:
        return JsonResponse({'error': 'no such message in this Mood'}, status=404)
    try:
        part = int(request.GET.get('part') or 0)
        piece = int(request.GET.get('piece') or 0)
    except ValueError:
        part = piece = 0
    # A message's later pieces are the same reading going on: only its start counts against the pace.
    if piece == 0 and not _under_limit(f'voice:{device.pk}', VOICE_PER_MINUTE):
        return JsonResponse({'error': 'slow down'}, status=429)
    intro = request.GET.get('intro', '')
    try:
        out = {}
        # ?check=1: only if it has words to say. Asked with the narrator's line, so a message with none (a
        # picture alone) is passed over before "Magent says:" is heard with nothing after it (Justin, 8 Nov).
        if request.GET.get('check') and not voice.has_words(message, part):
            return JsonResponse({'error': voice.NOTHING_TO_SAY, 'nothing': True}, status=400)
        if intro or request.GET.get('only') == 'intro':
            out['intro'] = voice.intro(message, device.entity_id, where=intro == 'where')
        if request.GET.get('only') != 'intro':
            out.update(voice.speak_piece(message, device.entity_id, part=part, piece=piece))
        return JsonResponse(out)
    except voice.VoiceError as e:
        return JsonResponse({'error': str(e), **({'nothing': True} if str(e) == voice.NOTHING_TO_SAY else {})}, status=e.status)


@require_GET
def api_voice_sample(request, voice_id):
    """A voice's sample (ElevenLabs' preview), served from here as audio/mpeg.

    Its host labels some samples text/plain, which Firefox won't play. Only
    the voices ElevenLabs lists -- nothing else is fetched -- and each kept a day.
    """
    from django.core.cache import cache
    from django.http import HttpResponse
    from .services import voice
    key = f'voice:sample:{voice_id[:40]}'
    audio = cache.get(key)
    if audio is None:
        try:
            listed = {v['voice_id']: v.get('preview_url') for v in voice.voices()}
        except voice.VoiceError:
            listed = {}
        # Ours, or one from the library a search here has just shown (voice.search_voices kept its sample's address).
        url = listed.get(voice_id) or cache.get(f'voice:library-sample:{voice_id[:40]}')
        if not url:
            return JsonResponse({'error': 'no sample of that voice'}, status=404)
        import requests
        try:
            answer = requests.get(url, timeout=15)
        except requests.RequestException:
            return JsonResponse({'error': 'the sample could not be fetched'}, status=502)
        if answer.status_code != 200 or not answer.content[:3] in (b'ID3', b'\xff\xfb', b'\xff\xf3', b'\xff\xf2'):
            return JsonResponse({'error': 'the sample is not audio'}, status=502)
        audio = answer.content
        cache.set(key, audio, 86400)
    response = HttpResponse(audio, content_type='audio/mpeg')
    response['Cache-Control'] = 'public, max-age=86400'
    return response


@require_GET
def api_voices(request):
    """The voices there are to choose from (for a ```voice block, or the house voice), and today's spend."""
    from .services import settings as knobs
    from .services import voice
    if not voice.enabled():
        return JsonResponse({'enabled': False, 'voices': []})
    from django.core.cache import cache
    note = ''
    try:
        listed = voice.voices()
        if cache.get('voice:refused'):
            note = f"{cache.get('voice:refused')} -- so these are ElevenLabs' standard voices, listed to anyone"
    except voice.VoiceError as e:
        listed = []
        note = (f"{e} -- so voices are named by id, and the house voice is "
                f"{knobs.global_value('voice') or voice.FALLBACK_VOICE_ID + ' (George)'}")
    return JsonResponse({'enabled': True, 'model': voice.TTS_MODEL, 'house_voice': knobs.global_value('voice'),
                         'spent_today_usd': voice.spent_today(),
                         'usd_per_day': knobs.global_value('voice_usd_per_day'), 'voices': listed,
                         # Who is read in which voice, where it's been chosen or given (voice.voice_of).
                         'speakers': voice.chosen_voices(), 'narrator': voice.NARRATOR,
                         **({'note': note} if note else {})})


# paused: stopped by something else (another app's sound) mid-clip; resumed: going on again after it.
HEARD_OUTCOMES = ('ended', 'failed', 'blocked', 'skipped', 'paused', 'resumed', 'yielded')


@require_POST
def api_voice_heard(request):
    """What a page's reader (reading as they come) did with one clip: {"mood", "message",
    "clip": intro|message|memo, or one of the page's own sounds (ready, compass, stopped, memo1...: moods.html's
    chimeRow), "outcome": ended|failed|blocked|skipped, "error", "hidden"}.
    Kept as a voice row in that Mood, so what a phone's player did can be read afterwards."""
    from .services import voice
    device = mood_auth.device_for(request)
    if device is None:
        return JsonResponse({'error': 'sign in first'}, status=401)
    if not _under_limit(f'heard:{device.pk}', 60):
        return JsonResponse({'error': 'slow down'}, status=429)
    try:
        body = json.loads(request.body)
        outcome, clip = str(body['outcome']), str(body.get('clip') or '')[:10]
    except (ValueError, KeyError, TypeError):
        return JsonResponse({'error': 'expected {"mood", "message", "clip", "outcome"}'}, status=400)
    mood = Mood.by_slug(str(body.get('mood') or ''))
    if mood is None or outcome not in HEARD_OUTCOMES:
        return JsonResponse({'error': f'a Mood, and an outcome of {", ".join(HEARD_OUTCOMES)}'}, status=400)
    error = redact(str(body.get('error') or ''))[0][:300]
    doing, button = redact(str(body.get('doing') or ''))[0][:600], str(body.get('button') or '')[:20]
    voice.record(mood, 'heard', device.entity_id, message=str(body.get('message') or '')[:40], clip=clip,
                 outcome=outcome, error=error[:200], hidden=bool(body.get('hidden')),
                 device=device.label[:60], **_heard_how(body), **({'doing': doing} if doing else {}),
                 **({'button': button} if button else {}))
    woke = False
    if clip == 'trouble' and outcome == 'failed':
        # What went wrong in voice mode wakes magent here, once in a few minutes (services/voice_trouble.py).
        from .services import voice_trouble
        what, _, why = error.partition(': ')
        woke = voice_trouble.report(mood, device.entity_id, device.tier, what or 'Something', why or error,
                                    doing=doing, button=button, at=str(body.get('at') or '')) is not None
    return JsonResponse({'kept': True, **({'woke': voice_trouble.TROUBLE_FOR} if woke else {})}, status=201)


@require_POST
def api_my_look(request):
    """{"art"?, "colours"?, "colour"?}: how your name is written on the Moods page -- at most 30 characters
    with every letter of your name in it, in order -- each character in one of ANSI's sixteen colours (a code
    each, 0-f, '.' for none), and your icon's colour, #rrggbb. Empty puts any back. Your own, from any device
    (services/settings.py: name_art, name_colours, icon_colour)."""
    from .services import settings as knobs
    from .views_admin import locked_response
    if locked_response():
        return locked_response()
    device = mood_auth.device_for(request)
    if device is None:
        return JsonResponse({'error': 'sign in first'}, status=401)
    if not device.entity.is_biological_human:
        return JsonResponse({'error': "a person's look: emergents have their colours"}, status=403)
    try:
        body = json.loads(request.body)
        assert isinstance(body, dict)
    except (ValueError, AssertionError):
        return JsonResponse({'error': 'expected {"art": ..., "colour": ...}'}, status=400)
    name, writes = device.entity_id, knobs.art_name(device.entity_id)
    # As it will be: what's sent, over what's kept. Every letter of their name has to be seen (settings.look_problem).
    was = knobs.looks().get(name, {})
    try:
        art = str(body['art'] if 'art' in body else was.get('art', '')).strip()
        colours, backs = (str(body[f] if f in body else was.get(f, '')).strip().lower() for f in ('colours', 'backs'))
    except (TypeError, ValueError):
        return JsonResponse({'error': 'expected {"art": ..., "colours": ..., "backs": ...}'}, status=400)
    if art and len(art) > knobs.NAME_ART_MAX:
        return JsonResponse({'error': f'at most {knobs.NAME_ART_MAX} characters'}, status=400)
    problem = knobs.look_problem(art, colours, backs, writes)
    if problem:
        return JsonResponse({'error': problem}, status=400)
    try:
        for key, field in (('name_art', 'art'), ('name_colours', 'colours'), ('name_backs', 'backs'), ('icon_colour', 'colour')):
            if field in body:
                knobs.change(key, body[field], agent=device.entity, by=device.entity)
        from .services.mood_cache import bust_moods_cache
        bust_moods_cache()
    except knobs.Invalid as e:
        return JsonResponse({'error': str(e)}, status=400)
    return JsonResponse(knobs.looks().get(name, {'art': '', 'colours': '', 'backs': '', 'colour': ''}))


@require_POST
def api_speaker_voice(request):
    """{"name", "voice"}: the voice `name`'s messages are read in (a voice's id
    or name; empty to be given one again). Your own, from any device; anyone
    else's -- an agent's included -- from a device signed in with an SSH key."""
    from .services import settings as knobs
    from .services import voice
    from .views_admin import locked_response
    if locked_response():
        return locked_response()
    device = mood_auth.device_for(request)
    if device is None:
        return JsonResponse({'error': 'sign in to choose voices'}, status=401)
    try:
        body = json.loads(request.body)
        name, chosen = str(body['name']).lower(), str(body.get('voice') or '').strip()
    except (ValueError, KeyError, TypeError):
        return JsonResponse({'error': 'expected {"name": ..., "voice": ...}'}, status=400)
    entity = ThinkingEntity.objects.filter(name=name).first()
    if entity is None and name != voice.NARRATOR:
        return JsonResponse({'error': f'nobody called {name}'}, status=404)
    if name != device.entity_id and (device.tier != 'key' or not device.entity.is_biological_human):
        return JsonResponse({'error': "only your own voice, from a PickiPedia sign-in; others' take your SSH key"},
                            status=403)
    owner = str(body.get('owner') or '').strip()
    if chosen:
        try:
            listed = voice.voices()
        except voice.VoiceError:
            listed = []
        known = {v['voice_id'] for v in listed} | {v['name'].lower() for v in listed}
        if owner and chosen not in known:
            # From ElevenLabs' library: added to the account first, the only way it will speak in it. That
            # changes the account (whose plan holds so many voices), so it takes an SSH key.
            if device.tier != 'key' or not device.entity.is_biological_human:
                return JsonResponse({'error': "a voice from ElevenLabs' library is added to the account: that takes your SSH key"},
                                    status=403)
            if not re.fullmatch(r'[A-Za-z0-9]{8,80}', owner) or not voice._VOICE_ID.match(chosen):
                return JsonResponse({'error': 'expected a library voice: its id and its owner'}, status=400)
            try:
                chosen = voice.add_library_voice(owner, chosen, str(body.get('voice_name') or ''))
            except voice.VoiceError as e:
                return JsonResponse({'error': str(e)}, status=e.status)
        elif chosen.lower() not in known and not voice._VOICE_ID.match(chosen):
            return JsonResponse({'error': f'no voice called {chosen}'}, status=400)
    try:
        if entity is None:  # the narrator: everyone's, so an SSH key's to change
            row = knobs.change('narrator_voice', chosen, by=device.entity, note=body.get('note', ''))
        else:
            row = knobs.change('speaker_voice', chosen, agent=entity, by=device.entity, note=body.get('note', ''))
    except knobs.Invalid as e:
        return JsonResponse({'error': str(e)}, status=400)
    return JsonResponse(knobs.describe(row), status=201)


@require_GET
def api_voice_search(request):
    """?q=: voices to choose from as it's typed -- ours, then ElevenLabs' library (voice.search_voices)."""
    from .services import voice
    if mood_auth.device_for(request) is None:
        return JsonResponse({'error': 'sign in to choose voices'}, status=401)
    if not voice.enabled():
        return JsonResponse({'voices': []})
    return JsonResponse({'voices': voice.search_voices(str(request.GET.get('q') or '')[:80])})


@require_POST
def api_narrate(request):
    """{"mood", "emergent", "where"}: the narrator saying an emergent has started work there
    ("Pound magenta interface. Magent is thinking."), for reading Moods as they come: {"url"}.
    {"mood", "deploy": a deploy row's id}: saying a server redeployed, or failed to.
    {"mood", "merge": a merge order's id}: saying githouse merged it (voice.merge_words)."""
    from .services import voice
    from .views_admin import locked_response
    if locked_response():
        return locked_response()
    device = mood_auth.device_for(request)
    if device is None:
        return JsonResponse({'error': 'sign in to hear Moods read aloud'}, status=401)
    try:
        body = json.loads(request.body)
    except ValueError:
        return JsonResponse({'error': 'expected JSON'}, status=400)
    mood = Mood.by_slug(str(body.get('mood') or ''))
    if mood is None and (body.get('merge') or body.get('deploy')):
        # News from no Mood, asked before the page had one open (seen in a browser: the first item read after a
        # load came with "mood": null): its voice row is kept in #general.
        mood = Mood.by_slug('general')
    if body.get('merge'):  # a merge githouse carried out, said as a redeploy is (Justin, #ramp, 12 Dec 2026, 02:19Z)
        from .models import MergeOrder
        order = MergeOrder.objects.filter(id=_uuid_or_none(str(body['merge'])), announced_at__isnull=False).first()
        if mood is None or order is None:
            return JsonResponse({'error': 'no such Mood, or no such merge'}, status=404)
        if not _under_limit(f'voice:{device.pk}', VOICE_PER_MINUTE):
            return JsonResponse({'error': 'slow down'}, status=429)
        try:
            return JsonResponse({'url': voice.narrate_merge(order, mood, device.entity_id)})
        except voice.VoiceError as e:
            return JsonResponse({'error': str(e)}, status=e.status)
    if body.get('deploy'):
        row = Message.objects.filter(id=_uuid_or_none(str(body['deploy'])), source_file='deploy').first()
        if mood is None or row is None:
            return JsonResponse({'error': 'no such Mood, or no such redeploy'}, status=404)
        if not _under_limit(f'voice:{device.pk}', VOICE_PER_MINUTE):
            return JsonResponse({'error': 'slow down'}, status=429)
        try:
            url = voice.narrate_deploy(row, mood, device.entity_id)
        except voice.VoiceError as e:
            return JsonResponse({'error': str(e)}, status=e.status)
        return JsonResponse({'url': url}) if url else JsonResponse({'error': 'only a finished or failed redeploy is said'}, status=400)
    agent = ThinkingEntity.objects.filter(name=str(body.get('emergent') or ''), is_biological_human=False).first()
    if mood is None or agent is None:
        return JsonResponse({'error': 'no such Mood, or no such emergent'}, status=404)
    if not _under_limit(f'voice:{device.pk}', VOICE_PER_MINUTE):
        return JsonResponse({'error': 'slow down'}, status=429)
    still = None
    if body.get('still'):
        # Still at it: for how long, and how many steps (tool calls) so far. Not words: an agent's thinking
        # may be kept hidden, and a response's token count is on each of its lines.
        import time
        from .models import ToolUse
        from .services.mood_view import activity
        doing = activity(mood, only=agent.name)
        if doing is None or doing['doing'] in ('waking', 'held'):
            return JsonResponse({'error': f'{agent.name} is not at work there now'}, status=409)
        steps = ToolUse.objects.filter(mood=mood, sender=agent, is_sidechain=False,
                                       timestamp__gte=int(doing['since'] * 1000)).count()
        from .services import chain_head
        from .views_moods import SECONDS_PER_BLOCK
        # How long, in blocks, as we keep time (Justin, 17 Nov: "a 'blocks since' in these messages"): counted
        # from the chain's head where the watcher has the blocks, else 12 s a block (his fallback).
        blocks = chain_head.blocks_since(doing['since'])
        if blocks is None:
            blocks = int((time.time() - doing['since']) // SECONDS_PER_BLOCK)
        still = (max(1, blocks), steps)
    waiting = str(body.get('waiting') or '')
    if waiting and not re.fullmatch(r'[\w.-]+(?:,\s*[\w.-]+)*', waiting):
        return JsonResponse({'error': 'waiting: emergents\' names'}, status=400)
    waiting_to = ' '.join(str(body.get('to') or '').split()[:8]) if waiting else ''
    if re.search(r'[<>]', waiting_to):
        return JsonResponse({'error': 'to: a few words'}, status=400)
    # With its tools, or only looking, as its wake said (Justin, #ramp, 11 Dec 2026).
    from .services.mood_view import activity
    tools = (activity(mood, only=agent.name) or {}).get('tools', '')
    try:
        return JsonResponse({'url': voice.narrate_thinking(mood, agent.name, device.entity_id,
                                                           where=bool(body.get('where')), still=still,
                                                           waiting=waiting, waiting_to=waiting_to, tools=tools)})
    except voice.VoiceError as e:
        return JsonResponse({'error': str(e)}, status=e.status)


@require_POST
def api_voice_status(request):
    """Voice mode's status (Justin, #ramp, 11 Dec 2026): {"url", "said"}, the narrator saying which emergents are
    at work in every Mood and for how long, or that no emergents are awake (services/voice_status.py)."""
    from .services import voice
    from .views_admin import locked_response
    if locked_response():
        return locked_response()
    device = mood_auth.device_for(request)
    if device is None:
        return JsonResponse({'error': 'sign in to hear who is at work'}, status=401)
    if not voice.enabled():
        return JsonResponse({'error': 'no voice here'}, status=503)
    if not _under_limit(f'voice:{device.pk}', VOICE_PER_MINUTE):
        return JsonResponse({'error': 'slow down'}, status=429)
    here = Mood.by_slug(request.GET.get('mood') or '') or Mood.by_slug('general')
    try:
        url, said = voice.narrate_status(here, device.entity_id)
    except voice.VoiceError as e:
        return JsonResponse({'error': str(e)}, status=e.status)
    return JsonResponse({'url': url, 'said': said})


@require_POST
def api_voice_warp(request):
    """Voice mode's warp pad (Justin, #ramp, 11 Dec 2026): {"url"}, the narrator saying the Mood they're now in
    ("Now in pound ramp.", or "Already in ..."), ?mood= that Mood. The page has gone there itself."""
    from .services import voice
    from .views_admin import locked_response
    if locked_response():
        return locked_response()
    device = mood_auth.device_for(request)
    if device is None:
        return JsonResponse({'error': 'sign in first'}, status=401)
    if not voice.enabled():
        return JsonResponse({'error': 'no voice here'}, status=503)
    mood = Mood.by_slug(request.GET.get('mood') or '')
    if mood is None:
        return JsonResponse({'error': 'no such Mood'}, status=404)
    if not _under_limit(f'voice:{device.pk}', VOICE_PER_MINUTE):
        return JsonResponse({'error': 'slow down'}, status=429)
    try:
        url = voice.narrate_switch(mood, device.entity_id, found=True, already=request.GET.get('already') == '1')
    except voice.VoiceError as e:
        return JsonResponse({'error': str(e)}, status=e.status)
    return JsonResponse({'url': url})


@require_GET
def api_voice_people(request):
    """Voice mode's pills for people: {"people": [{"who", "mood", "at"}]}, the last two people to post anything
    reading aloud reads, in any Mood, not counting whoever asks (mood_switch.last_people)."""
    from .services import mood_switch, settings as knobs
    device = mood_auth.device_for(request)
    if device is None:
        return JsonResponse({'error': 'sign in first'}, status=401)
    return JsonResponse({'people': mood_switch.last_people(device.entity_id, knobs.archived_slugs())})


@require_POST
def api_voice_last(request):
    """A person's pill pressed: ?who= their name, ?mood= where the listener is. As the compass's "read me the last
    message from Skyler" (_last_from_by_voice), with no words to hear: {"one": their newest message, for the page to
    read next, its Mood said first}, and "url", the narrator saying whose, where and how many blocks back. The pill
    only replays; going there is the warp pad's (Justin, #ramp, 11 Dec 2026, 23:12Z: one pill, one job)."""
    from .services import settings as knobs, voice
    from .views_admin import locked_response
    if locked_response():
        return locked_response()
    device = mood_auth.device_for(request)
    if device is None:
        return JsonResponse({'error': 'sign in first'}, status=401)
    if not voice.enabled():
        return JsonResponse({'error': 'no voice here'}, status=503)
    who = str(request.GET.get('who') or '').strip()[:60]
    if not who:
        return JsonResponse({'error': 'whose? ?who= a name'}, status=400)
    if not _under_limit(f'voice:{device.pk}', VOICE_PER_MINUTE):
        return JsonResponse({'error': 'slow down'}, status=429)
    here = Mood.by_slug(request.GET.get('mood') or '') or Mood.by_slug('general')
    try:
        return _last_from_by_voice(device, here, '', who, knobs.archived_slugs())
    except voice.VoiceError as e:
        return JsonResponse({'error': str(e)}, status=e.status)


GO_MAX_BYTES = 600_000  # a few seconds said: "go to jams"


@require_POST
def api_voice_go(request):
    """The audio of someone saying where they want to be ("go to jams"), ?mood= where they are: heard, matched
    against the Moods' names (services/mood_switch.py), and the narrator saying where they'll be, or that it
    didn't catch it. {"slug" (or null), "heard", "url"}. Nothing is posted (Justin, 22 Oct).
    Or where to read aloud from ("read back two messages ago in general", "...only in general"): with
    "read": {"from" (that message's time), "id", "back", "everywhere"}; the page reads from there.
    Or "read aloud starting three hundred blocks ago": "blocks", and "from" that block's time.
    Or a clip ("clip huh", "the Tony Clifton clip"): posted here, with "clip" (_clip_by_voice).
    ?key=: the page's own name for this one asking. Asked again with the same key (the page tries once more when
    the first didn't come back), it's answered as the first was, never heard or acted on twice: a clip posted once."""
    from .services import voice
    from .views_admin import locked_response
    if locked_response():
        return locked_response()
    device = mood_auth.device_for(request)
    if device is None:
        return JsonResponse({'error': 'sign in to go by voice'}, status=401)
    if not voice.enabled():
        return JsonResponse({'error': 'no voice here'}, status=503)
    key = re.sub(r'[^0-9A-Za-z-]', '', request.GET.get('key') or '')[:40]
    if not key:
        return _voice_go(request, device)
    from django.core.cache import cache
    answered, asking = f'voice:go:{device.pk}:{key}', f'voice:go:{device.pk}:{key}:asking'
    for _ in range(GO_WAIT_S):
        kept = cache.get(answered)
        if kept is not None:
            return JsonResponse(kept)
        if cache.add(asking, 1, GO_WAIT_S + 60):
            break
        time.sleep(1)  # the first asking is still being heard: its answer is this one's
    else:
        return JsonResponse({'error': 'still hearing the first try; a moment'}, status=409)
    try:
        response = _voice_go(request, device)
        if response.status_code == 200:
            cache.set(answered, json.loads(response.content), GO_KEEP_S)
        return response
    finally:
        cache.delete(asking)


GO_WAIT_S = 45     # how long a second asking waits on the first's answer
GO_KEEP_S = 600    # how long an answer is kept for asking again


def _voice_go(request, device):
    from .services import mood_switch, settings as knobs, voice
    if not _under_limit(f'voice:{device.pk}', VOICE_PER_MINUTE):
        return JsonResponse({'error': 'slow down'}, status=429)
    data = request.body
    if not data or len(data) > GO_MAX_BYTES:
        return JsonResponse({'error': 'a few seconds of audio, saying where to go'}, status=400)
    mime = (request.content_type or 'audio/webm').split(';')[0].strip()
    here = Mood.by_slug(request.GET.get('mood') or '') or Mood.by_slug('general')
    archived = knobs.archived_slugs()
    try:
        heard = voice.hear(data, mime, here, device.entity_id, budget_minutes=1)['text']
        moods = [m for m in Mood.objects.all() if m.slug not in archived]
        # "Clip huh", "play the Tony Clifton clip": the clip, posted where they are (Justin, #interfaces,
        # 10 Dec 2026: clips by voice, for a day of voice mode with Skyler).
        wanted = mood_switch.clip_request(heard)
        if wanted is not None:
            return _clip_by_voice(request, device, here, heard, wanted)
        # "Read me the last message from Skyler": theirs, the newest, wherever it is (Justin, #ramp, 11 Dec 2026).
        whose = mood_switch.from_request(heard)
        if whose is not None:
            return _last_from_by_voice(device, here, heard, whose, archived)
        # "Start read back two messages ago in general": where reading aloud starts, and whether only there
        # (Justin, #interfaces, 9 Dec 2026). Otherwise, as ever, a Mood to go to.
        asked = mood_switch.read_request(heard)
        if asked is not None:
            slug = mood_switch.match(asked['where'], moods) if asked['where'] else here.slug
            there = Mood.by_slug(slug) if slug else here
            blocks, start, since = asked['blocks'], None, None
            if slug and blocks:
                # "...three hundred blocks ago": from that block's time on, whatever was said since (Justin, 9 Dec).
                since = mood_switch.blocks_ago(blocks)
                start = mood_switch.first_since(since, there if asked['only'] else None)
            elif slug:
                start = mood_switch.nth_back(there, asked['back'])
                since = start.created_at if start else None
            url = voice.narrate_read(there, device.entity_id, asked['back'], asked['only'], found=bool(slug),
                                     blocks=blocks, quiet=bool(slug and blocks and not start))
            return JsonResponse({'slug': slug, 'heard': heard, 'url': url,
                                 'read': {'from': since.isoformat() if since else None,
                                          'id': str(start.id) if start else None,
                                          'back': asked['back'], 'blocks': blocks,
                                          'everywhere': not asked['only']} if slug else None})
        slug = mood_switch.match(heard, moods)
        there = Mood.by_slug(slug) if slug else here
        from .services import listening
        others = [who['name'] for who in listening.in_mood(there.slug) if who['name'] != device.entity_id]
        url = voice.narrate_switch(there, device.entity_id, found=bool(slug), already=slug == here.slug,
                                   listeners=others)
    except voice.VoiceError as e:
        return JsonResponse({'error': str(e)}, status=e.status)
    return JsonResponse({'slug': slug, 'heard': heard, 'url': url})


def _last_from_by_voice(device, here, heard, whose, archived):
    """The 🧭 asked for someone's last message: {"one": the message as /api/moods/recent/ lists one, for the page to
    read next}, and the narrator saying whose, where and how many blocks back; or {"one": null} and why."""
    import time as _time
    from .services import chain_head, mood_switch, voice
    from .services.mood_view import known_names, prose
    sender = mood_switch.who_named(whose, sorted(known_names()))
    msg = mood_switch.last_from(sender, archived) if sender else None
    blocks = None
    if msg is not None:
        blocks = chain_head.blocks_since(int(msg.created_at.timestamp()))
        if blocks is None:
            blocks = int((_time.time() - msg.created_at.timestamp()) // 12)
    url = voice.narrate_from(here, device.entity_id, sender, msg.mood_slug if msg else None, blocks)
    agents = set(ThinkingEntity.objects.filter(is_biological_human=False).values_list('name', flat=True))
    one = ({'kind': 'answered' if msg.sender_id in agents else 'said', 'at': msg.created_at.isoformat(),
            'mood': msg.mood_slug, 'who': msg.sender_id, 'id': str(msg.id), 'text': prose(msg.content)[:140]}
           if msg is not None else None)
    return JsonResponse({'slug': None, 'heard': heard, 'url': url, 'one': one, 'who': sender, 'blocks': blocks})


def _clip_by_voice(request, device, here, heard, wanted):
    """The 🧭 asked for a clip: posted in `here` as the composer posts '/clips <name>', and {"clip": {"name",
    "id", "sound"}} -- the clip's sound, for the page to play to whoever asked (their own posts aren't read
    to them); or {"clip": null} and the narrator saying it wasn't caught."""
    from .services import clips, voice, yarn_kept
    name = clips.heard_clip(wanted)
    if name is None:
        url = voice.narrate_clip(here, device.entity_id, None)
        return JsonResponse({'slug': None, 'heard': heard, 'url': url, 'clip': None})
    recent = Message.objects.filter(sender=device.entity, source_file=WEB_SOURCE,
                                    created_at__gt=timezone.now() - timedelta(minutes=1)).count()
    if recent >= PER_MINUTE:
        return JsonResponse({'error': 'slow down'}, status=429)
    text = clips.clip_line(name)
    message = Message.objects.create(id=uuid.uuid4(), sender=device.entity, content=text, mood=here,
                                     timestamp=int(time.time() * 1000), source_file=WEB_SOURCE,
                                     client_version=web_client(request, device))
    yarn_kept.keep_later(text)
    sound = voice._clip_sound(text.split()[-1])
    url = None if sound else voice.narrate_clip(here, device.entity_id, name)
    return JsonResponse({'slug': None, 'heard': heard, 'url': url,
                         'clip': {'name': name, 'id': str(message.id), 'sound': sound}})


@require_POST
def api_voice_listening(request):
    """{"mode": here|everywhere|off, "mood"?}: this device's person listening by voice, or not now -- said at
    once when it changes; while it lasts, the reader's asking says it (views_moods.api_recent)."""
    from .services import listening
    device = mood_auth.device_for(request)
    if device is None:
        return JsonResponse({'error': 'sign in first'}, status=401)
    try:
        body = json.loads(request.body or b'{}')
    except ValueError:
        return JsonResponse({'error': 'expected {"mode": ..., "mood"?: ...}'}, status=400)
    mode = body.get('mode')
    if mode not in ('here', 'everywhere', 'off'):
        return JsonResponse({'error': 'mode: here, everywhere or off'}, status=400)
    listening.note(device.entity_id, mode, str(body.get('mood') or '') or None)
    from django.core.cache import cache
    cache.delete('moods-live')  # the 🎧 shows (or goes) at the next look, not in a few seconds
    return JsonResponse({'listening': listening.everyone()})


def _heard_how(body):
    """How fast a clip was played and the pace it was taken to have, if the page said: numbers, or nothing."""
    out = {}
    # waited: seconds from the chime to the first sound of it (Justin, 11 Dec: "why is it taking the narrator three
    # or five seconds?"). ran: seconds one of the page's own sounds played before it ended (a chime's row); flowed:
    # seconds from the microphone opening to sound coming from it, before "speak now" (a Bluetooth call link).
    for key, low, high in (('rate', 0.25, 4.0), ('pace', 0, 600), ('waited', 0, 600), ('ran', 0, 600), ('flowed', 0, 600)):
        try:
            value = float(body.get(key))
        except (TypeError, ValueError):
            continue
        if low <= value <= high:
            out[key] = round(value, 2)
    return out


def _uuid_or_none(value):
    try:
        return uuid.UUID(str(value))
    except ValueError:
        return None


@require_GET
def api_verify(request, slug, message_id):
    """An attestation, checked again now (mood_auth.verify_attestation): anyone may ask."""
    from .services.mood_view import attestation_of
    message = Message.objects.filter(id=_uuid_or_none(message_id), mood=Mood.by_slug(slug)).first()
    proof = attestation_of(message) if message else None
    if proof is None:
        return JsonResponse({'error': 'no such attestation in this Mood'}, status=404)
    checked = mood_auth.verify_attestation(message.sender_id, proof, (message.content or {}).get('text', ''))
    return JsonResponse({'signer': message.sender_id, 'checked_at': timezone.now().isoformat(), **checked})


# --- signing in with PickiPedia (services/wiki_auth.py) ------------------------

@require_GET
def wiki_signin(request):
    """Off to PickiPedia to say who you are; back at wiki_signin_return."""
    from .services import wiki_auth
    if not wiki_auth.enabled():
        return render(request, 'conversations/mood_login.html', {'state': 'no-wiki'}, status=404)
    state = wiki_auth.new_state()
    response = HttpResponseRedirect(wiki_auth.authorize_url(_wiki_return(request), state))
    response.set_cookie(wiki_auth.STATE_COOKIE, state, max_age=wiki_auth.STATE_AGE, httponly=True,
                        secure=not settings.DEBUG, samesite='Lax')
    back = _back_to(request.GET.get('next'))
    if back:  # back where they were -- a link's discussion, say -- once signed in
        response.set_cookie(WIKI_NEXT_COOKIE, back, max_age=wiki_auth.STATE_AGE, httponly=True,
                            secure=not settings.DEBUG, samesite='Lax')
    return response


@require_GET
def wiki_signin_return(request):
    """PickiPedia vouched (or didn't): enrol this browser as a wiki-tier device."""
    from .services import wiki_auth
    from .views_admin import locked_response
    if not wiki_auth.enabled():
        return render(request, 'conversations/mood_login.html', {'state': 'no-wiki'}, status=404)
    if locked_response():
        return locked_response()
    expected = request.COOKIES.get(wiki_auth.STATE_COOKIE, '')
    if not expected or request.GET.get('state') != expected or not request.GET.get('code'):
        why = request.GET.get('error_description') or request.GET.get('error') or 'the sign-in went stale; try again'
        return render(request, 'conversations/mood_login.html', {'state': 'wiki-refused', 'why': why}, status=400)
    try:
        profile = wiki_auth.profile_for(request.GET['code'], _wiki_return(request))
        entity = wiki_auth.entity_for(profile['username'])
        from .services import settings as knobs
        if knobs.banned(entity.name):
            raise wiki_auth.SignInRefused('signing in is barred for this name; ask an admin')
    except wiki_auth.SignInRefused as e:
        return render(request, 'conversations/mood_login.html', {'state': 'wiki-refused', 'why': str(e)}, status=403)
    agent = request.META.get('HTTP_USER_AGENT', '')
    where = 'phone' if re.search(r'Mobi|Android|iPhone|iPad', agent, re.I) else 'browser'
    device, token = mood_auth.enrol_device(entity, f"PickiPedia sign-in ({profile['username']}, {where})", tier='wiki')
    from .services import access
    access.signed_in(device)  # said in #general: who, and with what
    response = HttpResponseRedirect(_back_to(request.COOKIES.get(WIKI_NEXT_COOKIE)) or '/moods/')
    response.set_cookie(mood_auth.COOKIE, token, max_age=mood_auth.COOKIE_AGE,
                        httponly=True, secure=not settings.DEBUG, samesite='Lax')
    response.delete_cookie(wiki_auth.STATE_COOKIE)
    response.delete_cookie(WIKI_NEXT_COOKIE)
    return response


WIKI_NEXT_COOKIE = 'mood_wiki_next'


def _back_to(path):
    """Where to go once signed in, if it's somewhere in magenta: a path of ours, never another site."""
    path = (path or '').strip()
    if not path.startswith('/') or path.startswith('//') or '\\' in path or len(path) > 300:
        return ''
    if any(ord(ch) < 32 for ch in path):
        return ''
    return path


def _wiki_return(request):
    return request.build_absolute_uri('/moods/auth/wiki/callback')


@require_http_methods(['GET', 'POST'])
def api_seen(request):
    """How far the device's person has read, in every Mood: {"seen": {slug: iso}}.

    POST {"mood": slug} marks it read up to now (never back). Any signed-in
    device, either tier: it's their own reading. The page merges these with
    its own, so a phone's unread counts know what the laptop read.
    """
    from .models import ReadMark
    device = mood_auth.device_for(request)
    if device is None:
        return JsonResponse({'error': 'sign in to keep your place'}, status=401)
    if request.method == 'POST':
        try:
            slug = str(json.loads(request.body or b'{}')['mood'])
        except (ValueError, KeyError, TypeError):
            return JsonResponse({'error': 'expected {"mood": slug}'}, status=400)
        mood = Mood.by_slug_or_404(slug)
        now = timezone.now()
        mark, made = ReadMark.objects.get_or_create(entity=device.entity, mood=mood, defaults={'seen_at': now})
        if not made and mark.seen_at < now:
            ReadMark.objects.filter(pk=mark.pk, seen_at__lt=now).update(seen_at=now)
    marks = ReadMark.objects.filter(entity=device.entity).values_list('mood__slug', 'seen_at')
    return JsonResponse({'seen': {slug: at.isoformat() for slug, at in marks}})



# --- notifications with magenta closed (services/push.py) ---------------------------

@require_GET
def api_push(request):
    """Whether push is on here, and if a key is set but push is off, why
    (the library missing, a key it can't read) -- never the key."""
    from .services import push
    return JsonResponse({'enabled': push.enabled(), 'problem': push.problem()})


@require_POST
def api_push_subscribe(request):
    """This device's push subscription, from the browser's PushManager:
    {"endpoint", "keys": {"p256dh", "auth"}}, and optionally "people"/"emergents":
    true to be told of every message from them too. Its bell, turned on (or
    those two changed: the page sends it again)."""
    from .models import PushSubscription
    from .services import push
    device = mood_auth.device_for(request)
    if device is None:
        return JsonResponse({'error': 'sign in to be notified'}, status=401)
    if not push.enabled():
        return JsonResponse({'error': "push isn't set up here"}, status=503)
    try:
        body = json.loads(request.body)
        endpoint, keys = str(body['endpoint']), body['keys']
        p256dh, auth = str(keys['p256dh']), str(keys['auth'])
    except (ValueError, KeyError, TypeError):
        return JsonResponse({'error': 'expected {"endpoint": ..., "keys": {"p256dh": ..., "auth": ...}}'}, status=400)
    if not endpoint.startswith('https://') or len(endpoint) > 2000 or len(p256dh) > 200 or len(auth) > 100:
        return JsonResponse({'error': 'not a push subscription'}, status=400)
    PushSubscription.objects.update_or_create(endpoint=endpoint, defaults={
        'device': device, 'p256dh': p256dh, 'auth': auth,
        'from_people': body.get('people') is True, 'from_emergents': body.get('emergents') is True})
    # A browser has one subscription at a time: one it made before (under an old key, or
    # before its storage was cleared) can still be delivered to, and each would show the
    # same notice again (Justin, 19 Oct: three at once for one message).
    PushSubscription.objects.filter(device=device).exclude(endpoint=endpoint).delete()
    return JsonResponse({'subscribed': True}, status=201)


@require_POST
def api_push_unsubscribe(request):
    """{"endpoint"}: no more pushes there. Its bell, turned off."""
    from .models import PushSubscription
    device = mood_auth.device_for(request)
    if device is None:
        return JsonResponse({'error': 'sign in first'}, status=401)
    try:
        endpoint = str(json.loads(request.body)['endpoint'])
    except (ValueError, KeyError, TypeError):
        return JsonResponse({'error': 'expected {"endpoint": ...}'}, status=400)
    PushSubscription.objects.filter(endpoint=endpoint, device__entity=device.entity).delete()
    return JsonResponse({'subscribed': False})


@require_POST
def api_media_to_pickipedia(request, sha256):
    """{"mood", "message", "name", "description", "license"}: put a picture on PickiPedia now, by magenta's
    wiki bot, for whoever pressed (services/wiki_upload.py), from either sign-in. Answers {"file", "page",
    "new"}; "new" is false if the very same picture was there already."""
    from .models import Media
    from .services import wiki_upload
    from .views_admin import locked_response
    if locked_response():
        return locked_response()
    device = mood_auth.device_for(request)
    if device is None:
        return JsonResponse({'error': 'sign in first'}, status=401)
    if not _under_limit(f'wiki-upload:{device.pk}', 6):
        return JsonResponse({'error': 'slow down'}, status=429)
    try:
        body = json.loads(request.body)
    except ValueError:
        return JsonResponse({'error': 'expected JSON'}, status=400)
    if not isinstance(body, dict):
        return JsonResponse({'error': 'expected JSON'}, status=400)
    media = Media.objects.filter(sha256=sha256).first()
    mood = Mood.by_slug(str(body.get('mood') or ''))
    if media is None or mood is None:
        return JsonResponse({'error': 'no such picture, or no such Mood'}, status=404)
    try:
        done = wiki_upload.send(media, str(body.get('name') or ''), str(body.get('description') or '')[:2000],
                                str(body.get('license') or 'cc-by-sa-4.0'), device, mood,
                                _uuid_or_none(body.get('message')))
    except wiki_upload.UploadError as e:
        return JsonResponse({'error': str(e)}, status=e.status)
    return JsonResponse(done)


@require_http_methods(['GET', 'POST'])
def api_media_faces(request, sha256):
    """Whose faces are in a picture (services/faces.py). GET: what's known, for anyone, as the picture
    is: {"looked": false, "can_look"} or {"looked": true, "width", "height", "faces": [{box, match,
    candidates, named}]}. POST, signed in: ask the faces service now (once; after that, as kept)."""
    from .models import Media
    from .services import faces
    media = Media.objects.filter(sha256=sha256).first()
    if media is None:
        return JsonResponse({'error': 'no such picture'}, status=404)
    if request.method == 'GET':
        return JsonResponse(faces.described(media))
    from .views_admin import locked_response
    if locked_response():
        return locked_response()
    device = mood_auth.device_for(request)
    if device is None:
        return JsonResponse({'error': 'sign in first'}, status=401)
    if not _under_limit(f'faces:{device.pk}', 12):
        return JsonResponse({'error': 'slow down'}, status=429)
    try:
        faces.look(media)
    except faces.FacesError as e:
        return JsonResponse({'error': str(e)}, status=e.status)
    return JsonResponse(faces.described(media))


@require_POST
def api_media_face_name(request, sha256):
    """{"box": [x, y, w, h], "person": "Their PickiPedia page"}: that face is theirs, says whoever's
    signed in ("person": "" takes it back). Answers as GET /api/media/<sha256>/faces/ does."""
    from .models import Media
    from .services import faces
    from .views_admin import locked_response
    if locked_response():
        return locked_response()
    device = mood_auth.device_for(request)
    if device is None:
        return JsonResponse({'error': 'sign in first'}, status=401)
    if not _under_limit(f'faces-name:{device.pk}', 60):
        return JsonResponse({'error': 'slow down'}, status=429)
    media = Media.objects.filter(sha256=sha256).first()
    if media is None:
        return JsonResponse({'error': 'no such picture'}, status=404)
    try:
        body = json.loads(request.body)
        faces.name(media, body.get('box'), body.get('person'), device.entity_id)
    except ValueError:
        return JsonResponse({'error': 'expected JSON'}, status=400)
    except AttributeError:
        return JsonResponse({'error': 'expected {"box", "person"}'}, status=400)
    except faces.FacesError as e:
        return JsonResponse({'error': str(e)}, status=e.status)
    return JsonResponse(faces.described(media))


VIDEOS_PER_MINUTE = 6


@require_POST
def api_video_ticket(request, slug):
    """Where this device's person sends a video, and the token to send it with (services/delivery_kid.py):
    {"url", "headers", "as"}. The bytes go from the browser to delivery-kid; none of them come here."""
    from .services import delivery_kid
    from .views_admin import locked_response
    if locked_response():
        return locked_response()
    device = mood_auth.device_for(request)
    if device is None:
        return JsonResponse({'error': 'sign in to write'}, status=401)
    Mood.by_slug_or_404(slug)
    if not _under_limit(f'video:{device.pk}', VIDEOS_PER_MINUTE):
        return JsonResponse({'error': 'slow down'}, status=429)
    try:
        return JsonResponse(delivery_kid.ticket(device))
    except delivery_kid.UploadError as e:
        return JsonResponse({'error': str(e)}, status=e.status)


@require_GET
def api_video_progress(request, slug, draft):
    """How a video sent from this Mood is coming along on delivery-kid (services/delivery_kid.progress).
    Read-only, and for anyone who can read the Mood, as its 🎬 line is."""
    from .services import delivery_kid
    mood = Mood.by_slug_or_404(slug)
    try:
        return JsonResponse(delivery_kid.progress(mood, draft))
    except delivery_kid.UploadError as e:
        return JsonResponse({'error': str(e)}, status=e.status)


@require_POST
def api_video_draft(request, slug):
    """{"draft", "file": {"name", "size"}}: a video's ReleaseDraft page, made by magenta's wiki bot as the
    upload starts, and brought up to date once it's all on delivery-kid (services/delivery_kid.write_page).
    Answers {"page", "title", "did"}. Nothing to say yes to: the sender is named as its uploader."""
    from .services import delivery_kid
    from .views_admin import locked_response
    if locked_response():
        return locked_response()
    device = mood_auth.device_for(request)
    if device is None:
        return JsonResponse({'error': 'sign in first'}, status=401)
    if not _under_limit(f'video-draft:{device.pk}', VIDEOS_PER_MINUTE * 2):
        return JsonResponse({'error': 'slow down'}, status=429)
    mood = Mood.by_slug_or_404(slug)
    try:
        body = json.loads(request.body)
    except ValueError:
        return JsonResponse({'error': 'expected JSON'}, status=400)
    if not isinstance(body, dict):
        return JsonResponse({'error': 'expected {"draft"}'}, status=400)
    try:
        done = delivery_kid.write_page(body.get('draft'), device, mood, said=body.get('file'))
    except delivery_kid.UploadError as e:
        return JsonResponse({'error': str(e)}, status=e.status)
    return JsonResponse({k: done[k] for k in ('page', 'title', 'did', 'draft')})


@require_http_methods(['GET', 'POST'])
def api_media_license(request, sha256):
    """A picture's license (services/media.LICENSES): {"license", "mine"}. POST {"license"}
    sets it: only whoever shared it may."""
    from .models import Media
    from .services import media as media_service
    media = Media.objects.filter(sha256=sha256).first()
    if media is None:
        return JsonResponse({'error': 'no such picture'}, status=404)
    device = mood_auth.device_for(request)
    if request.method == 'POST':
        if device is None:
            return JsonResponse({'error': 'sign in first'}, status=401)
        try:
            wanted = str(json.loads(request.body).get('license') or '')
        except (ValueError, AttributeError):
            return JsonResponse({'error': 'expected {"license": ...}'}, status=400)
        if wanted not in media_service.LICENSES:
            return JsonResponse({'error': 'CC BY-SA 4.0 or CC0: ' + ', '.join(media_service.LICENSES)}, status=400)
        if not media_service.relicense(media, wanted, device.entity_id):
            return JsonResponse({'error': "only whoever shared a picture can choose its license"}, status=403)
    return JsonResponse({'license': media.license, 'mine': bool(device) and media.added_by_id == device.entity_id})
