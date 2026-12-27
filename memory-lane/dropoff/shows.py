"""The nights a video may be of: every show the bacon graphs have from arthel and from PickiPedia's Show pages.

Read from the graph the wiki serves (assets/connectome/graph.json, built by pickipedia's tools/connectome_store.py), so
a night goes here by the id it goes by there (arthel:show:0-15735471): what a Release's `show:` says."""

import logging
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

from django.core.cache import cache

log = logging.getLogger(__name__)

KEY = 'dropoff:shows:1'
KEEP_FOR, MISS_FOR = 3600, 60
OURS = ('arthel:show:', 'wiki:Show:')


def _day(night):
    """'2022-10-12', on the show's own clock where the graph knows it."""
    if not night:
        return ''
    at, zone, day = (list(night) + ['', '', ''])[:3]
    if day:
        return day
    if not at:
        return ''
    try:
        clock = ZoneInfo(zone) if zone else timezone.utc
    except Exception:  # noqa: BLE001 -- a zone this machine hasn't heard of
        clock = timezone.utc
    return datetime.fromtimestamp(at, clock).date().isoformat()


def read(graph):
    """[{'id', 'title', 'artist', 'venue', 'city', 'day', 'block', 'people'}], newest first."""
    out = []
    for i, row in enumerate(graph.get('music') or []):
        if not str(row[0]).startswith(OURS) or row[1] != 'show':
            continue
        name, venue, city = (list(row[9]) + ['', '', ''])[:3] if len(row) > 9 and row[9] else ('', '', '')
        block = str(row[3]).removeprefix('block ')
        out.append({'id': row[0], 'title': name or str(row[4]).removeprefix('Show:').strip(), 'artist': row[2],
                    'venue': venue, 'city': city, 'day': _day((graph.get('nights') or {}).get(str(i))),
                    'block': int(block) if block.isdigit() else None,
                    'people': [graph['people'][who[0]][0] for who in graph['cast'][i]]})
    return sorted(out, key=lambda s: (s['day'], s['block'] or 0), reverse=True)


def shows():
    """The nights, kept an hour; [] when the wiki doesn't answer."""
    found = cache.get(KEY)
    if found is not None:
        return found
    import requests
    from conversations.services.mood_view import pickipedia_url
    try:
        answer = requests.get(f'{pickipedia_url()}/assets/connectome/graph.json', timeout=20,
                              headers={'User-Agent': 'memory-lane (magenta; the drop-off)'})
        answer.raise_for_status()
        found = read(answer.json())
        cache.set(KEY, found, KEEP_FOR)
    except Exception as e:  # noqa: BLE001 -- the wiki away, or its graph being rebuilt
        log.warning('dropoff: the graph of shows: %s', e.__class__.__name__)
        found = []
        cache.set(KEY, found, MISS_FOR)
    return found


def find(show_id):
    return next((s for s in shows() if s['id'] == show_id), None) if show_id else None


def said(show):
    """One night in a line, for the model and for the picker."""
    where = ', '.join(x for x in (show['venue'], show['city']) if x)
    return ' · '.join(x for x in (show['day'], show['title'], where, show['artist']) if x)
