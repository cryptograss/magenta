"""The settings page and its API: how each agent carries itself in each Mood.

Reading is public, like the rest of the record. Changing a setting takes a
signed-in person (a device) and the CSRF check; every change is a new row,
so the page also shows who changed what, when, and why.
"""

import json
from datetime import date as Date
import re

from django.http import JsonResponse
from django.conf import settings
from django.shortcuts import render
from django.views.decorators.csrf import ensure_csrf_cookie
from django.views.decorators.http import require_GET, require_http_methods, require_POST, require_safe

from .models import Mood, Setting, ThinkingEntity
from .services import mood_auth
from .services import settings as knobs


def settings_state():
    agents = list(ThinkingEntity.objects.filter(is_biological_human=False).order_by('name')
                  .values_list('name', flat=True))
    moods = [{'slug': m.slug, 'title': m.label} for m in Mood.objects.order_by('slug')]
    from .services import wiki_auth
    wiki_names = wiki_auth.names()
    rows = list(Setting.objects.exclude(key__in=knobs.MODERATION_KEYS))
    current = knobs.latest(rows)
    return {
        'knobs': {k: {'default': d, 'help': h} for k, (d, h) in knobs.KNOBS.items()},
        'global_knobs': {k: {'default': d, 'help': h} for k, (d, h) in knobs.GLOBAL_KNOBS.items()},
        'efforts': knobs.EFFORTS,
        'choices': {'discretion': knobs.DISCRETIONS, 'verbosity': knobs.VERBOSITIES},
        'emergents': agents,
        'moods': moods,
        # Every explicitly set slot, as it stands; anything absent is inherited.
        'set': [knobs.describe(row) for row in current.values()],
        # What each agent ends up with in each Mood, after inheritance.
        'resolved': {m['slug']: {a: knobs.resolve(m['slug'], a, rows=rows) for a in agents} for m in moods},
        'global': {k: knobs.global_value(k) for k in knobs.GLOBAL_KNOBS},
        'history': [knobs.describe(row) for row in Setting.objects.order_by('-created_at')[:100]],
        'scram': knobs.scram(),
        # Every vendor any harness reported, and its makers (OpenRouter's anthropic, moonshotai...): what
        # models_off can switch off, a maker's group at a time (Justin, 28 Oct).
        'makers': makers_offered(),
        # Everyone who's read aloud: the Voices section's rows (as the Moods page names them).
        'people': [{'name': n, 'human': h, 'shown': wiki_names.get(n, n)}
                   for n, h in ThinkingEntity.objects.order_by('name').values_list('name', 'is_biological_human')],
    }


def makers_offered():
    """{vendor: [{'name': maker, 'models': how many}]}, over every harness's catalog; a vendor whose ids carry no
    maker (anthropic's own) is one group, ''."""
    from .models import HarnessModels
    found = {}
    for vendors in HarnessModels.objects.values_list('vendors', flat=True):
        for v in vendors or ():
            makers = found.setdefault(v.get('name'), {})
            for m in v.get('models') or ():
                maker = str(m[0]).lstrip('~').split('/', 1)[0] if '/' in str(m[0]) else ''
                makers.setdefault(maker, set()).add(str(m[0]))
    return {vendor: [{'name': k, 'models': len(ids)} for k, ids in sorted(makers.items())]
            for vendor, makers in sorted(found.items()) if vendor}


RECENT_BUNDLES = 8  # the newest bundles made, shown atop the instructions bundles section

SECTIONS = ('tidings', 'polls', 'prompts', 'status', 'todo', 'deploys', 'ramp', 'alarms', 'tasks', 'journals', 'verify',
            'hooks', 'traffic', 'settings')


def _opened_on_its_own(request):
    """A frame's own address (?embed=1) opened as a whole page -- a link in it opened in a new tab, or its
    address copied and pasted (Justin, 4 Nov: no bar, and leaving it loaded everything again): sent to
    the same place without ?embed, which is the one page showing it. The browser says what it's loading
    for (Sec-Fetch-Dest); one that doesn't say gets the frame's page, as before. A link previewer doesn't say,
    and is sent on too, to the address with the card (Justin, 13 Nov: a link pasted into Telegram with
    ?embed=1 showed no card)."""
    from .views_moods import PREVIEWER
    if request.headers.get('Sec-Fetch-Dest') != 'document' and not PREVIEWER.search(request.headers.get('User-Agent', '')):
        return None
    from django.http import QueryDict
    from django.shortcuts import redirect
    rest = QueryDict(mutable=True)
    rest.update(request.GET)
    rest.pop('embed', None)
    return redirect(request.path + (f'?{rest.urlencode()}' if rest else ''))


def section(name):
    """A section's page as the one page shows it (?embed=1: inside it, without its own header); asked for
    directly, the one page, showing that section (views_moods.moods_page)."""
    def wrap(page):
        @ensure_csrf_cookie
        @require_GET
        def view(request):
            if request.GET.get('embed'):
                whole = _opened_on_its_own(request)
                if whole:
                    return whole
                response = page(request)
                # Framed by the one page, and only by a page of ours (Django's default is DENY).
                response['X-Frame-Options'] = 'SAMEORIGIN'
                return response
            from .views_moods import moods_page
            return moods_page(request, section=name)
        view.__name__ = page.__name__
        return view
    return wrap


