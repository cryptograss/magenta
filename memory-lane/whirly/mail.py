"""Whirly's mail: what arrives in its Fastmail mailbox, kept as Mail and matched to contacts, and what Whirly sends
from there (Justin, #interfaces.other-web, 17 Dec 2026). jmap.py does the talking; this decides what to keep.

`manage.py whirly_mail` keeps reading: it reads what changed, then waits for Fastmail to say something else did.
"""

import logging
import os
from datetime import datetime, timezone
from email.utils import formataddr

from django.core.cache import cache
from django.db import transaction

from . import eml, jmap
from .models import Contact, Mail, MailState

logger = logging.getLogger(__name__)

FIRST_READ = 500                 # the newest this many, the first time
SKIP_ROLES = {'drafts', 'junk', 'trash'}
OUR_DOMAINS = [d.strip().lower() for d in os.getenv('WHIRLY_MAIL_DOMAINS', 'justinholmes.com').split(',') if d.strip()]


def on():
    return bool(jmap.token())


def ours(address):
    address = (address or '').lower()
    domain = address.rpartition('@')[2]
    return any(domain == d or domain.endswith('.' + d) for d in OUR_DOMAINS)


def _addresses(people):
    return [p.get('email', '') for p in (people or []) if p.get('email')]


def _shown(people):
    return ', '.join(formataddr((p.get('name') or '', p['email'])) for p in (people or []) if p.get('email'))


def _when(value):
    if not value:
        return None
    try:
        return datetime.fromisoformat(value.replace('Z', '+00:00'))
    except ValueError:
        return None


def _text(email):
    values = email.get('bodyValues') or {}
    parts = []
    for part in email.get('textBody') or []:
        value = (values.get(part.get('partId')) or {}).get('value', '')
        parts.append(eml._plain(value) if part.get('type') == 'text/html' else value)
    return '\n\n'.join(p for p in parts if p).strip()


def keep(email, boxes):
    """A Mail from a JMAP Email, saved; None if it's one we leave (a draft, junk, the bin, or already kept)."""
    roles = {role for role, box in boxes.items() if box in (email.get('mailboxIds') or {})}
    if roles & SKIP_ROLES or Mail.objects.filter(jmap_id=email['id']).exists():
        return None
    out = 'sent' in roles
    senders = _addresses(email.get('from'))
    recipients = _addresses(email.get('to')) + _addresses(email.get('cc'))
    if out:
        mine = next((a for a in senders if ours(a)), senders[0] if senders else '')
        theirs = [a for a in recipients if not ours(a)]
    else:
        mine = next((a for a in recipients if ours(a)), recipients[0] if recipients else '')
        theirs = senders
    contact = Contact.objects.filter(email__iexact=theirs[0]).first() if theirs else None
    sender = (email.get('from') or [{}])[0]
    return Mail.objects.create(
        jmap_id=email['id'], thread_id=email.get('threadId') or '', blob_id=email.get('blobId') or '',
        direction=Mail.OUT if out else Mail.IN, ours=mine.lower()[:254],
        sender=_shown(email.get('from'))[:500], sender_email=(sender.get('email') or '').lower()[:254],
        reply_to=(_addresses(email.get('replyTo')) or [''])[0][:254],
        to=_shown(email.get('to')), cc=_shown(email.get('cc')),
        subject=(email.get('subject') or '')[:500], message_id=((email.get('messageId') or [''])[0])[:500],
        references=list(email.get('references') or []),
        text=_text(email), attachments=[a.get('name') or a.get('type') or 'attachment'
                                         for a in email.get('attachments') or []],
        received_at=_when(email.get('receivedAt')) or _when(email.get('sentAt')),
        contact=contact, seen=out or '$seen' in (email.get('keywords') or {}))


def read(client=None):
    """Read what's new in the mailbox; returns how many were kept. Records where it got to, or what went wrong."""
    client = client or jmap.Client()
    state = MailState.objects.get_or_create(name='email')[0]
    try:
        boxes = client.mailboxes()
        if state.value:
            try:
                ids, new_state = client.changes(state.value)
            except jmap.JMAPError as e:
                if e.kind != 'cannotCalculateChanges':
                    raise
                ids, new_state = client.latest(FIRST_READ), client.state()
        else:
            new_state = client.state()
            ids = client.latest(FIRST_READ)
        kept = 0
        with transaction.atomic(using=Mail.objects.db):
            for email in client.emails(ids):
                if keep(email, boxes):
                    kept += 1
        state.value, state.error = new_state, ''
    except jmap.JMAPError as e:
        state.error = str(e)
        logger.warning('whirly mail: %s', e)
        kept = 0
    state.checked_at = datetime.now(timezone.utc)
    state.save()
    return kept


# --- sending ---

def identities(client=None):
    """The addresses Whirly may send from, as Fastmail says; cached for ten minutes. [] if mail is off or unreachable."""
    if not on():
        return []
    found = cache.get('whirly:identities')
    if found is None:
        try:
            found = (client or jmap.Client()).identities()
        except jmap.JMAPError as e:
            logger.warning('whirly mail identities: %s', e)
            return []
        cache.set('whirly:identities', found, 600)
    return found


def identity_for(address, found):
    """The identity id to send as `address`: one that is that address, or '*@' its domain. None if there's none."""
    address = (address or '').lower()
    domain = address.rpartition('@')[2]
    exact = [i for i, email, _ in found if email.lower() == address]
    wild = [i for i, email, _ in found if email.lower() == f'*@{domain}']
    return (exact or wild or [None])[0]


def send(sender, to, subject, text, written_by, answering=None, client=None):
    """Send from one of our addresses, and keep it as Mail. Returns the Mail; JMAPError if Fastmail won't."""
    client = client or jmap.Client()
    identity = identity_for(sender, identities(client))
    if identity is None:
        raise jmap.JMAPError('noIdentity', f"Fastmail has no sending address for {sender}")
    email_id = client.send(identity, sender, to, subject, text,
                           in_reply_to=answering.message_id if answering and answering.message_id else None,
                           references=answering.references if answering else None)
    contact = Contact.objects.filter(email__iexact=to[0]).first() if to else None
    return Mail.objects.create(
        jmap_id=email_id, thread_id=answering.thread_id if answering else '', direction=Mail.OUT,
        ours=sender.lower(), sender=sender, sender_email=sender.lower(), to=', '.join(to), subject=subject[:500],
        references=(list(answering.references) + [answering.message_id]) if answering and answering.message_id else [],
        text=text, received_at=datetime.now(timezone.utc), seen=True, sent_by=written_by,
        contact=contact or (answering.contact if answering else None), show=answering.show if answering else None)


def senders(also=''):
    """The From choices: Fastmail's own sending addresses, then every address of ours Whirly has seen that a
    '*@domain' one covers (galax@booking.…, once mail came to it), and `also` if Fastmail lets us send as it."""
    found = identities()
    exact = [email.lower() for _, email, _ in found if '*' not in email]
    wild = {email.lower()[2:] for _, email, _ in found if email.startswith('*@')}
    seen = sorted({a for a in Mail.objects.exclude(ours='').values_list('ours', flat=True).distinct()
                   if a.rpartition('@')[2] in wild})
    if also and identity_for(also, found):
        seen.append(also.lower())
    out = []
    for a in exact + seen:
        if a not in out:
            out.append(a)
    return out
