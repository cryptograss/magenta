#!/usr/bin/env python3
"""The drop-off's half on your own computer: fetches the links a server isn't given, and sends them on.

YouTube (and some others) refuse a server and answer a person's own computer, signed in as they are. So this asks
magenta which of your links wait for that, has yt-dlp fetch each here with your browser's own sign-in, and sends the
file to delivery-kid in pieces, picking up where it stopped. Your cookies are read by yt-dlp on this computer and go
to the video's own site and nowhere else.

    magenta.sh drop-off firefox    # or chrome, safari, brave, edge, chromium, opera, vivaldi
    magenta.sh drop-off            # signed out: no cookies read

Your SSH key says who you are, as in `magenta.sh login`. What magenta gives back is good for a day, and only for your
own drop-offs. It needs yt-dlp (or uv, which fetches it), ffmpeg and OpenSSH; otherwise only Python's standard library.
"""
import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import mood_login  # noqa: E402

MAGENTA = mood_login.DEFAULT_BASE       # main() sets it, from --base
PIECE = 8 * 1024 * 1024
BROWSERS = ('firefox', 'chrome', 'safari', 'brave', 'edge', 'chromium', 'opera', 'vivaldi')
FILMS = ('.mp4', '.webm', '.mov', '.mkv', '.avi', '.ts', '.m4v')
KEEP = ('webpage_url', 'original_url', 'title', 'description', 'uploader', 'channel', 'upload_date', 'duration',
        'extractor_key')


class No(Exception):
    pass


def call(url, headers, data=None, method=None, tries=1):
    for left in range(tries - 1, -1, -1):
        try:
            req = urllib.request.Request(url, data=data, headers={'User-Agent': 'magenta-drop-off/1', **headers},
                                         method=method or ('POST' if data is not None else 'GET'))
            with urllib.request.urlopen(req, timeout=300) as r:
                return r.status, json.loads(r.read() or b'{}')
        except urllib.error.HTTPError as e:
            try:
                body = json.loads(e.read() or b'{}')
            except ValueError:
                body = {}
            if e.code < 500 or not left:
                return e.code, body
        except (urllib.error.URLError, OSError) as e:
            if not left:
                raise No("couldn't reach %s: %s" % (urllib.parse.urlsplit(url).hostname, e))
        time.sleep(5)


def magenta(path, key, data=None):
    status, body = call(MAGENTA + '/dropoff/laptop/' + path, {'X-Dropoff-Key': key, 'Content-Type': 'application/json'},
                        None if data is None else json.dumps(data).encode(), tries=4)
    if status != 200:
        raise No(body.get('error') or 'magenta answered %s' % status)
    return body


def yt_dlp():
    if shutil.which('yt-dlp'):
        return ['yt-dlp']
    if shutil.which('uvx'):
        return ['uvx', '--from', 'yt-dlp[default]', 'yt-dlp']
    raise No('this needs yt-dlp. On a Mac: brew install yt-dlp ffmpeg. Elsewhere: https://github.com/yt-dlp/yt-dlp/wiki/Installation')


def run(cmd, show):
    """yt-dlp's output, its last lines kept for when it fails; progress shown as it goes."""
    p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT if show else subprocess.PIPE, text=True,
                         errors='replace')
    if not show:
        out, err = p.communicate()
        if p.returncode:
            raise No((err.strip().splitlines() or ['yt-dlp failed'])[-1])
        return out
    tail = []
    for line in p.stdout:
        line = line.rstrip()
        if line.startswith('[download]') and '%' in line:
            print('\r  ' + line[:100].ljust(100), end='', flush=True)
        elif line:
            tail = (tail + [line])[-8:]
    p.wait()
    print()
    if p.returncode:
        raise No(next((t for t in reversed(tail) if t.startswith('ERROR')), (tail or ['yt-dlp failed'])[-1]))


def listed(tool, cookies, url):
    """A playlist's or a channel's videos: [{'url', 'title'}]. A channel's tabs are lists in the list."""
    def flat(entries):
        for e in entries or []:
            if not e:
                continue
            if e.get('entries') is not None:
                yield from flat(e['entries'])
            elif e.get('url') or e.get('webpage_url'):
                yield {'url': e.get('url') or e['webpage_url'], 'title': e.get('title') or ''}
    return list(flat([json.loads(run(tool + cookies + ['--flat-playlist', '-J', '--', url], False))]))


def fetch(tool, cookies, url, folder):
    run(tool + cookies + ['--no-playlist', '--newline', '--no-color', '--restrict-filenames', '--write-info-json',
                          '-f', 'bv*+ba/b' if shutil.which('ffmpeg') else 'b', '--merge-output-format', 'mp4/mkv/webm',
                          '--paths', 'home:' + folder, '-o', '%(title).100s-%(id)s.%(ext)s', '--', url], True)
    here = [os.path.join(folder, n) for n in os.listdir(folder)]
    films = [p for p in here if p.lower().endswith(FILMS)]
    if not films:
        raise No('yt-dlp left no video')
    info = {}
    for p in here:
        if p.endswith('.info.json'):
            with open(p, encoding='utf-8') as f:
                info = json.load(f)
    return max(films, key=os.path.getsize), {k: info[k] for k in KEEP if info.get(k)}