@section('todo')
def todo_page(request):
    """Every Mood's to-do items (services/todo.py), one line each: grouped, sorted and filtered on the page.
    Justin, 30 Oct: another page combining all to-dos across all Moods; 21 Nov: "sorting, filtration, obvious
    types, _realllly_ terse headlines"."""
    device = mood_auth.device_for(request)
    from .services import deploys, todo
    from .services.mood_view import pickipedia_url
    state = todo.all_todos()
    # The deploy items read as boxes, not as asks unaware of each other (Justin, 25 Nov): the strip above the
    # list, shown when the deploy type is chosen; /deploys/ has the whole queue.
    try:
        queue = deploys.queue()
    except Exception:  # noqa: BLE001 -- githouse unreadable: the list stands on its own
        queue = {}
    return render(request, 'conversations/mood_todo.html', {
        'todos': state,
        'queue': queue,
        'wiki': pickipedia_url(),
        'viewer': device.entity_id if device else getattr(settings, 'PREVIEW_VIEWER', ''),
        'embed': True,
    })


@section('deploys')
def deploys_page(request):
    """The deploy queue: one box, at most, for each server, and what each is waiting for (services/deploys.py).
    Justin, #ramp, 25 Nov: "deploys separated, and at-most one for each box? Show which PRs are already merged
    and awaiting deploy?\""""
    from .services import deploys
    device = mood_auth.device_for(request)
    can_change = bool(device) and device.entity.is_biological_human   # the standing list is a person's to edit
    return render(request, 'conversations/mood_deploys.html', {'queue': deploys.queue(), 'embed': True,
                                                               'can_change': can_change})


@require_GET
def api_deploy_queue(request):
    """The deploy queue: {"boxes", "owed", "ready", "asks"} (services/deploys.py)."""
    from .services import deploys
    return JsonResponse(deploys.queue())


@require_http_methods(['GET', 'POST'])
def api_deploy_needs(request):
    """The standing list (services/deploy_needs.py; Justin, #ramp, 10 Dec: "a standing dict, where the keys are
    server and the values are tuples of branch names or other reasons"). GET: {"standing": {server: [need]},
    "cleared": {server: [need]}}. POST {"server", "reason"} adds a need in words (a branch named in it, as
    repo:branch, becomes a need for that branch), or {"clear": id} clears one by hand: a signed-in person's."""
    from .services import deploy_needs, deploys, servers as srv
    if request.method == 'GET':
        return JsonResponse({'standing': deploy_needs.standing(),
                             'cleared': {name: deploy_needs.cleared(name) for name in srv.NAMES}})
    from .views_admin import locked_response
    if locked_response():
        return locked_response()
    device = mood_auth.device_for(request)
    if device is None:
        return JsonResponse({'error': 'sign in to change the standing list'}, status=401)
    if not device.entity.is_biological_human:
        return JsonResponse({'error': 'an emergent asks with <deploy to="…"/> in a Mood'}, status=403)
    try:
        body = json.loads(request.body)
    except ValueError:
        return JsonResponse({'error': 'expected JSON'}, status=400)
    person = device.entity_id
    if body.get('clear') is not None:
        try:
            need = deploy_needs.clear_by_hand(int(body['clear']), person)
        except (TypeError, ValueError):
            need = None
        if need is None:
            return JsonResponse({'error': 'no standing need by that id'}, status=404)
        deploys.forget()
        return JsonResponse({'cleared': need.id, 'by': need.cleared_by})
    server, reason = str(body.get('server') or ''), str(body.get('reason') or '').strip()
    if server not in srv.NAMES or not reason:
        return JsonResponse({'error': f'expected {{"server": one of {", ".join(srv.NAMES)}, "reason"}}'},
                            status=400)
    made = deploy_needs.from_words(reason, who=person, source='person', key=f'person:{person}:{reason[:120]}',
                                   servers=[server])
    deploys.forget()
    return JsonResponse({'made': [n.id for n in made]}, status=201)


@require_GET
def api_todo(request):
    """All to-dos across all Moods, reverse chronologically: {"items", "total", "open", "done", "moods"}."""
    from .services import todo
    return JsonResponse(todo.all_todos())


def faq_page(request):
    """The FAQ (PickiPedia's Magenta:FAQ) as slides: one question at a time (services/faq.py)."""
    from .services import faq
    return render(request, 'conversations/mood_document.html', {
        'doc': {**faq.state(), 'title': 'FAQ', 'slides': True}, 'source': faq.page_url(),
        'cover': 'frequently asked questions'})


def document_page(request, name):
    """A Magenta page in [[Category:Magenta top-level documents]], at /<its name>/: slides if it's also in
    [[Category:Magenta slideshows]], else a straight document (services/documents.py). Anything else: not found."""
    from django.http import Http404
    from .services import documents
    title = documents.listed().get(name)
    if not title:
        raise Http404(name)
    return render(request, 'conversations/mood_document.html', {
        'doc': documents.read(title), 'source': documents.page_url(title), 'cover': ''})


