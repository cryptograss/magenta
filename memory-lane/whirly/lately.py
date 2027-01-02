"""What's been happening in Whirly, newest first: the foot of the front page, and a page of its own (Justin,
#interfaces.whirly, 30 Dec 2026: "we need like a summary of all activities on whirly somewhere - bottom of the front
page?").

Read from what Whirly's tables keep, so it goes back to the start. It says who where that was kept: who added a contact,
a venue, a scene, an EPK, a pitch or a media item is kept since 30 Dec 2026 (models.Added), and not known before. A
detail changed on a show or a contact isn't here, nor an email deleted. A source is a table and how to say one of its rows.
"""

from dataclasses import dataclass, field
from datetime import timedelta
from itertools import groupby

from django.db.models import Count, Q
from django.urls import reverse
from django.utils import timezone

from . import calendar as cal
from . import prefs
from .models import (EPK, Access, Appointment, Cell, Contact, Intake, Mail, MediaItem, Money, Note, Pitch, PressImage,
                     PressRelease, Pref, Scene, Show, Text, Tour, Venue)

NAMED = 3            # of several of a kind in a row, how many are named


@dataclass
class Thing:
    """One thing that happened: `who` did `what` to `name` (at `url`), and `gist` is a few more words."""
    at: object
    icon: str
    what: str
    name: str = ''
    url: str = ''
    who: str = ''
    gist: str = ''
    alike: bool = False                      # several in a row are said as one: "added 12 contacts"
    more: list = field(default_factory=list)

    @property
    def names(self):
        return [self, *self.more][:NAMED]

    @property
    def others(self):
        return max(0, len(self.more) + 1 - NAMED)


def _show_url(show):
    return reverse('whirly:show', args=[show.pk])


def _show_name(show):
    return f'{show.place}, {show.date:%-d %b %Y}' if show.date else show.place


def _days(start, end=None):
    return f'{start:%-d %b %Y}' + (f' to {end:%-d %b %Y}' if end and end != start else '')


NOTED = {Note.EMAIL: ('✉', 'kept an email about'), Note.TEXT: ('💬', 'kept a text about'),
         Note.CALL: ('📞', 'noted a call about'), Note.MEETING: ('🤝', 'noted a talk in person about'),
         Note.APPLICATION: ('📝', 'filled out an application for'), Note.NOTE: ('🗒', 'wrote a note on')}


def _note(n):
    if n.show:
        name, url = _show_name(n.show), _show_url(n.show)
    elif n.contact:
        name, url = n.contact.name, reverse('whirly:contact', args=[n.contact.pk])
    else:
        name, url = str(n.venue or ''), ''
    if n.kind != Note.STATUS:
        icon, what = NOTED.get(n.kind, NOTED[Note.NOTE])
        return Thing(n.created_at, icon, what, name, url, n.written_by, n.body)
    status, _, rest = n.body.partition(': ')
    if rest.startswith('added'):                                # 'wanted: added', 'wanted: added, on the tour X'
        return Thing(n.created_at, '🎪', 'added a show,', name, url, n.written_by, status + rest[len('added'):])
    return Thing(n.created_at, '🎪', 'moved', name, url, n.written_by, n.body)


def _mail(m):
    url, subject = reverse('whirly:mail_item', args=[m.pk]), m.subject or '(no subject)'
    if m.direction == Mail.OUT:
        return Thing(m.received_at, '📤', 'sent', subject, url, m.sent_by, f'to {m.contact.name if m.contact else m.to}')
    return Thing(m.received_at, '📥', 'Mail in:', subject, url, '', f'from {m.contact.name if m.contact else m.sender}')


def _text(t):
    url, them = reverse('whirly:text_thread', args=[t.theirs]), t.contact.name if t.contact else t.number
    if t.direction == Text.OUT:
        return Thing(t.at, '💬', 'texted', them, url, t.sent_by, t.text or '(a picture)')
    return Thing(t.at, '💬', 'Text in from', them, url, '', t.text or '(a picture)')


