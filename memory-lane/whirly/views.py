"""Whirly's pages: the board of shows by status, a show, the contacts, the import, the scenes and
the EPKs, and the one public page.

All but the public page are booking's private half, for the people on Whirly's own list (Access),
signed in to magenta with any device (services/mood_auth.py). Anyone else gets a 403 that says so;
nothing private is in it. The public page shows only what the contemplation calls public: the scenes
we want, the venues in them we're after, confirmed dates, and the EPKs marked public.
"""

import gzip
import json
import mimetypes
import re
import secrets
from datetime import date, timedelta
from functools import lru_cache, wraps

from django.core.cache import cache
from django.db import OperationalError, router, transaction
from django.db.models import Count, F, Max, Prefetch, Q
from django.db.models.functions import Coalesce
from django.http import Http404, HttpResponse, HttpResponseBadRequest, JsonResponse, QueryDict, StreamingHttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.dateparse import parse_datetime
from django.utils.http import content_disposition_header
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_GET, require_POST

from conversations.services import mood_auth

from . import app
from . import calendar as cal
from . import eml, lately
from . import intake as intakes
from . import atlas, instagram, jmap, lookup, mail, marks, money, pictures, prefs, showpage, telnyx, texts, tours, turning, updating
from . import wiki
from .importing import import_contacts
from .models import (EPK, Access, Appointment, Cell, Column, Contact, Intake, Mail, MailFolder, MailState, MediaItem,
                     Money, Note, Pitch, PressImage, PressRelease, Scene, Show, Tag, Text, TextFile, Tour, Venue, done_by, instagram_handle, wiki_url)
from . import reading
from .routers import has_own

OPEN = [Show.WANTED, Show.PITCHED, Show.HELD, Show.CONFIRMED]
CLOSED = [Show.PLAYED, Show.DECLINED, Show.CANCELLED]
MAX_SHEET_BYTES = 5 * 1024 * 1024


def reader_of(request):
    """The name of the person behind this request if Whirly is theirs to read, else None."""
    device = mood_auth.device_for(request)
    if device is None or not device.entity.is_biological_human:
        return None
    name = (device.entity.name or '').lower()
    return name if Access.may_open(name) else None


def unreachable(request):
    return render(request, 'whirly/unreachable.html', {}, status=503)


def own_database(view):
    """Whirly's database isn't reachable from everywhere magenta runs: a branch preview is never let
    in to it. Say so, rather than a 500."""
    @wraps(view)
    def wrapped(request, *args, **kwargs):
        try:
            return view(request, *args, **kwargs)
        except OperationalError:
            if not has_own():
                raise
            return unreachable(request)
    return wrapped


def private(view):
    @own_database
    @wraps(view)
    def wrapped(request, *args, **kwargs):
        who = reader_of(request)
        if who is None:
            signed_in = mood_auth.device_for(request) is not None
            if not signed_in and app.here(request) and request.method == 'GET':
                return app.start(request)          # its app, on its own hostname: signed in by way of magenta
            return render(request, 'whirly/closed.html', {'signed_in': signed_in}, status=403)
        request.whirly_reader = who
        with done_by(who):
            return view(request, *args, **kwargs)
    return wrapped


def _date(value):
    try:
        return date.fromisoformat(value) if value else None
    except ValueError:
        return None


def _scene(name):
    return Scene.named(name)[0]


def _venue(name, scene):
    return Venue.named(name, scene)[0]


@require_GET
@private
def board(request):
    return _board_page(request)


def _board_page(request, tour_error='', typed=None):
    """The shows by where they stand, and the tours they're on (Justin, 28 Dec 2026: one page, not two)."""
    listed = []
    for t in Tour.objects.prefetch_related('shows__venue', 'shows__scene'):
        days = [d for s in t.shows.all() if s.status not in tours.FELL_THROUGH for d in s.days()]
        listed.append((t, len(t.shows.all()), tours.say(min(days), max(days)) if days else ''))
    shows = Show.objects.select_related('venue', 'scene', 'contact', 'tour').order_by('date', 'created_at')
    shows = mail.mark_new(shows)
    columns = [(status, label, [s for s in shows if s.status == status])
               for status, label in Show.STATUSES if status in OPEN]
    closed = [s for s in shows if s.status in CLOSED]
    return render(request, 'whirly/board.html', {
        'here': 'board',
        'columns': columns,
        'closed': closed,
        'scenes': Scene.objects.annotate(n_shows=Count('shows')).order_by('-wanted', 'name'),
        'wiki_venues': wiki.titles(('venue', 'festival')),
        'contacts': Contact.listed(),
        'statuses': [st for st in Show.STATUSES if st[0] in OPEN],
        'types': Show.TYPES, 'runs': Show.RUNS,
        'reader': request.whirly_reader,
        'counts': {'contacts': Contact.objects.count(), 'venues': Venue.objects.count()},
        'tours': listed, 'tour_error': tour_error, 'typed': typed or {},
    }, status=400 if tour_error else 200)


@require_POST
@private
def show_add(request):
    scene = _scene(request.POST.get('scene'))
    venue = _venue(request.POST.get('venue'), scene)
    if not (scene or venue):
        return HttpResponseBadRequest('A show needs a scene or a venue.')
    try:
        maybe = [d.isoformat() for d in cal.parse_dates(request.POST.get('maybe_dates'))]
    except ValueError as e:
        return HttpResponseBadRequest(f'Possible dates: {e}.')
    status = request.POST.get('status') or Show.WANTED
    if status not in dict(Show.STATUSES):
        return HttpResponseBadRequest('No such status.')
    contact = Contact.objects.filter(pk=request.POST.get('contact') or None).first()
    show = Show(
        scene=scene or (venue.scene if venue else None), venue=venue, contact=contact, status=status,
        date=_date(request.POST.get('date')), date_note=(request.POST.get('date_note') or '').strip()[:200],
        maybe_dates=maybe, notes=(request.POST.get('notes') or '').strip())
    show.set_kind_from(request.POST)
    show.save()
    Note.objects.create(show=show, kind=Note.STATUS, written_by=request.whirly_reader, body=f'{status}: added')
    return redirect('whirly:show', pk=show.pk)


@private
def show(request, pk):
    show = get_object_or_404(Show.objects.select_related('venue', 'scene', 'contact'), pk=pk)
    if request.method == 'POST':
        form = request.POST.get('form')
        who = request.whirly_reader
        if form == 'move':
            status = request.POST.get('status')
            if status not in dict(Show.STATUSES):
                return HttpResponseBadRequest('No such status.')
            if status != show.status:
                show.move_to(status, said_by=who, note=(request.POST.get('note') or '').strip())
        elif form == 'note':
            body = (request.POST.get('body') or '').strip()
            if body:
                kind = request.POST.get('kind') if request.POST.get('kind') in dict(Note.KINDS) else Note.NOTE
                Note.objects.create(show=show, contact=show.contact, kind=kind, body=body, written_by=who,
                                    happened_at=None)
        elif form == 'eml':
            files = request.FILES.getlist('eml')
            if not files:
                return HttpResponseBadRequest('No file.')
            read = []
            for f in files:
                try:
                    read.append(eml.read(f.read(eml.MAX_BYTES + 1)))
                except ValueError as e:
                    return HttpResponseBadRequest(f'{f.name}: {e}. Nothing kept.')
            for one in read:
                body = one.note_body()
                if show.whirly_notes.filter(kind=Note.EMAIL, body=body).exists():
                    continue                                  # the same email twice: kept once
                contact = Contact.objects.filter(email__in=one.addresses).first() if one.addresses else None
                Note.objects.create(show=show, contact=contact or show.contact, kind=Note.EMAIL, body=body,
                                    written_by=who, happened_at=one.sent_at)
        elif form == 'pitch':
            Pitch.objects.create(
                show=show, contact=Contact.objects.filter(pk=request.POST.get('contact') or None).first(),
                epk=EPK.objects.filter(pk=request.POST.get('epk') or None).first(),
                sent_on=_date(request.POST.get('sent_on')) or date.today(),
                notes=(request.POST.get('notes') or '').strip())
        elif form == 'wiki_page':
            try:
                outcome, title = showpage.write(show, who)
            except showpage.ShowPageError as e:
                return _show_page(request, show, error=f"Its Show page wasn't written: {e}.")
            if outcome != 'same':
                Note.objects.create(show=show, kind=Note.NOTE, written_by=who,
                                    body=f'Show page {outcome} on PickiPedia: {title}')
            return redirect('whirly:show', pk=show.pk)
        elif form == 'details':
            # Once it's confirmed its date is settled, and the form no longer asks for possible dates (Justin, 19
            # Dec 2026): what was typed before is kept, not wiped by a form that didn't send it.
            if 'maybe_dates' in request.POST:
                try:
                    show.maybe_dates = [d.isoformat() for d in cal.parse_dates(request.POST.get('maybe_dates'))]
                except ValueError as e:
                    return HttpResponseBadRequest(f'Possible dates: {e}.')
            wrong = show.set_times_from(request.POST)
            if wrong:
                return HttpResponseBadRequest(f'{wrong}.')
            show.ticket_stubs = request.POST.get('ticket_stubs') == 'on'
            show.set_stones = request.POST.get('set_stones') == 'on'
            show.date = _date(request.POST.get('date'))
            show.date_note = (request.POST.get('date_note') or '').strip()[:200]
            show.contact = Contact.objects.filter(pk=request.POST.get('contact') or None).first()
            show.deal = (request.POST.get('deal') or '').strip()
            show.lodging = (request.POST.get('lodging') or '').strip()
            show.wiki_show_title = (request.POST.get('wiki_show_title') or '').strip()[:255]
            show.notes = (request.POST.get('notes') or '').strip()
            show.set_kind_from(request.POST)
            show.save()
            if show.venue and 'venue_wiki_title' in request.POST:
                show.venue.wiki_title = (request.POST.get('venue_wiki_title') or '').strip()[:255]
                show.venue.save(update_fields=['wiki_title', 'updated_at'])
        else:
            try:
                if not money.change(request.POST, who, show=show):
                    return HttpResponseBadRequest('Which form?')
            except ValueError as e:
                return _show_page(request, show, error=_sentence(e))
            return redirect(reverse('whirly:show', args=[show.pk]) + '#money')
        return redirect('whirly:show', pk=show.pk)
    return _show_page(request, show)


def _show_page(request, show, error=''):
    return render(request, 'whirly/show.html', {
        'here': 'board',
        'show': show, 'can_read': bool(reading.key()),
        'error': error,
        'statuses': Show.STATUSES,
        'types': Show.TYPES, 'runs': Show.RUNS,
        'onward': show.ONWARD.get(show.status, []),
        'notes': show.whirly_notes.order_by(Coalesce('happened_at', 'created_at').desc(), '-id'),
        'pitches': show.pitches.select_related('contact', 'epk'),
        'texts': show.texts.select_related('contact')[:30],
        'mail': Mail.objects.about(show).select_related('contact')[:40],
        'money': show.money.all(), 'sum': money.Sum(show.money.all()), 'money_ins': Money.INS, 'money_outs': Money.OUTS,
        'write_to': Contact.objects.filter(pk__in=show.people_ids()).exclude(email=''),
        'contacts': Contact.listed(),
        'epks': EPK.objects.all(),
        'kinds': [k for k in Note.KINDS if k[0] != Note.STATUS],
        'wiki_venues': wiki.titles(('venue', 'festival')),
        'band_zone': cal.zone().key,
        'can_write_page': showpage.enabled(),
        'reader': request.whirly_reader,
    }, status=400 if error else 200)


