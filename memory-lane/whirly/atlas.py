"""Where a town is, from a list kept here (geo/cities.tsv.gz: GeoNames, CC BY 4.0), so that a tour can be put on a map
before PickiPedia has a page for each place on it, and without telling a map company where we mean to go.

A venue's or a scene's own PickiPedia page is asked first (tours.py); this is for the rest.
"""

import difflib
import gzip
import math
import re
import unicodedata
from collections import namedtuple
from functools import lru_cache
from pathlib import Path

GEO = Path(__file__).parent / 'geo'
HOME = ('US', 'CA')
# How much bigger a town of ours is taken to be when a name could be several: enough that 'St. Petersburg' is Florida's,
# not so much that 'London' is Ontario's.
HOME_COUNTS = 21
EARTH_MILES = 3958.8
# What people call a place that isn't one town, and the town that stands for it on the map. Said alone, these win over a
# town of that name: 'Triangle' is North Carolina's, and 'Triangle, Virginia' is still Virginia's.
REGIONS = {
    'triangle': ('Durham', 'NC'), 'research triangle': ('Durham', 'NC'), 'triad': ('Greensboro', 'NC'),
    'piedmont triad': ('Greensboro', 'NC'), 'bay area': ('San Francisco', 'CA'), 'twin cities': ('Minneapolis', 'MN'),
    'tampa bay': ('Tampa', 'FL'), 'lehigh valley': ('Allentown', 'PA'), 'dmv': ('Washington', 'DC'),
}

Town = namedtuple('Town', 'pk name region code cc country lat lon people')


def label(town):
    """'Raleigh, North Carolina'; 'Prague, Czechia'."""
    return f"{town.name}, {town.region if town.cc in HOME and town.region else town.country}"


def loose(name):
    """'St. Petersburg' and 'saint petersburg', 'Mt. Airy' and 'Mount Airy': as one."""
    plain = unicodedata.normalize('NFKD', name or '').encode('ascii', 'ignore').decode().lower()
    words = re.sub(r"[^a-z0-9]+", ' ', plain.replace("'", '').replace('.', '')).split()
    return ' '.join({'st': 'saint', 'ste': 'sainte', 'mt': 'mount', 'ft': 'fort'}.get(w, w) if i < len(words) - 1 else w
                    for i, w in enumerate(words))


@lru_cache(maxsize=1)
def _read():
    """(every town by its id, biggest first; the towns each name could mean)."""
    towns, names = {}, {}
    with gzip.open(GEO / 'cities.tsv.gz', 'rt', encoding='utf-8') as f:
        for line in f:
            pk, name, also, region, code, cc, country, lat, lon, people = line.rstrip('\n').split('\t')
            town = Town(int(pk), name, region, code, cc, country, float(lat), float(lon), int(people))
            towns[town.pk] = town
            for n in {loose(name), *(loose(a) for a in also.split('|') if a)}:
                if n:
                    names.setdefault(n, []).append(town)
    return towns, names


def town(pk):
    return _read()[0].get(pk) if pk else None


def _weight(t):
    return (t.people + 1) * (HOME_COUNTS if t.cc in HOME else 1)


def _is_in(t, place):
    """Is this town in 'NC', 'North Carolina', 'USA', 'Czech Republic'?"""
    said = loose(place)
    also = {'US': ('usa', 'united states of america'), 'CZ': ('czech republic',), 'GB': ('uk', 'england', 'scotland', 'wales'),
            'NL': ('the netherlands', 'holland')}
    return said in (loose(t.region), t.code.lower(), loose(t.country), t.cc.lower(), *also.get(t.cc, ()))


def find(name, region=''):
    """The town meant by 'Asheville', 'Asheville, NC', 'Springfield Missouri' or 'Prague, Czech Republic'; the biggest,
    if several could be. None if there's none."""
    names = _read()[1]
    name = (name or '').strip(' ,')
    if not name:
        return None
    if not region and (stands_for := REGIONS.get(re.sub(r'^the ', '', loose(name)))):
        name, region = stands_for
    asked = [(name, region)]
    if not region and ',' in name:
        parts = [p.strip() for p in name.split(',') if p.strip()]
        asked = [(parts[0], p) for p in parts[1:2]] if len(parts) > 1 else [(name.strip(', '), '')]
    elif not region:
        words = name.split()
        asked += [(' '.join(words[:-n]), ' '.join(words[-n:])) for n in (1, 2) if len(words) > n]
    for wanted, place in asked:
        found = [t for t in names.get(loose(wanted), []) if not place or _is_in(t, place)]
        if found:
            return max(found, key=_weight)
    return None


def nearly(name):
    """The town of some size whose name is spelled nearly like this, or None: 'Baltimroe' is close to Baltimore."""
    head, _, region = (name or '').partition(',')
    wanted = loose(head)
    if len(wanted) < 5:
        return None
    near = {n: max(ts, key=_weight) for n, ts in _read()[1].items()
            if n[0] == wanted[0] and abs(len(n) - len(wanted)) < 3 and max(t.people for t in ts) >= 20000}
    if region.strip():
        near = {n: t for n, t in near.items() if _is_in(t, region)}
    close = difflib.get_close_matches(wanted, near, n=3, cutoff=.84)
    return near[close[0]] if close else None


def like(typed, n=8):
    """The towns whose names start as typed, the likeliest first: for the box to offer."""
    head, _, tail = (typed or '').partition(',')
    head, tail = loose(head), tail.strip().lower()
    if len(head) < 2:
        return []
    found = {}
    for name, towns in _read()[1].items():
        if name.startswith(head):
            for t in towns:
                if not tail or t.code.lower() == tail or t.region.lower().startswith(tail) or t.country.lower().startswith(tail):
                    found[t.pk] = t
    return sorted(found.values(), key=_weight, reverse=True)[:n]


def miles(a, b):
    """Between two (lat, lon), as the crow flies."""
    la, lo, lb, lp = map(math.radians, (*a, *b))
    h = math.sin((lb - la) / 2) ** 2 + math.cos(la) * math.cos(lb) * math.sin((lp - lo) / 2) ** 2
    return 2 * EARTH_MILES * math.asin(min(1, math.sqrt(h)))


def nearest(at, within=60):
    """The town a click on the map means: of those within that many miles, one bigger counts as nearer. None at sea."""
    near = []
    for t in _read()[0].values():
        if abs(t.lat - at[0]) < 1.2 and abs(t.lon - at[1]) < 3:
            d = miles(at, (t.lat, t.lon))
            if d <= within:
                near.append(((d + 2) / (t.people + 10) ** .35, t))
    return min(near, key=lambda x: x[0])[1] if near else None


def big(people=150000):
    """The towns of at least that many people, biggest first."""
    out = []
    for t in _read()[0].values():
        if t.people < people:
            break
        out.append(t)
    return out


def names_for_the_map():
    """[name, lat, lon, how big it is to us]: the towns the map names, more of them where we are."""
    return [[t.name, t.lat, t.lon, t.people] for t in _read()[0].values()
            if t.people >= (20000 if t.cc in HOME else 300000)]
