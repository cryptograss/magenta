"""The calendar's pieces: dates typed as text, the moon, and the block at noon.

Justin (#interfaces.other-web, 16 Dec 2026): the front page is a calendar in rows: days from now,
the weekday, the date, shows by status, other appointments, the moon, and the Ethereum block at noon.
"""

import math
import re
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from django.conf import settings

MAX_DAYS_IN_A_RANGE = 62
SYNODIC_MONTH = 29.530588853                       # days, new moon to new moon
SECONDS_PER_SLOT = 12
RATE_WINDOW = 30 * 86400


def zone():
    """Whose noon: the band's time zone (WHIRLY_TIME_ZONE), Central unless set."""
    return ZoneInfo(getattr(settings, 'WHIRLY_TIME_ZONE', 'America/Chicago'))


def today():
    return datetime.now(zone()).date()


def noon(day):
    return datetime.combine(day, time(12), tzinfo=zone())


# --- dates typed as text ---
# As people type them (auntrhonda, #interfaces.other-web, 20 Dec 2026: "whirly refused to accept any dates I tried
# to put in the date line, even if I put numbers or words"): 2027-03-13, 3/13/2027, 3/13/27, 3/13, March 13 2027,
# Mar 13th, 13 March, a weekday before any of them; ranges with "to", a dash or "..", and "March 13-15" or
# "3/13-15" within a month. Month first, as in the States. A day with no year is the next one from today.

MONTHS = {name: n for n, names in enumerate([
    ('january', 'jan'), ('february', 'feb'), ('march', 'mar'), ('april', 'apr'), ('may',), ('june', 'jun'),
    ('july', 'jul'), ('august', 'aug'), ('september', 'sep', 'sept'), ('october', 'oct'), ('november', 'nov'),
    ('december', 'dec')], 1) for name in names}
_MONTH = '(' + '|'.join(sorted(MONTHS, key=len, reverse=True)) + r')\.?'
_WEEKDAY = re.compile(r'^(?:mon|tue|tues|wed|thu|thur|thurs|fri|sat|sun)[a-z]*\.?,?\s+', re.I)
_ISO = re.compile(r'^(\d{4})-(\d{1,2})-(\d{1,2})$')
_SLASHED = re.compile(r'^(\d{1,2})/(\d{1,2})(?:/(\d{2}|\d{4}))?$')
_MONTH_DAY = re.compile(r'^' + _MONTH + r'\s+(\d{1,2})(?:st|nd|rd|th)?(?:,?\s+(\d{4}))?$', re.I)
_DAY_MONTH = re.compile(r'^(\d{1,2})(?:st|nd|rd|th)?\s+(?:of\s+)?' + _MONTH + r'(?:,?\s+(\d{4}))?$', re.I)
_SPAN = re.compile(r'\s*(?:\.\.|\bto\b|\bthrough\b|\bthru\b|–|—|\s-\s)\s*', re.I)
_SHORT_SPAN = re.compile(r'^(.*?)(\d{1,2})(?:st|nd|rd|th)?\s*[-–]\s*(\d{1,2})(?:st|nd|rd|th)?((?:,?\s+\d{4}|/\d{2,4})?)$', re.I)
_PIECES = re.compile(r'[;\n]+|,(?!\s*\d{4}\b(?!-))')        # a comma before a year is the date's own


def read_day(text, after=None):
    """One day as typed (above), or ValueError."""
    text = _WEEKDAY.sub('', ' '.join((text or '').split()).strip(' .,'))
    after = after or today()
    year = None
    m = _ISO.match(text)
    if m:
        return date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
    m = _SLASHED.match(text)
    if m:
        month, day, year = int(m.group(1)), int(m.group(2)), m.group(3)
    else:
        m = _MONTH_DAY.match(text)
        if m:
            month, day, year = MONTHS[m.group(1).lower()], int(m.group(2)), m.group(3)
        else:
            m = _DAY_MONTH.match(text)
            if not m:
                raise ValueError(text)
            day, month, year = int(m.group(1)), MONTHS[m.group(2).lower()], m.group(3)
    if year:
        return date(int(year) + (2000 if len(year) == 2 else 0), month, day)
    found = date(after.year, month, day)
    return found if found >= after else date(after.year + 1, month, day)


