"""What PickiPedia says about the venues and scenes: their town, their state, where they are on a map.

Public facts live on PickiPedia, not in Whirly (Justin, 16 Dec 2026: "all public data is to be kept on
pickipedia and not duplicated"). Whirly keeps a venue's or a scene's page title, and reads the rest
from Template:Venue's and Template:Scene's properties: two asks for every page in Category:Venues and
Category:Scenes, kept an hour (a minute when the wiki doesn't answer, when Whirly shows no towns).
"""

import logging

from django.core.cache import cache

log = logging.getLogger(__name__)

KEY = 'whirly:wiki:places'
KEEP_FOR = 3600
MISS_FOR = 60

# Category: {our name for it: the property Template:Venue or Template:Scene writes}
ASKS = {
    'Venues': {'city': 'Has city', 'state': 'Has state', 'lat': 'Has latitude', 'lon': 'Has longitude'},
    'Scenes': {'region': 'Region', 'state': 'State'},
}


def _key(title):
    return ' '.join((title or '').replace('_', ' ').split()).lower()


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


def page(title, kind=None):
    """What PickiPedia says of one page, or None. kind: 'venue' or 'scene', to match only that."""
    facts = places().get(_key(title)) if title else None
    if facts and kind and facts['kind'] != kind:
        return None
    return facts


def titles(kind):
    """Every page title of that kind, sorted: for a list to pick from."""
    return sorted((f['title'] for f in places().values() if f['kind'] == kind), key=str.lower)


def where(title, kind=None):
    """'St. Pete, Florida', from a venue's page; 'Tampa Bay Area, Florida' from a scene's; else ''."""
    facts = page(title, kind)
    if not facts:
        return ''
    parts = [facts.get('city') or facts.get('region'), facts.get('state')]
    return ', '.join(p for p in parts if p)