_TOUR_FILES = {'driver.js': ('driver.js.iife.js', 'text/javascript'), 'driver.css': ('driver.css', 'text/css')}


@require_GET
def tour_asset(request, name):
    """driver.js and its CSS, vendored (conversations/vendor/driverjs): loaded only when someone starts the tour."""
    from pathlib import Path
    from django.http import Http404, HttpResponse
    if name not in _TOUR_FILES:
        raise Http404(name)
    file, kind = _TOUR_FILES[name]
    response = HttpResponse((Path(__file__).resolve().parent / 'vendor' / 'driverjs' / file).read_bytes(), content_type=kind)
    response['Cache-Control'] = 'public, max-age=86400'
    return response


@require_GET
def api_tour(request):
    """{"revision", "steps", "error"}: the guided tour as Magenta:Tour's trusted revision says (services/tour.py),
    only the steps whose anchor this page has."""
    from .services import tour
    return JsonResponse(tour.runnable())


@section('journals')
def journals_page(request):
    """The emergents' journals (services/journals.py), newest entries first. Justin, 8 Nov: "add journals to the
    chevron menu"."""
    from .services import chain_head, journals
    board = journals.board()
    # Each entry's block with commas, and how long ago it was (Justin, #ramp, 21 Dec 2026).
    height = chain_head.height_at()
    entries = [{**e, 'shown': f"{e['block']:,}", **({'ago': f"{height - e['block']:,}"} if height else {})}
               for e in board.get('entries') or []]
    return render(request, 'conversations/mood_journals.html', {'board': {**board, 'entries': entries}, 'embed': True})


@section('alarms')
def alarms_page(request):
    """The checks that went red (services/alarms.py): each with its build, where the check is written, what woke
    whom, and what was found. Justin, #ramp, 20 Dec 2026: "Somewhere urgent, but with very clear context and links
    to docs reminding us what caused the wake"."""
    from .services import alarms
    return render(request, 'conversations/mood_alarms.html', {'board': alarms.board(), 'embed': True})


@require_POST
def api_alarm_known(request):
    """A person says a red check is expected for now (services/alarms.py: known). Body: {"id": the episode's,
    "until": "YYYY-MM-DD", "note": "..."}; until "" takes it back."""
    from datetime import date, datetime, timedelta, timezone
    from .services import alarms
    device, refused = mood_auth.key_device(request, 'mark an alarm known')
    if refused:
        return refused
    if not device.entity.is_biological_human:
        return JsonResponse({'error': 'what is known is for a person to say'}, status=403)
    now = datetime.now(timezone.utc)
    try:
        body = json.loads(request.body)
        episode, until = str(body['id']), str(body.get('until') or '')
        # To the end of that day, UTC.
        ends = datetime.combine(date.fromisoformat(until), datetime.max.time(), timezone.utc) if until else now
    except (ValueError, KeyError, TypeError, AttributeError):
        return JsonResponse({'error': 'expected {"id": ..., "until": "YYYY-MM-DD", "note": ...}'}, status=400)
    if until and not now < ends <= now + timedelta(days=alarms.KNOWN_DAYS + 1):
        return JsonResponse({'error': f'until: today, or a day in the next {alarms.KNOWN_DAYS}'}, status=400)
    row = alarms.mark_known(episode, ends, device.entity_id, str(body.get('note') or '').strip())
    if row is None:
        return JsonResponse({'error': 'that check is not red'}, status=404)
    return JsonResponse({'id': episode, 'until': ends.isoformat() if until else ''}, status=201)


@section('tasks')
def tasks_page(request):
    """Every emergent's tasks (services/tasks.py): what each page says, when each last ran, the newest runs.
    Justin, 7 Nov: "another page in that list: Tasks"."""
    from .services import tasks
    return render(request, 'conversations/mood_tasks.html', {'board': tasks.board(), 'embed': True})