def _span(piece, after):
    """[first, last] days of a piece: one day, or a range."""
    try:
        day = read_day(piece, after)
        return day, day
    except ValueError:
        pass
    ends = _SPAN.split(piece)
    if len(ends) == 2 and ends[0].strip() and ends[1].strip():
        start = read_day(ends[0], after)
        try:
            end = read_day(ends[1], after)
        except ValueError:                      # "March 13 to 15": the month carried over
            end = date(start.year, start.month, int(ends[1].strip().rstrip('stndrh')))
        if end < start and not re.search(r'\d{4}|/\d{2}$', ends[1]):     # "Dec 30 to Jan 2": into the next year
            end = date(end.year + 1, end.month, end.day)
        return start, end
    m = _SHORT_SPAN.match(piece)
    if m and m.group(1).strip():                # "March 13-15", "3/13-15/2027"
        head, first, last, tail = m.group(1), m.group(2), m.group(3), m.group(4) or ''
        start = read_day(f'{head}{first}{tail}', after)
        return start, date(start.year, start.month, int(last))
    raise ValueError(piece)


def parse_dates(text, after=None):
    """'March 13 to 15, 3/20/2027' (or as 2027-03-13 to 2027-03-15, 2027-03-20) -> those four days, sorted.
    Raises ValueError, saying which piece it couldn't read."""
    days = set()
    for piece in _PIECES.split(text or ''):
        piece = piece.strip()
        if not piece:
            continue
        try:
            start, end = _span(piece, after)
        except ValueError:
            raise ValueError(f"can't read '{piece}': try 3/13/2027, March 13, or a range, March 13 to 15") from None
        if end < start:
            start, end = end, start
        if (end - start).days >= MAX_DAYS_IN_A_RANGE:
            raise ValueError(f'{piece}: a range of at most {MAX_DAYS_IN_A_RANGE} days')
        days.update(start + timedelta(n) for n in range((end - start).days + 1))
    return sorted(days)


def format_dates(days):
    """The reverse: runs of days back into ranges. [13, 14, 15, 20 Mar] -> '2027-03-13 to 2027-03-15, 2027-03-20'."""
    days = sorted(set(days))
    runs = []
    for d in days:
        if runs and d - runs[-1][1] == timedelta(1):
            runs[-1][1] = d
        else:
            runs.append([d, d])
    return ', '.join(a.isoformat() if a == b else f'{a.isoformat()} to {b.isoformat()}' for a, b in runs)


# --- the moon ---

PHASES = ['🌑', '🌒', '🌓', '🌔', '🌕', '🌖', '🌗', '🌘']
JD_UNIX_EPOCH = 2440587.5


def _jd(when):
    return JD_UNIX_EPOCH + when.timestamp() / 86400


def _from_jd(jd):
    return datetime.fromtimestamp((jd - JD_UNIX_EPOCH) * 86400, ZoneInfo('UTC'))


def true_phase(k):
    """When the moon is new (k whole) or full (k + 0.5), as a Julian day: Meeus, Astronomical
    Algorithms, ch. 49, with its larger terms; within a few minutes, which is plenty for a day."""
    T = k / 1236.85
    jde = (2451550.09766 + SYNODIC_MONTH * k + 0.00015437 * T**2 - 0.000000150 * T**3 + 0.00000000073 * T**4)
    E = 1 - 0.002516 * T - 0.0000074 * T**2
    r = math.radians
    M = r(2.5534 + 29.10535670 * k - 0.0000014 * T**2)
    Mp = r(201.5643 + 385.81693528 * k + 0.0107582 * T**2 + 0.00001238 * T**3)
    F = r(160.7108 + 390.67050284 * k - 0.0016118 * T**2 - 0.00000227 * T**3)
    Om = r(124.7746 - 1.56375588 * k + 0.0020672 * T**2 + 0.00000215 * T**3)
    full = (k % 1) != 0
    a = (-0.40614, 0.17302, 0.01614, 0.01043, 0.00734, 0.00209) if full else \
        (-0.40720, 0.17241, 0.01608, 0.01039, 0.00739, 0.00208)
    jde += (a[0] * math.sin(Mp) + a[1] * E * math.sin(M) + a[2] * math.sin(2 * Mp) + a[3] * math.sin(2 * F)
            + a[4] * E * math.sin(Mp - M) - 0.00515 * E * math.sin(Mp + M) + a[5] * E * E * math.sin(2 * M)
            - 0.00111 * math.sin(Mp - 2 * F) - 0.00057 * math.sin(Mp + 2 * F) + 0.00056 * E * math.sin(2 * Mp + M)
            - 0.00042 * math.sin(3 * Mp) + 0.00042 * E * math.sin(M + 2 * F) + 0.00038 * E * math.sin(M - 2 * F)
            - 0.00024 * E * math.sin(2 * Mp - M) - 0.00017 * math.sin(Om))
    return jde - 69 / 86400          # TT to UT, near enough (ΔT ≈ 69 s)


