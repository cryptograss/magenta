"""Whirly's mail: what arrives in its Fastmail mailbox, kept as Mail and matched to contacts, and what Whirly sends
from there (Justin, #interfaces.other-web, 17 Dec 2026). jmap.py does the talking; this decides what to keep.

`manage.py whirly_mail` keeps reading: it reads what changed, then waits for Fastmail to say something else did.
"""

import logging
import os
import re
from datetime import datetime, timedelta, timezone
from email.utils import formataddr

from django.core.cache import cache
from django.db import IntegrityError, transaction

from . import eml, jmap
from .models import Contact, Mail, MailState, Pitch, Show

logger = logging.getLogger(__name__)

FIRST_READ = 500                 # the newest this many, the first time
SKIP_ROLES = {'drafts', 'trash'}
JUNK_DAYS = 30                   # how long Whirly keeps what Fastmail called junk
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


# --- an email's files (auntrhonda, by way of Justin, #interfaces.other-web, 22 Dec 2026) ---
# The mailbox keeps the bytes. Whirly keeps each file's name, type and size, and fetches it when it's opened.

MAX_FILES_BYTES = 18 * 1024 * 1024      # together: Gmail and many others stop at 25 MB, and email makes files a third bigger
MIME = re.compile(r'^[a-z0-9][a-z0-9!#$&^_.+-]*/[a-z0-9][a-z0-9!#$&^_.+-]*$')


def file_type(value):
    """A MIME type fit for a header, without parameters."""
    value = (value or '').split(';')[0].strip().lower()
    return value if MIME.match(value) else 'application/octet-stream'


def file_name(value, fallback='attachment'):
    """A file's name without a path or control characters."""
    value = re.sub(r'[\x00-\x1f\x7f]', '', value or '').replace('\\', '/').rpartition('/')[2].strip()
    return value[:200] or fallback


def parts(email):
    """The JMAP parts that are files: the attachments, then the pictures and sound set among the words (as an
    iPhone sends a photo), which JMAP lists with the body and not with the attachments (RFC 8621, 4.1.4)."""
    found = list(email.get('attachments') or [])
    have = {p.get('blobId') for p in found if p.get('blobId')}
    for part in email.get('textBody') or []:
        if (part.get('type') or '').split('/')[0] in ('image', 'audio', 'video') and part.get('blobId') not in have:
            found.append(part)
    return found


def files(email):
    """What Whirly keeps of each file, in the order parts() gives them."""
    return [{'name': file_name(p.get('name'), p.get('type') or 'attachment'), 'type': file_type(p.get('type')),
             'size': p.get('size')} for p in parts(email)]


def open_file(item, n, client=None):
    """(name, type, streaming response) for a Mail's n-th file, counted from 0; None if the mailbox hasn't got it."""
    client = client or jmap.Client()
    found = client.emails([item.jmap_id])
    here = parts(found[0]) if found else []
    if n >= len(here) or not here[n].get('blobId'):
        return None
    kept = files(found[0])[n]
    return kept['name'], kept['type'], client.download(here[n]['blobId'], kept['name'], kept['type'])


def list_files_again(client=None):
    """Once: look again at the emails kept when only attachments' names were, for sizes and the pictures set among
    the words. Returns how many changed, or None if it was done before."""
    done = MailState.objects.get_or_create(name='files')[0]
    if done.value:
        return None
    client = client or jmap.Client()
    kept = {m.jmap_id: m for m in Mail.objects.only('id', 'jmap_id', 'attachments')}
    changed = 0
    for email in client.emails(list(kept)):
        item, now = kept[email['id']], files(email)
        if item.attachments != now:
            item.attachments = now
            item.save(update_fields=['attachments'])
            changed += 1
    done.value = 'done'
    done.save()
    return changed


def is_bulk(email):
    """Whether it was sent to a list, as its own headers say. An address like noreply@ says nothing either way: a
    festival's "we have your application" comes from one."""
    said = (email.get('header:Precedence:asText') or '').strip().lower()
    return bool(email.get('header:List-Unsubscribe:asURLs') or email.get('header:List-Id:asText') or said in ('bulk', 'list'))


def blocker(address):
    """Who called mail from this address junk; '' if nobody did, or it's a contact's or our own. (Anyone can write a
    contact's address on an email: calling that one junk mustn't shut the contact out.)"""
    if not address or ours(address) or Contact.objects.filter(email__iexact=address).exists():
        return ''
    return Mail.objects.filter(sender_email=address.lower()).exclude(junked_at=None).exclude(junked_by='') \
        .values_list('junked_by', flat=True).first() or ''


