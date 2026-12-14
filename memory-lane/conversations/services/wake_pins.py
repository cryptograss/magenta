"""Pinned wakes: an emergent's pill in voice mode, pressed, wakes it on every voice memo its presser posts in that
Mood (Justin, #ramp, 11 Dec 2026, driving in voice mode: three memos heard as "at magenta" or "Matt Magent" woke
magent look-only or not at all; "leave it on for a whole session").

A memo of theirs then reaches the emergent as an @mention of it would (views_moods.api_mentions), with the same
tools: the poller judges the post's sender as it does any mention's. Only a memo: the pin is there because speech
loses the @, and what's typed keeps it. A typed post goes to the Mood's discretion dial as ever (Justin, #emergence,
14 Dec 2026: "I thought it only applied on the device, and only at the time of sending the message" -- a pin had
woken magent on every typed post in #general, around "reserved"). Leaving voice mode lets go of every pin
(unpin_all), and a pin left on lasts a day at most (7,200 blocks), so none wakes an emergent for good.
"""

from datetime import timedelta

PINNED_FOR = timedelta(hours=24)


def spoken(text):
    """Whether a post carries a voice memo: the only kind a pin wakes on."""
    from .voice import _MEMO
    return bool(_MEMO.search(text or ''))


def pin(person, mood, emergent, on, now=None):
    from django.utils import timezone
    from conversations.models import WakePin
    now = now or timezone.now()
    return WakePin.objects.create(person=person, mood=mood, emergent=emergent, on=bool(on),
                                  until=now + PINNED_FOR if on else None)


def unpin_all(person, now=None):
    """Lets go of every pin `person` has on, in every Mood (voice mode left). The Moods it let go in."""
    from django.utils import timezone
    from conversations.models import WakePin
    now = now or timezone.now()
    on = {}
    for row in WakePin.objects.filter(person=person, created_at__gt=now - PINNED_FOR).order_by('created_at'):
        on[(row.mood, row.emergent)] = row.on and (row.until is None or row.until > now)
    let_go = sorted(key for key, still in on.items() if still)
    for mood, emergent in let_go:
        pin(person, mood, emergent, False, now=now)
    return sorted({mood for mood, _ in let_go})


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
