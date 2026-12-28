"""Builds the two files beside it, which the tour map is drawn from. Run by hand, when they need renewing:

    python3 build.py <a directory for the downloads>

- cities.tsv.gz: where towns are. GeoNames' cities500 (https://download.geonames.org/export/dump/, CC BY 4.0:
  the tour page credits it): every town of 500 people in the States and Canada, of 15,000 elsewhere.
- land.json.gz: the countries' outlines, and the States and Canada by state and province. Natural
  Earth's 1:50m vectors (public domain), rounded to a hundredth of a degree.
"""

import gzip
import io
import json
import re
import sys
import urllib.request
import zipfile
from pathlib import Path

HERE = Path(__file__).parent
GEONAMES = 'https://download.geonames.org/export/dump/'
NATURAL_EARTH = 'https://raw.githubusercontent.com/nvkelso/natural-earth-vector/master/geojson/'
SOURCES = {'cities500.zip': GEONAMES, 'admin1CodesASCII.txt': GEONAMES, 'countryInfo.txt': GEONAMES,
           'ne_50m_admin_1_states_provinces_lakes.geojson': NATURAL_EARTH, 'ne_50m_admin_0_countries_lakes.geojson': NATURAL_EARTH}
HOME = ('US', 'CA')
NOT_TOWNS = {'PPLX', 'PPLQ', 'PPLH', 'PPLW'}          # a part of a town; abandoned; historical; destroyed
WRONG = {'4300488'}                                   # Meads, Kentucky: a few hundred people, listed as 288,649
PLAIN = re.compile(r"[A-Z][A-Za-z .'\-]+")


def lines(path):
    return path.read_text(encoding='utf-8').splitlines()


def write(name, data):
    (HERE / name).write_bytes(gzip.compress(data, 9, mtime=0))
    print(name, f'{(HERE / name).stat().st_size:,} bytes')


def cities(src):
    regions = {code: name for code, name, *_ in (r.split('\t') for r in lines(src / 'admin1CodesASCII.txt'))}
    countries = {r[0]: r[4] for r in (r.split('\t') for r in lines(src / 'countryInfo.txt') if r and r[0] != '#')}
    out = []
    with zipfile.ZipFile(src / 'cities500.zip').open('cities500.txt') as f:
        for line in io.TextIOWrapper(f, encoding='utf-8'):
            r = line.rstrip('\n').split('\t')
            pid, name, plain, others, lat, lon, code, cc, admin1, pop = (r[0], r[1], r[2], r[3], r[4], r[5], r[7], r[8],
                                                                         r[10], int(r[14]))
            if pid in WRONG or code in NOT_TOWNS or (cc not in HOME and pop < 15000):
                continue
            also = {plain} if plain != name else set()
            if pop >= (50000 if cc in HOME else 1000000):
                also |= {o for o in others.split(',') if PLAIN.fullmatch(o)}
            also.discard(name)
            out.append((pop, [pid, name, '|'.join(sorted(also)), regions.get(f'{cc}.{admin1}', ''),
                              admin1 if cc == 'US' else '', cc, countries.get(cc, cc),
                              f'{float(lat):.3f}', f'{float(lon):.3f}', str(pop)]))
    out.sort(key=lambda x: (-x[0], x[1][0]))
    write('cities.tsv.gz', '\n'.join('\t'.join(r) for _, r in out).encode())
    print(f'{len(out):,} towns')


def rings(geometry):
    polygons = geometry['coordinates'] if geometry['type'] == 'MultiPolygon' else [geometry['coordinates']]
    for polygon in polygons:
        for ring in polygon:
            points = []
            for lon, lat in ring:
                p = [round(lon * 100), round(lat * 100)]
                if not points or p != points[-1]:
                    points.append(p)
            if len(points) > 3:
                # Each point as its step from the one before: smaller, and gzip likes it.
                yield [points[0]] + [[b[0] - a[0], b[1] - a[1]] for a, b in zip(points, points[1:])]


def land(src):
    def read(name):
        return json.loads((src / name).read_text(encoding='utf-8'))['features']
    countries = [r for f in read('ne_50m_admin_0_countries_lakes.geojson')
                 if f['properties']['ADM0_A3'] not in ('ATA', 'USA', 'CAN') for r in rings(f['geometry'])]
    states = [r for f in read('ne_50m_admin_1_states_provinces_lakes.geojson')
              if f['properties']['adm0_a3'] in ('USA', 'CAN') for r in rings(f['geometry'])]
    write('land.json.gz', json.dumps({'countries': countries, 'states': states}, separators=(',', ':')).encode())


if __name__ == '__main__':
    where = Path(sys.argv[1])
    where.mkdir(parents=True, exist_ok=True)
    for name, base in SOURCES.items():
        if not (where / name).exists():
            urllib.request.urlretrieve(base + name, where / name)
    cities(where)
    land(where)