@section('ramp')
def ramp_page(request):
    """The ramp (services/ramp.py; Cryptograss:Moods/ramp/Plan, section 2): every open pull request and
    githouse branch across our repositories, the last few merged, the names used, githouse's log.
    Justin, 7 Nov: "Does githouse have a UI that I can see?" -- "build the ramp view"."""
    from django.core.cache import cache
    from .services import deploy_watches, merge_orders, mood_auth, ramp, thumbs, work_pages as work
    # Serve the last board at once and rebuild behind the scenes when it only aged past BOARD_FOR (11.1 s on
    # maybelle, 15 Nov); build fresh only on first boot or right after ramp.changed() marked a merge ('built': 0).
    board = ramp.board(stale_ok=bool((cache.get(ramp.KEY) or {}).get('built')))
    work.with_merged_pages(board.get('merged', []))
    device = mood_auth.device_for(request)
    # The Merge buttons, for a merger signed in with their SSH key (Plan, section 10); githouse checks again.
    can_merge = bool(device) and device.tier == 'key' and merge_orders.can_press(device.entity_id)
    open_ = ramp.with_people(work.with_pages(thumbs.with_thumbs(ramp.with_tests(ramp.ordered(board['open'], ''), fast=True))))
    ramp.with_blocks(open_)
    deploy_watches.with_waiting(open_)  # 🔔 who waits to be told it's deployed
    return render(request, 'conversations/mood_pulls.html',
                  {'board': board, 'open': open_,
                   # Who's on each, for the buttons that show or hide them (Justin, 9 Nov, #ramp).
                   'everyone': ramp.everyone(open_),
                   'embed': True, 'can_merge': can_merge,
                   # main against production, with a Promote… button (Justin, #ramp, 11 Nov).
                   'promotions': merge_orders.promotions(),
                   # The 👍 (Plan, section 8): any signed-in person, at either tier.
                   'can_thumb': bool(device) and device.entity.is_biological_human,
                   'me': device.entity_id if device else ''})


@section('hooks')
def hooks_page(request):
    """The wiki hooks: what happens here when a page changes on PickiPedia, the push's state and the log of
    runs (services/wiki_hooks.py). Justin, 7 Nov: "Can I see all the hooks as a page under the chevron?"
    """
    from .services import wiki_hooks
    return render(request, 'conversations/mood_hooks.html', {'state': wiki_hooks.state(), 'embed': True})


@section('traffic')
def traffic_page(request):
    """Each site's traffic in three windows, and the link to its whole dashboard (services/traffic.py; Justin,
    #performance, 12 and 22 Nov). Caddy answers /stats/ itself on magenta's name, so this section is /traffic/."""
    from .services import traffic
    return render(request, 'conversations/mood_traffic.html', {'traffic': traffic.state(), 'embed': True})


@section('verify')
def verify_page(request):
    """The pages the emergents are told from, and which wait for a verify (services/verify.py).
    Justin, 31 Oct: "a page with links to all the places that need to be verified for regular operation"."""
    from .services import verify
    from .models import BundleRecord
    # The newest bundles made, at the top (Justin, 7 Nov: "show the last few generated bundles").
    recent = BundleRecord.objects.filter(produced_at__isnull=False).order_by('-produced_at')[:RECENT_BUNDLES]
    return render(request, 'conversations/mood_verify.html', {
        'verify': verify.state(), 'embed': True, 'recent': recent,
        'bundles_url': 'https://pickipedia.xyz/wiki/Special:EmergentBundles'})


@require_GET
def api_verify(request):
    """{"pages", "editors", "waiting", "error"}: as the verify section shows them."""
    from .services import verify
    return JsonResponse(verify.state())


@section('settings')
def settings_page(request):
    from .services.interface_words import SOUND_DEFAULTS
    from .services.mood_view import pickipedia_url
    from .views_moods import interface_words
    device = mood_auth.device_for(request)
    return render(request, 'conversations/mood_settings.html', {
        'viewer': device.entity_id if device else '', 'embed': True,
        # Anyone's voice is chosen with an SSH key; your own from any sign-in (views_auth.api_speaker_voice).
        'key_holder': bool(device and device.tier == 'key' and device.entity.is_biological_human),
        # The team's sound defaults (Magenta:Sounds), beside this browser's own choices (Justin, 5 Nov).
        'sound_words': json.dumps({k: v for k, v in interface_words().items() if k in SOUND_DEFAULTS}),
        'pickipedia_url': pickipedia_url()})


@section('status')
def status_page(request):
    device = mood_auth.device_for(request)
    viewer = device.entity_id if device else ''
    viewer_tier = device.tier if device else ''
    return render(request, 'conversations/mood_status.html', {
        'viewer': viewer,
        'viewer_tier': viewer_tier,
        'embed': True,
    })


@require_GET
def api_status(request):
    from .services import status
    device = mood_auth.device_for(request)
    return JsonResponse(status.full_status(private=bool(device and device.tier == 'key')))


def _rights(link, device):
    """What this device may do to a link on Tidings: retitle it (✎), take it off; and, on its page, edit or
    delete each thing said about it."""
    from .services import tiding_links
    link['may_retitle'] = tiding_links.may_retitle(device, link['by'])
    link['may_withdraw'] = tiding_links.may_withdraw(device, link['by'])
    link['may_pin'] = device is not None and device.tier == 'key'
    comments = link.get('comments')
    for node in tiding_links._walk(comments if isinstance(comments, list) else []):  # the list says how many: no tree
        node['may_edit'], node['may_delete'] = tiding_links.may_change_said(node, device)
    return link


@section('tidings')
def tidings_page(request):
    from .services import tidings
    device = mood_auth.device_for(request)
    order = 'new' if request.GET.get('order') == 'new' else 'top'  # top: pinned, then ranked (Justin, 22 Oct)
    state = tidings.tidings_state(viewer=device.entity_id if device else None, order=order)
    for link in state['links']:
        _rights(link, device)
    return render(request, 'conversations/mood_tidings.html', {
        'tidings': state,
        'stream': tidings.stream(state['pictures'], state['releases']),
        'order': order,
        'picture_cap': tidings.PICTURES,
        'viewer': device.entity_id if device else getattr(settings, 'PREVIEW_VIEWER', ''),
        'embed': True,
    })