@require_GET
@private
def venue(request, pk):
    """A venue as Whirly knows it: its people, its shows, and what's been said with them. What it is, its page says."""
    place = get_object_or_404(Venue.objects.select_related('scene'), pk=pk)
    people = place.contacts.prefetch_related('tags')
    return render(request, 'whirly/venue.html', {
        'here': 'board', 'venue': place, 'people': people,
        'shows': mail.mark_new(place.shows.select_related('scene', 'contact').order_by('-date', '-created_at')),
        'mail': Mail.objects.with_venue(place).select_related('contact')[:60],
        'texts': Text.objects.filter(Q(show__venue=place) | Q(show=None, contact__in=people)).select_related('contact')[:20],
        'reader': request.whirly_reader,
    })


CONTACT_FIELDS = {'name': 200, 'email': 254, 'phone': 50, 'website': 200}


def _contact_from(post, contact=None):
    """Fill a contact from a form; returns (contact, error). Not saved if there's an error."""
    contact = contact or Contact()
    for field, n in CONTACT_FIELDS.items():
        setattr(contact, field, (post.get(field) or '').strip()[:n])
    for field in ('how_we_know_them', 'notes', 'socials'):
        setattr(contact, field, (post.get(field) or '').strip())
    typed = (post.get('instagram') or '').strip()
    contact.instagram = instagram_handle(typed)
    if typed and not contact.instagram:
        return contact, f"'{typed}' doesn't look like an Instagram handle."
    if not contact.name:
        return contact, 'A contact needs a name.'
    if contact.website and not contact.website.startswith(('https://', 'http://')):
        contact.website = 'https://' + contact.website
    if contact.email and not re.fullmatch(r'[^@\s]+@[^@\s]+\.[^@\s]+', contact.email):
        return contact, f"'{contact.email}' doesn't look like an email address."
    return contact, ''


def _save_contact(post, contact=None):
    contact, error = _contact_from(post, contact)
    if error:
        return contact, error
    contact.save()
    tags = list(Tag.objects.filter(name__in=post.getlist('tags'))) + Tag.names(post.get('new_tags'))
    contact.tags.set(tags)
    scenes, places = _where_from(post)
    if scenes is not None:
        contact.scenes.set(scenes)
    if places is not None:
        contact.venues.set(places)
    return contact, ''


def _where_from(post):
    """The scenes and the places a contact's form names, made if new; None for either the form didn't have (Skyler,
    #general, 17 Dec 2026: "you should be able to fill out all the aspects of the form"). A place is a box each, since a
    name can have a comma in it. One scene given is the scene of a new place."""
    scenes = places = None
    if 'scene_names' in post:
        scenes = [s for s in (Scene.named(n)[0] for n in _names(post.get('scene_names'))) if s]
    if 'place' in post:
        home = scenes[0] if scenes and len(scenes) == 1 else None
        places = [v for v in (Venue.named(n, home)[0] for n in post.getlist('place')) if v]
    return scenes, places


def _already(card):
    """The contact we have that a card read from a paste is about: the same email or phone number, or else the same
    name, if only one has it. None if there's none."""
    people = Contact.objects.order_by('pk')
    if card.get('email') and (found := people.filter(email__iexact=card['email']).first()):
        return found
    numbers = set(texts.numbers(card.get('phone') or ''))
    if numbers and (found := next((c for c in people.exclude(phone='') if numbers & set(texts.numbers(c.phone))), None)):
        return found
    named = list(people.filter(name__iexact=(card.get('name') or '').strip())[:2])
    return named[0] if len(named) == 1 else None


def _add_to(contact, post):
    """What a form says of someone we already have: it fills in what's blank, adds the tags, places and scenes, and
    puts what differs in the notes. Nothing we had is written over. Returns (contact, error)."""
    said, error = _contact_from(post)
    if error:
        return contact, error
    more = []
    for field in ('email', 'phone', 'website', 'instagram', 'how_we_know_them'):
        new, had = getattr(said, field), getattr(contact, field)
        same = (texts.numbers(new) == texts.numbers(had) if field == 'phone' and texts.numbers(new)
                else new.casefold() == had.casefold())
        if new and not had:
            setattr(contact, field, new)
        elif new and not same:
            more.append(f"{field.replace('_', ' ').capitalize()}: {new}")
    contact.socials = '\n'.join(dict.fromkeys(filter(None, contact.socials.splitlines() + said.socials.splitlines())))
    for line in more + [said.notes]:
        if line and line not in contact.notes:
            contact.notes = '\n'.join(filter(None, [contact.notes, line]))
    contact.save()
    contact.tags.add(*Tag.objects.filter(name__in=post.getlist('tags')), *Tag.names(post.get('new_tags')))
    scenes, places = _where_from(post)
    contact.scenes.add(*(scenes or []))
    contact.venues.add(*(places or []))
    return contact, ''


def _names(typed):
    """Names typed comma-separated (or a line each), once each, in order."""
    out = []
    for n in re.split(r'[,\n]', typed or ''):
        n = n.strip()
        if n and n.casefold() not in {o.casefold() for o in out}:
            out.append(n)
    return out


def _contacts_page(request, read=None, error=''):
    tag = request.GET.get('tag', '')
    people = Contact.objects.prefetch_related('venues', 'scenes', 'tags').order_by('name')
    if tag:
        people = people.filter(tags__name=tag)
    return render(request, 'whirly/contacts.html', {
        'here': 'contacts',
        'contacts': people,
        'tags': Tag.objects.annotate(n=Count('contacts')).order_by('name'),
        'tag': tag,
        'wiki_places': wiki.for_forms(), 'read': read, 'error': error, 'can_read': bool(reading.key()),
        'reader': request.whirly_reader,
    }, status=400 if error else 200)


@private
def contacts(request):
    """Everyone we work with, by tag; add one by hand. Pasting what you have about someone is on the front page
    now (Justin, 19 Dec 2026), where it reads more than contacts."""
    if request.method == 'POST':
        contact, error = _save_contact(request.POST)
        if error:
            return _contacts_page(request, read={**request.POST.dict(), 'tags': request.POST.getlist('tags'),
                                        'places': request.POST.getlist('place')},
                                  error=error)
        return redirect('whirly:contact', pk=contact.pk)
    return _contacts_page(request)


@private
def contact(request, pk):
    person = get_object_or_404(Contact, pk=pk)
    error = ''
    if request.method == 'POST':
        if request.POST.get('form') == 'delete':
            person.delete()
            return redirect('whirly:contacts')
        person, error = _save_contact(request.POST, person)
        if not error:
            return redirect('whirly:contact', pk=person.pk)
        person.refresh_from_db()
    return render(request, 'whirly/contact.html', {
        'here': 'contacts', 'can_read': bool(reading.key()),
        'person': person, 'places': person.venues.select_related('scene'), 'wiki_places': wiki.for_forms(),
        'tags': Tag.objects.all(),
        'mine': set(person.tags.values_list('name', flat=True)),
        'shows': person.shows.select_related('venue', 'scene'),
        'media': person.media.select_related('press_release'),
        'mail': person.mail.here().order_by('-received_at')[:50],
        'texts': person.texts.all()[:20], 'numbers': [(n, texts.shown(n)) for n in texts.numbers(person.phone)],
        'notes': person.whirly_notes.order_by('-created_at')[:50],
        'error': error,
        'reader': request.whirly_reader,
    }, status=400 if error else 200)


@private
def import_sheet(request):
    report = None
    error = ''
    if request.method == 'POST':
        sheet = request.FILES.get('sheet')
        if sheet is None:
            error = 'Choose the sheet first (a CSV: in Google Sheets, File → Download → Comma-separated values).'
        elif sheet.size > MAX_SHEET_BYTES:
            error = 'That file is bigger than a contact list ought to be (5 MB).'
        else:
            raw = sheet.read()
            try:
                text = raw.decode('utf-8-sig')
            except UnicodeDecodeError:
                text = raw.decode('latin-1')
            dry_run = request.POST.get('go') != 'import'
            report = import_contacts(text, dry_run=dry_run)
            report.dry_run = dry_run
            report.filename = sheet.name
    return render(request, 'whirly/import.html', {
        'here': 'import',
        'report': report, 'error': error, 'reader': request.whirly_reader,
    })


@private
def people(request):
    """Who may open Whirly; anyone who may can let another in, or take them off. Every change is kept."""
    from conversations.models import ThinkingEntity
    error = ''
    if request.method == 'POST':
        name = (request.POST.get('name') or '').strip().lower()
        allowed = request.POST.get('allowed') == 'yes'
        note = (request.POST.get('note') or '').strip()[:200]
        now = Access.people()
        if not ThinkingEntity.objects.filter(name=name, is_biological_human=True).exists():
            error = f"There's nobody called '{name}' in magenta. A person's name there, as in a Mood."
        elif allowed and name in now:
            error = f'{name} can open Whirly already.'
        elif not allowed and name not in now:
            error = f"{name} can't open Whirly anyway."
        elif not allowed and now == [name]:
            error = 'That would leave nobody who can open Whirly.'
        else:
            Access.objects.create(name=name, allowed=allowed, by=request.whirly_reader, note=note)
            if name == request.whirly_reader and not allowed:
                return redirect('whirly:front')
            return redirect('whirly:people')
    return render(request, 'whirly/people.html', {
        'here': 'people',
        'people': Access.people(),
        'history': Access.objects.all()[:100],
        'error': error,
        'reader': request.whirly_reader,
    })


@private
def scenes(request):
    """The scenes: which we want (that's public), and their PickiPedia page, which says where they are."""
    if request.method == 'POST':
        if request.POST.get('form') == 'add':
            name = (request.POST.get('name') or '').strip()[:200]
            if name:
                Scene.named(name)
        else:
            scene = get_object_or_404(Scene, pk=request.POST.get('pk'))
            scene.wanted = request.POST.get('wanted') == 'yes'
            scene.wiki_title = (request.POST.get('wiki_title') or '').strip()[:255]
            scene.save()
        return redirect('whirly:scenes')
    return render(request, 'whirly/scenes.html', {
        'here': 'scenes',
        'scenes': Scene.objects.annotate(
            n_venues=Count('venues', distinct=True),
            n_open=Count('shows', filter=Q(shows__status__in=OPEN), distinct=True)).order_by('-wanted', 'name'),
        'wiki_scenes': wiki.titles('scene'),
        'reader': request.whirly_reader,
    })


@private
def epks(request):
    """The EPKs: several, for different rooms. Each can be listed on the public page, or not."""
    error = ''
    if request.method == 'POST':
        pk = request.POST.get('pk')
        epk = get_object_or_404(EPK, pk=pk) if pk else EPK()
        name = (request.POST.get('name') or '').strip()[:200]
        url = (request.POST.get('url') or '').strip()
        if not name:
            error = 'An EPK needs a name.'
        elif url and not url.startswith(('https://', 'http://')):
            error = 'Its link starts with https://.'
        elif EPK.objects.filter(name=name).exclude(pk=epk.pk).exists():
            error = f'There is an EPK called {name} already.'
        else:
            epk.name, epk.url = name, url[:200]
            epk.meant_for = (request.POST.get('meant_for') or '').strip()[:200]
            epk.public = request.POST.get('public') == 'yes'
            epk.notes = (request.POST.get('notes') or '').strip()
            epk.save()
            return redirect('whirly:epks')
    return render(request, 'whirly/epks.html', {
        'here': 'epks',
        'epks': EPK.objects.annotate(n_pitches=Count('pitches')),
        'error': error,
        'reader': request.whirly_reader,
    })


