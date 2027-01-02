"""Read-only public view of Moods.

Served by memory-lane because memory-lane is where the record lives. This
is a projection: nothing here writes, and nothing a reader does can change
the conversation.
"""

import functools
import json
import hashlib
import os
import re

from django.conf import settings
from django.db.models import Max
from django.http import Http404, HttpResponse, HttpResponseRedirect, JsonResponse
from django.shortcuts import get_object_or_404, render
from django.utils.dateparse import parse_datetime
from django.views.decorators.csrf import csrf_exempt, ensure_csrf_cookie
from django.core.exceptions import ValidationError
from django.views.decorators.http import require_GET, require_POST, require_safe

from .models import Message, Mood, MoodSession, ThinkingEntity, mood_slug
from .services import delivery_kid, faces, pr_cards, push, servers, wiki_auth, wiki_changes, wiki_feed, wiki_hooks, wiki_ledger, wiki_upload
# PickiPedia's front-page feeds, as `front_feeds`: `front_page` is this module's view of magenta's own front page
# (below), and the view's def replaced the module, so the pulse's front_page.nudge() raised AttributeError.
from .services import front_page as front_feeds
from .services import emergent_commands, merge_orders, mood_auth
from .services.mood_view import agent_names, bundle_marks, turn_tools, turn_wakes  # which tools and instructions a turn had
from .services.tiding_links import said_html  # a comment on a work's page, as the Mood shows it
from .services.mood_view import (
    TurnLookups, wakes_nobody,
    MACHINERY_SENDERS, how_payload, activity, activities, background_tasks, is_summary, is_wrapper, known_names, mentions_in, addressed_in, mood_payload,
    prose, render_html, step_detail, step_images, step_payload, timeline, turn_payload, turns, wiki_title,
)


# The bots that draw a link's preview where it's shared. Each is sent its card alone (card.html), not the whole
# page: most of a megabyte, which a previewer may give up on before it finds the tags (Justin, 13 Nov: Telegram
# shows PickiPedia's cards, not magenta's).
PREVIEWER = re.compile(r'TelegramBot|Twitterbot|facebookexternalhit|facebookcatalog|Slackbot|Discordbot|WhatsApp|'
                       r'LinkedInBot|Mastodon|Pleroma|Akkoma|Iframely|Embedly|Cardyb|redditbot|Applebot|SkypeUriPreview|'
                       r'vkShare|Pinterest|Snapchat|Google-PageRenderer|bingbot|Googlebot', re.I)


@ensure_csrf_cookie
@require_safe  # HEAD too: a tiding's page is this, and a link previewer may ask HEAD first
def moods_page(request, slug=None, section='', card=None):
    """The one page: the Moods, and tidings, prompts, status and settings beside them (`section`: which
    shows first). Each section is its own page, loaded once into it (?embed=1) and kept, so going back
    and forth loads nothing again (Justin, 21 Oct)."""
    if slug is not None:
        found = Mood.by_slug_or_404(slug)
        if found.slug != slug:  # renamed since: its page now has the new name
            from django.shortcuts import redirect
            return redirect(f'/moods/{found.slug}/', permanent=False)
    if card and PREVIEWER.search(request.headers.get('User-Agent', '')):
        return render(request, 'conversations/card.html', {
            'card': card, 'card_url': request.build_absolute_uri(),
            'card_icon': request.build_absolute_uri('/moods/icon-512.png')})
    device = mood_auth.device_for(request)
    return render(request, 'conversations/moods.html', {
        # A link's card where its address is shared (tiding_links.card): Open Graph tags, read before any script.
        'card': card, 'card_url': request.build_absolute_uri() if card else '',
        'card_icon': request.build_absolute_uri('/moods/icon-512.png') if card else '',
        'banner': banner_context(),
        'initial_slug': slug or '',
        'initial_section': section,
        # A preview can pretend to be someone, to show the composer; its
        # database is read-only, so nothing it sends is kept.
        'viewer': device.entity_id if device else getattr(settings, 'PREVIEW_VIEWER', ''),
        'preview_label': getattr(settings, 'PREVIEW_LABEL', ''),
        # [[ in the composer suggests PickiPedia titles, asked of the wiki itself.
        'pickipedia_url': getattr(settings, 'PICKIPEDIA_URL', 'https://pickipedia.xyz').rstrip('/'),
        # Voice memos and reading aloud, if an ElevenLabs key is set (services/voice.py).
        'voice_enabled': bool(getattr(settings, 'ELEVENLABS_API_KEY', '')),
        # 'key' or 'wiki' (services/wiki_auth.py): a wiki sign-in chats and mentions people only.
        'viewer_tier': device.tier if device else '',
        # A wiki sign-in with waking lent to them (services/wake_loans.py): their @emergent wakes.
        'viewer_lent': bool(device and device.tier == 'wiki' and _lent_now(device.entity_id)),
        'wiki_signin': wiki_auth.enabled(),
        # "→ PickiPedia" on a picture sent here, if uploading as its sharer is set up (services/wiki_upload.py).
        'wiki_upload': wiki_upload.enabled(),
        # Videos to delivery-kid, then a ReleaseDraft page, from the composer (services/delivery_kid.py).
        'dk_upload': delivery_kid.enabled(),
        # "Who's in it?" on a photo sent here, if the faces service is set up (services/faces.py).
        'faces_on': faces.enabled(),
        # An admin signed in with their SSH key may delete anyone's message (services/retract.py).
        'viewer_admin': bool(device) and device.tier == 'key' and device.entity_id in getattr(settings, 'MOOD_ADMINS', ()),
        # The merge button, /merge and a 🪢 ask's Merge…, for a merger signed in with their key (services/merge_orders).
        'can_merge': bool(device) and device.tier == 'key' and merge_orders.can_press(device.entity_id),
        # PickiPedia names, shown for the names here (from hunter's inventory).
        'wiki_names': wiki_auth.names(),
        # Notifications with magenta closed (services/push.py): what browsers subscribe with. '' if off.
        'push_key': push_key(),
        'page_version': page_version(),
        'git_commit': git_commit() or page_version()[:10],
        # The slash commands, for the composer to offer as one is typed (services/emergent_commands).
        'slash_commands': json.dumps(emergent_commands.suggestions()),
        # The words people read where they're settable on PickiPedia (Magenta:Interface; services/interface_words.py).
        'interface_words': json.dumps(interface_words()),
    })


def banner_context():
    """The message across the top: reads from disk first (never the DB, so it works when the DB is down),
    then falls back to settings knobs; empty colours fall back to warning colours."""
    from .services import banner
    disk_b = banner.get_banner()
    if disk_b:
        style = ';'.join(p for p in (f"background:{disk_b['bg']}" if disk_b.get('bg') else '',
                                     f"color:{disk_b['fg']}" if disk_b.get('fg') else '') if p)
        return {'text': disk_b.get('message', ''), 'style': style}
    try:
        from .services import settings as knobs
        at = knobs.global_values(['banner', 'banner_bg', 'banner_fg'])
        style = ';'.join(p for p in (f"background:{at['banner_bg']}" if at['banner_bg'] else '',
                                     f"color:{at['banner_fg']}" if at['banner_fg'] else '') if p)
        return {'text': at['banner'], 'style': style}
    except Exception:
        return {'text': '', 'style': ''}


def interface_words():
    """services/interface_words.words(), or its defaults if anything about the page is amiss: the page loads regardless."""
    from .services import interface_words as words
    try:
        return words.words()
    except Exception:  # noqa: BLE001
        return dict(words.DEFAULTS)


def push_key():
    """push.public_key(), or '' if anything about push is amiss: the page loads regardless."""
    try:
        return push.public_key()
    except Exception:
        import logging
        logging.getLogger(__name__).exception('push key unusable; push off for this page')
        return ''


@functools.cache
def git_commit():
    """The magenta git commit this runs from (Justin, 30 Oct: click the live dot to see/copy version):
    MAGENTA_COMMIT, else git rev-parse short HEAD; '' if neither says."""
    found = os.environ.get('MAGENTA_COMMIT', '').strip()
    if found:
        return found[:10]
    try:
        import subprocess
        return subprocess.run(
            ['git', 'rev-parse', '--short=10', 'HEAD'],
            capture_output=True, text=True, timeout=2,
            cwd=os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        ).stdout.strip()
    except Exception:
        return ''


@functools.cache
def page_version():
    """This page's code as served now, and the code that renders what it shows (a message's HTML is
    made on the server). A page left open compares it (api/servers) and offers a reload; a browser's
    kept copy of a Mood made under another version is dropped, not drawn (a fixed player would
    otherwise stay broken in it)."""
    from django.template.loader import get_template
    from .services import embeds, mood_view
    paths = (get_template('conversations/moods.html').origin.name,
             get_template('conversations/name_art_css.html').origin.name, mood_view.__file__, embeds.__file__)
    # Hashed again only when a file changes: ~700 KB read and hashed on every /api/servers otherwise.
    stamp = tuple((path, os.stat(path).st_mtime_ns, os.stat(path).st_size) for path in paths)
    if _page_version[0] != stamp:
        digest = hashlib.sha256()
        for path in paths:
            with open(path, 'rb') as f:
                digest.update(f.read())
        _page_version[:] = [stamp, digest.hexdigest()[:12]]
    return _page_version[1]


_page_version = [None, '']


@require_GET
def api_moods(request):
    """Every Mood, most recently active first; archived ones flagged (the page lists them apart)."""
    from .services.mood_cache import moods_list
    entry, how = moods_list(_build_moods_list)
    response = JsonResponse(entry['body'])
    response['Server-Timing'] = f'{how};dur=0, {entry["timing"]}'
    return response


def _build_moods_list():
    """(body, Server-Timing) of the Moods list: built off the request when it can be (services/mood_cache.py)."""
    from .services import settings as knobs
    # Timed (Justin, 29 Oct: reopening #search "took quite a while"; this list took 5-20s then): Server-Timing
    # says which part, and the slowest Mood's own payload; logged when slow.
    clock = LookClock()
    archived, pinned = clock('flags', lambda: (knobs.archived_slugs(), knobs.mood_flagged('pinned')))
    moods = list(Mood.objects.all())
    from .services.tools_ask import KINDS, open_requests
    asked = clock('tools', open_requests)  # 🔨 🪢 🖥️: emergents' open asks there
    from .services.temperature import temperatures
    warmth = clock('temperature', temperatures)  # each Mood's past day, people and emergents apart
    clock.lap('_')
    each, payloads = [], []
    for m in moods:
        began = clock.now()
        payloads.append({**mood_payload(m), 'archived': m.slug in archived, 'pinned': m.slug in pinned,
                         'temperature': warmth.get(m.pk, {}),
                         **({'asked': asked[m.slug]} if m.slug in asked else {})})
        each.append((clock.now() - began, m.slug))
    clock.lap('payloads')
    # A Mood nobody has spoken in yet ranks by when it was started: a new one first.
    started = {m.slug: m.created_at.isoformat() for m in moods}
    # A Mood is as recent as the newest word in it or in any of its threads, threads of threads too (Justin,
    # 31 Oct): a busy thread keeps the Mood it came from up the list, with the thread nested under it.
    active = {p['slug']: p['last_at'] or started[p['slug']] for p in payloads}
    parent = {p['slug']: p.get('thread_of') for p in payloads}
    for slug, at in list(active.items()):
        seen, up = {slug}, parent.get(slug)
        while up in active and up not in seen:
            active[up] = max(active[up], at)
            seen.add(up)
            up = parent.get(up)
    payloads.sort(key=lambda p: active[p['slug']], reverse=True)
    for p in payloads:
        p['active_at'] = active[p['slug']]  # the page re-sorts by it as live news arrives (Justin, 1 Nov: threads too)
    payloads.sort(key=lambda p: not p['pinned'])  # pinned first, each part still newest first
    people = ThinkingEntity.objects.order_by('name')
    look = knobs.looks()
    from .services.mood_view import GROUPS, group_members
    from .services.emergent_powers import frames, powers, pronouns, time_zones
    people = list(people)
    power = clock('powers', powers, [p.name for p in people if not p.is_biological_human])
    said = clock('pronouns', pronouns, [(p.name, p.is_biological_human) for p in people])
    framed = clock('frames', frames, [(p.name, p.is_biological_human) for p in people])
    zoned = clock('zones', time_zones, [(p.name, p.is_biological_human) for p in people])
    body = {'moods': payloads, 'people': [
        {'name': p.name, 'is_human': p.is_biological_human,
         **(look[p.name] if p.is_biological_human and p.name in look else {}),
         **({'for': power[p.name]['for'], 'for_short': power[p.name]['short']} if p.name in power else {}),
         **({'pronouns': said[p.name]} if p.name in said else {}),
         **({'frame': framed[p.name]} if p.name in framed else {}),
         **({'zone': zoned[p.name]} if p.name in zoned else {})}
        for p in people],
        # Tags for a group (@core): what each is, and who it mentions now.
        'groups': [{'name': g, 'is': what, 'members': group_members(g)} for g, what in GROUPS.items()]}
    clock.lap('people')
    if each:
        took, slug = max(each)
        clock.laps.append((f'slowest;desc="{slug}"', took))
    clock.report(HttpResponse(), 'Moods list')  # logged when slow
    return body, clock.header()


