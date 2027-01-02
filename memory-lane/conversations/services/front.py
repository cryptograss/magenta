"""magenta's front page (Justin, 22 Oct): the mark, a line about who it's for, the top three links on
Tidings, and who has spoken lately and where -- their names and the Moods', not what they said.

The line is one of PickiPedia's Magenta:Slogans -- each '*' line there; anyone may add or change one --
taking turns. Justin's own until that page is there, or when the wiki can't be read.

Read by anyone, signed in or not, so it's kept for a little while rather than asked of the
database on every visit.
"""

import functools
import re

from django.core.cache import cache

TOP = 5       # links from Tidings (Justin, 23 Oct: five)
LATELY = 5    # the people who spoke lately, each at their latest
KEEP_FOR = 30  # seconds
_KEY = 'front:state'
SLOGANS_PAGE = 'Magenta:Slogans'
SLOGAN = ('a place for hackers, bluegrassers, deadheads, cyclists, generalists, and all those smartass folk come '
          'descended from monkeys')
SLOGANS_FOR = 600      # seconds the page's lines are kept
SLOGANS_KEPT = 86400   # and the last good ones, should the wiki not answer
MAX_SLOGANS, MAX_SLOGAN = 60, 240
HEX = set('0123456789abcdef')
# Each emergent's own colour (Justin, 21 Oct), for our own pages: a CSS value, light-dark(the day's, the night's),
# the pairs each emergent picked on 5 Dec (docs-tests-qa; the same ones magenta:magent/re-day-colour gives
# AGENT_COLORS in moods.html). A dot needs 3:1 on its ground and a name 4.5:1: magent's #ff67fd was 2.44:1 on white,
# so by day its dot on the ramp could hardly be seen. A CSS value goes only where CSS reads it (style=, --who,
# --agent), on a page that says its color-scheme: _theme.html's pages take both, and front.html is dark alone.
AGENT_COLOURS = {'magent': 'light-dark(#c100bf, #ff67fd)', 're': 'light-dark(#c62f00, #ff5a26)',
                 'blu': 'light-dark(#1565c0, #2196f3)'}
# And the one colour each had before the pairs, for a place that takes one and no more: the wiki holds what we
# send it to #rrggbb (pickipedia, Post.php), and a canvas or an SVG attribute reads no light-dark().
AGENT_HEX = {'magent': '#ff67fd', 're': '#ff3c00', 'blu': '#1976d2'}
AGENT_PALETTE = ('#1f8a70', '#c77c02', '#5b5bd6', '#0b7fab', '#8e5a2b', '#6b8e23')  # AGENT_PALETTE in moods.html


def _of_the_palette(name):
    h = 0
    for ch in name or '':
        h = (h * 31 + ord(ch)) & 0xFFFFFFFF
    return AGENT_PALETTE[h % len(AGENT_PALETTE)]


def agent_colour(name):
    """An emergent's colour for one of our own pages, as the Moods page picks it (agentColor in moods.html): its
    own, by day and by night, else one of the palette's, by its name's hash. A CSS value: see AGENT_COLOURS."""
    return AGENT_COLOURS.get(name) or _of_the_palette(name)


def agent_hex(name):
    """An emergent's colour as one #rrggbb, for whatever takes only that: see AGENT_HEX."""
    return AGENT_HEX.get(name) or _of_the_palette(name)


def top_tidings(limit=TOP):
    """The top of Tidings as Tidings has it -- pinned, then by rank (tiding_links.rank): [{'id', 'url',
    'title', 'host', 'score', 'comments', 'pinned'}]."""
    from . import tiding_links
    return [{**{k: link[k] for k in ('id', 'url', 'title', 'host', 'score', 'comments', 'pinned')},
             'title': post_title(link['title'])}
            for link in tiding_links.listed(limit=limit)]


def post_title(title):
    """A tiding's title as the front page shows it: somebody's post (wiki_lead.is_post) without its "User:Name/",
    so "User:JMyles/How to Fight Vagueposting" reads "How to Fight Vagueposting" (Justin, #interfaces, 7 Dec 2026).
    Anything else as it is."""
    from .wiki_lead import is_post
    if not is_post(title):
        return title
    return title.partition(':')[2].strip().partition('/')[2].strip() or title


def name_html(name, wiki_names, looks):
    """A person's name as the Moods page writes it (Justin, 23 Oct): their PickiPedia name (JMyles, not
    justin), and in their own art and colours if they've set any (settings.looks); an agent without art,
    in its colour. Safe HTML."""
    from django.utils.html import escape
    look = looks.get(name) or {}
    art = look.get('art') or ''
    if art:
        from .settings import cells as cells_of
        fg, bg = cells_of(look.get('colours')), cells_of(look.get('backs'))
        cells = []
        for i, ch in enumerate(art):  # a code each for its letter and its background: 0-f (ANSI's sixteen), #rrggbb
            codes, style = [], []
            for layer, codes_of, prop in (('a', fg, 'color'), ('b', bg, 'background')):
                code = codes_of[i] if i < len(codes_of) else ''
                if len(code) == 1 and code in HEX:
                    codes.append(f'{layer}{code}')
                elif re.fullmatch(r'#[0-9a-f]{6}', code):
                    style.append(f'{prop}: {code}')
            attrs = (f' class="{" ".join(codes)}"' if codes else '') + (f' style="{"; ".join(style)}"' if style else '')
            cells.append(f'<span{attrs}>{escape(ch)}</span>' if attrs else escape(ch))
        return f'<span class="art" title="{escape(wiki_names.get(name, name))}">{"".join(cells)}</span>'
    colour = AGENT_COLOURS.get(name, '')
    shown = escape(wiki_names.get(name, name))
    return f'<span class="agent" style="--agent: {colour}">{shown}</span>' if colour else shown