@require_GET
@own_database
def public(request):
    """Where we want to play and where we're playing, for anyone.

    Nothing private comes through here: no contact, deal, lodging or note, and no date
    before a show is confirmed. Declined and cancelled shows aren't mentioned.
    """
    today = date.today()
    sought = Q(status__in=[Show.WANTED, Show.PITCHED, Show.HELD])
    coming = (Show.objects.select_related('venue', 'scene')
              .filter(status=Show.CONFIRMED).filter(Q(date__gte=today) | Q(date__isnull=True))
              .order_by(F('date').asc(nulls_last=True), 'created_at'))
    played = (Show.objects.select_related('venue', 'scene')
              .filter(status__in=[Show.CONFIRMED, Show.PLAYED], date__lt=today).order_by('-date')[:24])
    wanted = []
    for scene in Scene.objects.filter(wanted=True).order_by('name'):
        venues = sorted({s.venue for s in scene.shows.filter(sought).select_related('venue') if s.venue},
                        key=lambda v: v.name.lower())
        wanted.append((scene, venues))
    return render(request, 'whirly/public.html', {
        'coming': list(coming),
        'played': list(played),
        'wanted': wanted,
        'epks': EPK.objects.filter(public=True).exclude(url=''),
    })



# --- the calendar: the front page (Justin, 16 Dec 2026) ---

DEFAULT_BEFORE, DEFAULT_AFTER, MOST_DAYS = 30, 150, 800   # a month back, so today can sit mid-box


def _int(value, default, lo, hi):
    try:
        return max(lo, min(hi, int(value)))
    except (TypeError, ValueError):
        return default


def _day_rows(first, last, today):
    """(a row for each day from first to last, the open shows with no day at all, the band's columns)."""
    days = [first + timedelta(n) for n in range((last - first).days + 1)]

    by_day = {d: [] for d in days}
    undated = []
    for show in mail.mark_new(Show.objects.select_related('venue', 'scene').exclude(status__in=[Show.DECLINED, Show.CANCELLED])):
        on = show.days()
        if not on:
            if show.status in OPEN:
                undated.append(show)
            continue
        for d in on:
            if d in by_day:
                by_day[d].append(show)
    appointments = Appointment.during(first, last)
    media_on = {}
    for item in (MediaItem.objects.filter(date__gte=first, date__lte=last, status__in=[MediaItem.BOOKED, MediaItem.OUT])
                 .select_related('contact')):           # what airs or came out that day; not the day it was pitched
        media_on.setdefault(item.date, []).append(item)
    columns = list(Column.objects.all())
    cells = {(c.column_id, c.day): c.text for c in Cell.objects.filter(day__gte=first, day__lte=last)}
    blocks = cal.noon_blocks(days)
    order = {s: i for i, (s, _) in enumerate(Show.STATUSES)}

    rows = []
    for d in days:
        n = (d - today).days
        rows.append({
            'day': d, 'offset': n, 'today': n == 0, 'past': n < 0, 'weekend': d.weekday() >= 5,
            'month_ends': (d + timedelta(1)).month != d.month,
            'shows': sorted(by_day[d], key=lambda s: (order.get(s.status, 9), s.place)),
            'appointments': [a for a, start, end in appointments if start <= d <= end],
            'media': media_on.get(d, []),
            'moon': cal.moon(d),
            'block': (f'{blocks[d][0]:,}', blocks[d][1]) if d in blocks else None,
            'cells': [(c, cells.get((c.pk, d), '')) for c in columns],
        })
    return rows, undated, columns


def _to_calendar(query=''):
    return redirect(reverse('whirly:front') + (f'?{query}' if query else '') + '#calendar')


@require_GET
@private
def calendar(request):
    """Where the calendar was, for old links: it's on the front page (Justin, 28 Dec 2026)."""
    return _to_calendar(request.GET.urlencode())


def _calendar(request):
    """A row a day: days from now, weekday, date, shows by status, appointments, the moon, the block
    at noon, then the band's own columns. Shows not yet settled appear on every day they might be.
    The future is on top (Justin, 16 Dec 2026): the newest day first. The calendar's box opens with
    today a little below its middle and the five days before it showing (Justin, 17 Dec 2026: opening
    at +20 was disorienting); what's further out is scrolled up to."""
    today = cal.today()
    before = _int(request.GET.get('before'), DEFAULT_BEFORE, 0, MOST_DAYS)
    after = _int(request.GET.get('after'), DEFAULT_AFTER, 0, MOST_DAYS)
    rows, undated, columns = _day_rows(today - timedelta(before), today + timedelta(after), today)
    rows.reverse()
    return {
        'rows': rows, 'columns': columns, 'undated': undated,
        'before': before, 'after': after,
        'earlier': before + 30, 'later': after + 90,
        'statuses': [st for st in Show.STATUSES if st[0] in OPEN],
        'types': Show.TYPES, 'runs': Show.RUNS,
        'kinds': Appointment.KINDS,
        'contacts': Contact.listed(),
        'scenes': Scene.objects.order_by('name'),
        'wiki_venues': wiki.titles(('venue', 'festival')),
        'zone': cal.zone().key,
    }


def _appointment_from(post, item, kind='kind'):
    """Put a form on a calendar entry and save it; False, with nothing saved, if it lacks a title or a first day."""
    title, start = (post.get('title') or '').strip()[:200], _date(post.get('start'))
    if not (title and start):
        return False
    end = _date(post.get('end'))
    if end and end < start:
        start, end = end, start
    url = (post.get('url') or '').strip()
    item.title, item.start, item.end = title, start, end if end != start else None
    if post.get(kind) in dict(Appointment.KINDS):
        item.kind = post.get(kind)
    item.url = url[:200] if url.startswith(('https://', 'http://')) else ''
    for field in ('place', 'scene'):
        if field in post:
            setattr(item, field, ' '.join(post.get(field).split())[:200])
    item.hush = post.get('hush') == 'yes'
    item.notes = (post.get('notes') or '').strip()
    item.save()
    return True


@require_POST
@private
def appointment_add(request):
    if not _appointment_from(request.POST, Appointment(added_by=request.whirly_reader)):
        return HttpResponseBadRequest('An appointment needs a title and a first day.')
    return _to_calendar()


@private
def appointment(request, pk):
    item = get_object_or_404(Appointment, pk=pk)
    if request.method == 'POST':
        if request.POST.get('form') == 'delete':
            item.delete()
            return _to_calendar()
        if request.POST.get('form') == 'ours':
            made, error = _ours_from(request, item)
            if made:
                return redirect('whirly:show', pk=made.pk)
        else:
            _appointment_from(request.POST, item)
            return redirect('whirly:appointment', pk=item.pk)
    else:
        error = ''
    ours = request.POST if error else {
        'venue': item.place or turning.place_in(item.title, item.kind), 'date': item.start.isoformat(), 'status': Show.HELD,
        'show_type': Show.FESTIVAL if item.kind == Appointment.FESTIVAL else ''}
    if not error:
        ours['scene'] = item.scene or reading.scene_of(ours['venue'])
    return render(request, 'whirly/appointment.html', {
        'here': 'front', 'item': item, 'can_read': bool(reading.key()), 'kinds': Appointment.KINDS, 'reader': request.whirly_reader,
        'place': wiki.find(item.place, wiki.PLACES), 'place_url': wiki_url((wiki.find(item.place, wiki.PLACES) or {}).get('title')),
        'ours': ours, 'error': error, 'statuses': [s for s in Show.STATUSES if s[0] in OPEN], 'types': Show.TYPES,
        'scenes': Scene.objects.order_by('name'), 'wiki_places': wiki.for_forms(),
    }, status=400 if error else 200)


def _ours_from(request, item):
    """A calendar entry made a show of ours, as its form says (turning.py). Returns (Show or None, error)."""
    post, day, status = request.POST, _date(request.POST.get('date')), request.POST.get('status')
    if status not in OPEN:
        return None, 'Is it wanted, pitched, held or confirmed?'
    if not day:
        return None, 'Which day do we play?'
    scene = _scene(post.get('scene'))
    venue = _venue(post.get('venue'), scene)
    if not (scene or venue):
        return None, 'A show needs a venue or a scene.'
    show = Show(scene=scene or venue.scene, venue=venue, status=status, date=day)
    show.set_kind_from(post)
    return turning.into_show(item, show, request.whirly_reader), ''


@private
def columns(request):
    """The band's own columns: add, rename, move, take away (its notes go with it)."""
    error = ''
    if request.method == 'POST':
        form = request.POST.get('form')
        name = (request.POST.get('name') or '').strip()[:60]
        if form == 'add':
            if not name:
                error = 'A column needs a name.'
            elif Column.objects.filter(name=name).exists():
                error = f'There is a column called {name} already.'
            else:
                top = Column.objects.order_by('-position').values_list('position', flat=True).first()
                Column.objects.create(name=name, position=(top or 0) + 1)
        else:
            column = get_object_or_404(Column, pk=request.POST.get('pk'))
            if form == 'delete':
                column.delete()
            elif form == 'rename' and name and not Column.objects.filter(name=name).exclude(pk=column.pk).exists():
                column.name = name
                column.save()
            elif form in ('left', 'right'):
                ordered = list(Column.objects.all())
                i = ordered.index(column)
                j = i - 1 if form == 'left' else i + 1
                if 0 <= j < len(ordered):
                    ordered[i], ordered[j] = ordered[j], ordered[i]
                    for position, c in enumerate(ordered):
                        if c.position != position:
                            c.position = position
                            c.save(update_fields=['position'])
        if not error:
            return redirect('whirly:columns')
    return render(request, 'whirly/columns.html', {
        'here': 'front', 'columns': Column.objects.annotate(n=Count('cells')), 'error': error,
        'reader': request.whirly_reader})


@require_POST
@private
def cell(request):
    """Set what a band's column says on a day; empty text clears it. Answers JSON, for the calendar's
    click-to-edit, or redirects back to it."""
    column = get_object_or_404(Column, pk=request.POST.get('column'))
    day = _date(request.POST.get('day'))
    if day is None:
        return HttpResponseBadRequest('Which day?')
    text = (request.POST.get('text') or '').strip()[:300]
    if text:
        Cell.objects.update_or_create(column=column, day=day, defaults={'text': text, 'written_by': request.whirly_reader})
    else:
        Cell.objects.filter(column=column, day=day).delete()
    if request.headers.get('Accept', '').startswith('application/json'):
        return JsonResponse({'text': text})
    return _to_calendar()


# --- media: radio play, podcasts, press, and press releases (Justin, 17 Dec 2026) ---

def _media_from(post, item):
    item.kind = post.get('kind') if post.get('kind') in dict(MediaItem.KINDS) else MediaItem.PRESS
    item.status = post.get('status') if post.get('status') in dict(MediaItem.STATUSES) else MediaItem.PITCHED
    item.outlet = (post.get('outlet') or '').strip()[:200]
    item.title = (post.get('title') or '').strip()[:200]
    item.contact = Contact.objects.filter(pk=post.get('contact') or None).first()
    item.press_release = PressRelease.objects.filter(pk=post.get('press_release') or None).first()
    item.date = _date(post.get('date'))
    url = (post.get('url') or '').strip()
    item.url = url[:200] if url.startswith(('https://', 'http://')) else ''
    item.notes = (post.get('notes') or '').strip()
    return item


def _media_context(request):
    return {'kinds': MediaItem.KINDS, 'media_statuses': MediaItem.STATUSES,
            'contacts': Contact.listed().prefetch_related('tags'),
            'releases': PressRelease.objects.all(), 'reader': request.whirly_reader}


@private
def media(request):
    """Radio play, podcast appearances, press: pitched, booked, out. Filter by kind."""
    if request.method == 'POST':
        item = _media_from(request.POST, MediaItem())
        if not (item.outlet or item.contact or item.title):
            return HttpResponseBadRequest('Name the outlet, the contact or the title.')
        item.save()
        return redirect('whirly:media')
    kind = request.GET.get('kind', '')
    items = MediaItem.objects.select_related('contact', 'press_release')
    if kind in dict(MediaItem.KINDS):
        items = items.filter(kind=kind)
    columns = [(status, label, [i for i in items if i.status == status]) for status, label in MediaItem.STATUSES]
    return render(request, 'whirly/media.html', {
        'here': 'media', 'columns': columns, 'kind': kind, 'today': date.today(), **_media_context(request)})