def zones_here(mood):
    """{name: zone} for the emergents and the people who've spoken here, those who've set theirs."""
    from .services.emergent_powers import time_zones
    from .services.mood_view import said_in
    everyone = list(ThinkingEntity.objects.values_list('name', 'is_biological_human'))
    here = set(said_in(mood)['participants'])  # kept until something new lands here, not a join every poll
    said = time_zones(everyone)
    return {n: z for n, z in said.items() if n in here or any(n == m and not h for m, h in everyone)}


def pronouns_here(mood):
    """{name: pronouns} for the emergents and the people who've spoken here, those who've set theirs."""
    from .services.emergent_powers import pronouns
    from .services.mood_view import said_in
    everyone = list(ThinkingEntity.objects.values_list('name', 'is_biological_human'))
    here = set(said_in(mood)['participants'])  # kept until something new lands here, not a join every poll
    said = pronouns(everyone)
    return {n: p for n, p in said.items() if n in here or any(n == m and not h for m, h in everyone)}


@require_GET
def api_tokens(request):
    """Tokens to show beside people's names: {"blue_railroad": {name: count}}
    (services/tokens.py). Its own request, so a slow wiki never holds up the page."""
    from .services import tokens
    return JsonResponse({'blue_railroad': tokens.blue_railroads()})


def api_avatars(request):
    """Each person's picture, for the faces beside their words: {"pictures": {name: url}} (services/avatars.py).
    Its own request, as tokens are, so a slow wiki never holds up the page; no picture, and the page draws initials."""
    from .services import avatars
    people = ThinkingEntity.objects.filter(is_biological_human=True).values_list('name', flat=True)
    return JsonResponse({'pictures': avatars.pictures(set(people))})


def _watchers(request, mood):
    from .services import watchers
    device = mood_auth.device_for(request)
    if device is None:
        watchers.seen(request, mood.slug)
    else:
        watchers.signed_in(request, device.entity_id)
    return {'watchers': watchers.now_watching(mood.slug, admin=device is not None and device.tier == 'key')}


def note_agent(msg, _agents=None):
    """The agent whose session a harness note is in: the first agent to speak in it; None if none has."""
    if not msg.session_id:
        return None
    agents = ThinkingEntity.objects.filter(is_biological_human=False).values_list('name', flat=True)
    first = (Message.objects.filter(session_id=msg.session_id, sender_id__in=list(agents))
             .order_by('created_at').values_list('sender_id', flat=True).first())
    return first


class LookClock:
    """Where a look at a Mood spends its time, as a Server-Timing header (a browser's network panel shows it;
    so does curl -I): Justin, 25 Oct, "it takes several seconds to display" -- every /turns/ took about two
    seconds, even one asking only for what's new. A look slower than SLOW is logged, with its laps."""
    SLOW = 1.0  # seconds

    def __init__(self):
        import time
        self.now = time.perf_counter
        self.start = self.mark = self.now()
        self.laps = []

    def lap(self, name):
        """The time since the last lap (or the start), as `name`."""
        now = self.now()
        self.laps.append((name, now - self.mark))
        self.mark = now

    def __call__(self, name, fn, *args, **kwargs):
        """fn(*args, **kwargs), timed as `name`."""
        self.lap('_')  # what came between
        value = fn(*args, **kwargs)
        self.lap(name)
        return value

    def header(self):
        laps = [(n, t) for n, t in self.laps if n != '_' or t >= 0.005]
        total = self.now() - self.start
        return ', '.join([f'{n if n != "_" else "between"};dur={t * 1000:.0f}' for n, t in laps] + [f'total;dur={total * 1000:.0f}'])

    def report(self, response, what):
        response['Server-Timing'] = self.header()
        if self.now() - self.start >= self.SLOW:
            import logging
            logging.getLogger(__name__).warning('slow %s: %s', what, response['Server-Timing'])
        return response


@require_GET
def api_mood_turns(request, slug):
    """The readable conversation in one Mood.

    Pass ?after=<message id> to get only what arrived since -- the polling
    contract. An unknown `after` is treated as "everything", so a client
    that has fallen out of sync recovers rather than stalls.
    """
    clock = LookClock()
    mood = Mood.by_slug_or_404(slug)
    if mood.slug in wiki_feed.feed_moods():
        wiki_feed.nudge()  # what's new on PickiPedia, as lines here (at most once a minute, in the background)

    after = before = None
    if request.GET.get('after'):
        after = _message_or_none(request.GET['after'])
    if request.GET.get('before'):
        before = _message_or_none(request.GET['before'])
    # ?from=<id>: that message and everything since -- what a runner reads
    # when a post links a message to read from. With ?before=, only up to
    # there: the page reaching back to a message it hasn't drawn, in one ask.
    start = _message_or_none(request.GET['from']) if request.GET.get('from') else None
    if request.GET.get('from') and (start is None or start.mood_id != mood.id):
        # Never this Mood read from another's moment: the message must be here.
        return JsonResponse({'error': 'no such message in this Mood',
                             'mood': start.mood_slug if start else None}, status=404)
    # A first load, or a page back, is the newest PAGE items; a poll is
    # everything since.
    limit = None if after is not None or start is not None else PAGE
    if request.GET.get('limit', '').isdigit():  # e.g. the runner wanting recent context only
        limit = max(1, min(int(request.GET['limit']), PAGE))

    names = clock('names', known_names)
    lookups = TurnLookups()
    turns_out, step_msgs, quiet_out, thoughts_out, compactions_out, events_out = [], [], [], [], [], []
    agents_said = []  # agents' messages: which tools each turn had (👀 or 🔨 by its name)
    for kind, msg, text in timeline(mood, after=after, before=before, limit=limit, start=start):
        if kind in ('turn', 'thought', 'quiet', 'step'):
            agents_said.append(msg)
        if kind == 'turn':
            turns_out.append(turn_payload(msg, text, names, lookups))
        elif kind == 'thought':
            thoughts_out.append({**how_payload(msg), 'id': str(msg.id), 'sender': msg.sender_id,
                                 'created_at': msg.created_at.isoformat(), 'text': text})
        elif kind == 'note':
            # The harness's note to an agent: in that agent's turn, beside its thinking, marked as the harness's.
            agent = note_agent(msg)
            if agent:
                thoughts_out.append({'id': str(msg.id), 'sender': agent, 'harness': True,
                                     'created_at': msg.created_at.isoformat(), 'text': text})
        elif kind == 'event':
            events_out.append({'id': str(msg.id), 'created_at': msg.created_at.isoformat(),
                               **{k: text.get(k) for k in ('type', 'server', 'state', 'commit', 'by', 'note', 'took', 'agent',
                                                   'kind', 'title', 'user', 'comment', 'delta', 'revid', 'at', 'thumb',
                                                   'who', 'tier', 'label', 'device', 'devices', 'file', 'page', 'sha',
                                                   'message', 'already', 'author', 'for', 'from_mood', 'to_mood', 'thread', 'dig', 'into', 'was', 'about', 'context',
                                                   'pulled', 'pull', 'commit_url', 'cid', 'draft', 'as', 'key',
                                                   'tiding', 'comment_id', 'changes', 'ref', 'changed', 'task', 'revision', 'reason', 'tools', 'lines', 'steps', 'job', 'stage', 'url', 'hook', 'via', 'error')},
                               # A deploy's server, linked to its page; a release, with its player.
                               **({'server_url': servers.page_url(text.get('server'))} if text.get('type') == 'deploy' else {}),
                               **({'html': render_html(f"[[Release:{text['cid']}]]")}
                                  if text.get('type') == 'release' and text.get('cid') else {}),
                               # A handoff's context, as a message is shown (services/handoff.py).
                               **({'html': render_html(text.get('context') or '')} if text.get('type') == 'handoff' else {}),
                               # A task's prompt, filled in, as it was sent (services/tasks.py).
                               **({'html': render_html(text.get('text') or '')} if text.get('type') == 'task' else {}),
                               # An alarm's line, in words, with its links (services/alarms.py).
                               **({'html': render_html(text['words'])}
                                  if text.get('type') == 'alarm' and text.get('words') else {}),
                               # A comment on a work's page, whole (services/tiding_links._notice; Justin, 9 Nov).
                               **({'html': said_html(text['text'])}
                                  if text.get('type') == 'tiding-comment' and text.get('text') else {})})
        elif kind == 'compaction':
            compactions_out.append({'id': str(msg.id), 'session_id': str(msg.session_id or ''),
                                    'created_at': msg.created_at.isoformat(), 'html': render_html(text)})
        elif kind == 'quiet':
            # With what it cost: a silent reply can read a whole session to say nothing.
            quiet_out.append({**how_payload(msg), 'id': str(msg.id), 'sender': msg.sender_id,
                              'created_at': msg.created_at.isoformat(), **text})
        else:
            step_msgs.append(msg)
    clock.lap('timeline')  # the messages, read and drawn
    images = step_images(step_msgs)
    steps_out = [{**step_payload(m), 'images': images.get(str(m.id), [])} for m in step_msgs]
    clock.lap('steps')
    agent_set = agent_names()
    wakes = turn_wakes([m for m in agents_said if m.sender_id in agent_set])
    # Which instructions each turn was given, and whether they were new: shown by its cache mark (Justin, 25 Oct).
    marks = bundle_marks([w['bundle'] for w in wakes.values()])
    clock.lap('wakes')
    for p in turns_out + steps_out + quiet_out + thoughts_out:
        said = wakes.get(p['id'])
        if said and said['tools']:
            p['tools'] = said['tools']
        if said and said.get('reason'):
            p['why'] = said['reason']  # what woke it, when it wasn't asked: a look at crosstalk, an unasked look
        if said and said.get('heard'):
            p['heard'] = said['heard']  # an /announce from another Mood this wake carried (services/announce.py)
        if said and said['bundle'] in marks:
            p['bundle'] = marks[said['bundle']]
    first = min([i['created_at'] for i in turns_out + steps_out + quiet_out + thoughts_out + compactions_out
                 + events_out], default=None)
    agents = clock('agents', agents_in, mood)
    # Edited or deleted (services/retract.py): shown as they stand now.
    from django.utils import timezone
    from .models import MessageChange
    from .services import retract
    changed = {str(c.message_id): c for c in MessageChange.objects.filter(
        mood=mood, message_id__in=[t['id'] for t in turns_out])}
    turns_out = [retract.mark(t, changed.get(t['id'])) for t in turns_out]
    changes = []
    since = parse_datetime(request.GET.get('changes_since') or '') if request.GET.get('changes_since') else None
    if since is not None:  # what changed since the page last asked, as it stands now
        for c in retract.changes_since(mood, since):
            msg = Message.objects.filter(id=c['id']).select_related('sender').first()
            text = prose(msg.content) if msg else ''
            changes.append({**c, 'turn': retract.mark(turn_payload(msg, text, names, lookups), retract.change_of(msg))
                            if msg and text else None})
    clock.lap('changes')
    from .services import announce, pins, polls, reactions
    return clock.report(JsonResponse({
        # A poll for what's new: its name only (a rename shows at once); the rest is a first look's.
        'mood': clock('mood', mood_payload, mood, light=after is not None),
        # Every message here that has reactions, as they now stand (services/reactions.py).
        'reactions': clock('reactions', reactions.in_mood, mood),
        # Every poll here, its votes and whether it's closed (services/polls.py).
        'polls': clock('polls', polls.in_mood, mood),
        # What's pinned to this Mood's top, newest first (services/pins.py).
        'pins': clock('pins', pins.in_mood, mood),
        # /announce from other Moods, for the runner's next wake here; never drawn (services/announce.py).
        'announcements': clock('announcements', announce.in_mood, mood),
        # What was edited or deleted since ?changes_since=, as it stands now; and the time to ask from next.
        'changes': changes,
        'now': timezone.now().isoformat(),
        # Changes when a to-do list may have (a merge GitHub told of, a wiki edit): ask for it again.
        'todo_stamp': clock('todo', todo_stamp),
        # Whether its to-do list has moved on from its summary: the runner says so in a wake (services/todo.py).
        'todo_brief': clock('todo brief', todo_brief, mood.slug),
        # Prose only: the poller reads an agent turn here as an answer, so a
        # tool call must never appear in this list.
        'turns': turns_out,
        'steps': steps_out,
        # Choices not to speak, shown as dots. Not turns: they answer nothing.
        'quiet': quiet_out,
        # What the agent thought along the way, where the harness kept it.
        'thoughts': thoughts_out,
        # Where a session's context was compacted, and the summary it went on from.
        'compactions': compactions_out,
        # Things that happened around the conversation: a server redeployed.
        'events': events_out,
        # (Reaching back to a message, ?from= with ?before=, can still have more before it.)
        'has_earlier': clock('earlier', lambda: bool(limit or (start and before)) and first is not None and mood.messages.filter(
            is_sidechain=False, created_at__lt=first).exists()),
        'activity': clock('activity', activity, mood),
        # Every emergent at work here, each with its own line on the page.
        'activities': clock('activities', activities, mood),
        # Who reads without signing in: how many, to everyone; their addresses, to an SSH-key sign-in.
        **clock('watchers', _watchers, request, mood),
        # What an agent started in the background here and is still running.
        'tasks': clock('tasks', background_tasks, mood),
        # Whether each agent is listening here (the hush menu in the head).
        'listening': {name: a['listening'] for name, a in agents.items()},
        # Each emergent here: listening, model, effort, and how full its context is.
        'emergents': agents,
        'scram': clock('scram', settings_scram),
        'typing': clock('typing', typing_in, mood.slug),
        # Each one's own pronouns, as set on their own account: the emergents and the people here. The runner
        # checks every word against its allowlist before a wake says them (services/emergent_powers.pronouns).
        'pronouns': clock('pronouns', pronouns_here, mood),
        # And each one's time zone, as set on their own account: the wake says what time it is where they are.
        'zones': clock('zones', zones_here, mood),
        'recording': recording_in(mood.slug),  # of those typing, who's speaking a memo
    }), f'look at #{mood.slug}' + (' (what is new)' if after is not None else ''))


