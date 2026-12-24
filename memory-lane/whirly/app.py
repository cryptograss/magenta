"""Whirly as an app of its own on a phone: its own icon, and its own place in Android's share sheet (Justin,
#interfaces, 24 Dec 2026: "I'd really like for it to have its own icon on my phone, and to be able to 'Share To' it
separately. Often, when I need to put things in whirly, it's at a fairly rapid pace, because I'm in the middle of a
conversation with someone about an opportunity").

It has a hostname of its own, settings.WHIRLY_APP_HOST. magenta's app covers its whole site (its manifest's scope is
/), and a browser takes a page inside an installed app's scope to be that app, so it won't offer to install a second
one from there: https://web.dev/articles/building-multiple-pwas-on-the-same-domain. The same server answers at both
names, and Whirly's pages are the same at either; at its own, only Whirly's are there (OwnHost). Unset, there is no app.

**Signing in.** magenta's cookie is magenta's host's alone, and stays so. Asked for a private page with no sign-in
here, `start` leaves a state in a cookie and goes to magenta (`hand`), which, for someone signed in there whom Whirly
is open to, posts a signed word back: good for two minutes, once, in the browser that asked. `enter` makes this
browser a device of theirs, at the tier the magenta one has, listed and revoked as any other.

**Sharing.** The service worker keeps each thing shared in the browser (IndexedDB) and opens the front page, which
sends them to be read in private, one by one, and lets go of each only when Whirly has it (_app.html): one shared
where there's no signal, or signed out, waits. Each has an id, so one sent twice is read once (`once`).
"""

import functools
import re
import secrets
from pathlib import Path
from urllib.parse import urlencode

from django.conf import settings
from django.core import signing
from django.core.cache import cache
from django.http import Http404, HttpResponse, HttpResponseRedirect, JsonResponse
from django.shortcuts import redirect, render
from django.urls import reverse
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_GET, require_POST

from conversations.services import mood_auth

SALT = 'whirly-app-signin'
STATE_COOKIE = 'whirly_app_state'
GOOD_FOR = 120                 # seconds from magenta's page to this one's
STATE_FOR = 600                # and from asking to be signed in, to being so
SHARED_FOR = 7 * 86400         # how long a shared thing's id is remembered
ASSETS = Path(__file__).resolve().parent / 'assets'
ICONS = (180, 192, 512)
_STATE = re.compile(r'[A-Za-z0-9_-]{20,64}')
_SHARED = re.compile(r'[A-Za-z0-9-]{8,64}')


def host():
    return getattr(settings, 'WHIRLY_APP_HOST', '')


def here(request):
    """Whether this request came to Whirly's own hostname."""
    return bool(host()) and request.get_host().lower() == host()


def address(path='/whirly/'):
    """A path at Whirly's own hostname; '' if it has none."""
    return f"{'http' if settings.DEBUG else 'https'}://{host()}{path}" if host() else ''


def at_magenta(path):
    return settings.MAGENTA_URL + path


class OwnHost:
    """Middleware: at Whirly's own hostname, only Whirly. Anything else asked for there is at magenta."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        request.whirly_app = here(request)       # _base.html: every page there carries the app's manifest
        if request.whirly_app and not request.path.startswith(('/whirly/', '/static/')):
            if request.method not in ('GET', 'HEAD'):
                return HttpResponse('Only Whirly is here.', status=404, content_type='text/plain')
            return redirect('/whirly/' if request.path == '/' else at_magenta(request.get_full_path()))
        return self.get_response(request)


# --- signing in ------------------------------------------------------------------------------------------------

def _next(path):
    """A page of Whirly's to go on to, or its front."""
    from conversations.views_auth import _back_to
    path = _back_to(path)
    return path if path.startswith('/whirly/') and not path.startswith('/whirly/app/') else '/whirly/'