@private
def media_item(request, pk):
    item = get_object_or_404(MediaItem.objects.select_related('contact', 'press_release'), pk=pk)
    if request.method == 'POST':
        if request.POST.get('form') == 'delete':
            item.delete()
            return redirect('whirly:media')
        _media_from(request.POST, item).save()
        return redirect('whirly:media_item', pk=item.pk)
    return render(request, 'whirly/media_item.html', {
        'here': 'media', 'item': item, 'can_read': bool(reading.key()), **_media_context(request)})


@private
def press(request):
    """The press releases; make one, then send it to people from its page."""
    if request.method == 'POST':
        title = (request.POST.get('title') or '').strip()[:200]
        if not title:
            return HttpResponseBadRequest('A press release needs a title.')
        url = (request.POST.get('url') or '').strip()
        release = PressRelease.objects.create(
            title=title, issued_on=_date(request.POST.get('issued_on')),
            url=url[:200] if url.startswith(('https://', 'http://')) else '',
            body=(request.POST.get('body') or '').strip(), notes=(request.POST.get('notes') or '').strip())
        return redirect('whirly:press_release', pk=release.pk)
    return render(request, 'whirly/press.html', {
        'here': 'media', 'releases': PressRelease.objects.annotate(n=Count('sent')), 'reader': request.whirly_reader})


@private
def press_release(request, pk):
    """A press release, who it went to, and sending it to more: each one sent is a media item, pitched."""
    release = get_object_or_404(PressRelease, pk=pk)
    if request.method == 'POST':
        form = request.POST.get('form')
        if form == 'send':
            on = _date(request.POST.get('sent_on')) or date.today()
            already = set(release.sent.values_list('contact_id', flat=True))
            for person in Contact.objects.filter(pk__in=request.POST.getlist('to')).prefetch_related('tags', 'venues'):
                if person.pk in already:
                    continue
                MediaItem.objects.create(kind=MediaItem.kind_for(person), status=MediaItem.PITCHED,
                                         outlet=person.at[:200], contact=person, press_release=release,
                                         date=on, notes=f'Sent "{release.title}"')
        elif form == 'details':
            # Two people at it at once (Justin, 19 Dec 2026: "collaborative"): a save from an older copy than the
            # one kept is refused, and both texts are shown, so nobody's words are lost.
            try:
                had = int(request.POST.get('version', ''))
            except ValueError:
                had = -1
            if had != release.version:
                return _press_release_page(request, release, status=409, theirs=request.POST)
            title = (request.POST.get('title') or '').strip()[:200]
            if title:
                release.title = title
            release.issued_on = _date(request.POST.get('issued_on'))
            url = (request.POST.get('url') or '').strip()
            release.url = url[:200] if url.startswith(('https://', 'http://')) else ''
            release.body = (request.POST.get('body') or '').strip()
            release.notes = (request.POST.get('notes') or '').strip()
            release.version += 1
            release.saved_by, release.saved_at = request.whirly_reader, timezone.now()
            release.save()
        elif form == 'images':
            # Pictures with it (Justin, 20 Dec 2026), each numbered for the words to place: ![caption](img:<n>).
            files = request.FILES.getlist('images')
            made = []
            for f in files:
                ready = pictures.prepared(f.read(PressImage.MAX_BYTES + 1)) if f.size <= PressImage.MAX_BYTES else None
                if ready is None:
                    return _press_release_page(request, release, status=400,
                                               error=f"{f.name} wasn't kept: is it a picture, under 25 MB? Nothing else was kept either.")
                made.append(ready)
            n = (release.images.aggregate(top=Max('n'))['top'] or 0)
            for mime, full, shown, (width, height) in made:
                n += 1
                PressImage.objects.create(release=release, n=n, mime=mime, full=full, shown=shown, width=width,
                                          height=height, uploaded_by=request.whirly_reader,
                                          credit=(request.POST.get('credit') or '').strip()[:200])
        elif form == 'image':
            image = get_object_or_404(PressImage, release=release, n=request.POST.get('n') or 0)
            if request.POST.get('drop'):
                image.delete()
            else:
                image.caption = (request.POST.get('caption') or '').strip()[:300]
                image.credit = (request.POST.get('credit') or '').strip()[:200]
                image.save(update_fields=['caption', 'credit'])
        elif form == 'publish':
            if not release.token:
                release.token, release.published_at = secrets.token_urlsafe(18), timezone.now()
                release.save(update_fields=['token', 'published_at'])
        elif form == 'unpublish':
            release.token, release.published_at = '', None
            release.save(update_fields=['token', 'published_at'])
        return redirect('whirly:press_release', pk=release.pk)
    return _press_release_page(request, release)


def _press_images(release, public=False, absolute=None):
    """The release's pictures by number, as marks.figure() takes them: at Whirly's own addresses, or at the
    published release's (public), made absolute by `absolute` (request.build_absolute_uri) if given."""
    out = {}
    for image in release.images.defer('full', 'shown'):
        base = (reverse('whirly:press_public_image', args=[release.token, image.n]) if public
                else reverse('whirly:press_image', args=[release.pk, image.n]))
        full = base + 'full/'
        scale = min(1, PressImage.SHOWN_EDGE / max(image.width, image.height, 1))
        out[image.n] = {'src': base, 'href': absolute(full) if absolute else full, 'caption': image.caption,
                        'credit': image.credit, 'width': round(image.width * scale), 'height': round(image.height * scale),
                        'full_width': image.width, 'full_height': image.height, 'n': image.n, 'ext': image.ext}
    return out


def _picture(image, which, name):
    response = HttpResponse(bytes(image.full if which == 'full' else image.shown), content_type=image.mime)
    if which == 'full':
        response['Content-Disposition'] = f'inline; filename="{name}-{image.n}.{image.ext}"'
    return response


@private
def press_image(request, pk, n, which='shown'):
    """A release's picture, for Whirly's own people."""
    image = get_object_or_404(PressImage, release_id=pk, n=n)
    response = _picture(image, which, f'press-release-{pk}')
    response['Cache-Control'] = 'private, max-age=300'
    return response


@require_GET
@own_database
def press_public_image(request, token, n, which='shown'):
    """A published release's picture: only while it is published, at its address."""
    release = PressRelease.objects.filter(token=token).exclude(token='').first() if len(token) >= 20 else None
    image = PressImage.objects.filter(release=release, n=n).first() if release else None
    if image is None:
        raise Http404('No such picture.')
    response = _picture(image, which, re.sub(r'[^a-z0-9]+', '-', release.title.lower()).strip('-')[:60] or 'press')
    response['Cache-Control'] = 'public, max-age=300'
    response['X-Robots-Tag'] = 'noindex, nofollow'
    return response


def _press_release_page(request, release, status=200, theirs=None, error=''):
    sent = release.sent.select_related('contact')
    sent_to = {i.contact_id for i in sent}
    images = _press_images(release)
    tag = request.GET.get('tag', '')
    people = Contact.listed().prefetch_related('tags')
    if tag:
        people = people.filter(tags__name=tag)
    return render(request, 'whirly/press_release.html', {
        'here': 'media', 'release': release, 'sent': sent,
        'people': [p for p in people if p.pk not in sent_to], 'tags': Tag.objects.all(), 'tag': tag,
        'today': date.today(), 'reader': request.whirly_reader,
        'shown': marks.to_html(release.body, images), 'images': list(images.values()), 'error': error,
        'wikitext': marks.to_wikitext(release.body, _press_images(release, public=True,
                                                                  absolute=app.at_magenta if app.here(request)
                                                                  else request.build_absolute_uri)
                                      if release.token else None),
        # One address for the press, magenta's, whichever hostname it's read off.
        'public_url': (app.at_magenta if app.here(request) else request.build_absolute_uri)(
            reverse('whirly:press_public', args=[release.token])) if release.token else '',
        'theirs': theirs}, status=status)


@require_GET
@own_database
def press_public(request, token):
    """A published press release, for anyone with its link, and only them: its address can't be guessed, it isn't
    listed anywhere, and search engines are asked to leave it be. Only its title, date and words: never its
    notes, nor who it was sent to."""
    release = PressRelease.objects.filter(token=token).exclude(token='').first() if len(token) >= 20 else None
    if release is None:
        raise Http404('No such press release.')
    images = _press_images(release, public=True)
    response = render(request, 'whirly/press_public.html', {
        'release': release, 'shown': marks.to_html(release.body, images), 'images': list(images.values()),
        'artists': prefs.get('artists')})
    response['X-Robots-Tag'] = 'noindex, nofollow'
    response['Referrer-Policy'] = 'no-referrer'
    return response


# --- mail: Whirly's own Fastmail mailbox (Justin, 17 Dec 2026) ---

ADDRESS = re.compile(r'[^@\s,<>]+@[^@\s,<>]+\.[^@\s,<>]+')


def _send_from(request, answering=None):
    """Send what the form says; returns (Mail or None, error)."""
    sender = (request.POST.get('sender') or '').strip().lower()
    to = ADDRESS.findall(request.POST.get('to') or '')
    subject = (request.POST.get('subject') or '').strip()[:500]
    text = (request.POST.get('text') or '').strip()
    if not mail.ours(sender):
        return None, 'Send from one of our addresses.'
    if not to:
        return None, 'Whom to? No address there.'
    if not text:
        return None, 'Nothing to send: the message is empty.'
    attached = request.FILES.getlist('files')
    again = ' Pick the files again before you send.' if attached else ''    # a browser won't let a page refill them
    if sum(f.size for f in attached) > mail.MAX_FILES_BYTES:
        return None, (f'Those files are over {mail.MAX_FILES_BYTES // 2**20} MB together, more than many mailboxes take. '
                      f'Send a link to the big ones instead.{again}')
    try:
        return mail.send(sender, to, subject, text, request.whirly_reader, answering=answering, attached=attached,
                         show=_picked(Show, request.POST.get('show'))), ''
    except jmap.JMAPError as e:
        return None, f"Fastmail didn't send it: {e}.{again}"


def _picked(model, pk):
    return model.objects.filter(pk=pk).first() if (pk or '').isdecimal() else None


def _junk_or_not(items, is_junk, by):
    """Call emails junk, or not; returns what went wrong, in words."""
    try:
        error = mail.junk(items, by) if is_junk else mail.not_junk(items)
    except jmap.JMAPError as e:
        error = str(e)
    return f"Fastmail wouldn't move all of that: {error}. Try again." if error else ''


def _folder_from(request):
    """The folder a form names: a new one typed in, or one picked ('inbox' is none). Returns (folder or None, error)."""
    name = ' '.join((request.POST.get('new_folder') or '').split())[:60]
    if name:
        return (MailFolder.objects.filter(name__iexact=name).first()
                or MailFolder.objects.create(name=name, created_by=request.whirly_reader)), ''
    picked = request.POST.get('folder') or ''
    if picked == 'inbox':
        return None, ''
    folder = MailFolder.objects.filter(pk=picked).first() if picked.isdecimal() else None
    return folder, '' if folder else 'Pick a folder, or name a new one.'


def _trash_or_back(items, back, by):
    """Delete emails, or put them back; returns what went wrong, in words."""
    try:
        error = mail.put_back(items) if back else mail.trash(items, by)
    except jmap.JMAPError as e:
        error = str(e)
    return f"Fastmail wouldn't {'put back' if back else 'delete'} all of that: {error}. Try again." if error else ''


