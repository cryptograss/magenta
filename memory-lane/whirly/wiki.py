"""What PickiPedia says about the venues and scenes: their town, their state, where they are on a map.

Public facts live on PickiPedia, not in Whirly (Justin, 16 Dec 2026: "all public data is to be kept on
pickipedia and not duplicated"). Whirly keeps a venue's or a scene's page title, and reads the rest
from the properties its template writes: one ask for each category in ASKS, kept an hour (a minute when the wiki
doesn't answer, when Whirly shows no towns). A contact's places are these too: a room, a festival, a podcast.
"""

import logging
import re
import unicodedata
from collections import Counter

from django.core.cache import cache

log = logging.getLogger(__name__)

KEY = 'whirly:wiki:places:3'
KEEP_FOR = 3600
MISS_FOR = 60

# Category: {our name for it: the property its template writes}. A page in two of them is the later one's.
ASKS = {
    'Podcasts': {'website': 'Has website'},
    'Festivals': {'city': 'Has city', 'state': 'Has state', 'website': 'Has website', 'scene': 'Has scene'},
    'Venues': {'city': 'Has city', 'state': 'Has state', 'lat': 'Has latitude', 'lon': 'Has longitude',
               'website': 'Has website', 'phone': 'Has phone', 'capacity': 'Has capacity', 'scene': 'Has scene'},
    'Scenes': {'region': 'Region', 'state': 'State', 'lat': 'Has latitude', 'lon': 'Has longitude'},
}
# What a show can be at, and a contact can work at. A scene isn't one: it's where they are.
PLACES = ('venue', 'festival', 'podcast')


def _key(title):
    return ' '.join((title or '').replace('_', ' ').split()).lower()


def _loose(title):
    """A title without what people leave out or spell another way: 'The Ale & The Witch' as 'aleandthewitch'."""
    plain = unicodedata.normalize('NFKD', _key(title)).replace('&', ' and ')
    return re.sub(r'[^a-z0-9]+', '', re.sub(r'^the\s+', '', plain.strip()))


def _of(facts, kind):
    return kind is None or facts['kind'] in ((kind,) if isinstance(kind, str) else kind)


def _value(values):
    if not values:
        return ''
    v = values[0]
    if isinstance(v, dict):
        return v.get('fulltext') or ''
    return str(v)


def _fetch():
    """{title: {'title', 'kind', 'city', 'state', 'region', 'lat', 'lon'}} for every venue and scene page."""
    from conversations.services.embeds import _ask
    found = {}
    for category, props in ASKS.items():
        query = f'[[Category:{category}]]|' + '|'.join(f'?{p}' for p in props.values()) + '|limit=5000'
        answer = _ask({'action': 'ask', 'query': query}, timeout=6)
        for title, page in ((answer.get('query') or {}).get('results') or {}).items():
            printouts = {k.lower(): v for k, v in (page.get('printouts') or {}).items()}
            facts = {'title': title, 'kind': category[:-1].lower()}
            facts.update({ours: _value(printouts.get(prop.lower())) for ours, prop in props.items()})
            found[_key(title)] = facts
    return found


def places():
    """Every venue and scene PickiPedia has, by title in lower case; {} when the wiki doesn't answer."""
    found = cache.get(KEY)
    if found is not None:
        return found
    try:
        found = _fetch()
        cache.set(KEY, found, KEEP_FOR)
    except Exception as e:  # noqa: BLE001 -- the wiki away: Whirly still works, without towns
        log.warning('whirly: PickiPedia places: %s', e)
        found = {}
        cache.set(KEY, found, MISS_FOR)
    return found


def add(facts):
    """A page just made from here, known at once rather than at the next ask of the wiki."""
    found = dict(places())
    found[_key(facts['title'])] = facts
    cache.set(KEY, found, KEEP_FOR if len(found) > 1 else MISS_FOR)


def page(title, kind=None):
    """What PickiPedia says of one page, or None. kind: 'venue' or 'scene' (or several, as PLACES), to match only that."""
    facts = places().get(_key(title)) if title else None
    return facts if facts and _of(facts, kind) else None


def find(name, kind=None):
    """The page meant by a name as someone typed it: its title, or the one title that differs only in a 'The', an
    'and', or punctuation. None if there's none, or more than one."""
    found = page(name, kind)
    loose = _loose(name)
    if found or not loose:
        return found
    near = [f for f in places().values() if _of(f, kind) and _loose(f['title']) == loose]
    return near[0] if len(near) == 1 else None


def scene_for(city, state=''):
    """What PickiPedia calls the scene a town is in: the scene of that name, or the one most rooms there say they are in
    ('Tampa Bay' for St. Petersburg); else the town itself. '' for no town."""
    city, state = ' '.join((city or '').split()), ' '.join((state or '').split())
    if not city:
        return ''

    def same_state(facts):
        return not state or not facts.get('state') or _key(facts['state']) == _key(state)
    own = page(city, 'scene')
    if own and same_state(own):
        return own['title']
    said = Counter(f['scene'] for f in places().values()
                   if f.get('scene') and _key(f.get('city')) == _key(city) and same_state(f))
    return said.most_common(1)[0][0] if said else f'{city}, {state}' if own else city


def scene_of(name):
    """The scene a place is in, as its page says or its page's town does; '' for one without a page."""
    facts = find(name, PLACES)
    return (facts.get('scene') or scene_for(facts.get('city'), facts.get('state'))) if facts else ''


def for_forms():
    """Every place with a page, as the contact form shows it beside the name typed (_places.html)."""
    from .models import wiki_url
    return [{'title': f['title'], 'loose': _loose(f['title']), 'kind': f['kind'], 'url': wiki_url(f['title']),
             'where': where(f['title']), 'website': f.get('website', ''), 'phone': f.get('phone', ''),
             'capacity': f.get('capacity', '')}
            for f in sorted(places().values(), key=lambda f: f['title'].lower()) if _of(f, PLACES)]


def at(facts):
    """(lat, lon) as a page says it, or None."""
    try:
        lat, lon = float(facts['lat']), float(facts['lon'])
    except (KeyError, TypeError, ValueError):
        return None
    return (lat, lon) if -90 <= lat <= 90 and -180 <= lon <= 180 else None


def titles(kind):
    """Every page title of that kind, sorted: for a list to pick from."""
    return sorted((f['title'] for f in places().values() if _of(f, kind)), key=str.lower)


def where(title, kind=None):
    """'St. Pete, Florida', from a venue's page; 'Tampa Bay Area, Florida' from a scene's; else ''."""
    facts = page(title, kind)
    if not facts:
        return ''
    parts = [facts.get('city') or facts.get('region'), facts.get('state')]
    return ', '.join(p for p in parts if p)
