"""A tour on a map: where each show is, what we know of when, and what's open between them.

Justin, #interfaces.other-web, 24 Dec 2026: "make a constellation of the scenes and cities that i want to plan on a tour
with different dates and then have a map show a path [...] a lot of times there's going to be big unknowns [...] we'll play
new york sometime between july 15th and july 27th [...] i want a visual indication of what we know and what we don't".

A star is a Show: usually a scene and a run of days it might be (Show.maybe_dates), later a venue and a date. The path
goes through them by the middle of their days. Nothing here is guessed: what's open between two shows is given as the
fewest and the most days it can be.

The calendar's map is every show to come, whatever tour it's on or none (Justin, 25 Dec 2026: "for planning shows far
out, it's a little hard to know which tour / run they're part of [...] just see the map as an open-ended concept -
basically just another calendar view"). `tour` is None there, and the path breaks wherever two weeks are clear.
"""

import difflib
import re
from collections import namedtuple
from datetime import date, timedelta

from django.db.models import Q

from . import atlas, wiki
from . import calendar as cal
from .models import Appointment, Contact, Note, Scene, Show, Venue

SAME_PLACE = 12           # miles: two shows this near, one after the other, are one stop on the path
A_DAYS_DRIVE = 500        # miles, as the crow flies: more than this a day is worth a warning
MOST_LINES = 40
RUNS_APART = 14           # days clear for sure between two shows: on the map of everything, the path stops there
FELL_THROUGH = (Show.DECLINED, Show.CANCELLED)       # not on the path any more


class TourError(ValueError):
    """What was typed couldn't be used; the message is for whoever typed it."""


# --- reading 'New York, sometime between July 15th and July 27th' ---

_FILLER = re.compile(r"^(?:[\s,:;(@–—-]+|(?:sometime|some time|somewhere|around|about|on|from|between|in|for|maybe|probably|the)\b)+", re.I)
_MONTH_ALONE = re.compile(r'^(early|mid|middle of|late)?[\s-]*(' + '|'.join(sorted(cal.MONTHS, key=len, reverse=True)) + r')\.?(?:,?\s+(\d{4}))?$', re.I)
_PART = {'early': (1, 10), 'mid': (11, 20), 'middle of': (11, 20), 'late': (21, 31)}
_LIKE_A_DATE = re.compile(r'\d|\b(?:' + '|'.join(m for m in cal.MONTHS if len(m) > 3) + r')\b', re.I)


