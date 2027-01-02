"""The links in what was dropped, and what can be told of one from its address alone."""

import re
from urllib.parse import parse_qs, urlsplit

_URL = re.compile(r'https?://[^\s<>"\']+')
MOST = 60                       # links from one paste
YOUTUBE = ('youtube.com', 'youtu.be', 'youtube-nocookie.com')


def _host(url):
    host = (urlsplit(url).hostname or '').lower()
    return re.sub(r'^(www|m|music)\.', '', host)


def is_youtube(url):
    return _host(url) in YOUTUBE


def tidy(url):
    """The same video by one address, however it was copied: a YouTube link without its playlist, its time and its
    share tag."""
    parts = urlsplit(url)
    if is_youtube(url):
        q = parse_qs(parts.query)
        path = parts.path.strip('/').split('/')
        found = (path[0] if _host(url) == 'youtu.be' else q.get('v', [''])[0] if path[0] == 'watch' else
                 path[1] if len(path) > 1 and path[0] in ('shorts', 'live', 'embed', 'v') else '')
        if re.fullmatch(r'[\w-]{11}', found or ''):
            return f'https://www.youtube.com/watch?v={found}'
        if path[0] == 'playlist' and q.get('list'):
            return f"https://www.youtube.com/playlist?list={q['list'][0]}"
    return url


def several(url):
    """Whether this is a list of videos and not one: a YouTube playlist or channel. Elsewhere, yt-dlp finds out."""
    if not is_youtube(url):
        return False
    return not re.search(r'/watch\?v=[\w-]{11}$', tidy(url)) and _host(url) != 'youtu.be'


def split(text):
    """([links, each once, in the order said], what else was said)."""
    found = []
    for m in _URL.finditer(text or ''):
        url = m.group(0).rstrip('.,;:!?')
        while url.endswith(')') and url.count(')') > url.count('('):
            url = url[:-1]
        url = tidy(url)
        if urlsplit(url).hostname and len(url) <= 2000 and url not in found:
            found.append(url)
    words = re.sub(r'[ \t]+', ' ', _URL.sub('', text or ''))
    return found[:MOST], re.sub(r'\n{3,}', '\n\n', words).strip()[:6000]