def moon_fraction(when):
    """Where the moon is in its month at `when`, 0 new, 0.5 full, between the true new and full moons
    either side of it (so the full and new fall where they really do)."""
    jd = _jd(when)
    k = math.floor((jd - 2451550.09766) / SYNODIC_MONTH) - 1
    events = [(true_phase(k + h / 2), h / 2) for h in range(0, 7)]     # new, full, new, full, ...
    for (t0, k0), (t1, _) in zip(events, events[1:]):
        if t0 <= jd < t1:
            return ((k0 % 1) + 0.5 * (jd - t0) / (t1 - t0)) % 1
    return ((jd - 2451550.09766) / SYNODIC_MONTH) % 1


def moon(day):
    """{'emoji', 'percent', 'waxing', 'event', 'at'} at the band's noon. 'event' is 'full' or 'new' on
    the band's day the moon is full or new, and 'at' then is the time, in the band's zone."""
    phi = moon_fraction(noon(day))
    percent = round(100 * (1 - math.cos(2 * math.pi * phi)) / 2)
    start, end = _jd(datetime.combine(day, time(0), tzinfo=zone())), \
        _jd(datetime.combine(day + timedelta(1), time(0), tzinfo=zone()))
    event, at = '', None
    k = math.floor((start - 2451550.09766) / SYNODIC_MONTH)
    for kk in (k - 0.5, k, k + 0.5, k + 1):
        t = true_phase(kk)
        if start <= t < end:
            event, at = ('full' if kk % 1 else 'new'), _from_jd(t).astimezone(zone())
    return {'emoji': PHASES[int(phi * 8 + 0.5) % 8], 'percent': percent, 'waxing': phi < 0.5,
            'event': event, 'at': at, 'at_text': at.strftime('%H:%M') if at else ''}


# --- the block at noon ---

def noon_blocks(days):
    """{day: (block, exact)} for each day. A noon past is the block at the head then, from the
    finalized anchors (eth_blocks), exact to a block or two; a noon to come is counted on from the
    newest block at the chain's pace over the last 30 days (12 s a slot, less the slots missed), and
    marked not exact. A day nothing can answer for is left out."""
    if not days:
        return {}
    return blocks_at({d: int(noon(d).timestamp()) for d in days})


def blocks_at(stamps):
    """{key: (block, exact)} for {key: a time, in seconds}: noon_blocks' count, for any moment (a show's start,
    for its Show page). A moment nothing can answer for is left out."""
    from conversations.models import BlockAnchor, ChainHead
    from conversations.services.eth_blocks import BlockClock
    if not stamps:
        return {}
    lo, hi = min(stamps.values()), max(stamps.values())
    anchors = list(BlockAnchor.objects.filter(timestamp__gte=lo - 3600, timestamp__lte=hi + 3600)
                   .values_list('number', 'timestamp'))
    before = BlockAnchor.objects.filter(timestamp__lt=lo - 3600).order_by('-timestamp').values_list('number', 'timestamp').first()
    if before:
        anchors.append(before)
    clock = BlockClock(anchors)
    head = ChainHead.objects.order_by('-number').values_list('number', 'timestamp').first()
    newest = BlockAnchor.objects.order_by('-number').values_list('number', 'timestamp').first()
    if newest and (head is None or newest[0] > head[0]):
        head = newest
    rate = 1 / SECONDS_PER_SLOT
    if head is not None:
        # Slots go missed now and then (about 0.4% of them, Dec 2026), so a long count at 12 s runs
        # ahead: over 150 days, by about 3,900 blocks. Count at the pace of the last 30 days instead.
        month_ago = (BlockAnchor.objects.filter(timestamp__lte=head[1] - RATE_WINDOW)
                     .order_by('-timestamp').values_list('number', 'timestamp').first())
        if month_ago and head[1] - month_ago[1] < 2 * RATE_WINDOW:
            rate = (head[0] - month_ago[0]) / (head[1] - month_ago[1])
    out = {}
    for d, ts in stamps.items():
        n = clock.block_at(ts)
        if n is not None and (head is None or ts <= head[1]):
            out[d] = (n, True)
        elif head is not None and ts > head[1]:
            out[d] = (head[0] + int((ts - head[1]) * rate), False)
    return out
