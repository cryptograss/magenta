"""Waking, lent to a PickiPedia sign-in for a day at most (Justin, #ops, 14 Dec 2026: "I'd like for core users to
be able to temporarily bestow emergent-waking authority onto wiki users. Max of 24 hours." Then: "I'd like to be
able to lend tool-use as well.").

Someone signed in with an SSH key lends it in any Mood:

    /lend <name> [hours]          their @emergent wakes it, look-only
    /lend <name> tools [hours]    their @emergent wakes it with its full tools, as the lender's own would
    /lend <name> off              taken back

24 hours if no hours are said, and never more. The command is posted as written, so the Mood shows who lent what
to whom, with a line under it saying what it did ("🔑 skyler may wake emergents, look-only, until 21 Dec 00:33Z").
A loan lends waking only: settings still take an SSH key (mood_auth.key_device). A key holder lends what they have: their own mention already wakes an emergent with its tools.

While it's lent, each post <name> makes from a PickiPedia sign-in is marked as it's made (its client_version gets
'/lent', and '/tools' for a loan of tools; views_auth.web_client). A post is judged by the moment it was made: one
made under a loan still counts after the loan ends, and one made before it never does. The post stays tier 'wiki';
its turn says 'lent': 'look' or 'tools', and who lent it, and the poller gives full tools only for 'tools'
(mood_poller.lent_tools) and tells the woken emergent whose loan it is.

Rows are only added, as wake pins are: the newest for a person is in force, and the rest say when each loan ran.
"""

import re
from datetime import timedelta

LENT_FOR = timedelta(hours=24)  # the most a loan runs, and how long one runs if no hours are said
FORM = '/lend <name> [tools] [hours, 24 at most], or /lend <name> off'
DONE_MARK = '🔑 '  # the line under a /lend that says what it did, as posted (views_auth.api_say)
_COMMAND = re.compile(r'^/lend(?:\s|$)', re.I)
_OFF = ('off', 'back', 'end', 'stop', '0')


class Refused(Exception):
    pass


def parse(text):
    """(name, hours or None for 'off', tools) if `text` is a /lend command; None if it isn't one; Refused if it's
    one that can't be."""
    if not _COMMAND.match(text or ''):
        return None
    words = text.split()[1:]
    if not 1 <= len(words) <= 3:
        raise Refused(FORM)
    name = words[0].lstrip('@').lower()
    if not re.fullmatch(r'[a-z0-9_.-]{1,64}', name):
        raise Refused(f'"{words[0]}" is no one\'s name here. {FORM}')
    rest = [w.lower() for w in words[1:]]
    if len(rest) == 1 and rest[0] in _OFF:
        return name, None, False
    tools = bool(rest) and rest[0] == 'tools'
    if tools:
        rest = rest[1:]
    if len(rest) > 1:
        raise Refused(FORM)
    if not rest:
        return name, LENT_FOR.total_seconds() / 3600, tools
    m = re.fullmatch(r'(\d+(?:\.\d+)?)h?', rest[0])
    if not m or float(m.group(1)) <= 0:
        raise Refused(f'"{rest[0]}": hours, or off. {FORM}')
    hours = float(m.group(1))
    if hours > LENT_FOR.total_seconds() / 3600:
        raise Refused(f'{rest[0]} is more than a day: 24 hours at most.')
    return name, hours, tools


def may_lend(device):
    """Only a person signed in with an SSH key lends waking."""
    return device is not None and device.tier == 'key' and device.entity.is_biological_human


def lend(person, by, hours, tools=False, now=None):
    """Lend waking to `person` (a name) for `hours`, with tools or not; or take it back (hours None). The new row."""
    from django.utils import timezone
    from conversations.models import WakeLoan
    now = now or timezone.now()
    if hours is None:
        return WakeLoan.objects.create(person=person, lent_by=by, on=False, until=None)
    hours = min(float(hours), LENT_FOR.total_seconds() / 3600)
    return WakeLoan.objects.create(person=person, lent_by=by, on=True, tools=bool(tools),
                                   until=now + timedelta(hours=hours))


def at(person, when):
    """The loan `person` held at `when` (its row), or None."""
    from conversations.models import WakeLoan
    row = (WakeLoan.objects.filter(person=person, created_at__lte=when, created_at__gt=when - LENT_FOR)
           .order_by('-created_at', '-id').first())
    return row if row and row.on and row.until and row.until > when else None


def lent(person, now=None):
    """The loan `person` holds now (its row), or None."""
    from django.utils import timezone
    return at(person, now or timezone.now())


def command(text, device, now=None):
    """Run a /lend command from `device`: the note to show its sender, or None if `text` isn't one. Refused,
    saying why, if it can't run."""
    from conversations.models import ThinkingEntity
    asked = parse(text)
    if asked is None:
        return None
    if not may_lend(device):
        raise Refused('only someone signed in with an SSH key lends waking')
    name, hours, tools = asked
    who = ThinkingEntity.objects.filter(name=name).first()
    if who is None or not who.is_biological_human:
        raise Refused(f'no person here is called {name}: they sign in with PickiPedia once first')
    if name == device.entity_id:
        raise Refused('you wake emergents already')
    row = lend(name, device.entity_id, hours, tools=tools, now=now)
    if not row.on:
        return f'{name} no longer wakes emergents from a PickiPedia sign-in'
    how = 'with their full tools' if row.tools else 'look-only'
    return f'{name} may wake emergents, {how}, until {row.until:%d %b %H:%M}Z'
