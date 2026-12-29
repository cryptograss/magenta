"""What a show or a tour brings in and costs (Justin, #interfaces.whirly, 29 Dec 2026: "Tour money sounds good").

Far out, most of it is a guess, so an amount may be a range, and what's added up is a range too: the least that would
be left over, and the most. Once it's known what something really came to, that is counted instead. In dollars."""

import re
from datetime import date
from decimal import Decimal, InvalidOperation

from .models import Money, Show

MOST = Decimal('9999999')
_AMOUNT = r'\$?\s*(\d[\d,]*(?:\.\d{1,2})?|\.\d{1,2})\s*(k)?'
_ONE = re.compile(rf'\s*{_AMOUNT}\s*', re.I)
_TWO = re.compile(rf'\s*{_AMOUNT}\s*(?:-|–|—|\bto\b)\s*{_AMOUNT}\s*', re.I)


def _dollars(digits, k):
    try:
        n = Decimal(digits.replace(',', '')) * (1000 if k else 1)
    except InvalidOperation:
        raise ValueError(f"can't read '{digits}' as money") from None
    if n > MOST:
        raise ValueError("that's more money than there is on this tour")
    return n


def read(text):
    """'500', '$1,200', '200-600', '1.5k to 2k' -> (least, most). ValueError for anything else."""
    if m := _TWO.fullmatch(text or ''):
        a, b = _dollars(m[1], m[2] or (m[4] if Decimal(m[1].replace(',', '')) < 100 else '')), _dollars(m[3], m[4])
        return min(a, b), max(a, b)
    if m := _ONE.fullmatch(text or ''):
        return (_dollars(m[1], m[2]),) * 2
    raise ValueError(f"can't read '{(text or '').strip()}' as money: try 500, or 200 to 600")


def shown(n):
    """-1234.5 -> '−$1,234.50'; whole dollars without the cents."""
    n = Decimal(n)
    said = f'{abs(n):,.0f}' if n == n.to_integral_value() else f'{abs(n):,.2f}'
    return f"{'−' if n < 0 else ''}${said}"


def span(low, high):
    return shown(low) if low == high else f'{shown(low)} to {shown(high)}'


class Sum:
    """What lines add up to: in, out, and what's left, each (least, most)."""

    def __init__(self, lines=()):
        self.came = [Decimal(0), Decimal(0)]
        self.went = [Decimal(0), Decimal(0)]
        self.pays = False                          # whether anything here brings money in
        for line in lines:
            low, high = line.counted
            side = self.came if line.comes_in else self.went
            side[0] += low
            side[1] += high
            self.pays = self.pays or line.comes_in

    def __add__(self, other):
        out = Sum()
        out.came = [a + b for a, b in zip(self.came, other.came)]
        out.went = [a + b for a, b in zip(self.went, other.went)]
        out.pays = self.pays or other.pays
        return out

    @property
    def low(self):
        return self.came[0] - self.went[1]

    @property
    def high(self):
        return self.came[1] - self.went[0]

    @property
    def in_shown(self):
        return span(*self.came)

    @property
    def out_shown(self):
        return span(*self.went)

    @property
    def left_shown(self):
        return span(self.low, self.high)


def of_tour(tour, shows):
    """What a tour's page says of its money. A show that fell through counts only for what it really came to: a room
    that couldn't be cancelled is still paid for."""
    lines = {}
    for line in Money.objects.filter(show__in=[s.pk for s in shows]):
        lines.setdefault(line.show_id, []).append(line)
    rows, all_, sure, unpaid = [], Sum(tour.money.all()), Sum(tour.money.all()), 0
    for s in sorted(shows, key=lambda s: (s.days() or [date.max])[0]):
        mine, off = lines.get(s.pk, []), s.status in (Show.DECLINED, Show.CANCELLED)
        total = Sum(line for line in mine if not off or line.came_to is not None)
        if off and not (total.came[1] or total.went[1]):
            continue
        rows.append((s, total, bool(mine)))
        all_ += total
        if s.confirmed or off:
            sure += total
        if not off and not total.pays:
            unpaid += 1
    # What each show with no pay on it yet has to bring for the least to come out even, to the dollar above.
    need = -(all_.low // unpaid) if unpaid and all_.low < 0 else None
    return {'rows': rows, 'own': Sum(tour.money.all()), 'all': all_, 'sure': sure, 'unpaid': unpaid,
            'need': shown(need) if need else '', 'any': any(has for _, _, has in rows) or tour.money.exists(),
            'confirmed': sum(1 for s, _, _ in rows if s.confirmed)}


def change(post, who, show=None, tour=None):
    """Do what a money form asks, on a show or a tour. False if it's some other form; ValueError in words."""
    form = post.get('form') or ''
    if not form.startswith('money_'):
        return False
    mine = Money.objects.filter(show=show, tour=tour)
    if form == 'money_add':
        kind = post.get('kind')
        if kind not in dict(Money.KINDS):
            raise ValueError('Say what sort of money it is')
        low, high = read(post.get('amount'))
        times = (post.get('times') or '1').strip()
        if not times.isdecimal() or not 1 <= int(times) <= 999:
            raise ValueError(f"'{times}' isn't a number of times, from 1 to 999")
        Money.objects.create(show=show, tour=tour, kind=kind, what=(post.get('what') or '').strip()[:200], low=low,
                             high=high, times=int(times), added_by=who)
        return True
    pk = post.get('line') or ''
    line = mine.filter(pk=pk).first() if pk.isdecimal() else None
    if line is None:
        raise ValueError('That line is gone')
    if form == 'money_drop':
        line.delete()
    elif form == 'money_came':
        typed = (post.get('came_to') or '').strip()
        low, high = read(typed) if typed else (None, None)
        if low != high:
            raise ValueError('What it came to is one amount, not a range')
        line.came_to = low
        line.save(update_fields=['came_to'])
    else:
        raise ValueError('Which form?')
    return True