def send(path, ticket):
    """The file to delivery-kid, a piece at a time from wherever it has got to."""
    size, at = os.path.getsize(path), ticket['url'] + '/' + ticket['draft'] + '/upload'
    name, offset, stuck = os.path.basename(path), 0, 0
    ask = urllib.parse.urlencode({'name': name, 'size': size})
    with open(path, 'rb') as f:
        while offset < size:
            f.seek(offset)
            try:
                status, body = call('%s?%s&offset=%d' % (at, ask, offset),
                                    {**ticket['headers'], 'Content-Type': 'application/octet-stream'}, f.read(PIECE))
            except No:
                status, body = 0, {}
            detail = body.get('detail') if isinstance(body.get('detail'), dict) else body
            if isinstance(detail.get('received'), int) and detail['received'] != offset and status in (200, 409):
                offset, stuck = detail['received'], 0
                print('\r  sending %3d%%' % (100 * offset // size), end='', flush=True)
                continue
            stuck += 1
            if stuck > 8 or status in (400, 401, 403, 404, 413):
                raise No('delivery-kid stopped taking it: %s' % (detail.get('error') or body.get('detail') or status))
            time.sleep(min(60, 3 * stuck))
            try:                                                   # ask it how much it has
                status, body = call(at, ticket['headers'])
                offset = body.get('received', offset) if status == 200 else offset
            except No:
                pass
    print()
    status, body = call(at + '/complete', ticket['headers'], b'', tries=4)
    if status != 200:
        raise No('delivery-kid: %s' % (body.get('detail') or status))


def one(tool, cookies, drop, key):
    print('\n' + (drop.get('title') or drop['url']))
    try:
        if drop['several']:
            found = listed(tool, cookies, drop['url'])
            print('  %d videos in it' % magenta(drop['id'] + '/found/', key, {'videos': found})['added'])
            return True
        with tempfile.TemporaryDirectory(prefix='drop-off-') as folder:
            path, info = fetch(tool, cookies, drop['url'], folder)
            send(path, magenta(drop['id'] + '/ticket/', key, {}))
        magenta(drop['id'] + '/here/', key, {'info': info})
        print('  there')
        return True
    except No as e:
        print('  ✗ %s' % e)
        try:
            magenta(drop['id'] + '/trouble/', key, {'error': str(e)[:600]})
        except No:
            pass
        return False


def let_in(ssh_key):
    """The day's key to this person's own drop-offs, for their SSH signature."""
    challenge = mood_login.call(MAGENTA + '/api/auth/challenge/')['challenge']
    try:
        signature = mood_login.sign(mood_login.signed_message(challenge, MAGENTA, purpose='drop-off'), ssh_key)
    except subprocess.CalledProcessError:
        raise No('ssh-keygen could not sign with that key.')
    return mood_login.call(MAGENTA + '/dropoff/laptop/key/', {'challenge': challenge, 'signature': signature})['key']


def main(argv=None):
    global MAGENTA
    parser = argparse.ArgumentParser(prog='magenta.sh drop-off', description=__doc__.split('\n\n')[0])
    parser.add_argument('browser', nargs='?', type=str.lower, choices=BROWSERS,
                        help='whose sign-in yt-dlp uses (default: none, signed out)')
    parser.add_argument('--key', default=mood_login.default_key(), help='SSH private key (default: ~/.ssh/id_ed25519, …)')
    parser.add_argument('--base', default=os.environ.get('MEMORY_LANE_URL', mood_login.DEFAULT_BASE))
    args = parser.parse_args(argv)
    MAGENTA = args.base.rstrip('/')
    if not args.key:
        raise No('No SSH key found; pass --key.')
    if not shutil.which('ssh-keygen'):
        raise No('ssh-keygen not found; install OpenSSH.')
    cookies = ['--cookies-from-browser', args.browser] if args.browser else []
    tool = yt_dlp()                                                # before asking for a passphrase
    key = let_in(args.key)
    if not shutil.which('ffmpeg'):
        print("No ffmpeg here, so YouTube's best picture can't be had. On a Mac: brew install ffmpeg")
    seen, came = set(), 0
    while True:                                                    # a list adds more to do
        todo = [d for d in magenta('waiting/', key)['waiting'] if d['id'] not in seen]
        if not todo:
            break
        for drop in todo:
            seen.add(drop['id'])
            came += one(tool, cookies, drop, key) and not drop['several']
    print('\n%d sent. Look them over at %s/dropoff/' % (came, MAGENTA))
    return 0


if __name__ == '__main__':
    try:
        sys.exit(main())
    except No as e:
        sys.exit('✗ %s' % e)
    except KeyboardInterrupt:
        sys.exit('\nStopped. Run it again and it goes on with the rest.')
