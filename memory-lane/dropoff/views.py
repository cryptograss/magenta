"""The drop-off's page: a box for links to videos, and a card for each to look over (Justin, #interfaces.other-web,
25 Dec 2026: "I'd like another one, that I can feed URLs into - especially those that comport with yt-dlp and similar,
and have the content smartly go to delivery-kid and pickipedia").

For the people this magenta knows: someone on its names list, or signed in with their SSH key. Each sees their own."""

import json
import re
import time
from functools import wraps

from django.core import signing
from django.core.cache import cache
from django.http import Http404, JsonResponse
from django.shortcuts import redirect, render
from django.urls import reverse
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_GET, require_POST

from conversations.models import ThinkingEntity
from conversations.services import delivery_kid, mood_auth, page_words, settings as knobs, wiki_auth
from conversations.services.mood_view import pickipedia_url
from conversations.services.wiki_upload import UploadError
from conversations.views_admin import locked_response

from . import along, links, reading, shows
from .models import Drop

KEY_SALT, KEY_LIFE = 'dropoff.laptop', 24 * 3600
SHOWN, MOST_WAITING = 200, 1000


def _who(request):
    """(their name here, their PickiPedia name, '') or (None, None, why not)."""
    device = mood_auth.device_for(request)
    if device is None:
        return None, None, 'Sign in to magenta first.'
    if not device.entity.is_biological_human:
        return None, None, 'Videos are brought in by people.'
    if device.tier != 'key' and not wiki_auth.names().get(str(device.entity_id).lower()):
        return None, None, "The drop-off is for people magenta knows. Ask in a Mood and someone can add you."
    if not delivery_kid.enabled():
        return None, None, "delivery-kid isn't set up on this magenta."
    wiki_name = delivery_kid.wiki_name_for(device)
    if not wiki_name:
        return None, None, "magenta doesn't know your PickiPedia name, which delivery-kid records uploads under."
    return str(device.entity_id), wiki_name, ''


def person(view):
    @wraps(view)
    def wrapped(request, *args, **kwargs):
        request.dropper, request.wiki_name, why = _who(request)
        if why:
            return render(request, 'dropoff/closed.html', {'why': why}, status=403)
        return view(request, *args, **kwargs)
    return wrapped


def _mine(by, pk):
    drop = Drop.objects.filter(pk=pk, by=by).first()
    if drop is None:
        raise Http404
    return drop


def _look(drop):
    """How a drop is, for the page's script: enough to tell whether its card should be drawn again."""
    return {'id': str(drop.pk), 'state': drop.state, 'percent': drop.percent}


def _shown(by):
    """This person's newest. What waits for their computer is counted by itself, so a whole channel dropped off can't
    push a card that waits for them off the page."""
    mine = Drop.objects.filter(by=by).exclude(state=Drop.LEFT)
    return list(mine.exclude(state=Drop.LAPTOP)[:SHOWN]) + list(mine.filter(state=Drop.LAPTOP)[:MOST_WAITING])


@person
def front(request):
    said, error, pasted = '', '', ''
    if request.method == 'POST':
        pasted = (request.POST.get('pasted') or '').strip()
        made, had = along.drop_off(pasted, request.dropper, request.wiki_name)
        if made or had:
            return redirect(f"{reverse('dropoff:front')}?new={len(made)}&had={len(had)}")
        error = "There's no link in that. A link starts with https://"
    new, had = (request.GET.get(k, '') for k in ('new', 'had'))
    if had.isdigit() and int(had):
        said = f"{had} of those {'was' if had == '1' else 'were'} here already."
    drops = _shown(request.dropper)
    for d in drops:
        d.night = shows.find(d.card.get('show')) if d.state in (Drop.READ, Drop.FILED, Drop.OUT) else None
        d.lineup = ', '.join(d.card.get('performers') or (d.night or {}).get('people') or [])
        d.draft_page = delivery_kid.draft_page(d.draft) if d.draft else ''
        d.release = f'{pickipedia_url()}/wiki/Release:{d.cid}' if d.cid else ''
    laptop = [d for d in drops if d.state == Drop.LAPTOP]
    return render(request, 'dropoff/front.html', {
        'said': said, 'error': error, 'pasted': pasted, 'reader': request.dropper,
        'ready': [d for d in drops if d.state == Drop.READ], 'laptop': laptop,
        'moving': [d for d in drops if d.state in Drop.MOVING],
        'failed': [d for d in drops if d.state == Drop.FAILED],
        'done': [d for d in drops if d.state in (Drop.FILED, Drop.OUT)],
        'nights': [(s['id'], shows.said(s), ', '.join(s['people']), s['venue'], s['day']) for s in shows.shows()],
        'states': [_look(d) for d in drops],
        'words_page': reading.PAGE, 'words_url': page_words.page_url(reading.PAGE)}, status=400 if error else 200)


