"""A confirmed show's page on PickiPedia, made and kept up from Whirly at the press of a button (Justin,
#interfaces.other-web, 19 Dec 2026: "a button to make its show page automatically, and also that button can update
the info of the show page").

An Artificial Dumb: nothing here is a model's. The page says what people typed into Whirly, in Template:Show's
own words: the artists (Whirly's setting), the venue, the date, doors and show times, and the block the show
starts at. A show to come has no block yet, so it is counted on from the chain's head at its pace over the last
30 days (calendar.blocks_at), for the show time on the venue's clock, eight in the evening if none is given; the
page says that it is a projection. Its title is Show:<prefix>-<block>, as Template:Show names them.

Pressed again, only the {{Show}} template's own lines that Whirly knows are brought up to date (venue, date,
doors, show time); everything else on the page stays as people left it: the poster, the price, the ensemble,
the prose. The block is left alone unless the show has moved by more than six hours, so a block set by hand
after the night, or an older projection the title is named for, is not shuffled by a block or two.

One show, one page. A show Whirly has no page for may have one already, made by hand or by an emergent before
Whirly knew of the show (Show:JustinHolmes-26985417, Dee's on 1 Feb 2027, was: its block a projection made a week
before this one, 140 blocks off, so the title counted here would have been a second page for the same night).
So before a page is made, the wiki is asked for ours near that night (already): one at the same venue is the
show's page, and is brought up to date; one at another venue, or several, and nothing is written until a person
says which, in the show's own "Its Show page" field. A title that is a redirect is followed to the page it
points at, never written over.

It goes up from magenta's wiki bot (conversations/services/todo_ticks.Bot), as a picture does
(services/wiki_upload.py): nothing here can act as a person on the wiki. The edit's summary names who pressed.
Deal terms, lodging, contacts and notes never go: they are Whirly's private half.
"""

import re
from datetime import datetime, time

from . import calendar as cal
from . import prefs

ASSUMED_TIME = time(20, 0)
MOVED = 1800                     # blocks, six hours: a show's block is rewritten only if it's further off than this
OURS = ('venue', 'date', 'doors_time', 'show_time')      # the lines brought up to date on a page that exists


class ShowPageError(Exception):
    """Why the page can't be made, to tell whoever pressed."""


def enabled():
    from conversations.services import todo_ticks
    return todo_ticks.enabled()


def zone_of(show):
    from zoneinfo import ZoneInfo
    return ZoneInfo(show.time_zone) if show.time_zone else cal.zone()


def starts(show):
    """(when the music starts, whether the hour is assumed): the show time on the venue's clock, or eight."""
    return datetime.combine(show.date, show.show_time or ASSUMED_TIME, tzinfo=zone_of(show)), show.show_time is None


def clock(t):
    """'8:00 PM', as Template:Show's examples write a time."""
    return f'{t.hour % 12 or 12}:{t.minute:02d} {"AM" if t.hour < 12 else "PM"}'


def long_date(d):
    return f'{d:%A}, {d:%B} {d.day}, {d.year}'


def facts(show):
    """What Whirly says of the show, as Template:Show's parameters; and the block, with whether it is exact."""
    if not show.confirmed:
        raise ShowPageError('a show gets its page once it is confirmed')
    if not show.date:
        raise ShowPageError('it needs its date first')
    if not show.venue:
        raise ShowPageError('it needs a venue: a Show page is for a night at a place')
    when, _ = starts(show)
    found = cal.blocks_at({'show': int(when.timestamp())}).get('show')
    if not found:
        raise ShowPageError("the block clock here can't say what block that is")
    params = {'venue': show.venue.wiki_title or show.venue.name, 'blockheight': str(found[0]),
              'date': long_date(show.date)}
    if show.doors_time:
        params['doors_time'] = clock(show.doors_time)
    if show.show_time:
        params['show_time'] = clock(show.show_time)
    return params, found[1]


# --- the {{Show}} template on a page ---

def find(text):
    """(start, end, [(key, value)]) for the page's {{Show ...}}: where it sits, and its parameters in order; None if none."""
    from poller.wiki_rules import _split_top
    at = -1
    for i in range(len(text)):
        if text.startswith('{{Show', i) and text[i + 6:i + 7] in ('|', '}', '\n', ' '):
            at = i
            break
    if at < 0:
        return None
    depth, j = 0, at
    while j < len(text):
        two = text[j:j + 2]
        if two == '{{':
            depth, j = depth + 1, j + 2
        elif two == '}}':
            depth, j = depth - 1, j + 2
            if not depth:
                break
        else:
            j += 1
    if depth:
        return None
    params = []
    for part in _split_top(text[at + 2:j - 2])[1:]:
        key, eq, value = part.partition('=')
        if eq:
            params.append((key.strip(), value.strip()))
    return at, j, params


def template(params):
    return '{{Show\n' + ''.join(f'|{key}={value}\n' for key, value in params) + '}}'


def projection_note(show):
    when, assumed = starts(show)
    zone = show.time_zone or str(cal.zone())
    hour = f'{clock(when.timetz())}, {zone} time' + (' (no show time is given yet, so eight is assumed)' if assumed else '')
    return (f"''The block above is a projection for {hour}, counted on from the chain's head at its pace over the "
            "last 30 days. Once the show has happened, the page moves to the block it began at.''")