def start(request):
    """Off to magenta to be signed in, then back to the page asked for."""
    state = secrets.token_urlsafe(24)
    response = HttpResponseRedirect(at_magenta(reverse('whirly:app_hand')) + '?'
                                    + urlencode({'state': state, 'next': _next(request.get_full_path())}))
    response.set_cookie(STATE_COOKIE, state, max_age=STATE_FOR, httponly=True, secure=not settings.DEBUG,
                        samesite='Lax', path='/whirly/')
    response['Cache-Control'] = 'no-store'
    return response


@require_GET
def hand(request):
    """At magenta: whoever is signed in here, and may open Whirly, handed on to its app. The word goes in a form's
    body, never an address: addresses are logged, and the log is drawn in public."""
    from .views import reader_of
    if not host() or here(request):
        raise Http404('No app to sign in to.')
    state = request.GET.get('state', '')
    if not _STATE.fullmatch(state):
        return redirect('whirly:front')
    device = mood_auth.device_for(request)
    if reader_of(request) is None:
        return render(request, 'whirly/closed.html', {'signed_in': device is not None, 'app_url': address()}, status=403)
    response = render(request, 'whirly/app_hand.html', {
        'to': address(reverse('whirly:app_enter')), 'next': _next(request.GET.get('next')),
        'word': signing.dumps({'device': str(device.pk), 'state': state}, salt=SALT)})
    response['Cache-Control'] = 'no-store'
    return response


@csrf_exempt     # from magenta's page, another origin: the state cookie this browser was given is what vouches for it
@require_POST
def enter(request):
    """At Whirly's own hostname: the word magenta gave, taken once, makes this browser a device of theirs."""
    from conversations.models import Device
    from conversations.services import access
    from conversations.services import settings as knobs
    from conversations.views_admin import locked_response
    if not here(request):
        raise Http404('Not here.')
    if locked_response():
        return locked_response()
    try:
        word = signing.loads(request.POST.get('word', ''), salt=SALT, max_age=GOOD_FOR)
    except signing.BadSignature:
        word = {}
    state = word.get('state') or ''
    asked = request.COOKIES.get(STATE_COOKIE, '')
    magentas = Device.objects.select_related('entity').filter(pk=word['device']).first() if word else None
    if (not state or not secrets.compare_digest(state.encode(), asked.encode()) or magentas is None
            or mood_auth.device_state(magentas) != 'live' or knobs.banned(magentas.entity_id)
            or not cache.add(f'whirly:app:{state}', 1, GOOD_FOR * 2)):
        return render(request, 'whirly/closed.html', {'stale': True}, status=400)
    device, token = mood_auth.enrol_device(magentas.entity, f'Whirly app ({magentas.label})'[:100], tier=magentas.tier)
    access.signed_in(device)   # said in #general, as every sign-in is
    response = HttpResponseRedirect(_next(request.POST.get('next')))
    response.set_cookie(mood_auth.COOKIE, token, max_age=mood_auth.COOKIE_AGE, httponly=True,
                        secure=not settings.DEBUG, samesite='Lax')
    response.delete_cookie(STATE_COOKIE, path='/whirly/')
    return response


# --- the app ---------------------------------------------------------------------------------------------------

def _own(view):
    """Only at Whirly's own hostname."""
    @functools.wraps(view)
    def wrapped(request, *args, **kwargs):
        if not here(request):
            raise Http404('Whirly has no app here.')
        return view(request, *args, **kwargs)
    return wrapped


@require_GET
@_own
def manifest(request):
    return JsonResponse({
        'name': 'Whirly', 'short_name': 'Whirly', 'description': "Booking: who we know, and where we're playing.",
        'id': '/whirly/', 'start_url': '/whirly/', 'scope': '/whirly/', 'display': 'standalone',
        'background_color': '#fbfaf7', 'theme_color': '#b8106b',
        'icons': [{'src': f'/whirly/icon-{n}.png', 'sizes': f'{n}x{n}', 'type': 'image/png', 'purpose': 'any maskable'}
                  for n in (192, 512)],
        # What the private reading can read: words, a link, a contact's card from the phone's own contacts, pictures.
        'share_target': {
            'action': '/whirly/share/', 'method': 'POST', 'enctype': 'multipart/form-data',
            'params': {'title': 'title', 'text': 'text', 'url': 'url',
                       'files': [{'name': 'files', 'accept': ['image/*', 'text/plain', 'text/vcard', 'text/x-vcard',
                                                              '.vcf', '.txt']}]},
        },
    }, content_type='application/manifest+json')


