"""A thing on the calendar that is a show of ours after all, or a show that isn't (Justin, #interfaces.whirly, 30 Dec
2026: "what if it _is_ a show of ours? I don't have a way to correct / transition it"; and someone else's show, "then
later get asked to guest-in or open, which then does make it a show of ours").

On the page of what was read from a paste, a card is turned into the other kind before it's saved. On a calendar
entry's own page, the entry becomes a show. A calendar entry has a title and a show has a place, so the place is
guessed from the title, for a person to look over, and the title is kept in the show's notes.
"""

import re
from datetime import date

from django.db import router, transaction

from . import calendar as cal
from . import reading
from .models import Appointment, Note, Show

AT = re.compile(r'^.+\s(?:at|@)\s+(\S.*)$', re.I)       # the last 'at': 'Live at Five at Sample Hall'
UNSAID = 'Not announced yet.'


def place_in(title, kind):
    """The place a calendar entry's title names: what follows 'at', or a festival itself; '' if it doesn't say."""
    title = (title or '').strip()
    found = AT.match(title)
    return found[1].strip() if found else title if kind == Appointment.FESTIVAL else ''


def notes_of(title, venue, url, hush, notes):
    """A show's notes from a calendar entry: what it says that a show has no field for, each once."""
    lines = [title if title != venue else '', url, UNSAID if hush else '']
    return '\n'.join([line for line in lines if line and line not in (notes or '')] + [notes or '']).strip()


def over(card):
    """A pasted event's card as a show's, or a show's as an event's. What only the other kind has a field for stays on
    the card, out of sight, for turning it back."""
    sorted_as = (card.get('found') or {}).get('sort')           # a venue looked up is the same venue; a festival's days aren't its
    card = {k: v for k, v in card.items() if k != 'left_out' and (sorted_as == 'venue' or k not in ('found', 'filled', 'wiki_off'))}
    if card['kind'] == 'event':
        title, start, end = card.get('title') or '', card.get('start') or '', card.get('end') or ''
        venue = card.get('place') or place_in(title, card.get('what'))
        return {'contact': '', 'date_note': '', **card, 'kind': 'show', 'venue': venue,
                'scene': card.get('scene') or reading.scene_of(venue),
                'date': '' if end else start, 'maybe_dates': f'{start} to {end}' if start and end else '',
                'show_type': card.get('show_type') or (Show.FESTIVAL if card.get('what') == Appointment.FESTIVAL else ''),
                'status': Show.HELD, 'notes': notes_of(title, venue, card.get('url'), card.get('hush'), card.get('notes'))}
    notes = [card.get('notes') or '']
    try:
        days = [card['date']] if card.get('date') else [d.isoformat() for d in cal.parse_dates(card.get('maybe_dates'))]
    except ValueError:                                  # words nobody can read as days: a person sees them
        days = []
        notes.append(card['maybe_dates'])
    run = len(days) > 1 and (date.fromisoformat(days[-1]) - date.fromisoformat(days[0])).days == len(days) - 1
    if len(days) > 1 and not run:
        notes.append('Maybe ' + card['maybe_dates'])
    if card.get('date_note') and not days:
        notes.append(card['date_note'])
    return {'url': '', 'hush': False, **card, 'kind': 'event', 'title': card.get('title') or card.get('venue') or card.get('scene') or '',
            'place': card.get('venue') or '', 'scene': card.get('scene') or '',
            'start': days[0] if days else '', 'end': days[-1] if run else '',
            'what': Appointment.FESTIVAL if card.get('show_type') == Show.FESTIVAL else Appointment.SHOW,
            'notes': '\n'.join(n for i, n in enumerate(notes) if n and n not in notes[:i])}


def into_show(item, show, who):
    """Save `show`, made from the calendar entry `item`, and take the entry off the calendar: the show is on it."""
    show.notes = notes_of(item.title, show.venue.name if show.venue else '', item.url, item.hush, item.notes)
    with transaction.atomic(using=router.db_for_write(Show)):
        show.save()
        Note.objects.create(show=show, kind=Note.STATUS, written_by=who,
                            body=f'{show.status}: added, from the calendar, where it was “{item.title}”')
        item.delete()
    return show