@require_POST
@person
def move(request):
    """The open page's own push: take a step that's due, and say how each of them is."""
    along.move(by=request.dropper, most=1, seconds=5)
    return JsonResponse({'drops': [_look(d) for d in _shown(request.dropper)]})


@require_POST
@person
def file(request, pk):
    """The card as its person has it: kept, and its page made on PickiPedia."""
    drop = _mine(request.dropper, pk)
    if drop.state != Drop.READ:
        return redirect('dropoff:front')
    card, wrong = along.said(request.POST)
    drop.card, drop.note = {**drop.card, **card}, wrong
    drop.save()
    if not wrong:
        try:
            along.file(drop)
        except along.Trouble as e:
            drop.note = str(e)[:600]
            drop.save()
    return redirect(f"{reverse('dropoff:front')}#d-{drop.pk}")


@require_POST
@person
def leave(request, pk):
    drop = _mine(request.dropper, pk)
    if drop.state not in (Drop.FILED, Drop.OUT):
        along.leave(drop)
    return redirect('dropoff:front')


@require_POST
@person
def leave_ticked(request):
    """Of what waits for their computer, the ones they ticked: most of a channel, usually."""
    ids = [i for i in request.POST.getlist('id') if re.fullmatch(r'[0-9a-f-]{36}', i)]
    for drop in Drop.objects.filter(by=request.dropper, state=Drop.LAPTOP, pk__in=ids):
        along.leave(drop)
    return redirect('dropoff:front')


@require_POST
@person
def again(request, pk):
    drop = _mine(request.dropper, pk)
    if drop.state == Drop.FAILED:
        along.again(drop)
    return redirect('dropoff:front')


# --- the person's own computer: `magenta.sh drop-off` (tools/mood_dropoff.py; Justin, 29 Dec 2026, on the command that
# was here before, a script piped from curl: "I don't like that. Instead, let's build it into magenta.sh") ---

KEYS_PER_MINUTE = 20


@csrf_exempt  # authenticated by the SSH signature
@require_POST
def laptop_key(request):
    """{"challenge", "signature"} -> {"key"}: a day's key to the signer's own drop-offs, for the calls below."""
    minute = f'limit:dropoff-key:{int(time.time() // 60)}'
    cache.add(minute, 0, 120)
    if cache.incr(minute) > KEYS_PER_MINUTE:
        return JsonResponse({'error': 'too many attempts; wait a minute'}, status=429)
    try:
        body = json.loads(request.body)
        challenge, signature = str(body['challenge']), str(body['signature'])
    except (ValueError, KeyError, TypeError):
        return JsonResponse({'error': 'expected challenge and signature'}, status=400)
    if not mood_auth.challenge_is_fresh(challenge):
        return JsonResponse({'error': 'challenge expired; run it again'}, status=400)
    message = mood_auth.signed_message(challenge, mood_auth.origin_of(request), purpose='drop-off')
    signer = mood_auth.signer_of(message, signature)
    if not signer or not ThinkingEntity.objects.filter(name=signer, is_biological_human=True).exists():
        return JsonResponse({'error': 'signature not accepted'}, status=403)
    if locked_response():
        return locked_response()
    if knobs.banned(signer):
        return JsonResponse({'error': 'barred for this name; ask an admin'}, status=403)
    return JsonResponse({'key': signing.dumps({'by': signer}, salt=KEY_SALT)})


