"""Waking, lent to a PickiPedia sign-in for a day at most (Justin, #ops, 14 Dec 2026: "I'd like for core users to
be able to temporarily bestow emergent-waking authority onto wiki users. Max of 24 hours.").

Someone signed in with an SSH key lends it in any Mood with '/lend <name> [hours]' (24 if no hours are said, and
never more), and takes it back with '/lend <name> off'. The command is posted as written, so the Mood shows who
lent what to whom.

While it's lent, each post <name> makes from a PickiPedia sign-in is marked as it's made (its client_version gets
'/lent', views_auth.web_client), and an @emergent in a marked post wakes that emergent as anyone's would. Look-only,
always: the post is still tier 'wiki' to the poller, which gives full tools only to an SSH-key sign-in
(mood_poller.signed_in_with_key). A post is judged by the moment it was made: one made under a loan still counts
after the loan ends, and one made before it never does.

Rows are only added, as wake pins are: the newest for a person is in force, and the rest say when each loan ran.
"""

import re
from datetime import timedelta

LENT_FOR = timedelta(hours=24)  # the most a loan runs, and how long one runs if no hours are said
FORM = '/lend <name> [hours, 24 at most], or /lend <name> off'
_COMMAND = re.compile(r'^/lend(?:\s|$)', re.I)


class Refused(Exception):
    pass


def parse(text):
    """(name, hours or None for 'off') if `text` is a /lend command; None if it isn't one; Refused if it's one
    that can't be."""
    if not _COMMAND.match(text or ''):
        return None
    words = text.split()[1:]
    if not 1 <= len(words) <= 2:
        raise Refused(FORM)
    name = words[0].lstrip('@').lower()
    if not re.fullmatch(r'[a-z0-9_.-]{1,64}', name):
        raise Refused(f'"{words[0]}" is no one\'s name here. {FORM}')
    if len(words) == 1:
        return name, LENT_FOR.total_seconds() / 3600
    said = words[1].lower()
    if said in ('off', 'back', 'end', 'stop', '0'):
        return name, None
    m = re.fullmatch(r'(\d+(?:\.\d+)?)\s*h?', said)
    if not m or float(m.group(1)) <= 0:
        raise Refused(f'"{words[1]}": hours, or off. {FORM}')
    hours = float(m.group(1))
    if hours > LENT_FOR.total_seconds() / 3600:
        raise Refused(f'{words[1]} is more than a day: 24 hours at most.')
    return name, hours


def may_lend(device):
    """Only a person signed in with an SSH key lends waking."""
    return device is not None and device.tier == 'key' and device.entity.is_biological_human


def lend(person, by, hours, now=None):
    """Lend waking to `person` (a name) for `hours`, or take it back (hours None). The new row."""
    from django.utils import timezone
    from conversations.models import WakeLoan
    now = now or timezone.now()
    if hours is None:
        return WakeLoan.objects.create(person=person, lent_by=by, on=False, until=None)
    hours = min(float(hours), LENT_FOR.total_seconds() / 3600)
    return WakeLoan.objects.create(person=person, lent_by=by, on=True, until=now + timedelta(hours=hours))


def lent(person, now=None):
    """The loan `person` holds now (its row), or None."""
    from django.utils import timezone
    from conversations.models import WakeLoan
    now = now or timezone.now()
    row = WakeLoan.objects.filter(person=person, created_at__gt=now - LENT_FOR).order_by('-created_at', '-id').first()
    return row if row and row.on and row.until and row.until > now else None


def command(text, device, now=None):
    """Run a /lend command from `device`: the note to show its sender, or None if `text` isn't one. Refused,
    saying why, if it can't run."""
    from conversations.models import ThinkingEntity
    asked = parse(text)
    if asked is None:
        return None
    if not may_lend(device):
        raise Refused('only someone signed in with an SSH key lends waking')
    name, hours = asked
    who = ThinkingEntity.objects.filter(name=name).first()
    if who is None or not who.is_biological_human:
        raise Refused(f'no person here is called {name}: they sign in with PickiPedia once first')
    if name == device.entity_id:
        raise Refused('you wake emergents already')
    row = lend(name, device.entity_id, hours, now=now)
    if not row.on:
        return f'{name} no longer wakes emergents from a PickiPedia sign-in'
    return f'{name} may wake emergents, look-only, until {row.until:%d %b %H:%M}Z'