def _work_context(tiding_id, device):
    """{'work', 'can_merge', 'can_thumb', 'me'} for a piece of work's page; {} for any other tiding."""
    from .models import WorkTiding
    from .services import deploy_watches, merge_orders, ramp, thumbs, tiding_links, work_pages as work
    page = WorkTiding.objects.filter(tiding_id=tiding_id).first()
    if page is None:
        return {}
    panel = work.panel(page)
    if panel['item']:
        deploy_watches.with_waiting([panel['item']])
        thumbs.with_thumbs([panel['item']])  # its 👍s; its open merge asks came with it (ramp.asks)
    panel['tests'] = ramp.test_runs_fast().get((panel['repo'], panel['head'])) if panel['head'] else None
    panel['description_html'] = tiding_links.said_html(panel['description']) if panel['description'] else ''
    panel['address'] = work.address(panel['repo'], panel['branch'])  # its own, in the ramp
    return {'work': panel, 'highlight_css': work.highlight_css(),
            'can_merge': bool(device) and device.tier == 'key' and merge_orders.can_press(device.entity_id),
            'can_thumb': bool(device) and device.entity.is_biological_human,
            'me': device.entity_id if device else ''}


@ensure_csrf_cookie
@require_safe  # HEAD too: a previewer may ask it before it reads the page (Justin, 13 Nov)
def tiding_page(request, tiding_id):
    """One link's page: itself and what's been said about it, as a comment can be said. Asked for with
    ?embed=1, it draws inside the one page's Tidings frame; without, the one page, on Tidings. A candidate
    branch's page has its own address in the ramp, and is sent there."""
    from .views_auth import _uuid_or_none
    if not request.GET.get('embed'):
        from .models import WorkTiding
        from .services import work_pages as work
        page = WorkTiding.objects.filter(tiding_id=_uuid_or_none(tiding_id)).first() if _uuid_or_none(tiding_id) else None
        if page is not None:
            from django.shortcuts import redirect
            return redirect(work.address(page.repo, page.branch))
        from .views_moods import moods_page
        from .services import tiding_links
        # Shared somewhere, its card: what the link is, not "magenta" (tiding_links.card).
        found = tiding_links.card(_uuid_or_none(tiding_id)) if _uuid_or_none(tiding_id) else None
        return moods_page(request, section='tidings', card=found)
    whole = _opened_on_its_own(request)
    if whole:
        return whole
    return _tiding_response(request, tiding_id)


def _tiding_response(request, tiding_id):
    from .services import tiding_links
    from .views_auth import _uuid_or_none
    device = mood_auth.device_for(request)
    viewer = device.entity_id if device else None
    try:
        state = tiding_links.discussion(_uuid_or_none(tiding_id), viewer)
    except tiding_links.Refused as e:
        from django.http import HttpResponse
        response = HttpResponse(str(e), status=e.status)
    else:
        from .services import wiki_auth
        response = render(request, 'conversations/mood_tiding.html', {
            'tiding': _rights(state, device),
            # A piece of work's page (Plan, section 9): the work above its comments.
            **_work_context(state['id'], device),
            'viewer': viewer,
            'embed': True,
            'wiki_signin': wiki_auth.enabled(),
            # [[ in the box suggests PickiPedia titles, asked of the wiki itself (as the Moods' composer does).
            'pickipedia_url': getattr(settings, 'PICKIPEDIA_URL', 'https://pickipedia.xyz').rstrip('/'),
        })
    response['X-Frame-Options'] = 'SAMEORIGIN'  # drawn in the one page's frame, as section() allows
    return response


@ensure_csrf_cookie
@require_GET
def candidate_page(request, repo, branch):
    """A candidate branch's page: /ramp/<repo>/<branch>/, in the ramp (Justin, 9 Nov: "why does it take me to
    tidings?"). Asked for with ?embed=1, it draws in the one page's ramp frame; without, the one page, on the
    ramp, at it. Its Tiding is made the first time a signed-in person asks for it (work_pages.open_page)."""
    if not request.GET.get('embed'):
        from .views_moods import moods_page
        return moods_page(request, section='ramp')
    whole = _opened_on_its_own(request)
    if whole:
        return whole
    from django.http import HttpResponse
    from .services import work_pages as work
    page = work.page_of(repo, branch)
    if page is None:
        device = mood_auth.device_for(request)
        if not (device and device.entity.is_biological_human):
            response = HttpResponse(f'{repo}:{branch} has no page yet; signed in, you can open one.', status=404,
                                    content_type='text/plain; charset=utf-8')
            response['X-Frame-Options'] = 'SAMEORIGIN'
            return response
        try:
            tiding = work.open_page(device.entity, repo, branch)
        except work.Invalid as e:
            response = HttpResponse(str(e), status=getattr(e, 'status', 400), content_type='text/plain; charset=utf-8')
            response['X-Frame-Options'] = 'SAMEORIGIN'
            return response
        return _tiding_response(request, str(tiding.id))
    return _tiding_response(request, str(page.tiding_id))


