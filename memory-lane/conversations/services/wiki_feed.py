"""PickiPedia's recent changes, as lines in a Mood's thread (#general by default).

No scheduler: the runner asks for the pulse every second, so the pulse (and
a feed Mood's own page) nudge this at most once a minute, and the wiki is
asked in the background. Each new change becomes a system row, shown as an
event line -- "✎ SkymanJenkins edited [[Page]] (+120) · 'why'" -- never a
turn, so it wakes no agent and makes no Mood look busy. Bots' edits are
left out. The first look takes only the latest few, not the wiki's history.

A Mood's own to-do list (VersionControl:Todo/<slug>, or Cryptograss:Moods/<slug>/todo before it moved; services/todo.py)
is that Mood's business: an edit to it is shown there, under the name the
Mood has now or one it had, and not in the feed Moods. On PickiPedia's own
Special:RecentChanges it shows as any edit does.

A new release is the exception to leaving bots out (refresh_releases): its
Release: page is made by a bot (Blue Railroad Imports) once delivery-kid has
pinned it, and each one is news -- "until such time as it gets too loud"
(Justin, 2026-10-09). It gets a line of its own, with its player.

It got too loud on 19 Dec: Vowel Sounds, archived from Bandcamp, made 21 lines in
#general -- the record, its ten tracks, and each track's /Metadata page (Justin:
"Every time we discover a new record, it seems like it's going to scroll 2.5ish
pages of #general. So we don't want that."). A record is one line now. A track
of a record (its page names a parent_release) says nothing of its own, and
neither does a page whose title has a '/' after Release: -- a release's
/Metadata, or an archive.org recording's page, which names no cid to play
(blu's ask), as Tidings' release_scan already leaves them out. A track
delivered on its own still has its line.

On 2 Jan, eight tracks of 23 Dec came up as new: a track leaves no line, only a mark in the cache, and with those
marks gone they were read again while the wiki was restarting, so nothing said they were tracks. A page that can't
be read is asked for again at the next look, and one made over a day ago (RELEASE_LATE) is never new.

A picture uploaded to the wiki is a change too, though the wiki logs it rather than editing a page (Justin,
27 Oct: Aunt Rhonda's upload never showed): its line has a small thumbnail of it.
"""

import re
import threading
import time
import uuid

from django.conf import settings
from django.core.cache import cache

SOURCE = 'wiki'
RELEASE_SOURCE = 'release'
RELEASE_NS = 3004         # PickiPedia's Release: namespace
RELEASE_FRESH = 3 * 3600  # seconds: on the first look, a release this new is still news
RELEASE_LATE = 24 * 3600  # seconds: on any later look, one made longer ago than this is no news
EVERY = 60          # seconds between looks at the wiki
FIRST_LOOK = 3      # changes taken the first time, before there's anything to go on from
LIMIT = 25          # changes asked for per look
# New Release: pages asked for per look. A record comes as one page, then a page and a /Metadata page for each
# track, about 20 a minute (Vowel Sounds: 21 in 95 seconds): the record's page, the first made and the one shown,
# must not fall out of a look that the rest fill.
RELEASE_LIMIT = 200
THUMB = 120         # px: an uploaded picture's thumbnail, as the wiki makes it
_TODO = re.compile(r'^(?:VersionControl:Todo/([^/]+)|Cryptograss:Moods/([^/]+)/todo)$', re.I)


def feed_moods():
    return list(getattr(settings, 'WIKI_FEED_MOODS', ['general']))


def home_of(title):
    """For a Mood's to-do page, the slug of that Mood ('' if no Mood has that name, now or before); else None."""
    found = _TODO.match((title or '').replace('_', ' '))
    if not found:
        return None
    from .links import mood_names
    return mood_names().get((found.group(1) or found.group(2)).lower(), '')


def where(change, feeds):
    """The Moods (slugs) a change is shown in: its own Mood for a to-do list, else the feed Moods."""
    home = home_of(change.get('title'))
    return list(feeds) if home is None else ([home] if home else [])


def nudge(http=None, wait=False):
    """Look at the wiki if it's been a minute: in the background, unless `wait`."""
    if not feed_moods() or not cache.add('wiki-feed:lock', 1, EVERY):
        return False
    if wait:
        refresh(http)
        refresh_releases(http)
    else:
        threading.Thread(target=_refresh_and_close, args=(http,), daemon=True).start()
    return True