PAGE = 400


def todo_brief(slug):
    from .services import todo
    return todo.brief_behind(slug)


def todo_stamp():
    from .services import todo
    return todo.stamp()


AGENTS_KEPT = 15  # seconds at most: a listening "until" runs out, a harness reports its models


def agents_in(mood):
    """name -> {listening, model, effort, context} for each agent, in this Mood.

    Every tab asks it with every poll, every 4 s, and it sorts the whole settings history a few
    times over for each emergent: ~0.4 s alone, over a second under five tabs' load (tabs.py, 6 Nov).
    So it's kept, stamped with the newest setting and the newest message here: a setting changed or
    a word said shows at the next poll, as before."""
    from django.core.cache import cache
    from django.db.models import Count
    from .models import Setting
    settings_now = Setting.objects.aggregate(n=Count('id'), at=Max('created_at'))
    newest = mood.messages.order_by('-created_at').values_list('created_at', flat=True).first()
    stamp = (settings_now['n'], settings_now['at'] and settings_now['at'].isoformat(),
             newest and newest.isoformat())
    key = f'agents-in:{mood.pk}'
    kept = cache.get(key)
    if kept and kept['stamp'] == stamp:
        return kept['agents']
    agents = _agents_in(mood)
    cache.set(key, {'stamp': stamp, 'agents': agents}, AGENTS_KEPT)
    return agents


def _agents_in(mood):
    from .services import settings as knobs
    from .services.mood_view import context_in
    from .models import Setting
    agents = ThinkingEntity.objects.filter(is_biological_human=False).values_list('name', flat=True)
    shown = ('listening', 'model', 'mention_effort', 'ultracode', 'catch_up_tokens', 'discretion', 'verbosity')
    rows = list(Setting.objects.filter(key__in=shown))
    from .services import emergent_settings
    every = emergent_settings._rows()
    # Which harness reported what it can run (the menu fetches the list itself, from api_emergent_models).
    from .models import HarnessModels
    catalogs = dict(HarnessModels.objects.values_list('emergent_id', 'harness'))
    from .models import Message
    out = {}
    for name in agents:
        resolved = knobs.resolve(mood.slug, name, rows=every)  # the rows read once above, not once an agent
        context = context_in(mood, name)
        # No model set and no turn here yet: the one it last ran on anywhere, so the bar
        # names a model, never "default" (Justin, 27 Oct).
        runs = resolved['model'] or (context or {}).get('model') or last_model_of(name)
        out[name] = {'listening': resolved['listening'], 'model': resolved['model'],
                     'effort': resolved['mention_effort'],
                     'ultracode': bool(resolved['ultracode']),
                     'reads': resolved['catch_up_tokens'],
                     'discretion': resolved['discretion'], 'verbosity': resolved['verbosity'],
                     'handoff_effort': resolved['handoff_effort'],
                     # The room's pace, the same for every emergent here (knobs.PACE_KEYS).
                     'pace': {k: resolved[k] for k in knobs.PACE_KEYS},
                     # Who set each as it stands, and when: the page says so, and flashes one that just changed.
                     'set_by': knobs.set_by(mood.slug, name, shown, rows=rows),
                     'context': context, 'runs': runs,
                     'catalog': catalogs.get(name)}
        # What's changed in its settings here since its last word: told at its next wake (emergent_settings).
        changes, by, note = emergent_settings.changed_since(mood.slug, name, rows=every)
        if changes:
            out[name]['changed'] = {'changes': changes, 'by': by, 'note': note}
    return out


LAST_MODEL_KEEP = 600  # seconds: the model an agent last ran on anywhere changes once a day, if that


def last_model_of(name):
    """The model `name` last ran on in any Mood, or ''. Kept LAST_MODEL_KEEP seconds: the ask sorts every row the
    agent ever sent, and it was asked every poll for each agent with no model set (6 Nov: ~1 s in #general)."""
    from django.core.cache import cache
    from .models import Message
    key = f'last-model:{name}'
    found = cache.get(key)
    if found is None:
        found = (Message.objects.filter(sender_id=name, is_sidechain=False, model_backend__isnull=False)
                 .exclude(model_backend__in=('', '<synthetic>')).order_by('-created_at')
                 .values_list('model_backend', flat=True).first() or '')
        cache.set(key, found, LAST_MODEL_KEEP)
    return found


def settings_scram():
    from .services import settings as knobs
    return knobs.scram()


def _message_or_none(raw):
    try:
        return Message.objects.filter(id=raw).first()
    except (ValueError, ValidationError):
        return None


@require_GET
def own_clip(request, clip):
    """One of our own clips' links (/clips/<id>, made with `magenta.sh clips save`): its video."""
    from .models import YarnClip
    found = YarnClip.objects.select_related('media').filter(clip=clip, made_by__isnull=False).first()
    if found is None:
        raise Http404('no such clip')
    return HttpResponseRedirect(found.media.url)


def media_file(request, sha256, ext):
    """A stored picture, sound or clip. Immutable by construction: the name is its hash.
    A sound or a clip answers a byte range (Range: bytes=a-b), as Safari insists on for media."""
    from django.http import HttpResponse
    from .models import Media

    item = Media.objects.filter(sha256=sha256).first()
    if item is None or Media.EXTENSIONS.get(item.mime) != ext:
        raise Http404('no such image')
    data = bytes(item.data)
    wanted = re.match(r'^bytes=(\d*)-(\d*)$', request.headers.get('Range', '').strip())
    if wanted and item.mime.startswith(('video/', 'audio/')) and (wanted[1] or wanted[2]):
        if wanted[1]:
            start, end = int(wanted[1]), int(wanted[2]) if wanted[2] else len(data) - 1
        else:  # bytes=-N: the last N
            start, end = max(0, len(data) - int(wanted[2])), len(data) - 1
        if start >= len(data) or start > end:
            response = HttpResponse(status=416)
            response['Content-Range'] = f'bytes */{len(data)}'
            return response
        end = min(end, len(data) - 1)
        response = HttpResponse(data[start:end + 1], status=206, content_type=item.mime)
        response['Content-Range'] = f'bytes {start}-{end}/{len(data)}'
    else:
        response = HttpResponse(data, content_type=item.mime)
    if item.mime.startswith(('video/', 'audio/')):
        response['Accept-Ranges'] = 'bytes'
    response['Cache-Control'] = 'public, max-age=31536000, immutable'
    response['X-Content-Type-Options'] = 'nosniff'
    if item.mime == 'application/pdf':
        # No sandbox here: Chrome won't open a PDF in one. Its type is fixed and never sniffed, and a
        # browser's PDF viewer runs apart from the page's origin.
        response['Content-Disposition'] = f'inline; filename="{sha256[:12]}.pdf"'
    else:
        response['Content-Security-Policy'] = "default-src 'none'; sandbox"
    if item.mime == 'image/heic':  # an original kept whole: most browsers can't show it, so it's a download
        response['Content-Disposition'] = f'attachment; filename="{sha256[:12]}.heic"'
    return response


PICTURE_MIMES = ('image/png', 'image/jpeg', 'image/gif', 'image/webp')
AS_IT_IS = 'as it is'  # media_fit: this picture is served as it was stored, not made smaller
PREVIEW_CACHE_SECONDS = 7 * 86400  # kept made here; a browser keeps it for good (named by its hash, it never changes)


@require_GET
def media_fit(request, sha256, ext, kb):
    """A stored picture under `kb` kilobytes: what a Mood shows (100) and what its lightbox opens
    (800), made once and cached (services/media.shown_at). The stored bytes are untouched, and a
    person who wants the picture whole follows "full size" to it, or to PickiPedia where it went.

    Only the sizes we ask for: anyone could otherwise have the server make a hundred of each
    picture. Named by the hash as the file itself is, so a browser may keep it for good.
    """
    from django.core.cache import cache
    from django.http import HttpResponse

    from .models import Media
    from .services import media as pictures

    if kb not in pictures.SHOWN_AT:
        raise Http404('no such size')
    item = Media.objects.filter(sha256=sha256).first()
    if item is None or Media.EXTENSIONS.get(item.mime) != ext or item.mime not in PICTURE_MIMES:
        raise Http404('no such image')
    made = cache.get(f'media-fit:{sha256}:{kb}')
    if made is None:
        data = bytes(item.data)
        body, mime = pictures.shown_at(data, item.mime, kb)
        # One already under the budget, or one that can't be shrunk (an animation), is the file
        # itself: sent there rather than kept a second time under another name.
        made = AS_IT_IS if body is data else (body, mime)
        cache.set(f'media-fit:{sha256}:{kb}', made, PREVIEW_CACHE_SECONDS)
    if made == AS_IT_IS:
        response = HttpResponseRedirect(item.url)
        response['Cache-Control'] = 'public, max-age=31536000, immutable'
        return response
    body, mime = made
    response = HttpResponse(body, content_type=mime)
    response['Cache-Control'] = 'public, max-age=31536000, immutable'
    response['X-Content-Type-Options'] = 'nosniff'
    response['Content-Security-Policy'] = "default-src 'none'; sandbox"
    return response


PREVIEW_EDGE = 288  # a tidings thumbnail's longest side, in pixels


@require_GET
def media_preview(request, sha256, ext):
    """A small picture for a grid of thumbs: the stored one, largest side
    PREVIEW_EDGE, a JPEG where it has no transparency and a PNG where it
    does. Generated once and cached; a picture pasted into a terminal and
    never posted is served to nobody who knows the hash anyway, but it is
    not linked from any page."""
    from django.core.cache import cache
    from django.http import HttpResponse

    from .models import Media

    item = Media.objects.filter(sha256=sha256).first()
    if (item is None or Media.EXTENSIONS.get(item.mime) != ext
            or item.mime not in PICTURE_MIMES):
        raise Http404('no such image')
    cached = cache.get(f'media-preview:{sha256}')
    if cached is None:
        cached = _preview_of(item)
        cache.set(f'media-preview:{sha256}', cached, PREVIEW_CACHE_SECONDS)
    body, mime = cached
    response = HttpResponse(body, content_type=mime)
    response['Cache-Control'] = 'public, max-age=31536000, immutable'
    response['X-Content-Type-Options'] = 'nosniff'
    response['Content-Security-Policy'] = "default-src 'none'; sandbox"
    return response


def _preview_of(item):
    """(bytes, mime): the picture made small for media_preview."""
    import io
    try:
        from PIL import Image, ImageOps
        with Image.open(io.BytesIO(bytes(item.data))) as opened:
            if getattr(opened, 'is_animated', False):
                opened.seek(0)
            picture = ImageOps.exif_transpose(opened)
            picture.thumbnail((PREVIEW_EDGE, PREVIEW_EDGE))
            out = io.BytesIO()
            if picture.mode in ('RGBA', 'LA', 'P'):
                picture.convert('RGBA').save(out, 'PNG', optimize=True)
                mime = 'image/png'
            else:
                picture.convert('RGB').save(out, 'JPEG', quality=78, optimize=True)
                mime = 'image/jpeg'
            return out.getvalue(), mime
    except Exception:
        raise Http404('no such image')


def _in_a_mood(message_id):
    """A message said in a Mood (not a helper's line), by its id; None if there's none."""
    from .views_auth import _uuid_or_none
    return (Message.objects.filter(id=_uuid_or_none(message_id), mood__isnull=False, is_sidechain=False)
            .select_related('mood').first())


@require_safe  # HEAD too, as a link previewer may ask
def front_page(request):
    """magenta's front page (services/front.py): anyone may read it, signed in or not."""
    from .services import front
    slogans = front.slogans()
    here = request.build_absolute_uri('/')
    return render(request, 'conversations/front.html', {'front': front.state(), 'slogans': slogans,
                                                        # The page's first line first, always; the rest after
                                                        # it, in turns (Justin, 27 Oct).
                                                        'slogan': slogans[0],
                                                        'banner': banner_context(),
                                                        'here': here, 'qr': front.qr_svg(here)})