def _sort_mail(request):
    """The mail page's forms about emails already here: tick some and move, delete or put them back; add, rename or
    remove a folder. Returns (where to go next, error)."""
    form, do = request.POST['form'], request.POST.get('do')
    if form == 'ticked':
        items = Mail.objects.filter(pk__in=[pk for pk in request.POST.getlist('mail') if pk.isdecimal()])
        if not items:
            return None, 'Tick an email first.'
        if do in ('delete', 'back'):
            return request.get_full_path(), _trash_or_back(items, do == 'back', request.whirly_reader)
        if do in ('junk', 'not-junk'):
            return request.get_full_path(), _junk_or_not(items, do == 'junk', request.whirly_reader)
        if do in ('star', 'unstar'):
            items.update(priority=do == 'star')
            return request.get_full_path(), ''
        folder, error = _folder_from(request)
        if not error:
            items.update(folder=folder)
        return request.get_full_path(), error
    if form == 'folder_add':
        folder, error = _folder_from(request)
        return folder and f"{reverse('whirly:mail')}?folder={folder.pk}", error
    pk = request.POST.get('pk') or ''
    folder = MailFolder.objects.filter(pk=pk).first() if pk.isdecimal() else None
    if folder is None:
        return None, 'That folder is gone.'
    if do == 'remove':
        folder.delete()                                  # its emails go back to the inbox
        return reverse('whirly:mail'), ''
    name = ' '.join((request.POST.get('name') or '').split())[:60]
    if not name:
        return None, 'A folder needs a name.'
    if MailFolder.objects.filter(name__iexact=name).exclude(pk=folder.pk).exists():
        return None, f"There's already a folder called {name}."
    folder.name = name
    folder.save(update_fields=['name'])
    return request.get_full_path(), ''


@private
def mailbox(request):
    """Whirly's mail, newest first: the inbox (what's come in and isn't in a folder, a newsletter or junk; what comes
    first on top until it's read), a folder, what we sent, one address of ours, everything, newsletters, junk, or the
    trash; and a new email."""
    error, wrong, sent = '', '', None
    if request.method == 'POST' and request.POST.get('form') in ('ticked', 'folder_add', 'folder_edit'):
        onward, wrong = _sort_mail(request)
        if not wrong:
            return redirect(onward)
    elif request.method == 'POST':
        sent, error = _send_from(request)
        if sent:
            return redirect('whirly:mail_item', pk=sent.pk)
    which, picked = request.GET.get('to', ''), request.GET.get('folder', '')
    folder = get_object_or_404(MailFolder, pk=picked) if picked.isdecimal() else None
    here = Mail.objects.here()
    items = here.select_related('contact', 'show', 'folder')
    if request.GET.get('trash'):
        view = 'trash'
        items = Mail.objects.exclude(trashed_at=None).select_related('contact', 'show', 'folder').order_by('-trashed_at')
    elif request.GET.get('junk'):
        view = 'junk'
        items = Mail.objects.filter(trashed_at=None).exclude(junked_at=None).select_related('contact', 'show', 'folder')
    elif request.GET.get('news'):
        view, items = 'news', Mail.objects.newsletters().filter(folder=None).select_related('contact', 'show', 'folder')
    elif request.GET.get('first'):
        view, items = 'first', Mail.objects.first_class().select_related('contact', 'show', 'folder')
    elif folder:
        view, items = 'folder', items.filter(folder=folder)
    elif which:
        view, items = 'to', items.filter(ours=which)
    elif request.GET.get('dir') == Mail.OUT:
        view, items = 'sent', items.filter(direction=Mail.OUT)
    elif request.GET.get('all'):
        view = 'all'
    else:
        view, items = 'inbox', Mail.objects.came().filter(folder=None).select_related('contact', 'show', 'folder')
    groups = [('', items[:300])]
    if view == 'inbox':
        # On top until it's read, or for as long as it's starred by hand; then it takes its place by date.
        on_top = items.first_class().filter(Q(seen=False) | Q(priority=True))[:100]
        if on_top:
            groups = [('⭐ Priority', on_top), ('The rest', items.exclude(pk__in=[m.pk for m in on_top])[:300])]
    junk = Mail.objects.filter(trashed_at=None).exclude(junked_at=None)
    state = MailState.objects.filter(name='email').first()
    return render(request, 'whirly/mail.html', {
        'here': 'mail', 'groups': groups, 'items': [m for _, g in groups for m in g], 'which': which, 'view': view, 'folder': folder,
        'folders': MailFolder.objects.annotate(n=Count('mail', filter=Q(mail__trashed_at=None, mail__junked_at=None)),
                                               fresh=Count('mail', filter=Q(mail__trashed_at=None, mail__junked_at=None, mail__seen=False))),
        'inbox': Mail.objects.came().filter(folder=None).count(),
        'news': Mail.objects.newsletters().filter(folder=None).count(),
        'junked': junk.count(), 'junk_known': junk.filter(junked_by='', seen=False).exclude(contact=None).count(),
        'for_show': _picked(Show, request.POST.get('show') or request.GET.get('show')),
        'trashed': Mail.objects.exclude(trashed_at=None).count(),
        'addresses': here.exclude(ours='').values('ours').annotate(n=Count('id')).order_by('ours'),
        'on': mail.on(), 'junk_days': mail.JUNK_DAYS, 'state': state, 'senders': mail.senders(), 'error': error, 'wrong': wrong,
        'form': request.POST if error else {'sender': 'booking@justinholmes.com', 'to': request.GET.get('write', '')},
        'contacts': Contact.listed().exclude(email=''),
    }, status=400 if error or wrong else 200)


@private
def mail_item(request, pk):
    item = get_object_or_404(Mail.objects.select_related('contact', 'show', 'folder'), pk=pk)
    error = ''
    if request.method == 'POST':
        form = request.POST.get('form')
        if form == 'reply':
            sent, error = _send_from(request, answering=item)
            if sent:
                return redirect('whirly:mail_item', pk=sent.pk)
        elif form == 'file':
            item.contact = Contact.objects.filter(pk=request.POST.get('contact') or None).first()
            was, item.show = item.show, Show.objects.filter(pk=request.POST.get('show') or None).first()
            if item.thread_id and was != item.show:            # the whole thread goes with it, and what comes in it later
                Mail.objects.filter(thread_id=item.thread_id, show=was).update(show=item.show)
            fields = ['contact', 'show']
            if request.POST.get('folder') or request.POST.get('new_folder'):
                folder, error = _folder_from(request)
                if not error:
                    item.folder = folder
                    fields.append('folder')
            item.save(update_fields=fields)
            if not error:
                return redirect('whirly:mail_item', pk=item.pk)
        elif form in ('delete', 'back'):
            error = _trash_or_back([item], form == 'back', request.whirly_reader)
            if not error and form == 'back':
                return redirect('whirly:mail_item', pk=item.pk)
            if not error:                                       # on to the list it was in
                return redirect(reverse('whirly:mail') + (f'?folder={item.folder_id}' if item.folder_id else ''))
        elif form in ('junk', 'not-junk'):
            error = _junk_or_not([item], form == 'junk', request.whirly_reader)
            if not error:
                return redirect('whirly:mail') if form == 'junk' else redirect('whirly:mail_item', pk=item.pk)
        elif form in ('star', 'unstar'):
            item.priority = form == 'star'
            item.save(update_fields=['priority'])
            return redirect('whirly:mail_item', pk=item.pk)
        elif form == 'unseen':
            item.seen = False
            item.save(update_fields=['seen'])
            return redirect('whirly:mail')
        else:
            return HttpResponseBadRequest('Which form?')
    elif not item.seen:
        item.seen = True
        item.save(update_fields=['seen'])
    thread = Mail.objects.here().filter(thread_id=item.thread_id).exclude(pk=item.pk).order_by('received_at') \
        if item.thread_id else Mail.objects.none()
    subject = item.subject if item.subject.lower().startswith('re:') else f'Re: {item.subject}'.strip()
    quoted = '\n'.join('> ' + line for line in item.text.splitlines()[:200])
    text = request.POST.get('text', '')
    if not text and item.direction == Mail.IN:
        text = f'\n\n{item.sender} wrote:\n{quoted}'
    return render(request, 'whirly/mail_item.html', {
        'here': 'mail', 'item': item, 'thread': thread, 'error': error, 'senders': mail.senders(item.ours),
        'reply': {'sender': item.ours if mail.ours(item.ours) else '', 'to': item.answer_to, 'subject': subject,
                  'text': text},
        'contacts': Contact.listed(), 'folders': MailFolder.objects.all(),
        'shows': Show.objects.select_related('venue').order_by('-date')[:300],
    }, status=400 if error else 200)


SHOWN_FILES = {'application/pdf', 'image/jpeg', 'image/png', 'image/gif', 'image/webp'}


def _streamed(got):
    with got:
        yield from got.iter_content(64 * 1024)


@require_GET
@private
def mail_file(request, pk, n):
    """One of an email's files, from the mailbox. Anyone can email us anything, so only a PDF or a plain picture
    opens in the browser; the rest (a web page or an SVG could run as magenta) is only ever saved."""
    item = get_object_or_404(Mail, pk=pk)
    try:
        found = mail.open_file(item, n)
    except jmap.JMAPError as e:
        return HttpResponse(f"Fastmail didn't give the file: {e}", status=502, content_type='text/plain; charset=utf-8')
    if found is None:
        raise Http404("That file isn't in the mailbox any more.")
    name, kind, got = found
    response = StreamingHttpResponse(_streamed(got), content_type=kind)
    response['Content-Disposition'] = content_disposition_header(kind not in SHOWN_FILES, name)
    response['X-Content-Type-Options'] = 'nosniff'
    response['Cache-Control'] = 'private, max-age=300'
    return response


# --- texts: Whirly's own number, at Telnyx (Justin, 23 Dec 2026) ---

@csrf_exempt                    # Telnyx's, and known by its signature
@require_POST
@own_database
def texts_hook(request):
    """Telnyx tells us a text came in, or where one we sent got to. Anything it didn't sign is refused."""
    if not texts.on() or not telnyx.signed(request.body, request.headers.get('Telnyx-Signature-Ed25519', ''),
                                           request.headers.get('Telnyx-Timestamp', '')):
        return HttpResponse('Not signed by Telnyx.', status=403, content_type='text/plain')
    try:
        data = json.loads(request.body)['data']
        kind, payload = data['event_type'], data['payload']
    except (ValueError, KeyError, TypeError):
        return HttpResponseBadRequest('Not an event.')
    if kind == 'message.received':
        texts.keep({**payload, 'direction': 'inbound'})
    elif kind in ('message.sent', 'message.finalized'):
        texts.keep({**payload, 'direction': 'outbound'})
    return HttpResponse(status=204)


def _text_from(request, to):
    """Send what the form says to a number; returns (Text or None, error)."""
    words = (request.POST.get('text') or '').strip()
    if not texts.on():
        return None, 'Texts are off: Whirly has no number yet.'
    if not words:
        return None, 'Nothing to send: the text is empty.'
    if len(words) > texts.MOST:
        return None, f"That's {len(words)} characters; a text takes {texts.MOST} at most."
    try:
        return texts.send(to, words, request.whirly_reader), ''
    except telnyx.TelnyxError as e:
        if e.code == telnyx.STOPPED:
            return None, "Not sent: they've texted STOP, so nothing may be sent to them unless they text START."
        if e.maybe:
            return None, f"It may or may not have gone: {e}. If it did, it shows up here in a minute, so look before sending it again."
        return None, f"Telnyx didn't send it: {e}"


@private
def texts_page(request):
    """Every conversation, newest first; and a text to someone new."""
    error = ''
    form = {'to': request.GET.get('write', ''),
            'text': f"Hi, it's {prefs.get('artists')}'s booking. \n\nReply STOP to opt out."}
    if request.method == 'POST':
        form = {'to': request.POST.get('to', ''), 'text': request.POST.get('text', '')}
        found = texts.numbers(form['to'])
        if len(found) != 1:
            error = 'One phone number, with its area code.' if not found else 'One number at a time.'
        else:
            sent, error = _text_from(request, found[0])
            if sent:
                return redirect('whirly:text_thread', number=sent.theirs)
    return render(request, 'whirly/texts.html', {
        'here': 'texts', 'talks': texts.conversations(), 'on': texts.on(), 'ours': texts.shown(telnyx.number()),
        'state': MailState.objects.filter(name='texts').first(), 'error': error, 'form': form, 'most': texts.MOST,
        'open': bool(error or request.GET.get('write')),
        'contacts': Contact.listed().exclude(phone=''), 'reader': request.whirly_reader,
    }, status=400 if error else 200)


