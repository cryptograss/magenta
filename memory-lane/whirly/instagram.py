"""An Instagram post's caption, read for whoever pasted its link into Whirly's box (Justin, #interfaces.other-web,
19 Dec 2026: "instagram posts of the same (can we easily read these?)").

A post's page is a login wall to a fetch, but Instagram's oEmbed answers without one: given a public post's link,
it gives the caption (its "title") and the account (author_name), for any post its owner lets be embedded. Tried
on 19 Dec 2026 on @pickipedia.xyz's bacon-graph post (DgtWgQOG90E): the whole caption came back. A profile it
refuses (400), and a profile's page is a login wall too, so a bio still has to be pasted as words.

So before a paste is read, in private or in public, each post linked in it is asked for here, from Whirly's own
server, and its caption goes under what was pasted, said whose it is. The private reader (a small model) can't
open a link, and an emergent reading in public can't get past the wall either. What Instagram learns is the
post's link, from Whirly's server: nothing else that was pasted goes.
"""

import logging
import re

import requests
from django.core.cache import cache

logger = logging.getLogger(__name__)

OEMBED = 'https://www.instagram.com/api/v1/oembed/'
POST = re.compile(r'(?:https?://)?(?:www\.)?instagram\.com/(?:[A-Za-z0-9._]{1,30}/)?(p|reels?|tv)/([A-Za-z0-9_-]{5,40})',
                  re.I)
MOST = 3                  # posts read from one paste
CAPTION = 2200            # Instagram's own limit on a caption
KEEP_FOR = 86400          # a day: a caption is edited seldom
MISS_FOR = 600            # a post that couldn't be read is asked again after ten minutes
HEADING = '--- Read from Instagram by Whirly, for the links above ---'


def links(text):
    """The posts linked in the text, each once, in order: [(its canonical link, its code)], MOST at most."""
    seen, out = set(), []
    for kind, code in POST.findall(text or ''):
        if code in seen:
            continue
        seen.add(code)
        kind = 'reel' if kind.lower().startswith('reel') else kind.lower()
        out.append((f'https://www.instagram.com/{kind}/{code}/', code))
    return out[:MOST]


def caption(link):
    """{'author': handle, 'caption': text} for a public post, or None if Instagram wouldn't say."""
    key = 'whirly:instagram:' + link.rsplit('/', 2)[-2]
    found = cache.get(key)
    if found is not None:
        return found or None
    try:
        r = requests.get(OEMBED, params={'url': link}, timeout=8,
                         headers={'User-Agent': 'memory-lane (magenta; Whirly reads a pasted Instagram link)'})
        data = r.json() if r.status_code == 200 else {}
    except (requests.RequestException, ValueError) as e:
        logger.warning('whirly: instagram oembed for %s: %s', link, e.__class__.__name__)
        data = {}
    text = data.get('title') if isinstance(data, dict) else None
    if not isinstance(text, str):
        cache.set(key, {}, MISS_FOR)
        return None
    author = data.get('author_name') if isinstance(data.get('author_name'), str) else ''
    found = {'author': author.strip()[:60], 'caption': text.strip()[:CAPTION]}
    cache.set(key, found, KEEP_FOR)
    return found


def with_captions(text, room=None):
    """The text, and under it the caption of each post it links, said whose; or the text alone if it links none.
    `room`: how many characters the whole may be, at most; what's read is cut to fit, never what was pasted."""
    found = links(text)
    if not found:
        return text
    parts = []
    for link, _ in found:
        got = caption(link)
        if got is None:
            parts.append(f"{link}: Instagram wouldn't give its caption (the post is private, gone, or not to be embedded).")
        else:
            by = f"@{got['author']}" if got['author'] else 'an account it did not name'
            parts.append(f'{link}, posted by {by}:\n{got["caption"]}')
    added = '\n\n' + HEADING + '\n\n' + '\n\n'.join(parts)
    if room is not None:
        added = added[:max(0, room - len(text))]
        if len(added) < len(HEADING) + 2:
            return text
    return text + added