def _refresh_and_close(http):
    from django.db import connection
    try:
        for look in (refresh, refresh_releases):
            try:
                look(http)
            except Exception:
                pass  # the wiki or the network: next minute
    finally:
        connection.close()


def changes(http=None):
    """The wiki's newest changes by people, oldest first: edits, new pages and uploads (an upload is a log
    entry; the rest of the log -- sign-ups, moves, rights -- isn't news here). An upload has its thumbnail."""
    import requests
    from conversations.services.mood_view import pickipedia_url
    http = http or requests
    answer = http.get(f'{pickipedia_url()}/api.php', timeout=8, headers={'User-Agent': 'memory-lane (magenta)'},
                      params={'action': 'query', 'list': 'recentchanges', 'rcshow': '!bot', 'rctype': 'edit|new|log',
                              'rcprop': 'title|ids|sizes|user|comment|timestamp|loginfo', 'rclimit': LIMIT,
                              'format': 'json'})
    found = [c for c in answer.json()['query']['recentchanges']
             if c.get('type') != 'log' or c.get('logtype') == 'upload']
    uploads = [c for c in found if c.get('type') == 'log']
    for c in uploads:
        c['type'] = 'upload'
    if uploads:
        try:
            thumbs = thumbnails([c['title'] for c in uploads], http)
        except Exception:
            thumbs = {}
        for c in uploads:
            c['thumb'] = thumbs.get(c['title'], '')
    return list(reversed(found))


def thumbnails(titles, http):
    """{File: title: its thumbnail's URL, THUMB px wide}, as the wiki makes them."""
    from conversations.services.mood_view import pickipedia_url
    answer = http.get(f'{pickipedia_url()}/api.php', timeout=8, headers={'User-Agent': 'memory-lane (magenta)'},
                      params={'action': 'query', 'titles': '|'.join(sorted(set(titles))[:50]), 'prop': 'imageinfo',
                              'iiprop': 'url', 'iiurlwidth': THUMB, 'format': 'json', 'formatversion': 2})
    out = {}
    for page in (answer.json().get('query') or {}).get('pages') or []:
        info = (page.get('imageinfo') or [{}])[0]
        if info.get('thumburl') or info.get('url'):
            out[page.get('title', '')] = info.get('thumburl') or info.get('url')
    return out


def refresh(http=None):
    """Add what's new on the wiki to each feed Mood; how many lines were added."""
    from conversations.models import ConversationParticipant, Message, Mood
    feeds = feed_moods()
    if not Mood.objects.filter(slug__in=feeds).exists():
        return 0
    found = changes(http)
    routed = {}
    for change in found:
        for slug in where(change, feeds):
            routed.setdefault(slug, []).append(change)
    system, _ = ConversationParticipant.objects.get_or_create(name='system', defaults={'participant_type': 'system'})
    added = 0
    for mood in Mood.objects.filter(slug__in=list(routed)):
        mine = routed[mood.slug]
        shown = set(Message.objects.filter(mood=mood, source_file=SOURCE).order_by('-created_at')
                    .values_list('content__rcid', flat=True)[:500])
        shown.discard(None)
        # Only what's newer than the newest line here (rcids only grow): an
        # older change it never showed stays history, not news.
        fresh = [c for c in mine if c.get('rcid', 0) > max(shown)] if shown else mine[-FIRST_LOOK:]
        for change in fresh:
            if not cache.add(f"wiki-feed:{mood.slug}:{change['rcid']}", 1, 7 * 86400):
                continue  # another worker took it just now
            Message.objects.create(
                id=uuid.uuid4(), sender=system, mood=mood, source_file=SOURCE, timestamp=int(time.time() * 1000),
                content={'type': 'wiki', 'rcid': change['rcid'], 'kind': change.get('type', 'edit'),
                         'title': change.get('title', ''), 'user': change.get('user', ''),
                         'comment': (change.get('comment') or '')[:300], 'revid': change.get('revid'),
                         'delta': (change.get('newlen') or 0) - (change.get('oldlen') or 0),
                         'at': change.get('timestamp', ''),
                         **({'thumb': change['thumb']} if change.get('thumb') else {})})
            added += 1
            if home_of(change.get('title')):  # its to-do list changed: open pages ask for it again now
                from .todo import forget
                forget(mood)
    return added