def _pitch(p):
    to = f'to {p.contact.name}' if p.contact else ''
    return Thing(p.created_at, '🎯', 'pitched' if p.added_by else 'Pitched:', _show_name(p.show), _show_url(p.show), p.added_by,
                 ', '.join(filter(None, [to, f'with {p.epk}' if p.epk else ''])))


def _added(icon, one, many, url, gist=lambda row: ''):
    """How to say that a row of one of the Added was added; several in a row are one line."""
    return lambda row: Thing(row.created_at, icon, f'added to {many}:' if row.added_by else f'New {one}:',
                             getattr(row, 'label', '') or row.name, url(row), row.added_by, gist(row), alike=True)


def _money(m):
    name, url = (_show_name(m.show), _show_url(m.show)) if m.show else (m.tour.name, reverse('whirly:tour', args=[m.tour.pk]))
    return Thing(m.created_at, '💵', 'put money on' if m.added_by else 'Money on', name, url, m.added_by,
                 f'{m.get_kind_display()}{f" ({m.what})" if m.what else ""}: {m.amount}')


def _release(r):
    return reverse('whirly:press_release', args=[r.pk])


SOURCES = [
    # (rows, when, how to say one)
    (lambda: Note.objects.select_related('show__venue', 'show__scene', 'contact', 'venue'), 'created_at', _note),
    (lambda: Mail.objects.here().select_related('contact').defer('text'), 'received_at', _mail),
    (lambda: Text.objects.select_related('contact'), 'at', _text),
    (lambda: Pitch.objects.select_related('show__venue', 'show__scene', 'contact', 'epk'), 'created_at', _pitch),
    (lambda: Money.objects.select_related('show__venue', 'show__scene', 'tour'), 'created_at', _money),
    (lambda: Contact.objects.all(), 'created_at',
     _added('👤', 'contact', 'contacts', lambda c: reverse('whirly:contact', args=[c.pk]))),
    (lambda: Venue.objects.all(), 'created_at',
     _added('🏠', 'venue', 'venues', lambda v: reverse('whirly:venue', args=[v.pk]))),
    (lambda: Scene.objects.all(), 'created_at', _added('📍', 'scene', 'scenes', lambda s: reverse('whirly:scenes'))),
    (lambda: EPK.objects.all(), 'created_at', _added('🎁', 'EPK', 'EPKs', lambda e: reverse('whirly:epks'))),
    (lambda: Appointment.objects.all(), 'created_at', lambda a: Thing(
        a.created_at, '📅', 'put in the calendar:', a.title, reverse('whirly:appointment', args=[a.pk]), a.added_by,
        _days(a.start, a.end) + (' (not announced)' if a.hush else ''))),
    (lambda: Cell.objects.select_related('column'), 'updated_at', lambda c: Thing(
        c.updated_at, '📅', 'wrote under', c.column.name, reverse('whirly:front') + '#calendar', c.written_by,
        f'{_days(c.day)}: {c.text}')),
    (lambda: MediaItem.objects.select_related('contact').prefetch_related('contact__venues'), 'created_at',
     _added('📻', 'in media', 'media', lambda i: reverse('whirly:media_item', args=[i.pk]),
            lambda i: f'{i.get_kind_display()}, {i.get_status_display()}'.lower())),
    (lambda: PressRelease.objects.defer('body').exclude(added_by=''), 'created_at', lambda r: Thing(
        r.created_at, '📰', 'started the press release', r.title, _release(r), r.added_by)),
    (lambda: PressRelease.objects.defer('body'), 'saved_at', lambda r: Thing(
        r.saved_at, '📰', 'saved the press release', r.title, _release(r), r.saved_by)),
    (lambda: PressRelease.objects.defer('body'), 'published_at', lambda r: Thing(
        r.published_at, '📰', 'Published:', r.title, _release(r))),
    (lambda: PressImage.objects.select_related('release').defer('full', 'shown', 'release__body'), 'created_at', lambda i: Thing(
        i.created_at, '🖼', 'added a picture to', i.release.title, _release(i.release), i.uploaded_by, i.caption)),
    (lambda: Tour.objects.all(), 'created_at', lambda t: Thing(
        t.created_at, '🗺', 'started a tour,', t.name, reverse('whirly:tour', args=[t.pk]), t.made_by)),
    (lambda: Intake.objects.all(), 'created_at', lambda i: Thing(
        i.created_at, '📋', 'pasted an update:' if i.about_kind else 'pasted something to read:', i.first_line or '(nothing)', reverse('whirly:intake', args=[i.pk]), i.by)),
    (lambda: Access.objects.all(), 'created_at', lambda a: Thing(
        a.created_at, '🔑', 'let in' if a.allowed else 'took off the list:', a.name, reverse('whirly:people'), a.by)),
    (lambda: Pref.objects.all(), 'updated_at', lambda p: Thing(
        p.updated_at, '⚙', 'changed a setting:', prefs.PREFS[p.key][1] if p.key in prefs.PREFS else p.key,
        reverse('whirly:settings'), p.by)),
]


