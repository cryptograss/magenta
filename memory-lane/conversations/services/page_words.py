"""The words a model is given, kept on a PickiPedia page so a person can change them without a deploy.

Justin, #interfaces.other-web, 25 Dec 2026, of Whirly's private reader: "Yeah, I want that in a wiki too." As
everywhere else, only a revision by a trusted editor counts (poller/wiki_rules.EDITORS): an emergent can propose a
change there, and it does nothing until one of them verifies it. The page is asked for at most every FRESH_FOR
seconds. With the wiki away, the last copy read stands; with no page, or no such revision yet, the words in the code do.
"""

import logging

from django.core.cache import cache

log = logging.getLogger(__name__)

FRESH_FOR = 120
KEEP_FOR = 90 * 24 * 3600


def words(page, fallback):
    """(text, revision): the page's words as last trusted, or (fallback, None)."""
    from . import tasks
    key = 'page-words:' + '_'.join(page.split())
    kept = cache.get(key)                                   # {'text', 'revision'}, kept long
    if kept is not None and cache.get(key + ':fresh'):
        return (kept['text'], kept['revision']) if kept['text'] else (fallback, None)
    try:
        revision, text = tasks.shared_body(page, tasks.history)
        kept = {'text': text, 'revision': revision if text else None}
    except tasks.Refused as e:                              # no page, or nobody trusted has touched it
        log.info('page_words: %s', e)
        kept = {'text': '', 'revision': None}
    except Exception as e:  # noqa: BLE001 -- the wiki away: what was read last stands
        log.warning('page_words: %s: %s', page, e.__class__.__name__)
        kept = kept or {'text': '', 'revision': None}
    cache.set(key, kept, KEEP_FOR)
    cache.set(key + ':fresh', 1, FRESH_FOR)
    return (kept['text'], kept['revision']) if kept['text'] else (fallback, None)


def page_url(page):
    from urllib.parse import quote
    from .mood_view import pickipedia_url
    return f'{pickipedia_url()}/wiki/{quote(page.replace(" ", "_"), safe="/:")}'