def read_days(text, after=None):
    """The days typed, as calendar.parse_dates reads them, and also 'sometime between July 15th and July 27th', 'July'
    (all of it) and 'late July'. [] for nothing typed; ValueError, in words, for what can't be read."""
    after = after or cal.today()
    either = re.split(r'\s+or\s+', (text or '').strip(), flags=re.I)
    if len(either) > 1:                       # 'mid-May or early June': any day of either
        return sorted({d for one in either for d in read_days(one, after)})
    between = re.search(r'\bbetween\b', text or '', re.I)
    said = _FILLER.sub('', text or '').strip(' .)')
    if between:
        said = re.sub(r'\s+and\s+', ' to ', said, flags=re.I)
    m = _MONTH_ALONE.match(said)
    if m:
        month, year = cal.MONTHS[m.group(2).lower()], int(m.group(3) or 0)
        if not year:
            year = after.year if month >= after.month else after.year + 1
        end = (date(year + month // 12, month % 12 + 1, 1) - timedelta(1)).day
        first, last = _PART.get((m.group(1) or '').lower(), (1, 31))
        return [date(year, month, d) for d in range(first, min(last, end) + 1)]
    return cal.parse_dates(said, after)


def read_line(line, after=None):
    """'New York, July 15 to 27' -> ('New York', those days). The place is all that comes before the first thing that
    reads as days; with no days, the whole line."""
    line = ' '.join((line or '').split())
    wrong = None
    for m in re.finditer(r'[\s,:(]+', line):
        place, rest = line[:m.start()], line[m.start():]
        try:
            days = read_days(rest, after)
        except ValueError as e:
            wrong = wrong or (str(e) if _LIKE_A_DATE.match(_FILLER.sub('', rest)) else None)
            continue
        if place and days:
            if re.search(r'\d', place):
                break
            return _unsaid(place), days
    if _LIKE_A_DATE.search(line):
        raise TourError(f"'{line}': {wrong or 'I can’t read the days in that'}")
    return line.strip(' ,:'), []


def aside(line):
    """"St. Pete (Justin's house) May 1" -> ('St. Pete May 1', "Justin's house"). Days in brackets stay in the line."""
    m = re.search(r'\(([^()]*)\)', line or '')
    if not m or not m.group(1).strip():
        return line, ''
    try:
        if read_days(m.group(1)):
            return line, ''
    except ValueError:
        pass
    return f'{line[:m.start()]} {line[m.end():]}', ' '.join(m.group(1).split())


def _unsaid(place):
    """The place without the words that led up to its days: 'New York sometime' is New York."""
    return re.sub(r'(?:[\s,:]+(?:sometime|some time|around|about|on|from|between|in|for|maybe|probably|the))+$', '', place,
                  flags=re.I).strip(' ,:')


# --- where a show is ---

def at_scene(scene):
    if scene is None:
        return None
    town = atlas.town(scene.town)
    return (wiki.at(wiki.page(scene.wiki_title or scene.name, 'scene') or {})
            or ((town.lat, town.lon) if town else None)
            or _town_at(scene.name))


def _town_at(name, region=''):
    town = atlas.find(name, region)
    return (town.lat, town.lon) if town else None


def at_page(facts):
    """Where a venue's or a festival's page says it is: its point, or else the middle of its town."""
    if not facts:
        return None
    return wiki.at(facts) or (_town_at(facts['city'], facts.get('state', '')) if facts.get('city') else None)


def at_venue(venue):
    return (at_page(venue.page) or at_scene(venue.scene)) if venue else None


def where(show):
    """(lat, lon) of a show: its venue's page, or else its scene's, or else the town its scene is named for."""
    return at_venue(show.venue) or at_scene(show.scene)


# --- putting a show on ---

# A name that says it's a gathering and not a town: it can go on a tour before anyone says where it is.
_EVENT = re.compile(r'fest(?:ival)?\b|palooza\b|\b(?:jam|jamboree|gathering|camp-?out|convention|reunion|hoedown)\b', re.I)
_FESTIVAL = re.compile(r'fest(?:ival)?\b|palooza\b', re.I)


def _scene_in(town, name):
    """The scene for a town: ours, or the one PickiPedia has, or a new one called what was typed."""
    # 'Nashville, Tennessee' is the scene we call Nashville.
    scene = next((s for s in Scene.objects.all() if atlas.town(s.town) == town or atlas.find(s.wiki_title or s.name) == town), None)
    if scene:
        return scene
    page = next((t for t in wiki.titles('scene') if atlas.find(t) == town), '')
    if not page:
        # 'New York' stays as it was said; which one it is, the number remembers.
        return Scene.objects.create(name=name[:200], wanted=False, town=town.pk)
    return _unannounced(page)


def _unannounced(name):
    """The scene of that name; a new one isn't marked wanted."""
    scene, made = Scene.named(name)
    if made:
        scene.wanted = False
        scene.save(update_fields=['wanted', 'updated_at'])
    return scene


def _misspelled(name):
    """The scene we or PickiPedia have whose name is a slip away: 'Ashevile' is Asheville. None if it isn't plain which."""
    if len(name) < 5:
        return None
    ours = {n.lower(): n for n in [*wiki.titles('scene'), *Scene.objects.values_list('name', flat=True)]}
    close = difflib.get_close_matches(name.lower(), ours, n=2, cutoff=.88)
    return ours[close[0]] if len(close) == 1 else None


def _place(name):
    """(venue, scene) meant by a name on a tour. A room or a festival PickiPedia has a page for, a scene we have or it
    has, or a town, which becomes a scene. A scene made this way isn't marked wanted: that would put it on the public
    page, and a sketch of a tour isn't an announcement."""
    said = name
    scene = Scene.objects.filter(Q(name__iexact=name) | Q(wiki_title__iexact=name)).first()
    if scene:
        return None, scene
    if not wiki.page(name, 'scene'):
        if wiki.find(name, ('venue', 'festival')) or Venue.objects.filter(name__iexact=name).exists():
            venue, _ = Venue.named(name)
            return venue, venue.scene
        town = atlas.find(name)
        if town:
            return None, _scene_in(town, name)
        event, _, there = (p.strip() for p in name.partition(','))
        if _EVENT.search(event):                  # 'Sample Fest', or 'Sample Fest, Floyd, Virginia'
            town = atlas.find(there)
            if there and not town:
                raise _lost(there)
            venue, _ = Venue.named(event, _scene_in(town, there) if town else None)
            return venue, venue.scene
        name = _misspelled(name)
        if not name:
            raise _lost(said)
    return None, _unannounced(name)


def _lost(name):
    near = atlas.nearly(name)
    return TourError(f"I don't know where '{name}' is. " + (f'Did you mean {atlas.label(near)}?' if near else
                                                            'Try the town and its state, like Floyd, Virginia'))


def set_days(show, days):
    """One day settles it; more are the days it might be; none, and we don't know."""
    show.date = days[0] if len(days) == 1 else None
    show.maybe_dates = [d.isoformat() for d in days] if len(days) != 1 else show.maybe_dates


def add(tour, name, days, who='', notes=''):
    """A show, wanted, on a tour or (None) on none."""
    venue, scene = _place(name)
    if venue:                                 # the festival we had no days for: these are its days, not a second one
        ours = tour.shows if tour else Show.objects
        waiting = next((s for s in ours.filter(venue=venue, status=Show.WANTED) if not s.days()), None)
        if waiting:
            set_days(waiting, days)
            waiting.scene = waiting.scene or scene
            waiting.notes = '\n'.join(n for n in (waiting.notes, notes) if n)
            waiting.save()
            return waiting
    show = Show(tour=tour, venue=venue, scene=scene, status=Show.WANTED, notes=notes)
    if venue and (_FESTIVAL.search(venue.name) or (venue.page or {}).get('kind') == 'festival'):
        show.show_type = Show.FESTIVAL
    set_days(show, days)
    show.save()
    Note.objects.create(show=show, kind=Note.STATUS, written_by=who, body=(f'wanted: added, on the tour {tour.name}' if tour else 'wanted: added, on the map')[:500])
    return show


def add_lines(tour, text, who=''):
    """A star a line, what's in brackets kept as the show's note. All of them, or none (the caller's transaction): so
    nothing goes on twice. Every line that can't be read is said at once."""
    lines = [line for line in (text or '').splitlines() if line.strip()]
    if not lines:
        raise TourError('Name a place first: New York, July 15 to 27')
    if len(lines) > MOST_LINES:
        raise TourError(f'At most {MOST_LINES} lines at once')
    shows, wrong = [], []
    for line in lines:
        line, notes = aside(line)
        try:
            name, days = read_line(line)
            if not name:
                raise TourError('That has days but no place')
            shows.append(add(tour, name, days, who, notes))
        except TourError as e:
            wrong.append(str(e).rstrip('.'))
    if wrong:
        raise TourError(' · '.join(wrong))
    return shows


def take_off(show):
    """Off the tour. One nobody has done anything about goes altogether; anything more stays on the board."""
    if show.is_sketch:
        show.delete()
    else:
        show.tour = None
        show.save(update_fields=['tour', 'updated_at'])


# --- the path ---

Leg = namedtuple('Leg', 'a b miles fewest most order open_first open_last far')


class Stop:
    """One place on the path: a show, or several in a row in the same place."""

    def __init__(self, show, at):
        self.shows, self.at = [show], at

    @property
    def first(self):
        return min(s.days()[0] for s in self.shows)

    @property
    def last(self):
        return max(s.days()[-1] for s in self.shows)

    @property
    def settled(self):
        return all(s.settled for s in self.shows)

    @property
    def loose(self):
        """How many days it might be on, at its least sure: 1 when it's settled."""
        return max(1 if s.settled else len(s.days()) for s in self.shows)

    @property
    def when(self):
        return say_days(self.shows[0].days()) if len(self.shows) == 1 else say(self.first, self.last)

    @property
    def name(self):
        return self.shows[0].place


def _middle(show):
    days = show.days()
    return days[0].toordinal() + days[-1].toordinal(), days[0], show.pk


def leg(a, b):
    """What's between two stops: the fewest and the most days that can be open, the days that could be, and whether we
    even know which comes first."""
    miles = round(atlas.miles(a.at, b.at))
    leave = max(s.days()[0] for s in a.shows), a.last           # the soonest and the latest we could be done at a
    reach = b.first, min(s.days()[-1] for s in b.shows)         # and be wanted at b
    fewest = max(0, (reach[0] - leave[1]).days - 1)
    most = max(0, (reach[1] - leave[0]).days - 1)
    first, last = leave[1] + timedelta(1), reach[0] - timedelta(1)
    if first > last:                          # their days run together: anything between the outermost
        first, last = leave[0] + timedelta(1), reach[1] - timedelta(1)
    if first > last:
        first = last = None
    return Leg(a, b, miles, fewest, most, reach[0] > leave[1], first, last,
               miles > A_DAYS_DRIVE * max(1, (reach[1] - leave[0]).days))


def coming(today=None):
    """Every show still open that isn't over: any day it might be is today or later, or it has no days yet."""
    today = today or cal.today()
    shows = (Show.objects.select_related('venue__scene', 'scene', 'tour')
             .filter(status__in=[Show.WANTED, Show.PITCHED, Show.HELD, Show.CONFIRMED]))
    return [s for s in shows if not s.days() or s.days()[-1] >= today]


def path(shows):
    """(stops in order, the legs between them, the shows not on the path: no days yet, or nowhere we can find)."""
    stops, off = [], []
    on = [s for s in shows if s.status not in FELL_THROUGH]
    dated = sorted((s for s in on if s.days()), key=_middle)
    for show in dated:
        at = where(show)
        if at is None:
            off.append(show)
        elif stops and atlas.miles(stops[-1].at, at) < SAME_PLACE:
            stops[-1].shows.append(show)
        else:
            stops.append(Stop(show, at))
    off += [s for s in on if not s.days()] + [s for s in shows if s.status in FELL_THROUGH]
    return stops, [leg(a, b) for a, b in zip(stops, stops[1:])], off


# --- what could fill a gap ---

def known():
    """Everywhere we know something about: [{name, at, scene, rooms, people}], from our scenes, PickiPedia's scenes and
    rooms, and where our contacts are. Each page and each contact once."""
    spots = []

    def spot(at, name, scene=False):
        near = next((s for s in spots if atlas.miles(s['at'], at) < 25), None)
        if near is None:
            near = {'name': name or _town_name(at), 'at': at, 'scene': False, 'rooms': 0, 'people': set()}
            spots.append(near)
        near['scene'] = near['scene'] or scene
        return near

    for scene in Scene.objects.all():
        if at := at_scene(scene):
            spot(at, scene.name, True)
    for facts in wiki.places().values():
        if facts['kind'] == 'scene' and (at := wiki.at(facts)):
            spot(at, facts['title'], True)
    for facts in wiki.places().values():
        if facts['kind'] == 'venue' and (at := at_page(facts)):
            spot(at, '')['rooms'] += 1
    for person in Contact.objects.prefetch_related('scenes', 'venues__scene'):
        for at in [at_scene(s) for s in person.scenes.all()] + [at_venue(v) for v in person.venues.all()]:
            if at:
                spot(at, '')['people'].add(person.pk)
    return spots


def _town_name(at):
    town = atlas.nearest(at, 25)
    return atlas.label(town) if town else f'{at[0]:.2f}, {at[1]:.2f}'


def on_the_way(between, spots, on=(), n=7):
    """Places to fill a leg with: near its line, and not at either end. Those we know something about first (a contact, a
    scene, rooms PickiPedia has), then the bigger towns; no two of them near each other, nor near anywhere in `on`, which
    the tour has already."""
    a, b = between.a.at, between.b.at
    straight = atlas.miles(a, b)
    if straight < 80:
        return []

    def detour(at):
        to, on = atlas.miles(a, at), atlas.miles(at, b)
        return None if min(to, on) < 40 else to + on - straight

    room = max(40, straight * .18)
    found = []
    for s in spots:
        extra = detour(s['at'])
        if extra is not None and extra <= room:
            worth = 3 * bool(s['scene']) + 2 * min(3, len(s['people'])) + min(3, s['rooms']) - extra / room
            found.append((worth + 100, {'name': s['name'], 'at': s['at'], 'why': _why(s), 'extra': round(extra)}))
    for t in atlas.big():
        extra = detour((t.lat, t.lon))
        if extra is not None and extra <= room:
            found.append((t.people / 1e6 - extra / room, {'name': atlas.label(t), 'at': (t.lat, t.lon), 'extra': round(extra),
                                                         'why': f'{t.people:,} people'}))
    out = []
    apart = max(35, straight / 12)
    for _, place in sorted(found, key=lambda x: -x[0]):
        if any(atlas.miles(place['at'], at) < 25 for at in on):
            continue
        if all(atlas.miles(place['at'], o['at']) >= apart for o in out):
            out.append(place)
        if len(out) == n:
            break
    return sorted(out, key=lambda p: atlas.miles(a, p['at']))


def _why(spot):
    people, rooms = len(spot['people']), spot['rooms']
    said = [f"{people} contact{'s' * (people != 1)}" if people else '', f"{rooms} room{'s' * (rooms != 1)} on PickiPedia" if rooms else '',
            'a scene of ours' if spot['scene'] else '']
    return ', '.join(w for w in said if w)


# --- in words, and for the map ---

def say(first, last=None, year=False):
    """'Thu 8 Jul', '15–27 Jul', '28 Jun – 3 Jul'."""
    if last is None or first == last:
        return f"{first:%a} {first.day} {first:%b}" + (f' {first.year}' if year else '')
    if (first.year, first.month) == (last.year, last.month):
        return f"{first.day}–{last.day} {first:%b}"
    return f"{first.day} {first:%b} – {last.day} {last:%b}"


def say_days(days):
    """'11–20 May or 1–10 Jun': each run of days, or, when there are many, the first to the last."""
    runs = []
    for d in days:
        if runs and d - runs[-1][1] == timedelta(1):
            runs[-1][1] = d
        else:
            runs.append([d, d])
    return ' or '.join(say(a, b) for a, b in runs) if len(runs) < 4 else say(days[0], days[-1])


def say_open(leg):
    if not leg.most:
        return 'no days open'
    return f"{leg.most} day{'s' * (leg.most != 1)} open" if leg.fewest == leg.most else f'{leg.fewest} to {leg.most} days open'


def say_when(leg):
    """Which days those are: the ones open however the two shows fall, or, if there are none, the ones that could be."""
    if not leg.open_first:
        return ''
    words = say(leg.open_first, leg.open_last)
    return words if leg.fewest == leg.most else f'{words} for sure' if leg.fewest else f'some time in {words}'


def also_then(tour, first, last):
    """What else is on the calendar in those days: [(name, first, last, show or None)]. With no tour, every show is on
    the map already."""
    out = []
    others = Show.objects.select_related('venue', 'scene').exclude(tour=tour) if tour else Show.objects.none()
    for show in others.exclude(status__in=FELL_THROUGH):
        days = show.days()
        if days and days[0] <= last and days[-1] >= first:
            out.append((show.place, days[0], days[-1], show))
    for a in Appointment.objects.filter(start__lte=last).filter(Q(end__gte=first) | Q(end__isnull=True, start__gte=first)):
        out.append((('🤫 ' if a.hush else '') + a.title, a.start, a.end or a.start, None))
    return sorted(out, key=lambda x: x[1])


def picture(tour, shows):
    """All the page draws: the stops, the legs and what could fill them, the strip of days. With no tour, a leg with
    RUNS_APART days clear isn't one: it's the end of one run and the start of another."""
    stops, legs, off = path(shows)
    apart = [tour is None and one.fewest >= RUNS_APART for one in legs]
    spots = known() if not all(apart) else []
    data = {'stops': [], 'legs': [], 'bars': [], 'also': [], 'undated': []}
    for show in off:                          # we know where, and not when
        if show.status not in FELL_THROUGH and not show.days() and (at := where(show)):
            data['undated'].append({'pk': show.pk, 'name': show.place, 'at': at, 'status': show.status,
                                    'when': show.date_note or 'no days yet'})
    on = [s.at for s in stops] + [u['at'] for u in data['undated']]
    for n, s in enumerate(stops, 1):
        data['stops'].append({
            'n': n, 'name': s.name, 'at': s.at, 'settled': s.settled, 'loose': s.loose, 'shows': len(s.shows),
            'status': max((x.status for x in s.shows), key=lambda st: [k for k, _ in Show.STATUSES].index(st)),
            'when': s.when, 'first': s.first.isoformat(), 'last': s.last.isoformat(), 'pk': s.shows[0].pk})
        for x in s.shows:
            days = x.days()
            data['bars'].append({'n': n, 'pk': x.pk, 'name': x.place, 'status': x.status, 'settled': x.settled,
                                 'when': say_days(days), 'days': [d.isoformat() for d in days]})
    fills = []
    for one, broken in zip(legs, apart):
        fill = on_the_way(one, spots, on) if one.most and not broken else []
        fills.append(fill)
        data['legs'].append({'miles': one.miles, 'open': say_open(one), 'order': one.order, 'far': one.far, 'fill': fill,
                             'apart': broken,
                             'when': say_when(one),
                             'days': f'{one.open_first} to {one.open_last}' if one.open_first else ''})
    if stops:
        first, last = min(s.first for s in stops), max(s.last for s in stops)
        data['first'], data['last'] = first.isoformat(), last.isoformat()
        data['also'] = [{'name': name, 'first': a.isoformat(), 'last': b.isoformat(), 'when': say(a, b)}
                        for name, a, b, _ in also_then(tour, first, last)]
    # The list under the map: each stop, then what's between it and the next.
    rows = [{'n': n, 'stop': s, 'when': s.when, 'leg': one, 'open': say_open(one) if one else '',
             'fill': fill, 'apart': broken, 'days': f'{one.open_first} to {one.open_last}' if one and one.open_first else '',
             'open_when': say_when(one) if one else ''}
            for n, (s, one, fill, broken) in enumerate(zip(stops, [*legs, None], [*fills, []], [*apart, False]), 1)]
    return data, rows, off