@private
def text_thread(request, number):
    """Everything said with one number, oldest first, and the next thing to say."""
    talk = Text.objects.filter(theirs=number)
    last = talk.select_related('contact', 'show').order_by('-at', '-id').first()
    if last is None:
        raise Http404('No texts with that number.')
    error = ''
    if request.method == 'POST':
        form = request.POST.get('form')
        if form == 'send':
            sent, error = _text_from(request, number)
            if sent:
                return redirect('whirly:text_thread', number=number)
        elif form == 'file':
            contact = Contact.objects.filter(pk=request.POST.get('contact') or None).first()
            show = Show.objects.filter(pk=request.POST.get('show') or None).first()
            talk.update(contact=contact)
            # What was said about an earlier show stays with it: only the texts since, and the unfiled, move.
            talk.filter(Q(show=last.show) | Q(show=None)).update(show=show)
            if contact and not contact.phone:
                contact.phone = texts.shown(number)
                contact.save(update_fields=['phone', 'updated_at'])
            return redirect('whirly:text_thread', number=number)
        elif form == 'unseen':
            newest = talk.filter(direction=Text.IN).order_by('-at', '-id').first()
            if newest:
                Text.objects.filter(pk=newest.pk).update(seen=False)
            return redirect('whirly:texts')
        else:
            return HttpResponseBadRequest('Which form?')
    else:
        talk.filter(direction=Text.IN, seen=False).update(seen=True)
        if last.contact is None and (known := texts.whose(number)):         # added to the contacts since
            talk.filter(contact=None).update(contact=known)
            last.contact = known
    said = list(talk.select_related('show').prefetch_related(
        Prefetch('files', TextFile.objects.defer('data'))).order_by('-at', '-id')[:300])
    return render(request, 'whirly/text_thread.html', {
        'here': 'texts', 'number': number, 'shown': texts.shown(number), 'contact': last.contact, 'show': last.show,
        'said': said[::-1], 'on': texts.on(), 'error': error, 'text': request.POST.get('text', '') if error else '',
        'most': texts.MOST, 'contacts': Contact.listed(),
        'shows': Show.objects.select_related('venue').order_by('-date')[:300], 'reader': request.whirly_reader,
    }, status=400 if error else 200)


@require_GET
@private
def text_file(request, pk):
    """A picture that came with a text. As with mail (mail_file), only plain pictures and PDFs open in the browser."""
    file = get_object_or_404(TextFile, pk=pk)
    try:
        data = texts.data_of(file)
    except telnyx.TelnyxError as e:
        return HttpResponse(f"Telnyx didn't give the file: {e}", status=502, content_type='text/plain; charset=utf-8')
    kind = mail.file_type(file.mime)
    response = HttpResponse(data, content_type=kind)
    name = f'text-{file.text_id}-{file.n + 1}{mimetypes.guess_extension(kind) or ""}'
    response['Content-Disposition'] = content_disposition_header(kind not in SHOWN_FILES, name)
    response['X-Content-Type-Options'] = 'nosniff'
    response['Cache-Control'] = 'private, max-age=86400'
    return response


@require_GET
@own_database
def texting(request, which='terms'):
    """The public word on our texts: what they are, how to stop them, and what becomes of a number. The carriers'
    registration (10DLC) asks for the address of each."""
    return render(request, 'whirly/texting.html', {'which': which, 'artists': prefs.get('artists'),
                                                   'ours': texts.shown(telnyx.number())})


# --- the front page: paste anything, and what's coming (Justin, 19 Dec 2026) ---

MAX_PASTE = 20_000


def _shown(text):
    return (text or '').strip()[:MAX_PASTE]


@private
def front(request):
    """The landing page: a box to paste anything into, read in private (a small model, from Whirly's own server)
    or in public (an emergent, in a Mood, on the record); the calendar; what's come in and gone out by
    mail; our next shows; and what waits for someone."""
    error, pasted, public = '', '', False
    if request.method == 'POST' and (item := app.seen(request)):
        return redirect('whirly:intake', pk=item.pk)
    if request.method == 'POST':
        pasted, public = _shown(request.POST.get('pasted')), request.POST.get('how') == 'public'
        card = request.FILES.get('card')
        if card is not None:
            # A business card, scanned on a phone (Justin, 19 Dec 2026): read in private, always, since a card is
            # a person's details handed over in person. The photo is read and let go: it isn't kept.
            photo = reading.card_jpeg(card.read(reading.MAX_PHOTO + 1)) if card.size <= reading.MAX_PHOTO else None
            if photo is None:
                error = "That photo couldn't be read: is it a picture, under 30 MB?"
            elif not reading.key():
                error = "Reading a photo needs the model, and Whirly has no model key yet."
            else:
                item = Intake.objects.create(text=pasted or '(a photo of a card)', public=False,
                                             by=request.whirly_reader)
                app.remember(request, item)
                item.proposals, item.how = reading.read(pasted, _tag_names(), photo)
                if item.how == 'plain':
                    item.note = "The model couldn't read the photo just now; try again, or type what's on it."
                item.save()
                return redirect('whirly:intake', pk=item.pk)
            public = False
        elif not pasted:
            return redirect('whirly:front')
        elif public and len(pasted) > intakes.MAX_PUBLIC:
            error = (f"That's {len(pasted):,} characters; a public reading takes {intakes.MAX_PUBLIC:,} at most. "
                     "Cut it down, or read it in private.")
        else:
            # A post linked in it is read from Instagram first, and kept under what was pasted (whirly/instagram.py).
            pasted = instagram.with_captions(pasted, room=intakes.MAX_PUBLIC if public else reading.MAX_CHARS)
            item = Intake.objects.create(text=pasted, public=public, by=request.whirly_reader)
            app.remember(request, item)
            if public:
                device = mood_auth.device_for(request)
                intakes.ask(item, request.whirly_reader, key_holder=getattr(device, 'tier', '') == 'key')
            else:
                item.proposals, item.how, why = reading.read_why(pasted, _tag_names())
                if why:
                    item.note = f"The small model didn't read this: {why}. What's below was picked out without it."
                item.save()
            return redirect('whirly:intake', pk=item.pk)
    today = cal.today()
    shows = Show.objects.select_related('venue', 'scene')
    coming = [s for s in shows.filter(status__in=[Show.CONFIRMED, Show.HELD], date__gte=today).order_by('date')[:3]]
    counts = {status: 0 for status in OPEN}
    for status in shows.filter(status__in=OPEN).values_list('status', flat=True):
        counts[status] += 1
    mail.mark_new(coming)
    letters = Mail.objects.here().select_related('contact')
    waiting = [i for i in Intake.objects.all()[:40] if i.state == Intake.ASKED or i.open_proposals][:8]
    return render(request, 'whirly/front.html', {
        'here': 'front', 'error': error, 'pasted': pasted, 'public': public,
        'can_read': bool(reading.key()),
        'reader_name': prefs.get('reader'), 'reader_mood': prefs.get('reader_mood'),
        **_calendar(request), 'coming': coming,
        'counts': [(label, counts[status]) for status, label in Show.STATUSES if status in OPEN],
        'texts_on': texts.on(), 'text_talks': texts.conversations(5),
        'unseen_texts': Text.objects.filter(direction=Text.IN, seen=False).count(),
        'mail_on': mail.on(),
        'mail_in': Mail.objects.came().select_related('contact')[:6], 'mail_out': letters.filter(direction=Mail.OUT)[:4],
        'unseen': Mail.objects.came().filter(seen=False).count(),
        'waiting': waiting,
        'pitched_media': MediaItem.objects.filter(status=MediaItem.PITCHED).count(),
        'lately': lately.by_day(lately.happened(12)[0]), 'week': lately.week(),
        'reader': request.whirly_reader, 'in_app': app.here(request), 'app_url': app.address(),
    }, status=400 if error else 200)


@require_GET
@private
def lately_page(request):
    """Everything that's happened in Whirly, a hundred at a time (whirly/lately.py)."""
    try:
        before = parse_datetime(request.GET.get('before') or '')
    except ValueError:
        before = None
    if before and timezone.is_naive(before):
        before = None
    things, older = lately.happened(100, before)
    return render(request, 'whirly/lately.html', {
        'here': 'lately', 'reader': request.whirly_reader, 'zone': cal.zone().key, 'lately': lately.by_day(things),
        'week': [] if before else lately.week(), 'older': older.isoformat() if older else ''})


LINK = re.compile(r'https?://\S')


def _part(post, prefix):
    """The part of a form whose names begin with `prefix`, as a form of its own without it."""
    part = QueryDict(mutable=True)
    for name in post:
        if name.startswith(prefix):
            part.setlist(name[len(prefix):], post.getlist(name))
    return part


def _typed(proposal, part):
    """A proposal with what was typed over it, for another go at a form that wasn't saved."""
    if proposal['kind'] == 'change':
        return updating.typed(proposal, part)
    kept = {k: v for k, v in part.dict().items() if k not in ('take', 'place', 'tags')}
    if proposal['kind'] == 'contact':
        kept.update(places=part.getlist('place'), tags=part.getlist('tags'))
    if 'filled' in kept:                                 # drawn with what was looked up in it, and its box for the wiki
        kept.update(filled=True, wiki_off='wiki' not in part)
    if proposal['kind'] == 'event':
        kept.update(hush='hush' in part, place=part.get('place', proposal.get('place', '')))
    return {**proposal, **kept, 'left_out': 'take' not in part}


def _save_card(proposal, part, made, who):
    """Save one card as the form has it. `made`: {card number: contact} of the contacts saved before it, for a show's
    contact. Returns (what it became, error)."""
    if proposal['kind'] == 'contact':
        onto = Contact.objects.filter(pk=part.get('onto')).first() if (part.get('onto') or '').isdigit() else None
        return _add_to(onto, part) if onto else _save_contact(part)
    if proposal['kind'] == 'event':
        event = Appointment(added_by=who)
        return (event, '') if _appointment_from(part, event, kind='what') else (None, 'It needs a title and a first day.')
    scene = _scene(part.get('scene'))
    if proposal['kind'] == 'place':
        place = _venue(part.get('name'), scene)
        if place is None:
            return None, 'A place needs a name.'
        note = (part.get('notes') or '').strip()
        if note and note not in place.notes:
            place.notes = '\n'.join(filter(None, [place.notes, note]))
            place.save(update_fields=['notes', 'updated_at'])
        return place, ''
    venue = _venue(part.get('venue'), scene)
    if not (scene or venue):
        return None, 'A show needs a scene or a venue.'
    ref = part.get('contact') or ''
    contact = (made.get(int(ref[1:])) if re.fullmatch(r'n\d{1,4}', ref) else
               Contact.objects.filter(pk=ref).first() if ref.isdigit() else None)
    day = _date(part.get('date'))
    try:
        maybe = [] if day else [d.isoformat() for d in cal.parse_dates(part.get('maybe_dates'))]
    except ValueError as e:
        return None, f'Possible days: {e}.'
    notes, found = (part.get('notes') or '').strip(), proposal.get('found') or {}
    if 'filled' in part and 'wiki' not in part and lookup.where(found) and not (venue and venue.page):
        notes = '\n'.join(filter(None, [notes, 'Where: ' + lookup.where(found)]))      # no page to say so
    status = part.get('status') if part.get('status') in OPEN else Show.WANTED
    show = Show(scene=scene or venue.scene, venue=venue, contact=contact, status=status,
                date=day, maybe_dates=maybe, date_note=(part.get('date_note') or '').strip()[:200], notes=notes)
    show.set_kind_from(part)
    show.save()
    Note.objects.create(show=show, kind=Note.STATUS, written_by=who, body=f'{status}: added from what was pasted')
    return show, ''