@require_GET
@_own
def worker(request):
    response = HttpResponse(WORKER, content_type='text/javascript')
    response['Cache-Control'] = 'no-cache'
    return response


@csrf_exempt     # the share sheet's POST, if the service worker wasn't there to take it. Nothing is kept: said so.
@_own
def share(request):
    return redirect('/whirly/' + ('?shared=lost' if request.method == 'POST' else ''))


@require_GET
def icon(request, size):
    if size not in ICONS:
        raise Http404('No icon that size.')
    response = HttpResponse((ASSETS / f'icon-{size}.png').read_bytes(), content_type='image/png')
    response['Cache-Control'] = 'public, max-age=86400'
    return response


def _once_key(request):
    shared = request.POST.get('shared', '')
    return f'whirly:shared:{request.whirly_reader}:{shared}' if _SHARED.fullmatch(shared) else ''


def seen(request):
    """The Intake this shared thing already became, or None: a phone that lost the answer sends it again."""
    from .models import Intake
    key = _once_key(request)
    pk = cache.get(key) if key else None
    return Intake.objects.filter(pk=pk).first() if pk else None


def remember(request, item):
    key = _once_key(request)
    if key:
        cache.set(key, item.pk, SHARED_FOR)


WORKER = """// Whirly: here so it can be installed as an app, and to take what's shared to it. It caches
// nothing: every other request goes to the network, as if it weren't here.
self.addEventListener('install', () => self.skipWaiting());
self.addEventListener('activate', e => e.waitUntil(self.clients.claim()));
self.addEventListener('fetch', e => {
  if (e.request.method === 'POST' && new URL(e.request.url).pathname === '/whirly/share/') e.respondWith(take(e.request));
  else if (e.request.mode === 'navigate' && e.request.method === 'GET') e.respondWith(fetch(e.request));
});
function db() {
  return new Promise((resolve, reject) => {
    const open = indexedDB.open('whirly-shared', 1);
    open.onupgradeneeded = () => open.result.createObjectStore('things', { keyPath: 'id' });
    open.onsuccess = () => resolve(open.result);
    open.onerror = () => reject(open.error);
  });
}
// What was shared, as the things to be read: its words (a contact's card among them), and each picture, the
// first with the words. Kept until Whirly has them (the front page sends them).
async function take(request) {
  try {
    const form = await request.formData();
    const words = [];
    for (const k of ['title', 'text', 'url']) {
      const said = String(form.get(k) || '').trim();
      if (said && !words.some(w => w.includes(said))) words.push(said);
    }
    const pictures = [];
    for (const f of form.getAll('files')) {
      if (typeof f !== 'object' || !f.size) continue;
      if (/^image\\//.test(f.type)) pictures.push(f);
      else words.push((await f.text()).replace(/^PHOTO[^]*?\\r?\\n(?=[A-Z])/gm, '').slice(0, 20000));  // a card's photo is no use as text
    }
    const text = words.join('\\n').slice(0, 20000), at = Date.now();
    const things = pictures.length ? pictures.map((file, i) => ({ text: i ? '' : text, file })) : text ? [{ text }] : [];
    if (!things.length) return Response.redirect('/whirly/?shared=lost', 303);
    const store = await db();
    await new Promise((resolve, reject) => {
      const tx = store.transaction('things', 'readwrite');
      things.forEach((t, i) => tx.objectStore('things').put({ ...t, id: crypto.randomUUID(), at: at + i }));
      tx.oncomplete = resolve;
      tx.onerror = tx.onabort = () => reject(tx.error);
    });
  } catch (err) {
    return Response.redirect('/whirly/?shared=lost', 303);
  }
  return Response.redirect('/whirly/?shared=kept', 303);
}
"""