def by_key(view):
    @csrf_exempt
    @wraps(view)
    def wrapped(request, *args, **kwargs):
        try:
            who = signing.loads(request.headers.get('X-Dropoff-Key', ''), salt=KEY_SALT, max_age=KEY_LIFE)
        except signing.BadSignature:
            return JsonResponse({'error': 'That key is no good, or a day old: run magenta.sh drop-off again.'},
                                status=401)
        request.dropper = who['by']
        try:
            body = json.loads(request.body or b'{}')
        except ValueError:
            body = None
        if not isinstance(body, dict):
            return JsonResponse({'error': 'not JSON'}, status=400)
        try:
            return view(request, body, *args, **kwargs)
        except (along.Trouble, UploadError) as e:
            return JsonResponse({'error': str(e)}, status=502)
    return wrapped


def _waiting(request, pk):
    drop = _mine(request.dropper, pk)
    if drop.state != Drop.LAPTOP:
        raise along.Trouble("that one isn't waiting for your computer any more")
    return drop


@require_GET
@by_key
def waiting(request, body):
    drops = Drop.objects.filter(by=request.dropper, state=Drop.LAPTOP).order_by('created_at')
    return JsonResponse({'waiting': [{'id': str(d.pk), 'url': d.url, 'several': d.several,
                                      'title': d.source.get('source_title') or ''} for d in drops]})


@by_key
@require_POST
def ticket(request, body, pk):
    """Where its bytes go, and with what: an upload token for this person's own drafts, and no more."""
    drop = _waiting(request, pk)
    return JsonResponse({'draft': along.begin(drop), 'url': delivery_kid.base_url() + '/draft-content',
                         'headers': delivery_kid.token_headers(drop.wiki_name)})


@by_key
@require_POST
def here(request, body, pk):
    """It's all sent: take delivery-kid's word for that, and the script's for what the source said."""
    drop = _waiting(request, pk)
    draft = along._dk('GET', f'/{drop.draft}', drop) if drop.draft else {}
    if draft.get('status') != 'uploaded':
        raise along.Trouble("delivery-kid doesn't have it all yet")
    info = body.get('info') if isinstance(body.get('info'), dict) else {}
    day = str(info.get('upload_date') or '')
    say = {'source_url': info.get('webpage_url') or drop.url, 'source_title': info.get('title'),
           'source_description': info.get('description'), 'source_uploader': info.get('uploader') or info.get('channel'),
           'source_upload_date': f'{day[:4]}-{day[4:6]}-{day[6:]}' if re.fullmatch(r'\d{8}', day) else '',
           'source_extractor': info.get('extractor_key')}
    source = {k: str(v)[:20_000] for k, v in say.items() if v}
    if isinstance(info.get('duration'), (int, float)):
        source['source_duration_seconds'] = info['duration']
    along.arrived(drop, draft, source)
    drop.save()
    return JsonResponse({'ok': True})


@by_key
@require_POST
def found(request, body, pk):
    """What a playlist or a channel has in it: each a drop of its own, waiting like the rest."""
    drop = _waiting(request, pk)
    if not drop.several:
        raise along.Trouble("that link isn't a list")
    videos = [v for v in body.get('videos') or [] if isinstance(v, dict) and isinstance(v.get('url'), str)][:500]
    had = set(Drop.objects.filter(by=drop.by).values_list('url', flat=True))     # one left out stays left out
    added = 0
    for v in videos:
        url = links.tidy(v['url'].strip())
        if not re.match(r'https?://\S+$', url) or len(url) > 2000 or url in had or links.several(url):
            continue
        had.add(url)
        title = str(v.get('title') or '')[:300]
        along._new(url, drop.by, drop.wiki_name, drop.words, {'source_title': title} if title else {})
        added += 1
    drop.state = Drop.LEFT
    drop.save()
    return JsonResponse({'added': added})


@by_key
@require_POST
def trouble(request, body, pk):
    drop = _waiting(request, pk)
    drop.note = 'Your computer said: ' + str(body.get('error') or 'it failed')[:600]
    drop.save()
    return JsonResponse({'ok': True})