def _save_intake(pk, post, who):
    """Save every card ticked on the form, all of them or, if one is wrong, none: {card number: what's wrong}. The
    contacts go first, so a show can be with one of them."""
    db = router.db_for_write(Intake)
    with transaction.atomic(using=db):
        item = Intake.objects.using(db).select_for_update().get(pk=pk)
        errors, made, typed = {}, {}, list(item.proposals or [])
        order = {'contact': 0, 'place': 1, 'show': 2}
        cards = [(n, reading.renewed(p)) for n, p in enumerate(item.proposals or [])
                 if not p.get('saved') and not p.get('dropped') and f'p{n}-kind' in post]
        for n, proposal in sorted(cards, key=lambda c: order.get(c[1].get('kind'), 3)):
            part = _part(post, f'p{n}-')
            typed[n] = _typed(proposal, part)
            if 'take' not in part:
                proposal['dropped'] = True
                continue
            if proposal['kind'] == 'change':
                thing, changed, error = updating.save(proposal, part, made, who, item.text)
                if error:
                    errors[n] = error
                else:
                    proposal['saved'] = {'kind': 'change', 'of': proposal['of'], 'pk': thing.pk, 'changed': changed,
                                         'name': updating.name(proposal['of'], thing), 'kept': 'keep' in part}
                continue
            thing, error = _save_card(proposal, part, made, who)
            if error:
                errors[n] = error
                continue
            if proposal['kind'] == 'contact':
                made[n] = thing
            proposal['to_wiki'] = 'filled' in part and 'wiki' in part
            called = {'show': 'place', 'event': 'title'}.get(proposal['kind'], 'name')
            proposal['saved'] = {'kind': proposal['kind'], 'pk': thing.pk,
                                 'name': getattr(thing, called)}
        if errors:
            transaction.set_rollback(True, using=db)
        else:
            item.save(update_fields=['proposals'])
    if errors:                                   # keep what was typed, for another go
        Intake.objects.filter(pk=pk).update(proposals=typed)
    return errors


def _look(pk):
    """Look up the festivals among an intake's cards, once at a time, and keep what's found beside each. False if
    somebody's page is at it already."""
    if not cache.add(f'whirly:look:{pk}', 1, 90):
        return False
    try:
        found = lookup.look_all(Intake.objects.get(pk=pk).proposals)      # seconds long: nothing is locked meanwhile
        db = router.db_for_write(Intake)
        with transaction.atomic(using=db):
            item = Intake.objects.using(db).select_for_update().get(pk=pk)
            for n, said in found.items():
                if not item.proposals[n].get('saved') and not item.proposals[n].get('dropped'):
                    item.proposals[n]['found'] = said
            item.save(update_fields=['proposals'])
    finally:
        cache.delete(f'whirly:look:{pk}')
    return True


def _keep(pk, post):
    """Keep what has been typed so far, nothing saved from it, with what was looked up put where it's blank."""
    db = router.db_for_write(Intake)
    with transaction.atomic(using=db):
        item = Intake.objects.using(db).select_for_update().get(pk=pk)
        for n, p in enumerate(item.proposals or []):
            if f'p{n}-kind' in post and not p.get('saved') and not p.get('dropped'):
                item.proposals[n] = lookup.fill(_typed(reading.renewed(p), _part(post, f'p{n}-')))
        item.save(update_fields=['proposals'])


def _turn(pk, n, post):
    """Turn card `n` from something on the calendar into a show of ours, or back, keeping what's typed on every card;
    nothing is saved from any. False if there is no such card."""
    db = router.db_for_write(Intake)
    with transaction.atomic(using=db):
        item = Intake.objects.using(db).select_for_update().get(pk=pk)
        cards = item.proposals or []
        open_ = [i for i, p in enumerate(cards) if f'p{i}-kind' in post and not p.get('saved') and not p.get('dropped')]
        if n not in open_ or cards[n].get('kind') not in ('event', 'show'):
            return False
        if post[f'p{n}-kind'] != cards[n]['kind']:       # turned already, in another tab or by a second press
            return True
        for i in open_:
            cards[i] = _typed(reading.renewed(cards[i]), _part(post, f'p{i}-'))
        cards[n] = turning.over(cards[n])
        item.save(update_fields=['proposals'])
    return True


def _others(contacts, of=None, thing=None):
    """The contacts' cards read with an update that say something new: not one for whom it's about, nor for someone we have
    with all of it already."""
    out = []
    for card in contacts:
        have = _already(card)
        if have and (of == 'contact' and have.pk == thing.pk or not card['notes'] and all(
                not card[f] or updating.same('contact', f, card[f], have) for f in ('email', 'phone', 'website', 'instagram'))
                and {p.casefold() for p in card['places']} <= {p.casefold() for p in have.places}):
            continue
        out.append(card)
    return out


def _tag_names():
    return list(Tag.objects.values_list('name', flat=True))


@require_POST
@private
def update(request, of, pk):
    """Something pasted on the page of a show, a contact, a calendar entry or a media item, read for what it changes
    (updating.py). Nothing is changed until it's looked over, on the page this goes to."""
    thing = updating.get(of, pk)
    if thing is None:
        raise Http404('Nothing of that sort')
    pasted = _shown(request.POST.get('pasted'))
    if not pasted:
        return redirect(updating.url(of, pk))
    pasted = instagram.with_captions(pasted, room=reading.MAX_CHARS)
    item = Intake.objects.create(text=pasted, about_kind=of, about_pk=pk, by=request.whirly_reader)
    said, contacts, why = updating.read(pasted, of, thing, _tag_names())
    contacts = _others(contacts, of, thing)
    card = updating.card(of, thing, said, [(f'n{n}', c['name']) for n, c in enumerate(contacts, 1)])
    item.proposals, item.how = ([card] if card else []) + contacts, 'plain' if why else 'model'
    if why:
        item.note = f"The small model didn't read this: {why}. Nothing was picked out of it."
    item.save()
    return redirect('whirly:intake', pk=item.pk)


def _onto(pk, n, of, thing_pk, post):
    """Turn card `n`, a show or an event just pasted, into an update of the one like it that we have. False if either
    is gone. Everything typed is kept; the text is read again, for what it changes."""
    thing = updating.get(of, thing_pk)
    _keep(pk, post)
    item = Intake.objects.get(pk=pk)
    cards = item.proposals or []
    if thing is None or n >= len(cards) or cards[n].get('kind') not in ('show', 'event') or cards[n].get('saved') or cards[n].get('dropped'):
        return False
    said, _, why = updating.read(item.text, of, thing, _tag_names())       # seconds long: nothing is locked meanwhile
    had = updating.from_card(cards[n], of)
    notes = said.get('notes') if not why else had.get('notes')
    people = [(f'n{i}', p.get('name')) for i, p in enumerate(cards)
              if p.get('kind') == 'contact' and not p.get('saved') and not p.get('dropped')]
    said = {**had, **{k: v for k, v in said.items() if v}, 'notes': notes or ''}
    card = updating.card(of, thing, said, people) or updating.blank(of, thing)
    db = router.db_for_write(Intake)
    with transaction.atomic(using=db):
        item = Intake.objects.using(db).select_for_update().get(pk=pk)
        if item.proposals[n].get('saved') or item.proposals[n].get('dropped'):
            return False
        item.proposals[n] = card
        item.save(update_fields=['proposals'])
    return True


def _put_up(pk, who):
    """The festivals just saved whose box was ticked, put on PickiPedia; how it went is kept on each card. After the
    save, and apart from it: the wiki being away loses nothing."""
    item = Intake.objects.get(pk=pk)
    for n, p in enumerate(item.proposals or []):
        if not p.get('to_wiki') or (p.get('wiki') and not p['wiki'].get('why')):
            continue
        saved, found = p.get('saved') or {}, dict(p.get('found') or {})
        if saved.get('kind') == 'event':
            entry = Appointment.objects.filter(pk=saved.get('pk')).first()
            if entry and entry.place:
                item.proposals[n]['wiki'] = lookup.put_up(entry.place, found, entry.scene, who)
            continue
        show = Show.objects.select_related('venue', 'scene').filter(pk=saved.get('pk')).first()
        if show is None or show.venue is None:
            continue
        moved = bool(lookup.days(found)) and show.days() != lookup.days(found)
        if moved:                                        # the days were put right by hand: the page isn't to say the others
            found['announced'] = False
        done = lookup.put_up(show.venue.name, found, show.scene.name if show.scene else '', who)
        if moved and not done['why']:
            done['moved'] = True
        if done['title'] and not show.venue.wiki_title:
            show.venue.wiki_title = done['title']
            show.venue.save(update_fields=['wiki_title', 'updated_at'])
        item.proposals[n]['wiki'] = done
    item.save(update_fields=['proposals'])


def _card(n, proposal, people):
    """What the page needs to draw one card: the proposal, and who we already have that it's about."""
    p = reading.renewed(dict(proposal))
    if p['kind'] == 'change':
        thing = updating.get(p['of'], p['pk'])
        p.update(url=updating.url(p['of'], p['pk']) if thing else '', rows=updating.rows(p, thing) if thing else [], gone=thing is None)
        return p
    if p.get('saved') or p.get('dropped'):
        if p['kind'] == 'place' and p.get('saved'):
            p.update(infobox=reading.infobox(p), page=Venue(name=p['saved']['name']))
        if p.get('wiki'):
            p['wiki'] = {**p['wiki'], 'pages': [(title, how, wiki_url(title)) for title, how in p['wiki']['pages']]}
        return p
    if p['kind'] == 'contact':
        p['have'] = _already(p)
    elif p['kind'] == 'place':
        p['infobox'] = reading.infobox(p)
    elif p['kind'] in ('show', 'event'):
        p = lookup.fill(p)
        found = p.get('found') or {}
        p['at'] = lookup.place_of(p)
        if found and not found.get('why'):
            p['looked'] = {'days': lookup.in_words(found.get('start'), found.get('end')), 'where': lookup.where(found),
                           'last': lookup.in_words(found.get('last_start'), found.get('last_end')),
                           'pages': [title for title, _ in lookup.pages(p['at'], found)]}
        p['day'] = _date(p.get('date' if p['kind'] == 'show' else 'start'))
        p['like'] = [(of, thing.pk, updating.name(of, thing)) for of, thing in updating.like(p)]
    if p['kind'] == 'show':
        # Who it's with: what was picked, else the card of that name, else the contact of that name we have.
        name, ref = (p.get('contact') or '').strip().casefold(), p.get('contact') or ''
        if not re.fullmatch(r'n?\d+', ref):
            ref = next((f'n{i}' for i, q in people if (q.get('name') or '').strip().casefold() == name), '') if name else ''
            if name and not ref:
                known = _already({'name': name})
                ref = str(known.pk) if known else ''
        p['with'] = ref
    return p


