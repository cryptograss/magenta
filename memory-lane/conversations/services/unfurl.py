"""A link's preview card: its page's title, description and picture.

Paste a link to an article, a video, a festival's page, and like other chat
services the Mood shows a card under the message: the page's own title,
a line of its description, its picture, its site. Pages say these about
themselves in OpenGraph tags (og:title, og:description, og:image,
og:site_name; Twitter's, or <title> and the description meta, where those
are missing).

Fetching a page someone named is the part to be careful with:

- Only links in a message said in a Mood, asked for by the message
  (views_moods.api_unfurl): never a URL a reader names, so magenta is no one's
  fetcher.
- Only the public internet: every hop, redirects included, is resolved
  first, and a private, loopback, link-local or reserved address is refused
  -- nothing on hunter's or maybelle's own networks is reachable this way.
- A few seconds, half a megabyte, HTML only; three cards a message at most.
- Kept a day (a miss, an hour): a page is fetched once, not per reader.

The picture is the page's own, shown from where it is (https only, no
referrer). Links that already show in place -- PickiPedia, Commons,
delivery-kid, Yarn, a message here -- get no card (mood_view._link_url).

But a PickiPedia page's address on a line of its own is shared, not mentioned:
it gets a card too (mood_view.wiki_alone; Justin, #interfaces, 3 Dec 2026),
made from the wiki's own card of the page (api.php?action=pagecard, as
Tidings reads a post's masthead), not its OpenGraph tags, which call a post
"User:Name/Title" under the site's logo. A post's card says who wrote it and
how long it takes to read, with their picture if the post has none.
"""

import html
import ipaddress
import re
import socket
from urllib.parse import urljoin, urlparse

from django.core.cache import cache

MAX_BYTES = 512 * 1024
TIMEOUT = 4
MAX_HOPS = 4
PER_MESSAGE = 3
FOUND_FOR = 86400
MISSED_FOR = 3600
_META = re.compile(r'<meta\s[^>]*>', re.I | re.S)
_ATTR = re.compile(r'([\w:-]+)\s*=\s*("([^"]*)"|\'([^\']*)\'|([^\s>]+))', re.S)
_TITLE = re.compile(r'<title[^>]*>(.*?)</title>', re.I | re.S)


class Refused(Exception):
    """Not a page this fetches: why."""


def public(host):
    """Whether every address `host` resolves to is on the public internet."""
    try:
        infos = socket.getaddrinfo(host, None)
    except (socket.gaierror, UnicodeError):
        return False
    addresses = {info[4][0] for info in infos}
    for address in addresses:
        ip = ipaddress.ip_address(address.split('%')[0])
        if (ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved or ip.is_multicast
                or ip.is_unspecified or getattr(ip, 'is_site_local', False)):
            return False
    return bool(addresses)


def _fetch(url, http):
    """(final url, html) for a public web page; Refused if it isn't one."""
    for _ in range(MAX_HOPS):
        parts = urlparse(url)
        if parts.scheme not in ('http', 'https') or not parts.hostname:
            raise Refused('not a web address')
        if parts.port not in (None, 80, 443):
            raise Refused('not the usual port')
        if not public(parts.hostname):
            raise Refused('not on the public internet')
        response = http.get(url, timeout=TIMEOUT, stream=True, allow_redirects=False,
                            headers={'User-Agent': 'memory-lane (magenta; link previews)', 'Accept': 'text/html'})
        try:
            if response.status_code in (301, 302, 303, 307, 308) and response.headers.get('Location'):
                url = urljoin(url, response.headers['Location'])
                continue
            if response.status_code != 200:
                raise Refused(f'answered {response.status_code}')
            if 'html' not in (response.headers.get('Content-Type') or '').lower():
                raise Refused('not a web page')
            body = b''
            for chunk in response.iter_content(16384):
                body += chunk
                if len(body) >= MAX_BYTES:
                    break
            return url, body[:MAX_BYTES].decode(response.encoding or 'utf-8', errors='replace')
        finally:
            response.close()
    raise Refused('too many redirects')


def _unescape(text):
    """HTML entities as characters -- twice at most, as some pages (GitHub's) encode them twice."""
    once = html.unescape(text)
    return html.unescape(once) if '&' in once else once


