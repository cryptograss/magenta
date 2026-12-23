"""Whirly's phone number at Telnyx: sending a text, reading one back, and knowing a webhook is theirs (Justin,
#interfaces.other-web, 23 Dec 2026). texts.py decides what to keep; this only talks.

Three settings, from the vault by way of the deploy: WHIRLY_TELNYX_KEY (the API key), WHIRLY_TELNYX_PUBLIC_KEY
(what their webhooks are signed with) and WHIRLY_TELNYX_NUMBER (ours, as +16155550100). Without all three,
Whirly's texts are off.
"""

import base64
import os
import time
from urllib.parse import urlsplit

import requests
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

API = os.getenv('WHIRLY_TELNYX_API', 'https://api.telnyx.com/v2')
TIMEOUT = 20
TOLERANCE = 300                         # seconds a webhook's signature is good for
MAX_FILE = 10 * 1024 * 1024
STOPPED = '40300'                       # they texted STOP: Telnyx won't send to them


class TelnyxError(Exception):
    """Telnyx said no, or couldn't be asked. `code` is its error code; `maybe` if the text may have gone anyway."""

    def __init__(self, code, detail='', maybe=False):
        super().__init__(detail or code)
        self.code = code
        self.maybe = maybe


def key():
    return os.getenv('WHIRLY_TELNYX_KEY', '').strip()


def public_key():
    return os.getenv('WHIRLY_TELNYX_PUBLIC_KEY', '').strip()


def number():
    return os.getenv('WHIRLY_TELNYX_NUMBER', '').strip()


def on():
    return bool(key() and public_key() and number())


def _ask(method, path, **kw):
    try:
        r = requests.request(method, API + path, headers={'Authorization': f'Bearer {key()}'}, timeout=TIMEOUT, **kw)
    except requests.ConnectTimeout:
        raise TelnyxError('unreachable', "Telnyx couldn't be reached")
    except requests.RequestException as e:
        raise TelnyxError('unreachable', f'no answer from Telnyx ({e.__class__.__name__})', maybe=method == 'POST')
    try:
        said = r.json()
    except ValueError:
        said = {}
    if r.status_code >= 400:
        error = (said.get('errors') or [{}])[0]
        raise TelnyxError(str(error.get('code') or r.status_code),
                          error.get('detail') or error.get('title') or f'HTTP {r.status_code}',
                          maybe=method == 'POST' and r.status_code >= 500)
    return said


def send(to, text):
    """Text `to` from our number; returns the message as Telnyx has it. auto_detect: refused if it's too long."""
    return _ask('POST', '/messages', json={'from': number(), 'to': to, 'text': text, 'auto_detect': True})['data']


def message(id):
    """One message, ours or theirs, up to ten days back."""
    return _ask('GET', f'/messages/{id}')['data']


def received_since(day):
    """The ids of the texts that came in since a date, newest first (150 at most)."""
    out = []
    for page in (1, 2, 3):
        got = _ask('GET', '/detail_records', params={
            'filter[record_type]': 'messaging', 'filter[direction]': 'inbound',
            'filter[created_at][gte]': day.isoformat(), 'sort': '-created_at',
            'page[number]': page, 'page[size]': 50}).get('data') or []
        out += [r['uuid'] for r in got if r.get('uuid') and r.get('direction', 'inbound') == 'inbound']
        if len(got) < 50:
            break
    return out


def fetch(url):
    """A picture's bytes. Our key goes to Telnyx's own hosts and nobody else's."""
    parts = urlsplit(url)
    host = (parts.hostname or '').lower()
    if parts.scheme != 'https':
        raise TelnyxError('media', 'not an https address')
    headers = {'Authorization': f'Bearer {key()}'} if host.endswith('.telnyx.com') else {}
    try:
        with requests.get(url, headers=headers, timeout=TIMEOUT, stream=True) as r:
            if r.status_code != 200:
                raise TelnyxError('media', f'HTTP {r.status_code}')
            data = b''
            for piece in r.iter_content(64 * 1024):
                data += piece
                if len(data) > MAX_FILE:
                    raise TelnyxError('media', 'too big')
            return data
    except requests.RequestException as e:
        raise TelnyxError('media', e.__class__.__name__)


def signed(body, signature, timestamp, now=None):
    """Whether a webhook's body is Telnyx's: an Ed25519 signature over '<timestamp>|<body>', made just now."""
    try:
        if abs((now or time.time()) - int(timestamp)) > TOLERANCE:
            return False
        Ed25519PublicKey.from_public_bytes(base64.b64decode(public_key())).verify(
            base64.b64decode(signature), timestamp.encode() + b'|' + body)
        return True
    except (InvalidSignature, ValueError, TypeError, AttributeError):
        return False