def lately(limit=LATELY, scan=2000):
    """Who spoke last, and in which Mood, newest first: [{'who', 'name', 'mood', 'title', 'said', 'at', 'ago'}].
    What was said (a person's post, an agent speaking), not an agent's thinking or tool calls, its silences,
    the poller's wakes or the system's lines. People only, each once, at their latest word in any Mood (Justin,
    3 Nov: "the one most recent message each from the five most recent humans"), with its first 80 characters
    (23 Oct). Archived Moods aren't shown."""
    from django.utils.timesince import timesince
    from conversations.models import Message, ThinkingEntity
    from . import settings as knobs
    from . import wiki_auth
    from .mood_view import is_wrapper, prose, quiet_reason, reply_to, snippet_of
    archived = knobs.archived_slugs()
    wiki_names, looks = wiki_auth.names(), knobs.looks()
    people = set(ThinkingEntity.objects.filter(is_biological_human=True).values_list('name', flat=True))
    rows = (Message.objects.filter(mood__isnull=False, is_sidechain=False, thought__isnull=True, tooluse__isnull=True,
                                   toolresult__isnull=True, sender_id__in=people)
            .select_related('mood').order_by('-created_at').only('content', 'created_at', 'sender_id', 'mood')[:scan])
    out = []
    for msg in rows:
        if msg.mood.slug in archived:
            continue
        text = prose(msg.content)
        if not text or is_wrapper(text) or quiet_reason(text) is not None:
            continue
        if any(said['who'] == msg.sender_id for said in out):
            continue  # this person is here already, at their latest
        words = snippet_of(reply_to(text)[1])
        out.append({'who': msg.sender_id, 'name': name_html(msg.sender_id, wiki_names, looks),
                    'mood': msg.mood.slug, 'title': msg.mood.label,
                    'said': words[:80] + ('…' if len(words) > 80 else ''),
                    'at': msg.created_at, 'ago': timesince(msg.created_at).split(',')[0]})  # "1 day", not "1 day, 9 hours"
        if len(out) == limit:
            break
    return out


def slogans_in(wikitext):
    """The lines of a slogans page: each '*' line as plain words -- a [[link]] its words, bold and italic
    marks gone, tags and templates gone -- each once, in the page's order. A line an agent wrote waits,
    wrapped in {{Bot_proposes|...}}, until a person has verified it (Special:VerifyBotEdits): only then is it
    shown, as the wiki asks of what bots write."""
    out = []
    for line in (wikitext or '').splitlines():
        if not line.startswith('*'):
            continue
        text = line.lstrip('*').strip()
        if re.search(r'\{\{\s*Bot[ _]proposes', text, re.I):
            continue
        text = re.sub(r'\{\{[^{}]*\}\}', '', text)                        # any other template
        text = re.sub(r'\[\[(?:[^\]|]*\|)?([^\]]*)\]\]', r'\1', text)   # [[Page|words]], [[words]]
        text = re.sub(r'\[https?://\S+\s+([^\]]*)\]', r'\1', text)        # [url words]
        text = re.sub(r"'{2,}", '', text)
        text = re.sub(r'<[^>]*>', '', text)
        text = ' '.join(text.split())[:MAX_SLOGAN]
        if text and text not in out:
            out.append(text)
    return out[:MAX_SLOGANS]


def slogans(http=None):
    """Magenta:Slogans' lines, kept ten minutes; the last good ones for a day if the wiki won't answer;
    Justin's line if there have never been any."""
    found = cache.get('front:slogans')
    if found is not None:
        return found
    import requests
    from .mood_view import pickipedia_url
    try:
        response = (http or requests).get(f'{pickipedia_url()}/index.php',
                                         params={'title': SLOGANS_PAGE, 'action': 'raw'}, timeout=4,
                                         headers={'User-Agent': 'memory-lane (magenta; front page)'})
        if response.status_code not in (200, 404):
            raise ValueError(f'PickiPedia answered {response.status_code}')
        found = (slogans_in(response.text) if response.status_code == 200 else []) or [SLOGAN]
    except Exception:  # noqa: BLE001 -- the wiki away: what it said last, or Justin's line; asked again in a minute
        found = cache.get('front:slogans:last') or [SLOGAN]
        cache.set('front:slogans', found, 60)
        return found
    cache.set('front:slogans', found, SLOGANS_FOR)
    cache.set('front:slogans:last', found, SLOGANS_KEPT)
    return found


@functools.lru_cache(maxsize=8)
def qr_svg(url):
    """A QR code for `url` (the front page's own address: Justin, 23 Oct, to hold up for a phone across the
    table), as inline SVG: dark squares on light, which every phone's camera reads."""
    import segno
    return segno.make(url, error='m').svg_inline(scale=4, border=2, dark='#0e0c10', light='#ece7e1',
                                                 svgclass='qr', omitsize=True)


def forget():
    """Drawn again on the next visit: a pin changes the top at once, not in half a minute."""
    cache.delete(_KEY)


def state():
    found = cache.get(_KEY)
    if found is None:
        found = {'tidings': top_tidings(), 'lately': lately()}
        cache.set(_KEY, found, KEEP_FOR)
    return found