def read(page, url):
    """{'url', 'title', 'description', 'image', 'site'} from a page's HTML; None if it says nothing."""
    tags = {}
    for meta in _META.findall(page.split('</head>', 1)[0] if '</head>' in page else page[:200_000]):
        attrs = {m.group(1).lower(): m.group(3) if m.group(3) is not None else m.group(4) if m.group(4) is not None
                 else m.group(5) for m in _ATTR.finditer(meta)}
        key = (attrs.get('property') or attrs.get('name') or '').lower()
        if key and attrs.get('content') and key not in tags:
            tags[key] = _unescape(attrs['content']).strip()
    title_tag = _TITLE.search(page)
    title = tags.get('og:title') or tags.get('twitter:title') or (_unescape(title_tag.group(1)).strip() if title_tag else '')
    if not title:
        return None
    image = tags.get('og:image') or tags.get('og:image:url') or tags.get('twitter:image') or ''
    image = urljoin(url, image) if image else ''
    return {'url': url, 'title': ' '.join(title.split())[:200],
            'description': ' '.join((tags.get('og:description') or tags.get('twitter:description')
                                     or tags.get('description') or '').split())[:300],
            'image': image if image.startswith('https://') else '',
            'site': (tags.get('og:site_name') or urlparse(url).hostname or '')[:80]}


# A video page says nothing to a plain fetch (YouTube answers with a consent page), but its site's oEmbed
# says what it is. Only these, at their own addresses: nothing a reader names is fetched this way.
OEMBED = {'youtube.com': 'https://www.youtube.com/oembed', 'm.youtube.com': 'https://www.youtube.com/oembed',
          'youtu.be': 'https://www.youtube.com/oembed', 'vimeo.com': 'https://vimeo.com/api/oembed.json'}


def _oembed(url, http):
    """A video's card from its site's oEmbed, or None."""
    endpoint = OEMBED.get((urlparse(url).hostname or '').lower().removeprefix('www.'))
    if not endpoint:
        return None
    try:
        response = http.get(endpoint, params={'url': url, 'format': 'json'}, timeout=TIMEOUT,
                            headers={'User-Agent': 'memory-lane (magenta; link previews)'})
        data = response.json() if response.status_code == 200 else {}
    except Exception:  # noqa: BLE001 -- no answer: no card
        return None
    title = ' '.join(str(data.get('title') or '').split())[:200]
    if not title:
        return None
    image = str(data.get('thumbnail_url') or '')
    return {'url': url, 'title': title, 'description': str(data.get('author_name') or '')[:300],
            'image': image if image.startswith('https://') else '', 'site': str(data.get('provider_name') or '')[:80]}


def wiki_card(url, title, http):
    """A PickiPedia page's card from the wiki's own (pagecard): {'url', 'title', 'description', 'image',
    'site'}, or {} if the wiki has no such page or doesn't answer."""
    from .mood_view import pickipedia_url
    from .wiki_lead import post_of
    base = pickipedia_url()
    try:
        got = http.get(f'{base}/api.php', timeout=TIMEOUT, headers={'User-Agent': 'memory-lane (magenta; link previews)'},
                       params={'action': 'pagecard', 'titles': title, 'format': 'json', 'formatversion': 2}).json()
        page = (got.get('pagecard') or [{}])[0] if isinstance(got, dict) else {}
    except Exception:  # noqa: BLE001 -- no answer: no card
        return {}
    if not isinstance(page, dict) or page.get('kind') in (None, 'missing') or not page.get('title'):
        return {}
    post = post_of(page, base)
    image = page.get('image') or (post['author']['avatar'] if post else '') or ''
    site = ['PickiPedia']
    if post:
        site += [f"by {post['author']['name']}" if post['author']['name'] else '', post['reads']]
    return {'url': url, 'title': ' '.join(str(post['headline'] if post else page['title']).split())[:200],
            'description': ' '.join(str((post and post['dek']) or page.get('text') or '').split())[:300],
            'image': image if isinstance(image, str) and image.startswith('https://') else '',
            'site': ' · '.join(s for s in site if s)[:80]}


def card(url, http=None):
    """A link's card, kept a day; None if there isn't one to show."""
    from .mood_view import pickipedia_page
    key = 'unfurl:' + url[:400]
    found = cache.get(key)
    if found is None and (page := pickipedia_page(url)):
        import requests
        found = wiki_card(url, page[0], http or requests)
        cache.set(key, found, FOUND_FOR if found else MISSED_FOR)
    if found is None:
        import requests
        try:
            final, page = _fetch(url, http or requests)
            found = read(page, final) or {}
            if found:
                found['url'] = url  # the card goes where the link said
        except Exception:  # noqa: BLE001 -- refused, unreachable, unreadable: no card
            found = {}
        if not found:
            found = _oembed(url, http or requests) or {}
        cache.set(key, found, FOUND_FOR if found else MISSED_FOR)
    return found or None


def links_in(text):
    """The links in what was said that show as plain links, then PickiPedia pages on lines of their own: each
    gets a card, at most PER_MESSAGE."""
    from .mood_view import plain_links, wiki_alone
    return (plain_links(text) + wiki_alone(text))[:PER_MESSAGE]