def fresh(show, params, exact, wiki_name=''):
    """A new Show page's text."""
    lines = [('artists', prefs.get('artists')), ('venue', params['venue']), ('blockheight', params['blockheight']),
             ('date', params['date'])]
    lines += [(k, params[k]) for k in ('doors_time', 'show_time') if k in params]
    if wiki_name:
        # Typed into Whirly by its people, and sent up by one of them: a person's word, said who.
        lines += [('status', 'verified'), ('by', wiki_name), ('source', 'Whirly')]
    note = '' if exact else projection_note(show) + '\n\n'
    return f'{template(lines)}\n\n{note}[[Category:Shows]]\n'


def brought_up_to_date(text, params):
    """The page with its {{Show}} saying what Whirly says, where Whirly knows: the rest of the template and of the
    page as it was. A page with no {{Show}} gets one at its top."""
    found = find(text)
    if found is None:
        lines = [('artists', prefs.get('artists')), ('venue', params['venue']), ('blockheight', params['blockheight']),
                 ('date', params['date'])] + [(k, params[k]) for k in ('doors_time', 'show_time') if k in params]
        return template(lines) + '\n\n' + text
    start, end, had = found
    now = dict(had)
    wanted = {k: params[k] for k in OURS if k in params}
    try:
        moved = abs(int(now.get('blockheight', '').replace(',', '')) - int(params['blockheight'])) > MOVED
    except ValueError:
        moved = True
    if moved:
        wanted['blockheight'] = params['blockheight']
    lines = [(key, wanted.pop(key, value)) for key, value in had]
    # What the page didn't say yet goes in before its verification lines, where a reader looks for it.
    tail = next((n for n, (key, _) in enumerate(lines) if key in ('status', 'by', 'source')), len(lines))
    lines[tail:tail] = list(wanted.items())
    return text[:start] + template(lines) + text[end:]


def title_for(show, params):
    return show.wiki_show_title.strip() or f"Show:{prefs.get('show_prefix')}-{params['blockheight']}"


def same_place(a, b):
    def plain(name):
        name = (name or '').replace('[[', '').replace(']]', '').split('|')[0].replace('_', ' ')
        return ' '.join(name.split()).casefold()
    return plain(a) == plain(b)


def already(bot, params):
    """The title of the page this show has already, when Whirly wasn't told of one: ours (Show:<prefix>-<block>),
    within six hours of its block, at its venue. None if there is none such. ShowPageError, naming them, if a
    page of ours that night is at another venue, or there are several: which is the show's is a person's to say."""
    prefix = f"Show:{prefs.get('show_prefix')}-"
    near = []
    for title in bot.starting_with(prefix):
        try:
            block = int(title[len(prefix):].replace(',', ''))
        except ValueError:
            continue
        if abs(block - int(params['blockheight'])) <= MOVED:
            near.append(title)
    if not near:
        return None
    field = 'put its title in "Its Show page on PickiPedia", below, and press again'
    if len(near) > 1:
        raise ShowPageError(f"there are {len(near)} Show pages that night already ({', '.join(near)}); if one of "
                            f'them is this show, {field}; if none is, type there the title this one is to have')
    revision = bot.read(near[0])
    found = find(revision['slots']['main']['content']) if revision else None
    venue = dict(found[2]).get('venue', '') if found else ''
    if not same_place(venue, params['venue']):
        raise ShowPageError(f"{near[0]} is that night already, at {venue or 'no venue it names'}, and this show is "
                            f"at {params['venue']}; if it is this show, {field}; if it is not, type there the title "
                            'this one is to have')
    return near[0]


REDIRECT = re.compile(r'\s*#REDIRECT\s*:?\s*\[\[([^\]|#]+)', re.I)


def write(show, by, bot=None):
    """Make the show's page, or bring it up to date: ('made' | 'updated' | 'same', its title). Keeps the title on
    the show. ShowPageError, with why, if it can't."""
    from conversations.services import todo_ticks, wiki_auth
    params, exact = facts(show)
    if bot is None:
        if not enabled():
            raise ShowPageError("magenta's wiki bot isn't set up here")
        bot = todo_ticks.Bot(purpose='Whirly show pages')
        if not bot.login():
            raise ShowPageError("magenta's wiki bot couldn't sign in to PickiPedia")
    wiki_name = wiki_auth.names().get((by or '').lower(), '')
    who = f'[[User:{wiki_name}|{wiki_name}]]' if wiki_name else (by or 'someone')
    try:
        title = show.wiki_show_title.strip() or already(bot, params) or title_for(show, params)
        revision = bot.read(title)
        moved_to = REDIRECT.match(revision['slots']['main']['content']) if revision else None
        if moved_to:                                  # the page moved (to the block it began at, mostly): follow it
            title = moved_to.group(1).strip()
            revision = bot.read(title)
        if revision is None:
            text, outcome = fresh(show, params, exact, wiki_name), 'made'
        else:
            had = revision['slots']['main']['content']
            text, outcome = brought_up_to_date(had, params), 'updated'
            if text.strip() == had.strip():
                outcome = 'same'
        if outcome != 'same':
            done = bot.edit(title, text, f'Show page {outcome} from Whirly, for {who}', revision)
            if (done.get('edit') or {}).get('result') != 'Success':
                why = (done.get('error') or {}).get('info') or (done.get('error') or {}).get('code') or 'it was refused'
                raise ShowPageError(f'PickiPedia: {why}')
    except ShowPageError:
        raise
    except Exception as e:  # noqa: BLE001 -- the wiki away, or answering oddly
        raise ShowPageError(f"PickiPedia didn't answer as expected ({e.__class__.__name__})")
    if show.wiki_show_title != title:
        show.wiki_show_title = title
        show.save(update_fields=['wiki_show_title', 'updated_at'])
    return outcome, title