def keep(email, boxes):
    """A Mail from a JMAP Email, saved; None if it's one we leave (a draft, the bin, or already kept). Junk is kept as
    junk, apart, so that what Fastmail got wrong can be found."""
    roles = {role for role, box in boxes.items() if box in (email.get('mailboxIds') or {})}
    if roles & SKIP_ROLES:
        return None
    have = Mail.objects.filter(jmap_id=email['id']).first()
    if have:
        if not have.message_id:                          # one Whirly sent: Fastmail gave it its Message-ID on the way out
            have.message_id = ((email.get('messageId') or [''])[0])[:500]
            have.save(update_fields=['message_id'])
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
    address = (sender.get('email') or '').lower()[:254]
    thread = Mail.objects.filter(thread_id=email.get('threadId') or '-')
    junked_by = '' if out else blocker(address)
    return Mail.objects.create(
        junked_at=datetime.now(timezone.utc) if 'junk' in roles or junked_by else None, junked_by=junked_by,
        bulk=not out and is_bulk(email), answers=not out and thread.filter(direction=Mail.OUT).exists(),
        show_id=thread.here().exclude(show=None).values_list('show', flat=True).first() if 'junk' not in roles else None,
        jmap_id=email['id'], thread_id=email.get('threadId') or '', blob_id=email.get('blobId') or '',
        direction=Mail.OUT if out else Mail.IN, ours=mine.lower()[:254],
        sender=_shown(email.get('from'))[:500], sender_email=address,
        reply_to=(_addresses(email.get('replyTo')) or [''])[0][:254],
        to=_shown(email.get('to')), cc=_shown(email.get('cc')),
        subject=(email.get('subject') or '')[:500], message_id=((email.get('messageId') or [''])[0])[:500],
        references=list(email.get('references') or []),
        text=_text(email), attachments=files(email),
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
        kept, blocked = 0, []
        with transaction.atomic(using=Mail.objects.db):
            for email in client.emails(ids):
                try:
                    with transaction.atomic(using=Mail.objects.db):
                        item = keep(email, boxes)
                except IntegrityError:                   # one Whirly is sending: send() kept it a moment before
                    continue
                if item:
                    kept += 1
                    if item.junked_by:
                        blocked.append(item)
        if blocked:                                # out of Fastmail's inbox too; Whirly has it as junk either way
            try:
                _move(blocked, 'junk', client, JUNK)
            except jmap.JMAPError as e:
                logger.warning('whirly mail: junk left in the inbox at Fastmail: %s', e)
        state.value, state.error = new_state, ''
    except jmap.JMAPError as e:
        state.error = str(e)
        logger.warning('whirly mail: %s', e)
        kept = 0
    state.checked_at = datetime.now(timezone.utc)
    state.save()
    return kept


# --- deleting, and putting back (auntrhonda, #interfaces.other-web, 23 Dec 2026) ---

def _move(items, role, client, keywords=None):
    """Move them at Fastmail; returns (those moved, the first error's type). One Fastmail hasn't got any more counts
    as moved, since Whirly's copy is then the only one."""
    failed = client.move([m.jmap_id for m in items], role, keywords) if items else {}
    failed = {i: why for i, why in failed.items() if why != 'notFound'}
    return [m for m in items if m.jmap_id not in failed], next(iter(failed.values()), '')


def trash(items, by, client=None):
    """Delete: into Fastmail's Trash, and out of sight here but for Whirly's own trash. Returns an error's type, or ''."""
    moved, error = _move(list(items), 'trash', client or jmap.Client())
    Mail.objects.filter(pk__in=[m.pk for m in moved]).update(trashed_at=datetime.now(timezone.utc), trashed_by=by)
    return error


def put_back(items, client=None):
    """Out of the trash, to the inbox (or Sent, for one we sent) and the folder it was in. Returns an error's type, or ''."""
    client, items, error = client or jmap.Client(), list(items), ''
    for direction, role in ((Mail.IN, 'inbox'), (Mail.OUT, 'sent')):
        moved, wrong = _move([m for m in items if m.direction == direction], role, client)
        Mail.objects.filter(pk__in=[m.pk for m in moved]).update(trashed_at=None, trashed_by='')
        error = error or wrong
    return error


# --- junk, and what comes first (Justin, #interfaces.whirly, 29 Dec 2026) ---
# Fastmail's filter has the first word. Its help says it learns from what is moved in its own app, and says nothing of
# mail moved as Whirly moves it; so Whirly sets the keywords meant for that (RFC 8621, 4.1.1) and remembers for itself.

JUNK = {'$junk': True, '$notjunk': False}
NOT_JUNK = {'$junk': False, '$notjunk': True}


def junk(items, by, client=None):
    """Into junk, here and at Fastmail; what comes from those addresses later goes there by itself (blocker).
    Returns an error's type, or ''."""
    items = [m for m in items if m.direction == Mail.IN]
    moved, error = _move(items, 'junk', client or jmap.Client(), JUNK)
    Mail.objects.filter(pk__in=[m.pk for m in moved]).update(junked_at=datetime.now(timezone.utc), junked_by=by)
    return error


def not_junk(items, client=None):
    """Back to the inbox, and their addresses are let in again. Returns an error's type, or ''."""
    moved, error = _move(list(items), 'inbox', client or jmap.Client(), NOT_JUNK)
    Mail.objects.filter(pk__in=[m.pk for m in moved]).update(junked_at=None, junked_by='')
    Mail.objects.filter(sender_email__in={m.sender_email for m in moved} - {''}).update(junked_by='')
    return error


def sweep_junk():
    """Let go of what Fastmail called junk a month ago. What a person called junk stays: it is how an address is known."""
    return Mail.objects.filter(junked_by='', junked_at__lt=datetime.now(timezone.utc) - timedelta(JUNK_DAYS)).delete()[0]


def sort_again(client=None):
    """Once: what Whirly now notes as mail arrives, for the mail it already had (whose it is, whether it went to a list,
    whether it answers us), and the junk Fastmail holds. Returns how many it looked at, or None if it was done before."""
    done = MailState.objects.get_or_create(name='sorted')[0]
    if done.value:
        return None
    client = client or jmap.Client()
    for person in Contact.objects.exclude(email=''):
        claim(person)
    wrote = {}
    for thread, at in Mail.objects.filter(direction=Mail.OUT).exclude(thread_id='').values_list('thread_id', 'received_at'):
        if at and (thread not in wrote or at < wrote[thread]):
            wrote[thread] = at
    kept = {m.jmap_id: m for m in Mail.objects.filter(direction=Mail.IN).only('id', 'jmap_id', 'thread_id', 'received_at')}
    for email in client.emails(list(kept)):
        item = kept[email['id']]
        item.bulk = is_bulk(email)
        item.answers = bool(item.received_at and item.thread_id in wrote and wrote[item.thread_id] < item.received_at)
        item.save(update_fields=['bulk', 'answers'])
    boxes = client.mailboxes()
    if boxes.get('junk'):
        for email in client.emails(client.latest(200, boxes['junk'])):
            keep(email, boxes)
    done.value = 'done'
    done.save()
    return len(kept)


def claim(person):
    """Mail from or to someone's address that came before they were a contact is theirs."""
    if person.email:
        loose = Mail.objects.filter(contact=None)
        loose.filter(direction=Mail.IN, sender_email__iexact=person.email).update(contact=person)
        loose.filter(direction=Mail.OUT, to__icontains=person.email).update(contact=person)


def mark_new(shows):
    """Give each show `new_mail`: how many unread emails are on its page (MailQuerySet.about), newsletters aside. A few
    questions of the database for however many shows."""
    shows = list(shows)
    unread = list(Mail.objects.came().filter(seen=False).values_list('show', 'contact'))
    of = {}                                        # contact: the shows still ahead that are theirs
    if any(contact and not show for show, contact in unread):
        live = [s for s in shows if s.status in Show.LIVE]
        pairs = {(s.contact_id, s.pk) for s in live if s.contact_id}
        pairs |= set(Pitch.objects.filter(show__in=[s.pk for s in live]).exclude(contact=None).values_list('contact', 'show'))
        at = {}
        for contact, venue in Contact.venues.through.objects.filter(
                venue__in={s.venue_id for s in live if s.venue_id}).values_list('contact', 'venue'):
            at.setdefault(venue, []).append(contact)
        pairs |= {(contact, s.pk) for s in live for contact in at.get(s.venue_id, [])}
        for contact, show in pairs:
            of.setdefault(contact, []).append(show)
    counts = {}
    for show, contact in unread:
        for pk in [show] if show else of.get(contact, []):
            counts[pk] = counts.get(pk, 0) + 1
    for s in shows:
        s.new_mail = counts.get(s.pk, 0)
    return shows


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


def send(sender, to, subject, text, written_by, answering=None, client=None, attached=(), show=None):
    """Send from one of our addresses, with any files `attached` (Django's uploads), and keep it as Mail, filed under
    `show`, or the show of the one it answers.
    Returns the Mail; JMAPError if Fastmail won't."""
    client = client or jmap.Client()
    identity = identity_for(sender, identities(client))
    if identity is None:
        raise jmap.JMAPError('noIdentity', f"Fastmail has no sending address for {sender}")
    ready = []
    for f in attached:
        kind = file_type(f.content_type)
        ready.append({'blobId': client.upload(f, kind), 'name': file_name(f.name), 'type': kind, 'size': f.size})
    new = client.send(identity, sender, to, subject, text,
                      in_reply_to=answering.message_id if answering and answering.message_id else None,
                      references=answering.references if answering else None, files=ready)
    contact = Contact.objects.filter(email__iexact=to[0]).first() if to else None
    contact = contact or (answering.contact if answering else None)
    show = show or (answering.show if answering else None)
    # The reader (whirly_mail) hears of it from Fastmail as it goes, and may have kept it already.
    item, made = Mail.objects.get_or_create(jmap_id=new['id'], defaults=dict(
        thread_id=new.get('threadId') or (answering.thread_id if answering else ''), blob_id=new.get('blobId') or '',
        direction=Mail.OUT, ours=sender.lower(), sender=sender, sender_email=sender.lower(), to=', '.join(to), subject=subject[:500],
        references=(list(answering.references) + [answering.message_id]) if answering and answering.message_id else [],
        text=text, attachments=[{k: f[k] for k in ('name', 'type', 'size')} for f in ready], received_at=datetime.now(timezone.utc), seen=True, sent_by=written_by,
        contact=contact, show=show))
    if not made:
        item.sent_by, item.contact, item.show = written_by, contact or item.contact, show or item.show
        item.save(update_fields=['sent_by', 'contact', 'show'])
    return item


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
