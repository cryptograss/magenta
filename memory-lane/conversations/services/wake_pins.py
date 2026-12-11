"""Pinned wakes: an emergent's pill in voice mode, pressed, wakes it on everything its presser posts in that Mood
(Justin, #ramp, 11 Dec 2026, driving in voice mode: three memos heard as "at magenta" or "Matt Magent" woke magent
look-only or not at all; "leave it on for a whole session").

A post of theirs then reaches the emergent as an @mention of it would (views_moods.api_mentions), with the same
tools: the poller judges the post's sender as it does any mention's. Pinned for a day at most (7,200 blocks), so
one left on doesn't wake an emergent on everything for good.
"""

from datetime import timedelta

PINNED_FOR = timedelta(hours=24)


def pin(person, mood, emergent, on, now=None):
    from django.utils import timezone
    from conversations.models import WakePin
    now = now or timezone.now()
    return WakePin.objects.create(person=person, mood=mood, emergent=emergent, on=bool(on),
                                  until=now + PINNED_FOR if on else None)


def pinned(person, mood, now=None):
    """The emergents `person` has pinned in `mood` now."""
    from django.utils import timezone
    from conversations.models import WakePin
    now = now or timezone.now()
    newest = {}
    for row in WakePin.objects.filter(person=person, mood=mood, created_at__gt=now - PINNED_FOR).order_by('created_at'):
        newest[row.emergent] = row
    return sorted(e for e, row in newest.items() if row.on and (row.until is None or row.until > now))


class Pins:
    """Every pin of one emergent's lately, to ask of many posts whether each was made while it was pinned."""

    def __init__(self, emergent, since=None):
        from conversations.models import WakePin
        rows = WakePin.objects.filter(emergent=emergent)
        if since is not None:
            rows = rows.filter(created_at__gt=since - PINNED_FOR)
        self.rows = {}
        for row in rows.order_by('created_at'):
            self.rows.setdefault((row.person, row.mood), []).append(row)

    def __bool__(self):
        return bool(self.rows)

    def at(self, person, mood, when):
        """Whether `person`'s post in `mood` at `when` came while they had this emergent pinned there."""
        state = None
        for row in self.rows.get((person, mood), ()):
            if row.created_at > when:
                break
            state = row
        return bool(state and state.on and (state.until is None or state.until > when))