def a_release(title):
    """Is this the page of a release (Release:<cid>), not one under it (its /Metadata) or an archive.org recording's
    (Release:Archive.org/<item>/<file>)? A cid has no '/' in it."""
    head, _, rest = (title or '').partition(':')
    return head == 'Release' and bool(rest) and '/' not in rest


def new_releases(http=None):
    """Release: pages made lately (by anyone, the bot included), oldest first: a release's own page only."""
    import requests
    from conversations.services.mood_view import pickipedia_url
    http = http or requests
    answer = http.get(f'{pickipedia_url()}/api.php', timeout=8, headers={'User-Agent': 'memory-lane (magenta)'},
                      params={'action': 'query', 'list': 'recentchanges', 'rcnamespace': RELEASE_NS, 'rctype': 'new',
                              'rcprop': 'title|ids|user|timestamp', 'rclimit': RELEASE_LIMIT, 'format': 'json'})
    found = answer.json()['query']['recentchanges']
    return [c for c in reversed(found) if a_release(c.get('title'))]


def release_card(title, http=None):
    """{'title', 'by', 'kind', 'part'} from a Release page's YAML (its uploader's wiki name, without 'wiki:'; part:
    the record it's a track of, its parent_release). None when the wiki doesn't give the page, so it's asked for
    again; {} when the page is there and isn't YAML, and the line still says a release was made."""
    import requests
    import yaml
    from conversations.services.mood_view import pickipedia_url
    http = http or requests
    try:
        answer = http.get(f'{pickipedia_url()}/index.php', params={'title': title, 'action': 'raw'}, timeout=8,
                          headers={'User-Agent': 'memory-lane (magenta)'})
        answer.raise_for_status()
    except Exception:
        return None
    try:
        data = yaml.safe_load(answer.text)
    except yaml.YAMLError:
        return {}
    if not isinstance(data, dict):
        return {}
    by = str(data.get('uploaded_by') or '')
    return {'title': str(data.get('title') or '').strip()[:200], 'by': by.removeprefix('wiki:')[:80],
            'kind': str(data.get('release_type') or '')[:40], 'part': str(data.get('parent_release') or '')[:100]}


def refresh_releases(http=None):
    """Put each new release in the feed Moods, once; how many lines were added."""
    from datetime import datetime, timezone
    from conversations.models import ConversationParticipant, Message, Mood
    moods = list(Mood.objects.filter(slug__in=feed_moods()))
    if not moods:
        return 0
    found = new_releases(http)
    if not found:
        return 0
    system, _ = ConversationParticipant.objects.get_or_create(name='system', defaults={'participant_type': 'system'})
    now = datetime.now(timezone.utc)

    def recent(change, within):
        try:
            when = datetime.fromisoformat(change['timestamp'].replace('Z', '+00:00'))
        except (KeyError, ValueError):
            return False
        return (now - when).total_seconds() < within

    cards, added = {}, 0
    for mood in moods:
        shown = set(Message.objects.filter(mood=mood, source_file=RELEASE_SOURCE).order_by('-created_at')
                    .values_list('content__rcid', flat=True)[:500])
        shown.discard(None)
        # Only what's newer than the newest line here; the first time, only what's recent.
        fresh = ([c for c in found if c.get('rcid', 0) > max(shown) and recent(c, RELEASE_LATE)] if shown
                 else [c for c in found if recent(c, RELEASE_FRESH)])
        for change in fresh:
            mark = f"wiki-feed:release:{mood.slug}:{change['rcid']}"
            if not cache.add(mark, 1, 7 * 86400):
                continue  # another worker took it just now
            title = change['title']
            if title not in cards:
                cards[title] = release_card(title, http)
            card = cards[title]
            if card is None:  # the wiki is down or restarting: ask again at the next look
                cache.delete(mark)
                continue
            if card.get('kind') == 'track' and card.get('part'):
                continue  # a track of a record: the record's own line says it
            cid = title.partition(':')[2]
            Message.objects.create(
                id=uuid.uuid4(), sender=system, mood=mood, source_file=RELEASE_SOURCE,
                timestamp=int(time.time() * 1000),
                content={'type': 'release', 'rcid': change['rcid'], 'cid': cid, 'page': title,
                         'title': card.get('title') or cid, 'by': card.get('by', ''), 'kind': card.get('kind', ''),
                         'at': change.get('timestamp', '')})
            added += 1
    if added:
        cache.delete('embeds:releases')  # its player, at once: the release list is kept ten minutes
        from conversations.services.tidings import releases_changed
        releases_changed()  # and on Tidings
    return added
