"""Each person's picture, for the face beside their words in a Mood (Justin, 1 Dec 2026, after Element).

The picture is the one their PickiPedia user page shows, as the person card
has it (wiki_preview.from_wikitext: the infobox's image, else the page's
first File:), cropped round on the page. PickiPedia has no PageImages, so it
is two asks for everyone at once: every user page's wikitext, then a small
thumbnail of each picture. An ASCII portrait isn't a picture here, and anyone
without one gets their initials on the page instead. Emergents have none yet.

Kept an hour (a minute when the wiki doesn't answer), so the page asks it
once per load and the wiki is asked a couple of times an hour at most.
"""

import logging

from django.core.cache import cache

logger = logging.getLogger(__name__)

KEY = 'avatars:people'
KEEP_FOR = 3600
MISS_FOR = 60
SIZE = 96      # px: twice the largest a face is drawn, for a sharp one on a dense screen
BATCH = 50     # titles per ask, MediaWiki's limit for a client without apihighlimits


def _batches(items):
    items = list(items)
    for i in range(0, len(items), BATCH):
        yield items[i:i + BATCH]


def _pages(ask, titles):
    """{title as asked: wikitext} for those that exist (a redirect followed)."""
    found = {}
    for batch in _batches(titles):
        answer = ask({'action': 'query', 'titles': '|'.join(batch), 'prop': 'revisions', 'rvprop': 'content',
                      'rvslots': 'main', 'redirects': 1, 'formatversion': 2})['query']
        back = {}  # where each title asked for ended up: normalized, then redirected
        for hop in (answer.get('normalized') or []) + (answer.get('redirects') or []):
            back[hop['to']] = back.get(hop['from'], hop['from'])
        for page in answer.get('pages') or []:
            if page.get('missing') or not page.get('revisions'):
                continue
            found[back.get(page['title'], page['title'])] = page['revisions'][0]['slots']['main']['content']
    return found


def _thumbs(ask, files):
    """{file name: a SIZE-px thumbnail's URL}."""
    found = {}
    for batch in _batches(files):
        answer = ask({'action': 'query', 'titles': '|'.join(f'File:{f}' for f in batch), 'prop': 'imageinfo',
                      'iiprop': 'url', 'iiurlwidth': SIZE, 'iiurlheight': SIZE, 'formatversion': 2})['query']
        back = {n['to']: n['from'] for n in answer.get('normalized') or []}
        for page in answer.get('pages') or []:
            info = (page.get('imageinfo') or [{}])[0]
            url = info.get('thumburl') or info.get('url')
            if url:
                found[back.get(page['title'], page['title']).removeprefix('File:')] = url
    return found


def pictures(names, ask=None):
    """{name here: picture URL}, for those of `names` whose user page shows a picture."""
    from .embeds import _ask
    from .person_card import wiki_name
    from .wiki_preview import from_wikitext
    found = cache.get(KEY)
    if found is not None:
        return {n: url for n, url in found.items() if n in names}
    ask = ask or (lambda params: _ask(params, timeout=8))
    try:
        title_of = {name: 'User:' + wiki_name(name) for name in names}
        texts = _pages(ask, sorted(set(title_of.values())))
        file_of = {}
        for name, title in title_of.items():
            if title in texts:
                image = from_wikitext(texts[title])['image_file']
                if image:
                    file_of[name] = image.replace('_', ' ').strip()
        thumbs = _thumbs(ask, sorted(set(file_of.values())))
        found = {name: thumbs[f] for name, f in file_of.items() if f in thumbs}
        cache.set(KEY, found, KEEP_FOR)
    except Exception as e:  # the wiki away: initials for now, asked again in a minute
        logger.warning(f'avatars: {e}')
        found = {}
        cache.set(KEY, found, MISS_FOR)
    return found