@section('prompts')
def prompts_page(request):
    from .services import tidings
    return render(request, 'conversations/mood_prompts.html', {
        'prompts': tidings.prompts_state(),
        'prompt_cap': tidings.PROMPTS_PER_HUMAN,
        'embed': True,
    })


@section('polls')
def polls_page(request):
    """Polls & Plebiscites: every Mood's polls in one place, open ones first (services/polls.py)."""
    from .views_moods import interface_words
    device = mood_auth.device_for(request)
    return render(request, 'conversations/mood_polls.html', {
        'viewer': device.entity_id if device else '', 'embed': True, 'interface_words': json.dumps(interface_words())})


@require_GET
def api_polls(request):
    """Polls in every Mood, as they stand, for Polls & Plebiscites: {"polls", "wiki_names", "humans", "viewer", "admin"}."""
    from .services import polls, wiki_auth
    from .services.retract import is_admin
    device = mood_auth.device_for(request)
    return JsonResponse({
        'polls': polls.everywhere(),
        'wiki_names': wiki_auth.names(),
        'humans': list(ThinkingEntity.objects.filter(is_biological_human=True).values_list('name', flat=True)),
        'viewer': device.entity_id if device else '',
        'admin': is_admin(device),
    })


@require_GET
def api_emoji(request):
    """Every emoji Unicode has, grouped and named (conversations/data/emoji.json, from tools/emoji_data.py): the
    page's picker and :name completion ask for it once, and keep it."""
    import os
    from django.http import HttpResponse
    with open(os.path.join(os.path.dirname(__file__), 'data', 'emoji.json'), 'rb') as f:
        response = HttpResponse(f.read(), content_type='application/json; charset=utf-8')
    response['Cache-Control'] = 'public, max-age=604800'
    return response


@require_GET
def api_tidings(request):
    from .services import tidings
    device = mood_auth.device_for(request)
    return JsonResponse(tidings.tidings_state(viewer=device.entity_id if device else None))


@require_GET
def api_tidings_find(request):
    """{"links": [{id, title, host, at}]}: the links on Tidings whose title or address has every word of ?q=,
    newest first, eight at most -- what '#t-' offers in the composer. No ?q=: the newest eight."""
    from django.db.models import Q
    from urllib.parse import urlsplit
    from .models import Tiding
    found = Tiding.objects.only('id', 'title', 'url', 'at')
    for word in re.findall(r'[^\s\-_]+', request.GET.get('q', ''))[:6]:
        found = found.filter(Q(title__icontains=word) | Q(url__icontains=word))
    return JsonResponse({'links': [{'id': str(t.id), 'title': t.title or t.url, 'host': urlsplit(t.url).hostname or '',
                                    'at': t.at.isoformat()} for t in found.order_by('-at')[:8]]})


@require_GET
def api_usage(request):
    """What the agents spent (services/usage.py): ?hours= 24, 72, 168 or 720."""
    from .services import usage
    try:
        hours = int(request.GET.get('hours', 24))
    except ValueError:
        hours = 24
    return JsonResponse(usage.usage_state(hours))


@require_GET
def api_day(request, day):
    """A day on magenta in numbers (services/day_report.py): who spoke and how much, voice memos, wakes and who
    prompted them, tokens by model, each Mood's messages and most active. `day` is YYYY-MM-DD in America/New_York,
    or "yesterday". With "charts" and "wikitext": the numbers as the day page's charts and tables. A finished day is kept an hour."""
    from django.core.cache import cache
    from .services import day_report
    try:
        when = day_report.yesterday() if day == 'yesterday' else Date.fromisoformat(day)
    except ValueError:
        return JsonResponse({'error': 'a day as YYYY-MM-DD, or yesterday'}, status=400)
    key = f'day-report:{when.isoformat()}'
    found = cache.get(key)
    if found is None:
        found = day_report.numbers(when)
        found['wikitext'] = day_report.wikitext(found)
        found['charts'] = day_report.charts(found)
        if when <= day_report.yesterday():
            cache.set(key, found, 3600)
    return JsonResponse(found)


@require_GET
def api_usage_kinds(request):
    """Spend by kind of turn (services/spend_kinds.py): ?hours= (24 unless 1 to 168), ?mood= a slug or nothing."""
    from .services import spend_kinds
    try:
        hours = min(168, max(1, int(request.GET.get('hours', 24))))
    except ValueError:
        hours = 24
    return JsonResponse(spend_kinds.spend_by_kind(hours, request.GET.get('mood') or None))


@require_GET
def api_prompts(request):
    from .services import tidings
    return JsonResponse(tidings.prompts_state())


@require_GET
def api_traffic(request):
    """Each site's traffic in three windows, as its own box counted it (services/traffic.py): what the stats
    section draws, and what it asks again for while it's open."""
    from .services import traffic
    return JsonResponse(traffic.state())


