"""Public facts Whirly once kept, folded into the row's private notes on their way out.

Whirly kept a venue's town, state, website and coordinates, and a scene's region and coordinates, until
16 Dec 2026, when they went to PickiPedia only. Anything typed into those columns isn't dropped: it goes
into the row's notes under a line saying it belongs on the PickiPedia page, for a person to move there.
Used by migration 0006 (rows already in Whirly's own database) and by whirly_move_to_own_db (rows still
in magenta's, at an older migration).
"""

HEAD = 'Kept in Whirly before 16 Dec 2026; it belongs on the PickiPedia page:'

# table: (PickiPedia's template, {column: the template's parameter})
GONE = {
    'whirly_venue': ('Venue', {'city': 'city', 'region': 'state', 'website': 'website',
                               'latitude': 'lat', 'longitude': 'lon'}),
    'whirly_scene': ('Scene', {'region': 'region', 'latitude': 'lat', 'longitude': 'lon'}),
}


def fold(notes, template, values):
    """notes, with the non-empty {parameter: value} added under HEAD, as the template's call to paste
    into the page; notes as they were if every value is empty."""
    kept = [f'{k}={v}' for k, v in values.items() if v not in (None, '')]
    if not kept:
        return notes or ''
    return '\n'.join(filter(None, [(notes or '').rstrip(), HEAD, '{{' + template + '|' + '|'.join(kept) + '}}']))
