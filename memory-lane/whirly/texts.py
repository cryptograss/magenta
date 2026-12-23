"""Whirly's texts: what comes to its number and what's sent from it, kept and matched to contacts like its mail
(Justin, #interfaces.other-web, 23 Dec 2026). telnyx.py does the talking.

A text arrives by webhook (views.texts_hook). Telnyx tries that twice, at once, and never again, so one that comes
while magenta restarts would be lost: catch_up(), run by the mail reader's loop, asks what came in and keeps what's
missing. It also saves the pictures, whose addresses last thirty days. A person presses send on every text.
"""

import logging
import re
from datetime import datetime, timedelta, timezone

from django.db import transaction

from . import telnyx
from .models import Contact, MailState, Text, TextFile

logger = logging.getLogger(__name__)

MOST = 765                      # characters: five parts. Telnyx takes 670 if any is outside the old GSM alphabet
EVERY = timedelta(minutes=10)
FINAL = {'delivered', 'delivery_failed', 'sending_failed', 'delivery_unconfirmed'}
EARLY = {'queued', 'sending'}     # what our own answer says: its webhook may already have said more


def on():
    return telnyx.on()


# --- numbers ---

_NUMBER = re.compile(r'\+?\(?\d[\d\s().\-/]{5,}\d')


def _e164(found):
    digits = re.sub(r'\D', '', found)
    if found.lstrip().startswith('+'):
        return '+' + digits if 8 <= len(digits) <= 15 else ''
    if len(digits) == 11 and digits[0] == '1':
        digits = digits[1:]
    return '+1' + digits if len(digits) == 10 and digits[0] in '23456789' else ''


def numbers(typed):
    """The phone numbers in what someone typed, as +16155550100. With no + and no country, it's a US one."""
    out = []
    for found in _NUMBER.findall(typed or ''):
        n = _e164(found)
        if n and n not in out:
            out.append(n)
    return out


def shown(number):
    """+16155550100 as (615) 555-0100; any other as it is."""
    m = re.fullmatch(r'\+1(\d{3})(\d{3})(\d{4})', number or '')
    return f'({m[1]}) {m[2]}-{m[3]}' if m else number


def whose(number):
    """The contact with this number, or None."""
    for c in Contact.objects.exclude(phone='').order_by('pk'):
        if number in numbers(c.phone):
            return c
    return None


# --- keeping ---

def _when(value):
    try:
        return datetime.fromisoformat((value or '').replace('Z', '+00:00'))
    except ValueError:
        return datetime.now(timezone.utc)


def _status(payload):
    to = (payload.get('to') or [{}])[0]
    errors = payload.get('errors') or []
    why = '; '.join(str(e.get('detail') or e.get('title') or e.get('code') or '') for e in errors)
    return str(to.get('status') or '')[:40], why[:500]


def _last(number):
    return Text.objects.filter(theirs=number).order_by('-at', '-id').first()


def keep(payload, sent_by=''):
    """A Text from a message as Telnyx gives it, saved once; or, for one already here, its newer status."""
    out = payload.get('direction') == 'outbound'
    to = [p.get('phone_number', '') for p in payload.get('to') or []]
    cc = [p.get('phone_number', '') for p in payload.get('cc') or []]
    sender = (payload.get('from') or {}).get('phone_number', '')
    theirs = ((to or [''])[0] if out else sender)[:40]
    if not payload.get('id') or not theirs:
        return None
    ours = sender if out else telnyx.number() if telnyx.number() in to + cc else (to or [''])[0]
    status, error = _status(payload) if out else ('', '')
    before = _last(theirs)
    with transaction.atomic(using=Text.objects.db):
        text, new = Text.objects.get_or_create(telnyx_id=payload['id'], defaults={
            'direction': Text.OUT if out else Text.IN, 'theirs': theirs, 'ours': ours[:40],
            'others': [] if out else [n for n in to + cc if n and n != ours],
            'text': payload.get('text') or '', 'status': status, 'error': error, 'sent_by': sent_by, 'seen': out,
            'at': _when(payload.get('received_at')), 'contact': whose(theirs) or (before.contact if before else None),
            'show': before.show if before else None})             # the talk goes on about the same show
        if new:
            for n, m in enumerate(payload.get('media') or []):
                if m.get('url') and not out:
                    TextFile.objects.create(text=text, n=n, url=m['url'], mime=(m.get('content_type') or '')[:100])
    if not new:
        changed = []
        if out and status not in ('', text.status) and text.status not in FINAL and not (text.status and status in EARLY):
            text.status, text.error = status, error
            changed += ['status', 'error']
        if sent_by and not text.sent_by:                          # its webhook got here before our own answer did
            text.sent_by = sent_by
            changed.append('sent_by')
        if changed:
            text.save(update_fields=changed)
    return text