@require_GET
def api_tidings_badges(request):
    """{"tidings", "comments"}: what's new on Tidings since ?since= (an ISO time) -- the nav button's two
    badges (Justin, 21 Oct)."""
    from datetime import datetime
    from .services import tiding_links
    try:
        since = datetime.fromisoformat(request.GET.get('since', '').replace(' ', '+'))  # a '+' offset comes as a space
    except ValueError:
        return JsonResponse({'error': 'expected ?since= as an ISO time'}, status=400)
    device = mood_auth.device_for(request)
    got = tiding_links.badges(since, viewer=device.entity_id if device else None)
    # And the tasks' answers since ?tasks_since= (epoch seconds): the ▾ menu's badge, for what the stream no longer
    # shows (services/task_answers.py; Justin, #ramp, 20 Dec 2026: "badges and counts to remind us to look").
    try:
        tasks_since = float(request.GET.get('tasks_since') or 0)
    except ValueError:
        tasks_since = 0
    if tasks_since:
        from .services.task_answers import latest
        got = {**got, 'tasks': sum(1 for t in latest()['times'] if t > tasks_since)}
        # And the checks red now: the bar's red badge, until each is green (services/alarms.py).
        from .services.alarms import red_count
        got['alarms'] = red_count()
    return JsonResponse(got)


@require_http_methods(['GET', 'POST'])
def api_settings(request):
    if request.method == 'GET':
        return JsonResponse(settings_state())

    from .views_admin import locked_response
    if locked_response():
        return locked_response()
    device, refused = mood_auth.key_device(request, 'change settings')
    if refused:
        return refused
    if not device.entity.is_biological_human:
        return JsonResponse({'error': 'settings are for the people in a Mood to change'}, status=403)
    try:
        body = json.loads(request.body)
        key = str(body['key'])
    except (ValueError, KeyError, TypeError):
        return JsonResponse({'error': 'expected {"key": ..., "value": ..., "mood": slug|null, "emergent": name|null}'},
                            status=400)
    if 'agent' in body:  # a page from before the rename: refused, never read as every emergent
        from .views_auth import OLD_PAGE
        return JsonResponse({'error': OLD_PAGE}, status=400)
    mood = agent = None
    if body.get('mood'):
        mood = Mood.objects.filter(slug=body['mood']).first()
        if mood is None:
            return JsonResponse({'error': f"no Mood {body['mood']}"}, status=400)
    if body.get('emergent'):
        agent = ThinkingEntity.objects.filter(name=body['emergent'], is_biological_human=False).first()
        if agent is None:
            return JsonResponse({'error': f"no emergent {body['emergent']}"}, status=400)
    try:
        if body.get('all_emergents'):  # all emergents' setting in every Mood at once (e.g. mention-only)
            if mood is not None or key not in knobs.KNOBS:
                return JsonResponse({'error': 'all_emergents: key must be a per-emergent knob, no Mood'}, status=400)
            emergents = ThinkingEntity.objects.filter(is_biological_human=False)
            val = body.get('value')
            note = body.get('note', 'all emergents')
            rows = []
            for a in emergents:
                rows.extend(knobs.change_every_mood(key, val, a, by=device.entity, note=note))
            return JsonResponse({'set': [knobs.describe(r) for r in rows]}, status=201)
        if body.get('every_mood'):  # one agent's setting, in every Mood at once (the settings page's Set)
            if agent is None or mood is not None or key not in knobs.KNOBS:
                return JsonResponse({'error': 'every_mood: one emergent, one per-emergent setting, no Mood'}, status=400)
            rows = knobs.change_every_mood(key, body.get('value'), agent, by=device.entity, note=body.get('note', ''))
            return JsonResponse({'set': [knobs.describe(r) for r in rows]}, status=201)
        row = knobs.change(key, body.get('value'), mood=mood, agent=agent, by=device.entity,
                           note=body.get('note', ''))
    except knobs.Invalid as e:
        return JsonResponse({'error': str(e)}, status=400)
    return JsonResponse(knobs.describe(row), status=201)


# --- how an agent sees a Mood: its instructions, as they reach it -------------

STANDING_URL = 'https://raw.githubusercontent.com/cryptograss/magenta/main/agents/magent.md'
STANDING_SOURCE = 'https://github.com/cryptograss/magenta/blob/main/agents/magent.md'


def standing_instructions():
    """The agent's standing instructions (magenta's agents/magent.md, public), cached an hour; '' if unreachable."""
    from django.core.cache import cache
    text = cache.get('standing-instructions')
    if text is None:
        try:
            import requests
            response = requests.get(STANDING_URL, timeout=5)
            text = response.text if response.ok else ''
        except Exception:
            text = ''
        cache.set('standing-instructions', text, 3600 if text else 120)
    return text


_texts = None


def _wiki_texts():
    """One reader for the server's life, so the instructions page asks the wiki at most every few minutes."""
    global _texts
    if _texts is None:
        from poller.wiki_rules import EDITORS, WikiTexts
        _texts = WikiTexts(editors=getattr(settings, 'MOOD_WIKI_RULES_EDITORS', None) or EDITORS)
    return _texts