@private
def intake(request, pk):
    """One thing pasted, and what was read out of it: contacts, shows, places and days for the calendar, each a card on one form, saved at
    one press (Justin, 24 Dec 2026: "make these kinds of things happen in one swoop")."""
    item = get_object_or_404(Intake, pk=pk)
    errors = {}
    if request.method == 'POST':
        form = request.POST.get('form')
        about = updating.get(item.about_kind, item.about_pk)
        if form == 'forget':
            item.delete()
            return redirect(updating.url(item.about_kind, about.pk) if about else reverse('whirly:front'))
        if form == 'look':                               # asked by the page itself, once it's drawn
            return JsonResponse({'done': _look(item.pk)})
        if form == 'keep':
            _keep(item.pk, request.POST)
            return redirect('whirly:intake', pk=item.pk)
        if (turn := re.fullmatch(r'turn-(\d{1,4})', form or '')):
            if not _turn(item.pk, int(turn[1]), request.POST):
                return HttpResponseBadRequest('That one is saved or left out already.')
            return redirect(reverse('whirly:intake', args=[item.pk]) + f'#p-{turn[1]}')
        if (onto := re.fullmatch(r'onto-(\d{1,4})-(show|event)-(\d{1,9})', form or '')):
            if not _onto(item.pk, int(onto[1]), onto[2], int(onto[3]), request.POST):
                return HttpResponseBadRequest("That one is saved, left out, or not in Whirly any more.")
            return redirect(reverse('whirly:intake', args=[item.pk]) + f'#p-{onto[1]}')
        if form == 'wiki':
            _put_up(item.pk, request.whirly_reader)
            return redirect('whirly:intake', pk=item.pk)
        if form != 'save':
            return HttpResponseBadRequest('Which form?')
        errors = _save_intake(item.pk, request.POST, request.whirly_reader)
        if not errors:
            _put_up(item.pk, request.whirly_reader)
            return redirect(updating.url(item.about_kind, about.pk)) if about else redirect('whirly:intake', pk=item.pk)
        item.refresh_from_db()
    people = [(n, p) for n, p in enumerate(item.proposals or [])
              if p.get('kind') == 'contact' and not p.get('saved') and not p.get('dropped')]
    cards = [(n, _card(n, p, people), errors.get(n, '')) for n, p in enumerate(item.proposals or [])]
    about = updating.get(item.about_kind, item.about_pk)
    return render(request, 'whirly/intake.html', {
        'here': 'front', 'item': item, 'errors': errors,
        'about': {'name': updating.name(item.about_kind, about), 'url': updating.url(item.about_kind, about.pk)} if about else None,
        'cards': cards, 'open': item.open_proposals,
        'people': [(f'n{n}', p.get('name')) for n, p in people], 'contacts': Contact.listed(),
        'wiki_places': wiki.for_forms(),
        'tags': Tag.objects.all(), 'types': Show.TYPES, 'kinds': Appointment.KINDS,
        'statuses': [s for s in Show.STATUSES if s[0] in OPEN],
        'waiting': item.state == Intake.ASKED,
        # The festivals among them still to be looked up: the page asks for it, so the cards needn't wait.
        'looking': [lookup.place_of(item.proposals[n]) for n in lookup.wanted(item.proposals)] if item.state == Intake.READ and reading.key() else [],
        # A link read in private wasn't opened: one press has the emergent open it, in public.
        'openable': not item.public and not item.about_kind and bool(LINK.search(item.text)) and len(item.text) <= intakes.MAX_PUBLIC,
        'reader_name': prefs.get('reader'), 'reader_mood': prefs.get('reader_mood'),
        'reader': request.whirly_reader,
    }, status=400 if errors else 200)


@private
def settings_page(request):
    """Whirly's own settings: the small model that reads in private; who reads what's pasted in public, with which model and whose instructions; and
    the name and title a Show page made from here carries."""
    from conversations.models import Mood, ThinkingEntity
    from conversations.services import settings as knobs
    error = ''
    if request.method == 'POST':
        values = {key: (request.POST.get(key) or '').strip()[:300] for key in prefs.PREFS}
        try:
            small = values['small_model']
            if small and small != prefs.get('small_model'):
                wrong = reading.unfit(small)
                if wrong:
                    raise knobs.Invalid(wrong)
            if values['reader_model']:
                knobs.clean('model', values['reader_model'])
            if values['reader_effort']:
                knobs.clean('mention_effort', values['reader_effort'].lower())
            if values['reader_cap']:
                float(values['reader_cap'])
            who, where = values['reader'] or prefs.PREFS['reader'][0], values['reader_mood'].lstrip('#')
            values['reader_mood'] = where
            if not ThinkingEntity.objects.filter(name=who.lower(), is_biological_human=False).exists():
                raise knobs.Invalid(f"'{who}' isn't an emergent here.")
            values['reader'] = values['reader'].lower()
            parent = where.rsplit('.', 1)[0] if '.' in where else ''
            if where and Mood.by_slug(where) is None and not (parent and Mood.by_slug(parent)):
                raise knobs.Invalid(f"There's no Mood '{where}', nor a Mood for it to be a thread of.")
        except knobs.Invalid as e:
            error = str(e)
        except ValueError:
            error = f"The cap, '{values['reader_cap']}', isn't a number of dollars."
        if not error:
            for key, value in values.items():
                prefs.put(key, value, by=request.whirly_reader)
            return redirect('whirly:settings')
    shown = prefs.everything()
    if error:                                         # what was typed, to put right
        shown = [(key, values[key], label, word, default) for key, _, label, word, default in shown]
    return render(request, 'whirly/settings.html', {
        'here': 'settings', 'error': error, 'prefs': shown,
        'reader': request.whirly_reader,
    }, status=400 if error else 200)


# --- tours: planned on a map (Justin, 24 Dec 2026; tours.py) ---

def _sentence(error):
    """What went wrong, ended as a sentence: with a full stop, unless it asks something."""
    return str(error) if str(error).endswith('?') else f'{error}.'


@private
def tours_page(request):
    """A new tour: a name, and as many shows as you know already. The tours are listed with the shows (board)."""
    if request.method == 'POST':
        typed = {'name': (request.POST.get('name') or '').strip()[:200], 'lines': request.POST.get('lines') or ''}
        if not typed['name']:
            error = 'A tour needs a name.'
        elif Tour.objects.filter(name__iexact=typed['name']).exists():
            error = f"There's a tour called {typed['name']} already."
        else:
            try:
                with transaction.atomic(using=router.db_for_write(Tour)):
                    made = Tour.objects.create(name=typed['name'], made_by=request.whirly_reader)
                    if typed['lines'].strip():
                        tours.add_lines(made, typed['lines'], request.whirly_reader)
                return redirect('whirly:tour', pk=made.pk)
            except tours.TourError as e:
                error = _sentence(e)
        return _board_page(request, tour_error=error, typed=typed)
    return redirect(reverse('whirly:board') + '#tours')


@private
def tour(request, pk):
    """A tour's map, its strip of days, and the list of its stars with what's open between them."""
    one = get_object_or_404(Tour, pk=pk)
    error, typed = '', ''
    if request.method == 'POST':
        try:
            with transaction.atomic(using=router.db_for_write(Tour)):
                gone = _change_tour(one, request.POST, request.whirly_reader)
            return redirect(reverse('whirly:board') + '#tours') if gone else redirect('whirly:tour', pk=one.pk)
        except (tours.TourError, ValueError) as e:
            error = _sentence(e)
            typed = request.POST.get('lines') or ''
            one.refresh_from_db()
    shows = list(one.shows.select_related('venue__scene', 'scene'))
    others = [s for s in Show.objects.select_related('venue', 'scene').filter(tour=None, status__in=OPEN) if s.place != 'somewhere']
    return render(request, 'whirly/tour.html', {
        'here': 'board', 'tour': one, 'others': others,
        'n_shows': len(shows), 'n_real': sum(1 for s in shows if not s.is_sketch),
        **_on_the_map(one, shows), 'purse': money.of_tour(one, shows), 'money': one.money.all(),
        'money_ins': Money.INS, 'money_outs': Money.OUTS, 'error': error, 'typed': typed, 'reader': request.whirly_reader,
    }, status=400 if error else 200)


@private
def calendar_map(request):
    """The calendar as a map: every show to come, on whatever tour or none (Justin, 25 Dec 2026)."""
    error, typed = '', ''
    if request.method == 'POST':
        try:
            with transaction.atomic(using=router.db_for_write(Show)):
                _change_shows(None, request.POST, request.whirly_reader)
            return redirect('whirly:calendar_map')
        except (tours.TourError, ValueError) as e:
            error = _sentence(e)
            typed = request.POST.get('lines') or ''
    return render(request, 'whirly/calendar_map.html', {
        'here': 'front', **_on_the_map(None, tours.coming()), 'error': error, 'typed': typed,
        'reader': request.whirly_reader,
    }, status=400 if error else 200)


def _on_the_map(one, shows):
    """What a map page draws and lists, for a tour's shows or (None) for all to come."""
    picture, rows, off = tours.picture(one, shows)
    return {
        'picture': picture, 'rows': rows, 'off': off, 'placeless': {s.pk for s in off if tours.where(s) is None},
        'places': sorted({*wiki.titles(('scene', 'venue', 'festival')), *Scene.objects.values_list('name', flat=True)}),
    }


def _change_shows(one, post, who):
    """The forms a tour's page and the calendar's map both have: add shows, change one's days, take one off. `one` is the
    tour, or None for the map of everything, where only a sketch can be taken off. False if the form is none of these."""
    form = post.get('form')
    if form == 'add':
        tours.add_lines(one, post.get('lines'), who)
    elif form == 'fill':
        place = (post.get('place') or '').strip()
        if not place:
            raise tours.TourError('Name a place first')
        tours.add(one, place, tours.read_days(post.get('when')), who)
    elif form in ('days', 'off'):
        show = get_object_or_404(one.shows if one else Show, pk=_int(post.get('show'), 0, 0, 2 ** 31))
        if form == 'off':
            if one is None and not show.is_sketch:
                raise tours.TourError(f"{show.place} is more than a sketch by now: change where it stands on its own page")
            tours.take_off(show)
            return True
        days = tours.read_days(post.get('when'))
        if show.confirmed and len(days) != 1:
            raise tours.TourError(f'{show.place} is {show.status}, so it needs its one day')
        tours.set_days(show, days)
        show.save(update_fields=['date', 'maybe_dates', 'updated_at'])
    elif one is None:
        raise tours.TourError('Which form?')
    else:
        return False
    return True


def _change_tour(one, post, who):
    """What a form on a tour's page asks for. True if the tour is gone after it."""
    if money.change(post, who, tour=one):
        return False
    if _change_shows(one, post, who):
        return False
    form = post.get('form')
    if form == 'include':
        show = Show.objects.filter(pk=_int(post.get('show'), 0, 0, 2 ** 31), tour=None).first()
        if show is None:
            raise tours.TourError('Choose a show first')
        show.tour = one
        show.save(update_fields=['tour', 'updated_at'])
    elif form == 'details':
        name = (post.get('name') or '').strip()[:200]
        if not name:
            raise tours.TourError('A tour needs a name')
        if Tour.objects.filter(name__iexact=name).exclude(pk=one.pk).exists():
            raise tours.TourError(f"There's a tour called {name} already")
        one.name, one.notes = name, (post.get('notes') or '').strip()
        one.save()
    elif form == 'delete':
        for show in one.shows.all():
            tours.take_off(show)
        one.delete()
        return True
    else:
        raise tours.TourError('Which form?')
    return False


@lru_cache(maxsize=1)
def _land():
    """The map itself, zipped: coastlines, state lines and the names of towns. The same for everyone, so made once."""
    land = json.loads(gzip.decompress((atlas.GEO / 'land.json.gz').read_bytes()))
    land['towns'] = atlas.names_for_the_map()
    return gzip.compress(json.dumps(land, separators=(',', ':')).encode(), mtime=0)


@require_GET
@private
def tour_land(request):
    response = HttpResponse(_land(), content_type='application/json')
    response['Content-Encoding'] = 'gzip'
    response['Cache-Control'] = 'private, max-age=604800'
    return response


@require_GET
@private
def tour_towns(request):
    """Towns whose names start as typed (?q=), or the one a click on the map means (?lat=&lon=)."""
    if 'q' in request.GET:
        return JsonResponse({'towns': [atlas.label(t) for t in atlas.like(request.GET['q'])]})
    try:
        lat, lon = float(request.GET['lat']), float(request.GET['lon'])
    except (KeyError, ValueError):
        return HttpResponseBadRequest('Where?')
    town = atlas.nearest((lat, lon), _int(request.GET.get('within'), 60, 5, 200))
    return JsonResponse({'towns': [atlas.label(town)] if town else []})
