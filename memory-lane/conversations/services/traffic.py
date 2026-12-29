"""What the stats section shows: each site's traffic, in three windows.

Each box that serves one of our sites keeps its own count, from its own Caddy access log
(maybelle-config, roles/goaccess: traffic-rollup.py, once a minute), and writes it where Caddy
already serves /stats/ from. This fetches both, and keeps the answer so the page isn't two fetches
each time it's drawn (Justin, #performance, 22 Nov). A copy older than OLDEST is never shown: it was,
however old, and the real numbers took its place a minute or two later (Justin, #ops.performance, 23 Dec).

The rollup is what decides what a window holds and what is left out of it; this only carries it.
Nothing here is per-reader, so one copy serves everyone.

A box that counts visits by town (maybelle-config, roles/ip-places) says so in `places`, a window at a time, and
in `where`, its last ninety days. The wiki knows where the scenes are; put together, they say which scene is
wanted next (Justin, #interfaces, 29 Dec 2026: "can we keep stats somewhere about where people are and thus
figure out what scenes are most needed?").
"""

import logging
import math

import requests

from conversations.services import mood_cache

KEY = 'traffic:windows'
KEPT = 60          # seconds before one thread fetches again; the rollups write once a minute
OLDEST = 150       # seconds past which a copy isn't shown: the first to look after a quiet spell gets a fresh one
MISS_KEPT = 20     # a site that didn't answer isn't asked again at once
TIMEOUT = 6

SITES = (
    {'name': 'magenta', 'host': 'magenta.pickipedia.xyz',
     'what': 'This site: the Moods, Tidings, the ramp, and every poll the open tabs make.'},
    {'name': 'PickiPedia', 'host': 'pickipedia.xyz',
     'what': 'The wiki, and Rabbithole beside it.'},
)
SCENES = 'https://pickipedia.xyz/api.php'
SCENES_ASKED = '[[Category:Scenes]] [[Has latitude::+]] [[Has longitude::+]]|?Has latitude|?Has longitude|limit=200'
FAR = 75           # miles from every scene past which a town has none: about as far as anyone drives to a jam
WANTED = 12        # towns the page lists as wanting one
WINDOWS = (('3h', 'the last 3 hours'), ('24h', 'the last 24 hours'), ('7d', 'the last 7 days'))


def state(http=None):
    """{'sites': [...], 'windows': [[key, words], ...]}, each site with its rollup's windows, or why
    it has none. Kept KEPT seconds, then served as it is while one thread fetches again; past OLDEST,
    whoever asks waits for the fetch."""
    return mood_cache.kept(KEY, lambda: _fetch(http), KEPT, on_error=_nothing, miss_fresh=MISS_KEPT,
                           oldest=OLDEST)


def _nothing():
    return {'sites': [dict(site, error='nothing fetched yet') for site in SITES],
            'windows': [list(w) for w in WINDOWS]}


def _fetch(http=None):
    http = http or requests
    sites = []
    for site in SITES:
        sites.append(dict(site, **_one(http, site['host'])))
    if any(site.get('where') for site in sites):
        scenes = _scenes(http)
        for site in sites:
            if site.get('where'):
                site['where'] = _wanted(site['where'], scenes)
    return {'sites': sites, 'windows': [list(w) for w in WINDOWS]}


def _scenes(http):
    """[(name, lat, lon)] of every scene the wiki has a page for, or [] when it doesn't say."""
    try:
        answer = http.get(SCENES, params={'action': 'ask', 'format': 'json', 'query': SCENES_ASKED},
                          timeout=TIMEOUT, headers={'User-Agent': 'memory-lane (magenta)'})
        answer.raise_for_status()
        found = answer.json()['query']['results']
        return [(name, float(row['printouts']['Has latitude'][0]), float(row['printouts']['Has longitude'][0]))
                for name, row in found.items()]
    except Exception as e:  # noqa: BLE001 -- as for a rollup: another box, and SMW answers [] for none
        logging.getLogger(__name__).warning('traffic: the scenes: %s', e)
        return []


def _miles(lat, lon, lat2, lon2):
    lat, lon, lat2, lon2 = map(math.radians, (lat, lon, lat2, lon2))
    h = math.sin((lat2 - lat) / 2) ** 2 + math.cos(lat) * math.cos(lat2) * math.sin((lon2 - lon) / 2) ** 2
    return 2 * 3958.8 * math.asin(min(1, math.sqrt(h)))


def _wanted(where, scenes):
    """The rollup's ninety days, and the towns in them farther than FAR from every scene, most visits first, each
    with the scene nearest it. With no scenes read, `wanted` is None: every town would look as if it had none."""
    if not scenes:
        return dict(where, wanted=None)
    rows = []
    for town in where.get('places') or []:
        if town.get('lat') is None or town.get('lon') is None:
            continue
        miles, scene = min((_miles(town['lat'], town['lon'], lat, lon), name) for name, lat, lon in scenes)
        if miles > FAR:
            rows.append({'what': town['what'], 'n': town['n'], 'scene': scene, 'miles': round(miles)})
    return dict(where, wanted=rows[:WANTED])


def _one(http, host):
    """A site's rollup, as it wrote it. A site that can't be reached says so and shows no numbers:
    an empty window would read as no traffic, which is a different thing."""
    try:
        answer = http.get(f'https://{host}/stats/traffic.json', timeout=TIMEOUT,
                          headers={'User-Agent': 'memory-lane (magenta)'})
        if answer.status_code == 404:
            return {'error': 'the rollup hasn’t written its first count here yet'}
        answer.raise_for_status()
        body = answer.json()
    except Exception as e:  # noqa: BLE001 -- another box, over the network: anything can happen
        logging.getLogger(__name__).warning('traffic: %s said %s', host, e)
        return {'error': f'couldn’t read it from {host}'}
    if not isinstance(body, dict) or not isinstance(body.get('windows'), dict):
        return {'error': f'{host} answered with something unreadable'}
    # `since` and `catching_up`: how far back the box's own count reaches, and whether it is still
    # reading the rolled logs behind it. A window holding an hour would otherwise read exactly like a
    # quiet week (Justin, #performance, 22 Nov), and each window carries its own `since` and `full`.
    return {'updated': body.get('updated', ''), 'windows': body['windows'],
            'since': body.get('since') or '', 'catching_up': body.get('catching_up') or 0,
            'where': body['where'] if isinstance(body.get('where'), dict) else None}