def send(to, words, sent_by):
    """Text one number, and keep it. TelnyxError if Telnyx won't."""
    return keep({'direction': 'outbound', **telnyx.send(to, words)}, sent_by=sent_by)


def data_of(file):
    """A picture's bytes: kept, or fetched now and kept."""
    if file.data is None:
        file.data = telnyx.fetch(file.url)
        file.save(update_fields=['data'])
    return bytes(file.data)


def _one(id):
    """One message from Telnyx; None if it won't give that one, so one bad message doesn't hold up the rest."""
    try:
        return telnyx.message(id)
    except telnyx.TelnyxError as e:
        if e.code == 'unreachable':
            raise
        logger.warning('whirly texts: message %s: %s', id, e)
        return None


def catch_up(now=None):
    """Keep any text whose webhook never got here, the last word on ones sent, and pictures not yet saved. At most
    every ten minutes; returns how many texts were missing, or None if it wasn't time."""
    if not on():
        return None
    now = now or datetime.now(timezone.utc)
    state = MailState.objects.get_or_create(name='texts')[0]
    if state.checked_at and now - state.checked_at < EVERY:
        return None
    missing = 0
    try:
        since = max(state.checked_at or now, now - timedelta(days=8)) - timedelta(days=1)
        ids = telnyx.received_since(since.date())
        here = set(Text.objects.filter(telnyx_id__in=ids).values_list('telnyx_id', flat=True))
        for id in reversed([i for i in ids if i not in here]):
            message = _one(id)
            if message:
                missing += keep({**message, 'direction': 'inbound'}) is not None
        for text in (Text.objects.filter(direction=Text.OUT, at__gt=now - timedelta(days=2), at__lt=now - EVERY)
                     .exclude(status__in=FINAL)[:20]):
            message = _one(text.telnyx_id)
            if message:
                keep({**message, 'direction': 'outbound'})
        state.error, state.checked_at = '', now
    except telnyx.TelnyxError as e:
        state.error = str(e)
        logger.warning('whirly texts: %s', e)
    state.save()
    for file in TextFile.objects.filter(data=None, created_at__gt=now - timedelta(days=30))[:20]:
        try:
            data_of(file)
        except telnyx.TelnyxError as e:
            logger.warning('whirly texts: a picture of text %s: %s', file.text_id, e)
    return missing


# --- reading ---

def conversations(limit=200):
    """The newest text with each number, newest first, each with .new (how many of theirs nobody has opened)."""
    unseen = {}
    for number in Text.objects.filter(direction=Text.IN, seen=False).values_list('theirs', flat=True):
        unseen[number] = unseen.get(number, 0) + 1
    out, had = [], set()
    for text in Text.objects.select_related('contact', 'show').order_by('-at', '-id').iterator(chunk_size=500):
        if text.theirs not in had:
            had.add(text.theirs)
            text.new = unseen.get(text.theirs, 0)
            out.append(text)
            if len(out) >= limit:
                break
    return out