def happened(limit, before=None):
    """(the newest `limit` things from before a time, or from now; the time to ask for what's older, None if that's all)."""
    most = limit * 5                                            # rows read of each table: several may be said as one
    things, floor = [], None
    for rows, when, say in SOURCES:
        found = rows().exclude(**{when: None})
        if before:
            found = found.filter(**{f'{when}__lt': before})
        found = list(found.order_by(f'-{when}')[:most])
        things += [say(row) for row in found]
        if len(found) == most:                                  # there's more of these: nothing older can be said yet
            oldest = getattr(found[-1], when)
            floor = max(floor, oldest) if floor else oldest
    things = sorted((t for t in things if not floor or t.at >= floor), key=lambda t: t.at, reverse=True)
    out, last = [], None
    for thing in things:
        with_it = _alike(out, thing)
        if with_it:
            with_it.more.append(thing)
        elif len(out) == limit:
            return out, last
        else:
            out.append(thing)
        last = thing.at
    return out, last if floor else None


def _alike(out, thing):
    """The line this one belongs on: the same person adding the same kind of thing that day, with nothing between but
    other things added (a contact comes with its venue, so a sheet of them alternates)."""
    if thing.alike:
        for had in reversed(out):
            if not had.alike or _day(had) != _day(thing):
                return None
            if (had.what, had.who) == (thing.what, thing.who):
                return had
    return None


def _day(thing):
    return thing.at.astimezone(cal.zone()).date()


def by_day(things):
    """[(day, its things)], newest first, by the band's own clock."""
    return [(day, list(those)) for day, those in groupby(things, key=_day)]


def week():
    """[(how many, of what)] in the past seven days, the ones there were any of."""
    since = timezone.now() - timedelta(7)
    mail = Mail.objects.here().filter(received_at__gte=since).aggregate(
        out=Count('pk', filter=Q(direction=Mail.OUT)), come=Count('pk', filter=Q(direction=Mail.IN)))
    texts = Text.objects.filter(at__gte=since).count()
    notes = Note.objects.filter(created_at__gte=since)
    counts = [
        (mail['come'], 'email in', 'emails in'), (mail['out'], 'email sent', 'emails sent'), (texts, 'text', 'texts'),
        (Show.objects.filter(created_at__gte=since).count(), 'new show', 'new shows'),
        (notes.filter(kind=Note.STATUS, body__contains=' → ').count(), 'show moved', 'shows moved'),
        (Pitch.objects.filter(created_at__gte=since).count(), 'pitch', 'pitches'),
        (notes.exclude(kind=Note.STATUS).count(), 'note', 'notes'),
        (Contact.objects.filter(created_at__gte=since).count(), 'new contact', 'new contacts'),
        (MediaItem.objects.filter(created_at__gte=since).count(), 'new in media', 'new in media'),
    ]
    return [(n, one if n == 1 else many) for n, one, many in counts if n]