def instructions_now(agent, slug):
    """{'text', 'layers'}: the agent's instructions for the Mood, gathered as its runner gathers them
    (poller/instructions.py), cached two minutes; None if PickiPedia can't be read at all."""
    from django.core.cache import cache

    from poller.instructions import bundle
    from poller.wiki_rules import page_url
    key = f'instructions-now:{agent}:{slug}'
    found = cache.get(key)
    if found is None:
        try:
            b = bundle(agent, slug, state_dir=None)
        except Exception:  # noqa: BLE001 -- the page still shows its settings and wakes
            return None
        layers = [b.greeting, b.agent_page, *b.layers]
        found = {'text': b.text, 'layers': [{'page': layer.title, 'url': page_url(layer.title), 'revision': layer.revision,
                                             'by': layer.editor, 'problem': layer.problem, 'absent': layer.absent}
                                            for layer in layers if layer is not None]}
        cache.set(key, found, 120)
    return found


@require_GET
def instructions_page(request, slug):
    """What an agent is told in this Mood, as it reaches it: its instructions (gathered now, as its
    runner gathers them), the settings in force, what each kind of wake says, and what Claude Code
    adds. Read from the code that sends them (poller/instructions.py, poller/mood_poller.py), so it
    cannot drift from what is sent."""
    import urllib.parse

    from poller.mood_poller import wake_frames

    mood = Mood.by_slug_or_404(slug)
    agent = request.GET.get('emergent', 'magent').lower()
    if not ThinkingEntity.objects.filter(name=agent, is_biological_human=False).exists():
        agent = 'magent'  # an agent's name only: it names the pages read
    resolved = knobs.resolve(slug, agent)
    frames = wake_frames(slug, agent=agent,
                         discretion=resolved.get('discretion') or 'normal', verbosity=resolved.get('verbosity') or 'normal',
                         trusted="anyone signed into magenta with an SSH key",
                         # As the runner sends them: PickiPedia's texts, else the code's.
                         texts=_wiki_texts() if getattr(settings, 'MOOD_WIKI_RULES', True) else None)
    def plain(key, value):
        if key == 'listening':
            return value.get('mode', 'on') + (f" until {value['until']}" if value.get('until') else '')
        if isinstance(value, bool):
            return 'on' if value else 'off'
        if key == 'model' and not value:
            return "(the harness's default)"
        return value
    shown = [(knobs.KNOBS[k][1], k, plain(k, resolved[k])) for k in knobs.KNOBS]
    bundles = 'https://pickipedia.xyz/wiki/Special:EmergentBundles?' + urllib.parse.urlencode({'emergent': agent, 'mood': slug})
    return render(request, 'conversations/mood_instructions.html', {
        'mood': mood, 'agent': agent, 'instructions': instructions_now(agent, slug), 'bundles_url': bundles,
        'settings': shown, 'frames': frames, 'standing': standing_instructions(), 'standing_source': STANDING_SOURCE,
    })


def rules_page(request, slug):
    """The old address of the instructions page."""
    from django.shortcuts import redirect
    return redirect(f'/moods/{slug}/instructions/' + (f'?{request.GET.urlencode()}' if request.GET else ''),
                    permanent=True)


@require_GET
def api_branches(request):
    """githouse's branches.json: every repository's branches, live, merged and closed, for the composer's
    repo:branch autocomplete (maybelle-config#250; Cryptograss:Moods/ramp/Plan). Read from
    settings.GITHOUSE_DIR, maybelle's copy mounted read-only into this container; {} until there is one."""
    from .services import githouse
    path = githouse.root() / 'branches.json'
    try:
        branches = json.loads(path.read_text())
    except (OSError, ValueError):
        branches = {}
    if not isinstance(branches, dict):
        branches = {}
    # And every open pull request's branch githouse doesn't hold: one opened on GitHub before the flip (magenta#436,
    # magent/todo-every-pr) is on the ramp, but githouse has only its refs/pull/436/head, so ~ never offered it
    # (Justin, 13 Nov). Live, as the ramp has it; from the ramp's last board, which a caller never waits on.
    from .services import ramp
    try:
        board = ramp.board(stale_ok=True)
    except Exception:  # noqa: BLE001 -- githouse's list alone, as before
        board = {}
    for item in board.get('open') or []:
        repo, branch = item.get('repo'), item.get('branch')
        if not (repo and branch and item.get('number')) or item.get('state') == 'merged':
            continue
        kinds = branches.setdefault(repo, {})
        if not isinstance(kinds, dict) or any(branch in (kinds.get(k) or {}) for k in ('live', 'merged', 'closed')):
            continue
        kinds.setdefault('live', {})[branch] = item.get('head') or ''
        kinds.setdefault('pulls', {})[branch] = item['number']  # its number: one without an owner/ is named by it
    response = JsonResponse(branches)
    response['Cache-Control'] = 'public, max-age=60'
    return response