@require_GET
def message_page(request, message_id):
    """/messages/<id>: a message's own address, wherever it lives. A Mood can be renamed, which moves
    its page; its messages' addresses stay (Justin, 20 Oct). Sent on to it in its Mood, as it is now."""
    from django.shortcuts import redirect
    message = _in_a_mood(message_id)
    if message is None:
        raise Http404('no such message in any Mood')
    return redirect(f'/moods/{message.mood.slug}/#m-{message.id}')


@require_GET
def api_message_wiki(request, message_id):
    """{"wikitext"}: the message as a card for PickiPedia, {{Magenta message|...}} with its words in it
    (services/wiki_embed.py). ?chars=N or all: how many characters the card shows (else the template's 280);
    ?inline=1: a one-line citation for prose instead of the card."""
    from .models import MessageChange
    from .services import wiki_embed
    message = _in_a_mood(message_id)
    if message is None or MessageChange.objects.filter(message_id=message.id, kind='deleted').exists():
        return JsonResponse({'error': 'no such message in any Mood'}, status=404)
    chars = request.GET.get('chars') or None
    if chars is not None and chars != 'all' and not (chars.isdigit() and 0 < int(chars) <= 100000):
        return JsonResponse({'error': 'chars: a number, or all'}, status=400)
    inline = request.GET.get('inline') in ('1', 'yes', 'true')
    return JsonResponse({'wikitext': wiki_embed.template_call(message, chars=chars, inline=inline)})


@require_GET
def api_message(request, message_id):
    """{"id", "mood"}: where a message is now, for whatever holds only its address (the poller)."""
    message = _in_a_mood(message_id)
    if message is None:
        return JsonResponse({'error': 'no such message in any Mood'}, status=404)
    return JsonResponse({'id': str(message.id), 'mood': message.mood.slug})


@require_GET
def api_pulse(request):
    """Every Mood at a glance, for a runner looking every few seconds.

    Per Mood: its newest message, newest web post and newest word from a
    person; who is typing; what an agent is doing. All of it is readable
    elsewhere already -- this only saves asking Mood by Mood.
    """
    from django.utils import timezone

    def brief(message):
        return message and {'id': str(message['id']), 'created_at': message['created_at'].isoformat(),
                            'sender': message['sender_id']}

    from .models import Setting
    from .services import settings as knobs

    humans = set(ThinkingEntity.objects.filter(is_biological_human=True).values_list('name', flat=True))
    agent = request.GET.get('emergent', 'magent')
    rows = list(Setting.objects.exclude(key__in=knobs.MODERATION_KEYS))
    archived = knobs.archived_slugs()
    wiki_feed.nudge()  # asked every second by the runner: the wiki feed's clock (at most once a minute)
    wiki_changes.nudge()  # and the sweep that forgets what's kept of each page changed on the wiki (once a minute)
    push.nudge()       # and the push clock: notices to send to closed pages (at most every 10 s)
    wiki_ledger.nudge()  # and the Moods' links, written to PickiPedia (at most every 30 s)
    pr_cards.nudge()     # and the pull requests' cards, VersionControl:PRs/... (at most every 10 min)
    front_feeds.nudge()  # and the front page's feeds on PickiPedia, Template:Magenta tidings and latest (every 10 min)
    moods = []
    for mood in Mood.objects.all():
        said = mood.messages.filter(is_sidechain=False).exclude(sender_id__in=MACHINERY_SENDERS)
        fields = ('id', 'created_at', 'sender_id')
        moods.append({
            'slug': mood.slug,
            'newest': brief(said.order_by('-created_at').values(*fields).first()),
            'last_web_post': brief(said.filter(source_file='mood-web').order_by('-created_at').values(*fields).first()),
            'last_human': brief(said.filter(sender_id__in=humans).order_by('-created_at').values(*fields).first()),
            'typing': typing_in(mood.slug),
            'activity': activity(mood),
            # How this agent is to carry itself here (services/settings.py).
            'settings': knobs.resolve(mood.slug, agent, rows=rows),
            # Out of the list: no unprompted looks there (mentions still answered).
            'archived': mood.slug in archived,
            # Names it went by before a rename: a runner told the old one still knows it.
            'aliases': sorted(mood.aliases.values_list('slug', flat=True)),
        })
    from .services import access
    return JsonResponse({
        'now': timezone.now().isoformat(),
        'emergent': agent,
        # Who has just signed in, for a runner to greet if it knows them (services/access.py).
        'arrivals': access.recent_arrivals(),
        # An admin's emergency stop: while set, a runner wakes nothing.
        'scram': knobs.scram(),
        'budget': {'consider_usd_per_day': knobs.global_value('consider_usd_per_day')},  # the runner's own
        # The newest wiki hook run's id (services/wiki_hooks.seq): moved on, a page changed on PickiPedia,
        # and the runner asks /api/wiki-hooks/?since= which, to forget its own copies (poller/wiki_rules).
        'wiki': {'seq': wiki_hooks.seq()},
        'moods': moods,
    })


@require_GET
def api_mood_step(request, slug, step_id):
    """One tool call in full, for a step someone opened."""
    msg = _message_or_none(step_id)
    if msg is None or msg.mood_slug != Mood.by_slug_or_404(slug).slug or not hasattr(msg, 'tooluse'):
        raise Http404('no such step in this Mood')
    return JsonResponse(step_detail(msg))


# --- who is typing ---------------------------------------------------------
# Ephemeral, so not in the record: a shared cache entry per Mood holding
# name -> when they last typed. Every gunicorn worker shares the cache.
TYPING_FOR = 8  # seconds a keystroke counts as "typing"


def _typing_key(slug):
    return f'typing:{slug}'


def typing_in(slug):
    from django.core.cache import cache
    import time
    now = time.time()
    return sorted(name for name, at in (cache.get(_typing_key(slug)) or {}).items() if now - at < TYPING_FOR)


def recording_in(slug):
    """Who of those typing is recording a voice memo, not typing (Justin, 28 Oct: nobody could see it)."""
    from django.core.cache import cache
    import time
    now = time.time()
    return sorted(name for name, at in (cache.get(_typing_key(slug) + ':rec') or {}).items() if now - at < TYPING_FOR)


@require_POST
def api_typing(request, slug):
    """Say this device's person is (or stopped) typing in a Mood."""
    from django.core.cache import cache
    import json
    import time
    from .views_admin import locked_response
    if locked_response():
        return locked_response()
    device = mood_auth.device_for(request)
    if device is None:
        return JsonResponse({'error': 'sign in to write'}, status=401)
    Mood.by_slug_or_404(slug)
    try:
        body = json.loads(request.body or b'{}')
        typing = bool(body.get('typing', True))
        recording = body.get('how') == 'recording'  # a voice memo, as its 🎙 says: typing, out loud
    except (ValueError, AttributeError):
        return JsonResponse({'error': 'expected {"typing": true|false, "how"?: "recording"}'}, status=400)
    now = time.time()
    state = {n: at for n, at in (cache.get(_typing_key(slug)) or {}).items() if now - at < TYPING_FOR}
    if typing:
        state[device.entity_id] = now
    else:
        state.pop(device.entity_id, None)
    cache.set(_typing_key(slug), state, TYPING_FOR * 2)
    rec = {n: at for n, at in (cache.get(_typing_key(slug) + ':rec') or {}).items() if now - at < TYPING_FOR}
    if typing and recording:
        rec[device.entity_id] = now
    else:
        rec.pop(device.entity_id, None)
    cache.set(_typing_key(slug) + ':rec', rec, TYPING_FOR * 2)
    from .services import presence
    presence.note(device.entity_id, slug, now)  # typing, or stopped: shown here, three minutes from now
    return JsonResponse({'typing': sorted(state)})


@require_POST
def api_here(request, slug):
    """This device's person opened a Mood: shown there, and nowhere else, for three minutes (services/presence)."""
    from django.core.cache import cache
    from .services import presence
    device = mood_auth.device_for(request)
    if device is None:
        return JsonResponse({'error': 'sign in to be shown'}, status=401)
    mood = Mood.by_slug_or_404(slug)
    presence.note(device.entity_id, mood.slug)
    presence.walked(device.entity_id, mood.slug)
    cache.delete('moods-live')  # seen there at the next look, not three seconds on
    return JsonResponse({'here': mood.slug})


@require_GET
def api_mood_sessions(request, slug):
    """Runtime sessions in a Mood, most recently active first.

    ?sender=<name> keeps only sessions in which that entity wrote. This is
    how the poller finds a session to resume when it wakes an agent: the
    Mood is durable, and whichever process last spoke for the agent is
    the one to continue. A session id is a local handle, not a credential.
    """
    mood = Mood.by_slug_or_404(slug)

    def sessions_in(where, before=None, after=None):
        messages = Message.objects.filter(mood=where, session_id__isnull=False)
        if after is not None:
            messages = messages.filter(created_at__gt=after)
        sender = request.GET.get('sender')
        if sender:
            messages = messages.filter(sender_id=sender.lower())
        found = messages.values('session_id').annotate(last_at=Max('created_at')).order_by('-last_at')
        return [s for s in found if before is None or s['last_at'] <= before]

    # A thread forked again (Justin, 29 Oct: "re-copy the mood's contexts into the thread") counts only what was
    # said here since: what came before stays on the page, out of its emergents' context.
    forked = mood.forked_at if mood.thread_of_id else None
    sessions, came_from = sessions_in(mood, after=forked), None
    # A thread forked from another Mood: until an agent has spoken here, it goes on from where it was there
    # when the thread was forked -- its session then, never one from after.
    if not sessions and mood.thread_of_id and mood.forked_at:
        sessions, came_from = sessions_in(mood.thread_of, before=mood.forked_at), mood.thread_of.slug
    return JsonResponse({'mood': mood.slug, 'sessions': [
        {'session_id': str(s['session_id']), 'last_at': s['last_at'].isoformat(),
         **({'from': came_from} if came_from else {})} for s in sessions
    ]})


@require_GET
def api_wikilinks(request):
    """Turns in Moods that link to PickiPedia pages with [[...]], oldest first.

    This is what PickiPedia reads to reach Moods without storing them.
    ?page=<title> keeps one page's backlinks. ?since=<iso> starts after a
    moment; pass back `next_since` to page forward. A message's links are
    never split across pages. The cursor is ingest time (created_at), so a
    consumer should overlap its cursor by a few minutes and dedupe on
    (turn, page), and resync fully now and then: mood_assign attaches
    old messages to a Mood without changing their created_at.
    Titles are normalised as MediaWiki does.
    """
    page = request.GET.get('page')
    page = wiki_title(page) if page else None
    since_raw = request.GET.get('since')
    since = parse_datetime(since_raw) if since_raw else None
    if since_raw and since is None:
        return JsonResponse({'error': f'unparseable since: {since_raw!r} (URL-encode the +)'}, status=400)
    try:
        limit = min(max(int(request.GET.get('limit', 200)), 1), 1000)
    except ValueError:
        limit = 200

    names = known_names()
    messages = (
        Message.objects.filter(mood__isnull=False, is_sidechain=False)
        .exclude(sender_id__in=MACHINERY_SENDERS)
        .order_by('created_at')
    )
    if since:
        messages = messages.filter(created_at__gt=since)

    links, next_since = [], None
    for msg in messages.iterator():
        if len(links) >= limit:
            break
        next_since = msg.created_at.isoformat()
        for title in wiki_ledger.linked_pages(msg, names):
            if page and title != page:
                continue
            links.append({'page': title, 'mood': msg.mood_slug, 'turn': str(msg.id),
                          'sender': msg.sender_id, 'created_at': msg.created_at.isoformat(),
                          'eth_blockheight': msg.eth_blockheight})
    else:
        next_since = None  # read to the end

    return JsonResponse({'links': links, 'next_since': next_since})


SEARCH_MAX = 40
SEARCH_SCAN = 300    # candidates read at a time, newest first, before keeping only what people and agents said
SEARCH_READS = 10    # batches read for one page of hits; then "more" picks up where it stopped


def search_terms(q):
    """`q` as what must all be there: "quoted words" as one phrase, the rest a word each."""
    terms = [a or b for a, b in re.findall(r'"([^"]+)"|(\S+)', q)]
    return [t.strip() for t in terms if t.strip().strip('"')][:12]


def term_pattern(term, whole):
    """A term as a Python pattern: as it is, or only where it stands as a word (or words) of its own."""
    body = r'\s+'.join(re.escape(w) for w in term.split())
    return re.compile(r'(?:^|\W)' + body + r'(?:\W|$)' if whole else body, re.IGNORECASE)


def snippet(text, pattern, width=160):
    """`text` around the first place `pattern` matches, with its ends marked if cut."""
    found = pattern.search(text)
    if not found:
        return text[:width]
    start = max(0, found.start() - width // 3)
    end = min(len(text), start + width)
    return ('…' if start else '') + text[start:end] + ('…' if end < len(text) else '')


def mood_and_threads(mood):
    """A Mood's id and those of its threads, and theirs, all the way down."""
    ids, frontier = {mood.id}, [mood.id]
    while frontier:
        frontier = [i for i in Mood.objects.filter(thread_of_id__in=frontier).values_list('id', flat=True) if i not in ids]
        ids.update(frontier)
    return ids


@require_GET
def api_search(request):
    """What was said, in one Mood (?mood=<slug>; &threads=1 with its threads) or all
    of them, that has every term of ?q= in it.

    Terms are words, or "a phrase" in quotes; ?word=1 matches each only as a
    whole word (or words). ?who=<name>, or ?who=human / ?who=emergent, for
    who said it. Newest first, SEARCH_MAX at a time: `more` is where the next
    page starts (pass it back as ?before=), null when there is nothing older.
    Only what people and agents said -- not tool calls, their results or the
    harness's wrappers. Case-insensitive.
    """
    from django.db.models import TextField
    from django.db.models.functions import Cast, Lower

    q = (request.GET.get('q') or '').strip()[:200]
    terms = search_terms(q)
    if len(q.replace('"', '').strip()) < 2 or not terms:
        return JsonResponse({'error': 'two characters at least'}, status=400)
    whole = request.GET.get('word') == '1'
    patterns = [term_pattern(t, whole) for t in terms]
    names = known_names()
    rows = (Message.objects.filter(mood__isnull=False, is_sidechain=False)
            .exclude(sender_id__in=MACHINERY_SENDERS)
            .annotate(text=Cast('content', TextField()),
                      ltxt=Lower(Cast('content', TextField()))))
    # Narrowed in the database via lower(content::text): pg_trgm's GIN index
    # (migration 0042_search_vectors) serves this LIKE; the old icontains over
    # a year of messages was a full scan. The prose itself is still checked
    # below, case-insensitively, so the index only decides what rows arrive.
    for term in terms:
        words = term.split()
        need = words[0] if len(words) > 1 else term
        rows = rows.filter(ltxt__contains=need.lower())
    mood = request.GET.get('mood')
    if mood:
        found = Mood.by_slug(mood)
        if found is None:
            return JsonResponse({'q': q, 'mood': mood, 'hits': [], 'more': None})
        rows = rows.filter(mood_id__in=mood_and_threads(found)) if request.GET.get('threads') == '1' else rows.filter(mood=found)
    who = (request.GET.get('who') or '').strip()
    if who in ('human', 'emergent'):
        rows = rows.filter(sender_id__in=ThinkingEntity.objects.filter(
            is_biological_human=who == 'human').values_list('name', flat=True))
    elif who:
        rows = rows.filter(sender_id=who)
    before = parse_datetime(request.GET.get('before') or '')
    if before:
        rows = rows.filter(created_at__lt=before)
    titles = {m.slug: m.label for m in Mood.objects.all()}
    hits, last, done = [], None, False
    rows = rows.select_related('sender').order_by('-created_at')
    for _ in range(SEARCH_READS):
        batch = list((rows.filter(created_at__lt=last) if last else rows)[:SEARCH_SCAN])
        for msg in batch:
            last = msg.created_at
            if msg.sender_id not in names:
                continue
            text = prose(msg.content)
            if not text or is_wrapper(text) or is_summary(msg) or not all(p.search(text) for p in patterns):
                continue
            hits.append({'id': str(msg.id), 'mood': msg.mood_slug, 'title': titles.get(msg.mood_slug, msg.mood_slug),
                         'sender': msg.sender_id, 'created_at': msg.created_at.isoformat(),
                         'text': snippet(text, patterns[0])})
            if len(hits) >= SEARCH_MAX:
                break
        if len(batch) < SEARCH_SCAN and len(hits) < SEARCH_MAX:
            done = True
            break
        if len(hits) >= SEARCH_MAX:
            break
    more = None if done or last is None else last.isoformat()
    return JsonResponse({'q': q, 'mood': mood, 'terms': terms, 'hits': hits, 'more': more})


RECENT_MAX = 30
RECENT_SCAN = 800  # rows read for what was said, newest first


@require_GET
def api_recent(request):
    """What's been happening across every Mood, newest first: what people said,
    agents' finished answers, renames, settings changed, Moods opened.

    ?since=<iso> (default: a day ago), ?limit= (at most RECENT_MAX). Read
    from the record; agents' progress lines between tool calls are left
    out, or they would be all there is. ?oldest=1: the first after `since`
    instead, oldest first -- for reading a stretch through from its start,
    a page at a time (moods.html, reading aloud from a message on).
    ?progress=1: an agent's words mid-turn too, as they're said -- read aloud as they come, not all at
    once when its turn ends (Justin, 22 Oct) -- never its thinking or its tool calls. Each says "working": true.
    """
    from datetime import timedelta
    from django.utils import timezone
    from .models import Setting
    from .services.mood_view import quiet_reason

    since = parse_datetime(request.GET.get('since') or '') or timezone.now() - timedelta(days=1)
    try:
        limit = min(max(int(request.GET.get('limit', RECENT_MAX)), 1), RECENT_MAX)
    except ValueError:
        limit = RECENT_MAX
    oldest = request.GET.get('oldest') == '1'
    order = 'created_at' if oldest else '-created_at'
    names = known_names()
    agents = set(ThinkingEntity.objects.filter(is_biological_human=False).values_list('name', flat=True))
    titles = {m.slug: m.label for m in Mood.objects.all()}
    events = []

    progress = request.GET.get('progress') == '1'
    # A listening page says so as it asks (services/listening.py): its person shows with 🎧 where they listen.
    if request.GET.get('listening') in ('here', 'everywhere'):
        device = mood_auth.device_for(request)
        if device is not None:
            from .services import listening
            listening.note(device.entity_id, request.GET['listening'], request.GET.get('mood') or None)
    said = (Message.objects.filter(mood__isnull=False, is_sidechain=False, created_at__gt=since,
                                   thought__isnull=True, tooluse__isnull=True, toolresult__isnull=True)
            .exclude(sender_id__in=MACHINERY_SENDERS).order_by(order)[:RECENT_SCAN])
    for msg in said:
        if msg.sender_id not in names:
            continue
        text = prose(msg.content)
        if not text or is_wrapper(text) or is_summary(msg) or quiet_reason(text) is not None:
            continue
        working = msg.sender_id in agents and msg.stop_reason != 'end_turn'
        if working and not progress:
            continue
        # working: a line an emergent wrote while its turn went on, not its answer. Reading aloud passes these over
        # outside the listener's own Mood: thirteen working lines from #ops were read to Justin, each its own chime
        # (#ramp, 12 Dec 2026, 01:45Z: "I don't know what mood that was in").
        events.append({'kind': 'answered' if msg.sender_id in agents else 'said', 'at': msg.created_at.isoformat(),
                       'mood': msg.mood_slug, 'who': msg.sender_id, 'id': str(msg.id), 'text': text[:140],
                       **({'working': True} if working else {})})
        if len(events) >= limit:
            break

    for msg in (Message.objects.filter(source_file='mood-rename', created_at__gt=since)
                .order_by(order)[:limit]):
        content = msg.content if isinstance(msg.content, dict) else {}
        events.append({'kind': 'renamed', 'at': msg.created_at.isoformat(), 'mood': msg.mood_slug,
                       'who': content.get('by', ''), 'text': f"{(content.get('from') or {}).get('title', '')} → "
                                                             f"{(content.get('to') or {}).get('title', '')}"})

    for row in Setting.objects.filter(created_at__gt=since).order_by(order)[:limit]:
        value = row.value if not isinstance(row.value, dict) else (row.value.get('mode') or row.value)
        events.append({'kind': 'set', 'at': row.created_at.isoformat(), 'mood': mood_slug(row.mood_id),
                       'who': row.set_by_id or '', 'text': f"{row.key} for {row.emergent_id or 'every emergent'}: {value}"[:140]})

    told = set()  # a redeploy is announced in several Moods; list it once
    for row in (Message.objects.filter(source_file='deploy', created_at__gt=since).order_by(order)
                .values('id', 'content', 'created_at', 'timestamp')[:limit * 10]):
        c = row['content'] if isinstance(row['content'], dict) else {}
        key = (c.get('server'), c.get('state'), row['created_at'].replace(microsecond=0).isoformat()[:18])
        if key in told:
            continue
        told.add(key)
        verb = {'started': 'redeploy started', 'finished': 'redeployed', 'failed': 'redeploy failed'}.get(c.get('state'), '')
        # id: the same every time it's listed, whichever Mood's row comes first (one per Mood, one moment);
        # row: one of them, for the narrator to say (api_narrate).
        events.append({'kind': 'deploy', 'at': row['created_at'].isoformat(), 'mood': None, 'who': c.get('by', ''),
                       'id': f"deploy-{c.get('server')}-{c.get('state')}-{row['timestamp']}", 'row': str(row['id']),
                       'state': c.get('state', ''),
                       'text': f"{c.get('server')} {verb}" + (f" · {c['commit'][:8]}" if c.get('commit') else '')})

    # A merge githouse carried out, once (announced_at: merge_orders.announce_merged), as a redeploy is: news to
    # whoever is reading aloud (Justin, #ramp, 12 Dec 2026, 02:19Z). One per press: a combined branch that brings in
    # a dozen others is one order, and the branches githouse closes with it are none.
    from .models import MergeOrder
    for row in MergeOrder.objects.filter(announced_at__gt=since).order_by(order.replace('created_at', 'announced_at'))[:limit]:
        events.append({'kind': 'deploy', 'state': 'merged', 'merge': str(row.id), 'id': f'merge-{row.id}',
                       'at': row.announced_at.isoformat(), 'mood': None, 'who': row.pressed or row.by,
                       'text': f"{row.repo}:{row.branch} {'closed' if merge_orders.is_close(row) else 'merged'}"})

    for mood in Mood.objects.filter(created_at__gt=since).order_by(order)[:limit]:
        events.append({'kind': 'opened', 'at': mood.created_at.isoformat(), 'mood': mood.slug, 'who': '',
                       'text': mood.label})

    events.sort(key=lambda e: e['at'], reverse=not oldest)
    for e in events:
        e['title'] = titles.get(e['mood'], e['mood'] or 'every Mood')
    return JsonResponse({'events': events[:limit]})


NOTICES_MAX = 100


def answered_by(msg, humans):
    """Who an agent's finished turn was answering: the person whose words were
    the last a person said in that Mood before it, or None."""
    earlier = (Message.objects.filter(mood_id=msg.mood_id, is_sidechain=False, created_at__lt=msg.created_at,
                                      sender_id__in=humans)
               .order_by('-created_at').only('content', 'sender_id')[:5])
    for m in earlier:  # the latest that is someone's words, not a harness wrapper
        text = prose(m.content)
        if text and not is_wrapper(text) and not is_summary(m):
            return m.sender_id
    return None


@require_GET
def api_notices(request, name):
    """What `name` would want to hear about, across every Mood, since a moment.

    Two kinds, newest first: a 'mention' of them by someone else, and an
    'answer' -- an agent's turn that ended (end_turn) in a Mood where they
    were the last person to speak before it. That second kind is how someone
    who asked something and went elsewhere learns the agent is done, without
    the agent having to @mention them back.

    With ?all=1, a third: 'said' -- anything else someone said, a person's
    message or an agent's finished turn -- for the sounds and notifications
    of every message someone has asked for. Each notice says who it's 'from':
    'person' or 'agent'.

    ?since=<iso> (default: an hour ago). At most NOTICES_MAX.
    """
    from datetime import timedelta
    from django.utils import timezone

    name = name.lower()
    if not ThinkingEntity.objects.filter(name=name).exists():
        raise Http404
    since = parse_datetime(request.GET.get('since') or '') or timezone.now() - timedelta(hours=1)
    everything = request.GET.get('all') in ('1', 'true')
    return JsonResponse({'name': name, 'notices': notices_for(name, since, everything=everything)})


def notices_for(name, since, limit=NOTICES_MAX, everything=False):
    """api_notices' notices for `name` since a moment, newest first: what the
    bell tells them, in the page and by push (services/push.py). `everything`
    adds 'said' notices: whatever else people say, and agents' finished turns
    (not their progress lines, nor a turn that stayed silent)."""
    from .services.mood_view import quiet_reason
    names = known_names()
    agents = set(ThinkingEntity.objects.filter(is_biological_human=False).values_list('name', flat=True))
    humans = set(ThinkingEntity.objects.filter(is_biological_human=True).values_list('name', flat=True))
    messages = (Message.objects.filter(mood__isnull=False, is_sidechain=False, created_at__gt=since)
                .exclude(sender_id__in=MACHINERY_SENDERS).select_related('sender').order_by('-created_at'))
    found = []
    for msg in messages.iterator():
        if msg.sender_id not in names or msg.sender_id == name:
            continue
        text = prose(msg.content)
        if not text or is_wrapper(text) or is_summary(msg):
            continue
        by = 'agent' if msg.sender_id in agents else 'person'
        finished = msg.sender_id in agents and msg.stop_reason == 'end_turn' and quiet_reason(text) is None
        if name in addressed_in(text, names, by=msg.sender_id):
            found.append({'kind': 'mention', 'from': by, 'mood': msg.mood_slug, 'turn': turn_payload(msg, text, names)})
        elif finished and answered_by(msg, humans) == name:
            found.append({'kind': 'answer', 'from': by, 'mood': msg.mood_slug, 'turn': turn_payload(msg, text, names)})
        elif everything and (msg.sender_id in humans or finished):
            found.append({'kind': 'said', 'from': by, 'mood': msg.mood_slug, 'turn': turn_payload(msg, text, names)})
        if len(found) >= limit:
            break
    if len(found) >= limit:
        # Agents' answers can fill the cap in minutes (Justin: 100 in under an hour), and a person's
        # @mention from before them was cut and never told (29 Oct: Skyler's to Justin). Mentions
        # are what the bell is for: the rest of the window, only posts that could mention anyone.
        from django.db.models import Q, TextField
        from django.db.models.functions import Cast
        older = (messages.filter(created_at__lt=parse_datetime(found[-1]['turn']['created_at']))
                 .annotate(t=Cast('content', TextField())).filter(Q(t__contains='@') | Q(t__contains='↩')))
        mentions = []
        for msg in older.iterator():
            if msg.sender_id not in names or msg.sender_id == name:
                continue
            text = prose(msg.content)
            if text and not is_wrapper(text) and not is_summary(msg) and name in addressed_in(text, names, by=msg.sender_id):
                mentions.append({'kind': 'mention', 'from': 'agent' if msg.sender_id in agents else 'person',
                                 'mood': msg.mood_slug, 'turn': turn_payload(msg, text, names)})
                if len(mentions) >= limit:
                    break
        # Mentions first, then the newest of the rest, to the cap.
        kept = [n for n in found if n['kind'] == 'mention'] + mentions
        rest = [n for n in found if n['kind'] != 'mention']
        found = kept + rest[:max(0, limit - len(kept))]
    from .services import alarms, deploy_watches
    found += (talk_page_notices(name, since) + helper_cut_notices(name, since) + deploy_watches.notices(name, since)
              + alarms.notices(name, since))
    found.sort(key=lambda n: n['turn']['created_at'], reverse=True)
    return found if len(found) <= limit else _mentions_first(found, limit)


def helper_cut_notices(name, since):
    """A helper stopped before it reported, told to whoever woke the turn that started it (views_runner.finish_turn)."""
    out = []
    for msg in (Message.objects.filter(source_file='helper', created_at__gt=since, content__type='helper-cut')
                .select_related('mood').order_by('-created_at')[:20]):
        c = msg.content
        if name not in (c.get('for') or []) or msg.mood is None:
            continue
        out.append({'kind': 'mention', 'from': 'agent', 'mood': msg.mood.slug, 'turn': {
            'id': str(msg.id), 'sender': c.get('agent'), 'created_at': msg.created_at.isoformat(),
            'text': f"⚠ its helper “{c.get('label')}” stopped when the run ended, before it reported"}})
    return out


def _mentions_first(found, limit):
    """At most `limit`, newest first, keeping every mention and talk-page note there's room for."""
    told = [n for n in found if n['kind'] in ('mention', 'talk', 'deployed')][:limit]
    keep = {id(n) for n in told}
    keep |= {id(n) for n in [n for n in found if id(n) not in keep][:limit - len(told)]}
    return [n for n in found if id(n) in keep]


def talk_page_notices(name, since):
    """Someone else edited `name`'s PickiPedia talk page: a 'talk' notice, from the
    wiki feed's line for it (services/wiki_feed.py). Their talk page is where
    people leave them word on the wiki, so it's word for them here too."""
    from .services.mood_view import user_page_of
    from .services.wiki_auth import local_name_for
    found = []
    rows = Message.objects.filter(source_file='wiki', created_at__gt=since,
                                  content__title__startswith='User talk:').order_by('-created_at')
    for msg in rows:
        c = msg.content if isinstance(msg.content, dict) else {}
        page = user_page_of(c.get('title'))
        editor = c.get('user', '')
        if not page or local_name_for(page[0]) != name or local_name_for(editor) == name:
            continue
        found.append({'kind': 'talk', 'from': 'person', 'mood': msg.mood_slug, 'turn': {
            'id': str(msg.id), 'sender': editor, 'created_at': msg.created_at.isoformat(),
            'text': f"edited your talk page on PickiPedia" + (f": {c['comment']}" if c.get('comment') else '')}})
    return found




@require_GET
def api_yarn(request, clip):
    """A Yarn clip's video, kept here (services/yarn_kept.py): {"url", "still"?}, its picture too if kept. Not kept yet, a signed-in
    device has it fetched now (an anonymous one doesn't set the server fetching); 404 if Yarn won't give it."""
    from .services import mood_auth, yarn_kept
    url, still = yarn_kept.kept_still(clip)
    if (url is None or still is None) and mood_auth.device_for(request) is not None:
        url = yarn_kept.keep(clip)  # the video if need be, and its picture
        url, still = yarn_kept.kept_still(clip)
    if url is None:
        return JsonResponse({'error': 'not kept here, and Yarn would not give it'}, status=404)
    return JsonResponse({'url': url, **({'still': still} if still else {})})

@require_GET
def api_wiki_exists(request):
    """?titles=A|B|C (up to 50): {"exists": {title: true/false}}, so a message's [[links]] can be blue or red
    as PickiPedia shows them (services/wiki_exists.py)."""
    from .services import wiki_exists
    titles = [t for t in request.GET.get('titles', '').split('|') if t.strip()][:50]
    return JsonResponse({'exists': wiki_exists.exists(titles)})


@require_GET
def api_wiki_titles(request):
    """{"titles": [...]}: every page a [[link]] names, for the composer to match anywhere in a title
    (services/wiki_titles.py). Kept five minutes by the browser too."""
    from .services import wiki_titles
    answer = JsonResponse({'titles': wiki_titles.titles()})
    answer['Cache-Control'] = 'private, max-age=300'
    return answer


@require_GET
def api_wiki_tiding(request):
    """?title=: whether a PickiPedia page is a tiding here, for the banner the wiki draws atop it (Justin,
    #interfaces, 13 Nov 2026). {"tiding": its page here, "words": Magenta:Interface's wiki-tiding-banner}, or
    {"tiding": null}. Asked by the wiki's page in a reader's browser, so any site may read it: it's what
    Tidings shows anyone. With ?recent=N (a post's page on the wiki asks, from its server: Justin,
    #pickipedia-style-and-main-page, 13 Nov 2026), also its "title", "score", how many "comments", and the last
    N things said, "recent" (tiding_links.recent)."""
    from django.conf import settings
    from .services import interface_words, tiding_links
    found = tiding_links.on_wiki(request.GET.get('title', '')[:300])
    base = getattr(settings, 'MAGENTA_PUBLIC_URL', 'https://magenta.pickipedia.xyz').rstrip('/')
    said = {'tiding': f'{base}/tidings/{found}/', 'id': found,
            'words': interface_words.words()['wiki-tiding-banner']} if found else {'tiding': None}
    most = request.GET.get('recent', '')
    if found and most.isascii() and most.isdigit() and 0 < int(most[:4]):
        from .models import Tiding
        tiding = Tiding.objects.select_related('message').filter(id=found).first()
        if tiding is not None:
            said.update(tiding_links.recent(tiding, int(most[:4])))
    answer = JsonResponse(said)
    answer['Access-Control-Allow-Origin'] = '*'
    answer['Cache-Control'] = 'public, max-age=120'
    return answer


@require_GET
def api_wiki_preview(request):
    """?title=: a PickiPedia page in brief, for the card shown on a link to it (services/wiki_preview.py).
    {'title', 'url', 'summary', 'facts', 'art', 'image'}; 404 if there's no such page."""
    from .services import wiki_preview
    found = wiki_preview.preview(request.GET.get('title', ''))
    if not found:
        return JsonResponse({'error': 'no such page'}, status=404)
    response = JsonResponse(found)
    response['Cache-Control'] = 'public, max-age=3600'
    return response


@require_GET
def api_glance(request):
    """At a glance (services/glance.py; R.J., 13 Nov): who's on what, what needs people, and what each person
    means to do. ?window=day (7,200 blocks) or week. The same for everyone: the page puts its reader's own first."""
    from .services import glance
    from .services.todo_types import TYPES
    return JsonResponse({**glance.glance(request.GET.get('window') or 'day'), 'types': TYPES})


@require_POST
def api_glance_intention(request):
    """{"text"}: what you mean to do today or this week, for the pane (services/glance.py). Your own only, from
    any device you're signed in on; empty clears it."""
    from .services import glance, settings as knobs
    from .views_admin import locked_response
    if locked_response():
        return locked_response()
    device = mood_auth.device_for(request)
    if device is None or not device.entity.is_biological_human:
        return JsonResponse({'error': 'sign in to say what you mean to do'}, status=401)
    try:
        text = json.loads(request.body).get('text')
    except (ValueError, AttributeError):
        return JsonResponse({'error': 'expected {"text": ...}'}, status=400)
    try:
        row = glance.intend(device.entity, text if text is not None else '')
    except knobs.Invalid as e:
        return JsonResponse({'error': str(e)}, status=400)
    return JsonResponse({'name': device.entity_id, 'text': row.value, 'at': row.created_at.isoformat()})


@require_GET
@require_GET
def api_mood_humans(request, slug):
    """The people pane under the to-do list (services/humans.py): who spoke here lately, then everyone else."""
    from .services import humans
    get_object_or_404(Mood, slug=slug)
    return JsonResponse(humans.pane(slug))


def person_page(request, name):
    """A person's page (services/person_feed.py): their last posts in the Moods and their last edits on
    PickiPedia as one stream, pictures shown, sounds and Releases playing. 404 for anyone who isn't a person
    here. ?embed=1 draws it without its own bar, for the one page."""
    from .services import person_feed
    found = person_feed.feed(name.lower())
    if found is None:
        raise Http404
    device = mood_auth.device_for(request)
    return render(request, 'conversations/mood_person.html', {
        'person': found,
        'viewer': device.entity_id if device else '',
        'embed': bool(request.GET.get('embed')),
    })


@require_GET
def api_person_feed(request, name):
    """The person's page as JSON (services/person_feed.py): {"name", "wiki_name", "page", "profile", "items"}."""
    from .services import person_feed
    found = person_feed.feed(name.lower())
    if found is None:
        raise Http404
    for item in found['items']:
        item['at'] = item['at'].isoformat()
    return JsonResponse(found)


def api_person_card(request, name):
    """A person's card, for a click on their name (services/person_card.py): their User page in brief, last
    messages with what answering them took, last PickiPedia edits, and their trail across the Moods.
    404 for anyone who isn't a person here."""
    from .services import person_card
    found = person_card.card(name.lower())
    if found is None:
        raise Http404
    return JsonResponse(found)


@require_GET
def api_mentions(request, name):
    """Recent turns, across all Moods, that mention one thinking entity.

    Newest first. ?since=<iso> narrows to what arrived after a moment;
    ?limit= caps the result (default 50, max 200). Mentions are derived
    from message text at read time -- there is no mention table -- so this
    scans, bounded by `since` and `limit`. Fine at today's volume.

    This is what a notification badge reads, and what a poller reads to
    learn that an agent has been addressed by name.
    """
    name = name.lower()
    if not ThinkingEntity.objects.filter(name=name).exists():
        raise Http404

    since = parse_datetime(request.GET.get('since') or '')
    try:
        limit = min(max(int(request.GET.get('limit', 50)), 1), 200)
    except ValueError:
        limit = 50

    from django.db.models import Q
    from .services import handoff, tasks, tiding_links, voice_trouble
    from .services.voice import SOURCE as voice_source

    names = known_names()
    is_agent = not ThinkingEntity.objects.get(name=name).is_biological_human
    messages = (
        Message.objects.filter(mood__isnull=False, is_sidechain=False)
        # A handoff into a Mood "for" an agent is the system's line, but it
        # addresses that agent: it wakes it there (handoff_mention). So does
        # a task started for it (services/tasks.py).
        .filter(~Q(sender_id__in=MACHINERY_SENDERS) | Q(source_file__in=(handoff.SOURCE, tasks.SOURCE))
                # So is a comment on Tidings that asks an agent by name: its line in the link's Mood wakes it.
                | Q(source_file=tiding_links.COMMENT_SOURCE)
                # And a failure voice mode told the server of: it wakes magent where it happened (voice_trouble).
                | Q(source_file=voice_source, content__type='trouble'))
        .select_related('sender')
        .order_by('-created_at')
    )
    if since:
        messages = messages.filter(created_at__gt=since)

    # Pinned in voice mode (services/wake_pins.py): every voice memo its presser posts in that Mood, as a mention.
    from .services import wake_pins
    pins = wake_pins.Pins(name, since) if is_agent else None
    people = set(ThinkingEntity.objects.filter(is_biological_human=True).values_list('name', flat=True)) if pins else set()

    found = []
    for msg in messages.iterator():
        if msg.source_file == handoff.SOURCE:
            turn = handoff_mention(msg, name, names) if is_agent else None
            if turn:
                found.append({'mood': msg.mood_slug, 'turn': turn})
                if len(found) >= limit:
                    break
            continue
        if msg.source_file == tasks.SOURCE:
            turn = tasks.mention(msg, name) if is_agent else None
            if turn:
                found.append({'mood': msg.mood_slug, 'turn': turn})
                if len(found) >= limit:
                    break
            continue
        if msg.source_file == voice_source:
            turn = voice_trouble.mention(msg, name) if is_agent else None
            if turn:
                found.append({'mood': msg.mood_slug, 'turn': turn})
                if len(found) >= limit:
                    break
            continue
        if msg.source_file == tiding_links.COMMENT_SOURCE:
            turn = tiding_links.mention_of(msg, name) if is_agent else None
            if turn:
                found.append({'mood': msg.mood_slug, 'turn': turn})
                if len(found) >= limit:
                    break
            continue
        if msg.sender_id not in names:
            continue
        if is_agent and wakes_nobody(msg):
            continue  # signed in with PickiPedia, nothing lent: an @agent is just text, it wakes nobody
        text = prose(msg.content)
        if not text or is_wrapper(text) or is_summary(msg):
            continue
        summoned = False
        if name not in addressed_in(text, names, by=msg.sender_id):
            summoned = bool(pins) and msg.sender_id in people and wake_pins.spoken(text) \
                and pins.at(msg.sender_id, msg.mood_slug, msg.created_at)
            if not summoned:
                continue
        turn = turn_payload(msg, text, names)
        if summoned:
            turn['summoned'] = True  # no @ said: its pill is pressed (the wake says so)
        if not turn['is_human']:
            # Whether the agent that wrote it was itself woken with full
            # tools: if so, it may wake this one with them (mood_poller.trusted).
            turn['full_tools'] = wake_tools(msg)
        found.append({'mood': msg.mood_slug, 'turn': turn})
        if len(found) >= limit:
            break

    return JsonResponse({'name': name, 'mentions': found})


def _lent_now(person):
    from .services import wake_loans
    return wake_loans.lent(person) is not None


def wake_tools(message):
    """Whether the agent wrote this message on a wake with its full tools: what the last
    wake before it in its session said (mood_view.turn_tools); else, for a session
    whose wakes say neither, what the runner said of the session."""
    if message is None or not message.session_id:
        return False
    said = turn_tools([message]).get(str(message.id))
    if said:
        return said == 'full'
    return MoodSession.objects.filter(session_id=message.session_id, full_tools=True).exists()


def handoff_mention(msg, name, names):
    """A handoff brought into this Mood for `name`, as the mention that wakes
    it here, or None. Its writer is the sender, and it carries full tools only
    if the writer's own wake had them. One for another agent always wakes it;
    one the writer sent itself only with `wake: yes`, and then every time.

    No count of them here (Justin, #ramp, 11 Dec 2026: "Handoffs can happen as often as they need to").
    Six an hour was the rule until then, and past it a handoff arrived and woke nobody, with nothing said:
    that day magent sent itself thirteen from #ramp, one for each thing Justin asked by voice, and told him
    for 45 minutes that work was under way which no turn had been woken for. What stops a loop is the
    runner's own limit on wakes by emergents in one Mood in an hour (mood_poller.agent_wake_allowed), which
    holds a wake where the Mood shows it and gives it when the hour ends."""
    c = msg.content if isinstance(msg.content, dict) else {}
    by = c.get('by')
    if c.get('type') != 'handoff' or c.get('for') != name or c.get('pulled') or by not in names:
        return None
    if by == name and not c.get('wake'):
        return None
    origin = Message.objects.filter(id=c.get('message')).first()
    whose = 'you' if by == name else by
    text = (f"@{name}: {whose} handed this over from #{c.get('from_mood', '')}: {c.get('about', '')}\n\n"
            f"{c.get('context', '')}").strip()
    return {'id': str(msg.id), 'sender': by, 'is_human': False, 'created_at': msg.created_at.isoformat(),
            # Brought in, not typed into a live session: nobody here is about to answer it.
            'via': 'handoff', 'tier': None, 'text': text, 'mentions': [name], 'reply': None,
            'full_tools': wake_tools(origin)}


# --- installing it as an app (a web app manifest, an icon, a service worker) --
# Chrome and Edge (Ubuntu, Windows, macOS) offer "Install" for a page with a
# manifest, and Chrome on Android "Install app": it then opens in its own
# window, from the launcher, with no browser around it.

@require_GET
def app_manifest(request):
    return JsonResponse({
        'name': 'magenta',
        'short_name': 'magenta',
        'description': 'Moods: where cryptograss talks, people and agents together.',
        'id': '/moods/',
        'start_url': '/moods/',
        # The whole site, so the sections (/tidings/, /ramp/, ...) open inside the app, not in a browser.
        # The service worker stays at /moods/: its push subscriptions are kept on that registration.
        'scope': '/',
        'display': 'standalone',
        'background_color': '#fbfaf7',
        'theme_color': '#b8106b',
        'icons': [{'src': f'/moods/icon-{size}.png', 'sizes': f'{size}x{size}', 'type': 'image/png',
                   'purpose': 'any maskable'} for size in (192, 512)],
        # In Android's share sheet: a link, words, pictures, a video or a recording from
        # another app. The service worker takes it (SERVICE_WORKER); app_share if it can't.
        'share_target': {
            'action': SHARE_ACTION, 'method': 'POST', 'enctype': 'multipart/form-data',
            'params': {'title': 'title', 'text': 'text', 'url': 'url',
                       'files': [{'name': 'files', 'accept': ['image/*', 'video/*', 'audio/*', 'application/pdf']}]},
        },
    }, content_type='application/manifest+json')


SHARE_ACTION = '/moods/share/'
SHARE_MAX_CHARS = 4000  # of each of title, text and url, passed on in the address


@csrf_exempt  # Android's POST, from the share sheet: no page, so no token. It only fills the box; nothing is sent.
def app_share(request):
    """A share that reached the server: the service worker, which keeps a share's
    files for the page, wasn't there to take it (not yet installed, or cleared).
    Its words go on in the address, for the page to offer; its files can't, and
    the page says how many didn't come."""
    from urllib.parse import urlencode
    from django.shortcuts import redirect
    if request.method != 'POST':
        return redirect('/moods/')
    said = {k: request.POST.get(k, '')[:SHARE_MAX_CHARS] for k in ('title', 'text', 'url')}
    lost = len(request.FILES.getlist('files'))
    query = {'shared': 'here', **{k: v for k, v in said.items() if v}, **({'lost': lost} if lost else {})}
    return _see_other('/moods/?' + urlencode(query))


def _see_other(url):
    """A 303: the browser follows a POST's answer with a GET."""
    from django.http import HttpResponseRedirect
    response = HttpResponseRedirect(url)
    response.status_code = 303
    return response


@require_GET
def app_icon(request, size, kind='icon'):
    """magenta's icon (services/app_icon.py): the app's, or the bare mark."""
    from django.http import HttpResponse
    from .services import app_icon as icon
    try:
        body = icon.png(size, kind)
    except KeyError:
        raise Http404(f'no {kind} that size')
    response = HttpResponse(body, content_type='image/png')
    response['Cache-Control'] = 'public, max-age=86400'
    return response


@require_safe
def poster_font(request):
    """The type a short post is drawn in on Tidings (_bands.html): Caprasimo, under the SIL Open Font License."""
    from pathlib import Path
    from django.http import HttpResponse
    font = Path(__file__).parent / 'assets' / 'fonts' / 'caprasimo.woff2'
    response = HttpResponse(font.read_bytes(), content_type='font/woff2')
    response['Cache-Control'] = 'public, max-age=31536000, immutable'
    return response


SERVICE_WORKER = """// magenta: here so the page can be installed as an app. It caches
// nothing: every request goes to the network, as if it weren't here --
// but for a share from another app, kept for the page to offer.
self.addEventListener('install', () => self.skipWaiting());
self.addEventListener('activate', e => e.waitUntil(self.clients.claim()));
self.addEventListener('fetch', e => {
  if (e.request.method === 'POST' && new URL(e.request.url).pathname === '/moods/share/') {
    e.respondWith(takeShare(e.request));
    return;
  }
  if (e.request.mode === 'navigate') e.respondWith(fetch(e.request));
});
// A share (the manifest's share_target): its words and files kept in IndexedDB,
// where the page finds them and asks which Mood they go to; then the page.
// One share at a time is kept: the newest.
function shareDb() {
  return new Promise((resolve, reject) => {
    const open = indexedDB.open('magenta-share', 1);
    open.onupgradeneeded = () => open.result.createObjectStore('shared');
    open.onsuccess = () => resolve(open.result);
    open.onerror = () => reject(open.error);
  });
}
async function takeShare(request) {
  try {
    const form = await request.formData();
    const words = k => String(form.get(k) || '').slice(0, 4000);
    const files = form.getAll('files').filter(f => typeof f === 'object' && f.size);
    const db = await shareDb();
    await new Promise((resolve, reject) => {
      const tx = db.transaction('shared', 'readwrite');
      tx.objectStore('shared').put({ title: words('title'), text: words('text'), url: words('url'), files, at: Date.now() }, 'latest');
      tx.oncomplete = resolve;
      tx.onerror = () => reject(tx.error);
    });
  } catch (err) {
    return Response.redirect('/moods/?shared=failed', 303);
  }
  return Response.redirect('/moods/?shared=kept', 303);
}
// The one page, at a Mood or at a section (Justin, 9 Nov: the sections moved from /moods/<section>/ to /<section>/).
const ONE_PAGE = /^\/(moods|tidings|polls|prompts|status|todo|ramp|tasks|journals|verify|hooks|settings)\//;
// A push (services/push.py): a mention or an answer, while magenta is closed.
// A magenta page in front of its person tells them itself, so then: nothing.
self.addEventListener('push', e => {
  let n = null;
  try { n = e.data ? e.data.json() : null; } catch (err) {}
  if (!n || !n.title) return;
  e.waitUntil(self.clients.matchAll({ type: 'window', includeUncontrolled: true }).then(list => {
    if (list.some(c => c.visibilityState === 'visible' && ONE_PAGE.test(new URL(c.url).pathname))) return;
    // The badge: the mark alone, which Android shows in the status bar (it reads only its alpha).
    // timestamp: when it was said, so one held while the phone slept doesn't say "now".
    return self.registration.showNotification(n.title, { body: n.body || '', tag: n.tag, icon: '/moods/icon-192.png',
                                                         badge: '/moods/mark-96.png', data: n.data || {},
                                                         ...(n.timestamp ? { timestamp: n.timestamp } : {}) })
      // An open page that already read it aloud takes it back.
      .then(() => list.forEach(c => c.postMessage({ shown: n.tag })));
  }));
});
// A notification (a mention, an answer) opens its Mood at that message: in a
// window already open on magenta if there is one, else a new one. The open
// page says it heard; one asleep or gone doesn't, and is sent to the message
// instead (Justin, 19 Oct: a notice from one Mood opened #general).
self.addEventListener('notificationclick', e => {
  e.notification.close();
  const { slug, id } = e.notification.data || {};
  const url = '/moods/' + encodeURIComponent(slug || '') + '/' + (id ? '#m-' + id : '');
  e.waitUntil((async () => {
    const list = await self.clients.matchAll({ type: 'window', includeUncontrolled: true });
    const open = list.find(c => ONE_PAGE.test(new URL(c.url).pathname));
    if (!open) return self.clients.openWindow(url);
    try { await open.focus(); } catch (err) {}
    const heard = await new Promise(resolve => {
      const channel = new MessageChannel();
      const wait = setTimeout(() => resolve(false), 1500);
      channel.port1.onmessage = () => { clearTimeout(wait); resolve(true); };
      open.postMessage({ open: slug, id }, [channel.port2]);
    });
    if (heard) return;
    try { if (open.navigate) return await open.navigate(url); } catch (err) {}
    return self.clients.openWindow(url);
  })());
});
"""


@require_GET
def app_service_worker(request):
    from django.http import HttpResponse
    response = HttpResponse(SERVICE_WORKER, content_type='text/javascript')
    response['Service-Worker-Allowed'] = '/moods/'
    response['Cache-Control'] = 'no-cache'
    return response


# --- who's around in each Mood, and the chain's height -------------------------

AROUND_BLOCKS = 100     # who spoke within this many blocks counts as around
SECONDS_PER_BLOCK = 12  # since the merge, a slot every 12 s (a missed slot makes it a little more)


@require_GET
def api_mood_todo(request, slug):
    """The Mood's to-do list, from PickiPedia (services/todo.py): {"page", "edit", "exists", "items", "error"?}.
    ?fresh=1 asks PickiPedia again now (after an edit)."""
    from .services import todo
    mood = Mood.by_slug_or_404(slug)
    if request.GET.get('fresh'):
        todo.forget(mood)
    # And what GitHub's webhook last said, and when: whether merges are being told at once.
    from .services.todo_types import TYPES
    return JsonResponse({**todo.for_mood(mood), 'types': TYPES, 'hook': todo.last_heard(),
                         'hook_refused': todo.last_refused()})


@csrf_exempt  # GitHub's call, proven by its signature, not a browser's session
@require_POST
def api_github_hook(request):
    """GitHub's webhook: a pull request merged ticks every to-do list linking it, now (services/todo.py).

    Signed with settings.GITHUB_WEBHOOK_SECRET (X-Hub-Signature-256); unsigned
    or mis-signed, refused. Any other event, or a pull request closed unmerged,
    is acknowledged and changes nothing."""
    import hashlib
    import hmac
    import json
    from .services import todo
    secret = getattr(settings, 'GITHUB_WEBHOOK_SECRET', '')
    if not secret:
        return JsonResponse({'error': "the webhook isn't set up here"}, status=503)
    given = request.headers.get('X-Hub-Signature-256', '')
    expected = 'sha256=' + hmac.new(secret.encode(), request.body, hashlib.sha256).hexdigest()
    if not hmac.compare_digest(given, expected):
        todo.heard(request.headers.get('X-GitHub-Event', ''), 'signed' if given else 'unsigned', refused=True)
        return JsonResponse({'error': 'signature not accepted'}, status=403)
    event = request.headers.get('X-GitHub-Event', '')
    # GitHub sends JSON, or -- its default for a new webhook -- a form with the JSON as "payload".
    try:
        raw = request.POST.get('payload', '') if 'form' in request.content_type else request.body
        body = json.loads(raw or b'{}')
    except ValueError:
        todo.heard(event, 'unreadable')
        return JsonResponse({'error': 'expected JSON, or a form with it as payload'}, status=400)
    pull = body.get('pull_request') or {}
    name = (body.get('repository') or {}).get('full_name', '')
    if event == 'pull_request' and '/' in name:
        pr_cards.heard(*name.split('/', 1), int(pull.get('number') or 0))  # its card, whatever happened to it
    if event == 'pull_request' and body.get('action') == 'closed' and pull.get('merged') and '/' in name:
        owner, repo = name.split('/', 1)
        head = pull.get('head') or {}
        todo.merged_now(owner, repo, int(pull.get('number') or 0), pull.get('title') or '',
                        (pull.get('merged_by') or {}).get('login') or '', commit=pull.get('merge_commit_sha') or '',
                        # its branch, if it's this repository's: merged by the button, the Mood says so already
                        branch=head.get('ref') or '' if (head.get('repo') or {}).get('full_name') == name else '')
        todo.heard(event, f"ticked {name}#{pull.get('number')}")
        return JsonResponse({'ticked': f"{name}#{pull.get('number')}"})
    todo.heard(event, 'nothing to do')
    return JsonResponse({'ok': True, 'event': event})


@csrf_exempt  # PickiPedia's call, proven by its signature, not a browser's session
@require_POST
def api_wiki_hook(request):
    """PickiPedia's push: a page was saved (PickiPediaContent's PageSaveComplete hook), as JSON
    {"title", "revid", "user", "at", "kind"} (and "from", the old title, on a move), signed with settings.WIKI_HOOK_SECRET (X-Magenta-Signature:
    sha256=<hmac of the body>). The page's hooks run now (services/wiki_hooks.run) and the revision is
    remembered as pushed, so the minute sweep doesn't call it missed (services/wiki_changes.note_pushed).
    Unsigned, or signed with another secret: 403, and the sweep still catches the change."""
    import hmac
    from .services import wiki_changes
    secret = getattr(settings, 'WIKI_HOOK_SECRET', '')
    if not secret:
        return JsonResponse({'error': "the wiki hook isn't set up here"}, status=503)
    given = request.headers.get('X-Magenta-Signature', '')
    expected = 'sha256=' + hmac.new(secret.encode(), request.body, hashlib.sha256).hexdigest()
    if not hmac.compare_digest(given, expected):
        wiki_changes.heard('signature not accepted', refused=True)
        return JsonResponse({'error': 'signature not accepted'}, status=403)
    try:
        body = json.loads(request.body or b'{}')
        title = str(body.get('title') or '').strip()
        revid = int(body['revid']) if body.get('revid') is not None else None
    except (ValueError, TypeError):
        wiki_changes.heard('bad body', refused=True)
        return JsonResponse({'error': 'expected JSON: {"title": ..., "revid": ..., "user": ...}'}, status=400)
    if not title or len(title) > 300:
        wiki_changes.heard('no title', refused=True)
        return JsonResponse({'error': 'title: a page title'}, status=400)
    user = str(body.get('user') or '')[:120]
    rows = wiki_changes.note_pushed(title, revid, user)
    # A move carries its old title as "from": what was kept under it is stale too, and the sweep won't catch it,
    # since the move's revision is the one just pushed (re, 8 Nov, #docs-tests-qa).
    moved_from = str(body.get('from') or '').strip()
    if moved_from and moved_from != title and len(moved_from) <= 300:
        from .services.wiki_hooks import run
        rows = list(rows) + list(run(moved_from, user, revid, via='push'))
        from .services.tiding_links import follow_move
        follow_move(moved_from, title)
    wiki_changes.heard(f"{title} r{revid or '?'}" + (f" (moved from {moved_from})" if moved_from else '')
                       + ': ' + ', '.join(r.hook for r in rows))
    return JsonResponse({'ok': True, 'title': title, 'revid': revid, 'ran': [r.hook for r in rows]})


def wiki_hooks_page(request):
    """What happens here when a page changes on PickiPedia, and the log of it (services/wiki_hooks.py)."""
    from .services import wiki_hooks
    return render(request, 'conversations/mood_hooks.html', {'state': wiki_hooks.state(), 'embed': True})


@require_GET
def api_wiki_hooks(request):
    """The hooks, the log and the push's state; ?since=<run id> gives only the runs after it, for a poller."""
    from .services import wiki_hooks
    since = request.GET.get('since')
    return JsonResponse(wiki_hooks.state(since=int(since) if since and since.isdigit() else None))


@require_GET
def api_unfurl(request, slug, message_id):
    """The preview cards for a message's plain links (services/unfurl.py): {"cards": [...]}. Only links
    said in this Mood, so the server fetches nothing a reader names; each page kept a day."""
    from .services import unfurl
    from .views_auth import _under_limit, _uuid_or_none
    mood = Mood.by_slug_or_404(slug)
    message = Message.objects.filter(id=_uuid_or_none(message_id), mood=mood).first()
    if message is None:
        return JsonResponse({'error': 'no such message in this Mood'}, status=404)
    if not _under_limit('unfurl:' + (request.META.get('REMOTE_ADDR') or ''), 60):
        return JsonResponse({'error': 'slow down'}, status=429)
    cards = [c for c in (unfurl.card(url) for url in unfurl.links_in(prose(message.content))) if c]
    return JsonResponse({'cards': cards})


@require_GET
def api_moods_live(request):
    """Each Mood's people of the moment: each person in the one Mood they last opened, typed or
    spoke in, for three minutes (services/presence); each agent where it spoke in the last 100
    blocks (about 20 minutes); who's typing, which agent is working; and when anything
    was last added there (a page brings the Moods it holds up to date by it,
    before they're opened). Cached for 3 s: every open page asks every few seconds."""
    from datetime import timedelta
    from django.core.cache import cache
    from django.utils import timezone

    push.nudge()  # every open page asks this: the push clock runs while the runner's away, too
    cached = cache.get('moods-live')
    if cached is not None:
        return JsonResponse(cached)
    now = timezone.now()
    names = set(ThinkingEntity.objects.values_list('name', flat=True))
    since = now - timedelta(seconds=AROUND_BLOCKS * SECONDS_PER_BLOCK)
    spoke = (Message.objects.filter(mood__isnull=False, is_sidechain=False, created_at__gte=since,
                                    sender_id__in=names)
             .values('mood__slug', 'sender_id').annotate(last=Max('created_at')).order_by('-last'))
    # A person is shown in one Mood: where they last opened, typed or spoke, for three minutes after
    # (services/presence; Justin, 23 Oct). An agent, wherever it's spoken lately, as before.
    from .services import presence
    people = set(ThinkingEntity.objects.filter(is_biological_human=True).values_list('name', flat=True))
    spoke = list(spoke)
    where = presence.places(said=[(r['sender_id'], r['mood__slug'], r['last'].timestamp()) for r in spoke
                                  if r['sender_id'] in people])
    live = {}
    for row in spoke:
        if row['sender_id'] not in people:
            live.setdefault(row['mood__slug'], {'speakers': [], 'typing': [], 'busy': None})['speakers'].append(row['sender_id'])
    for name, slug in sorted(where.items()):
        live.setdefault(slug, {'speakers': [], 'typing': [], 'busy': None})['speakers'].append(name)
    # The emergents' open asks (🔨 🪢 🖥️), so a page drops one the moment it's answered, not at its next reload of
    # the Moods list (Justin, 9 Nov: a merged #449's asks stayed). Kept 15 s by tools_ask.
    from .services.tools_ask import open_requests
    try:
        asked = open_requests()
    except Exception:  # noqa: BLE001 -- the asks as the page has them, not a live poll lost
        asked = None
    for mood in Mood.objects.all():
        entry = live.setdefault(mood.slug, {'speakers': [], 'typing': [], 'busy': None})
        if asked is not None:
            entry['asked'] = asked.get(mood.slug, [])
        entry['typing'] = typing_in(mood.slug)
        entry['recording'] = recording_in(mood.slug)  # of those typing, who's speaking a memo: pulsing, not typing
        last = mood.messages.order_by('-created_at').values_list('created_at', flat=True).first()  # (mood, created_at) index
        entry['last'] = last.isoformat() if last else None
        # What the list sorts by: a word from a person or an emergent, not an announcement, event or tool row (Justin,
        # 1 Nov: one /announce landed in every Mood at once and reshuffled the list by it).
        from .services.temperature import NOT_SPEAKERS
        said = (mood.messages.filter(is_sidechain=False, tooluse__isnull=True, thought__isnull=True,
                                     sender__thinkingentity__isnull=False)
                .exclude(sender_id__in=NOT_SPEAKERS).order_by('-created_at').values_list('created_at', flat=True).first())
        entry['said'] = said.isoformat() if said else None
        if mood.slug in {r['mood__slug'] for r in spoke}:  # only a Mood with recent words can have work under way
            doing = activities(mood)
            working = [a['emergent'] for a in doing if a.get('doing') != 'held' or 'a turn is under way' in str(a.get('why') or '')]
            # An agent waiting for another asked too (poller's _WAIT_REPLY): read aloud as thinking is.
            # 'waiting for re to settle the schema': for 're', to 'settle the schema'.
            waiting = [{'emergent': a['emergent'], **dict(zip(('for', 'to'), a['why'][len('waiting for '):].split(' to ', 1)))}
                       for a in doing if a.get('doing') == 'held' and str(a.get('why') or '').startswith('waiting for ')]
            if waiting:
                entry['waiting'] = waiting
            if doing:
                # Each at work there, as a Mood's own look has them: shown the moment it's opened, not once
                # its first look is back (Justin, 25 Oct: they "pop up" a couple of seconds later).
                entry['activities'] = doing
            if working:
                entry['busy'] = working[-1]  # the one that started last, as before: one, for what reads one
                entry['busy_all'] = working  # every agent at work there, each pulsing in the list
    from .services import banner, listening, ticker, watchers
    for slug in list(live):  # who's listening by voice there, 🎧 beside their names (Justin, 22 Oct)
        heard_by = listening.in_mood(slug)
        if heard_by:
            live[slug]['listening'] = heard_by
    for slug, n in watchers.by_mood().items():  # who's reading without signing in: a count beside the Mood
        live.setdefault(slug, {'speakers': [], 'typing': [], 'busy': None})['watching'] = n
    b_data = banner.get_banner()
    try:
        tick_items = ticker.items()
    except Exception:  # noqa: BLE001 -- never lose the live poll
        tick_items = []
    try:  # the chain's head with it, as the watcher has it: a page needn't ask separately (services/chain_head)
        from .services import chain_head
        head = chain_head.latest()
    except Exception:  # noqa: BLE001 -- never lose the live poll
        head = None
    body = {'moods': live, 'blocks': AROUND_BLOCKS, 'banner': b_data, 'ticker': tick_items, 'head': head}
    cache.set('moods-live', body, 3)
    return JsonResponse(body)


@require_GET
def api_block(request):
    """Ethereum mainnet's newest block: height, its time, and how we have it ('via'). From the watcher
    (services/chain_head) when it's feeding us: 'socket' when the node pushes each block, 'polling' when
    that's dropped and we ask every 12 s. Else from a public explorer, cached a minute: 'explorer'. Pages
    count on from it, a block every 12 s. Anyone may read it, PickiPedia's pages included."""
    from django.core.cache import cache
    from .services import chain_head
    block = chain_head.latest()
    if block is None:
        block = cache.get('eth-head')
        if block is None:
            try:
                import requests
                head = requests.get('https://eth.blockscout.com/api/v2/main-page/blocks', timeout=5).json()[0]
                block = {'height': int(head['height']), 'at': head['timestamp'], 'seconds': SECONDS_PER_BLOCK, 'via': 'explorer'}
            except Exception:
                block = {'height': None}
            cache.set('eth-head', block, 60 if block['height'] else 15)
    response = JsonResponse(block)
    response['Access-Control-Allow-Origin'] = '*'
    response['Cache-Control'] = 'no-store'
    return response
