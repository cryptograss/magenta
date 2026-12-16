"""Whirly's pages: the board of shows by status, a show, the contacts, the import, the scenes and
the EPKs, and the one public page.

All but the public page are booking's private half, for the people on Whirly's own list (Access),
signed in to magenta with any device (services/mood_auth.py). Anyone else gets a 403 that says so;
nothing private is in it. The public page shows only what the contemplation calls public: the scenes
we want, the venues in them we're after, confirmed dates, and the EPKs marked public.
"""

from datetime import date
from functools import wraps

from django.db.models import Count, F, Q
from django.http import HttpResponseBadRequest
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_GET, require_POST

from conversations.services import mood_auth

from .importing import import_contacts
from .models import EPK, Access, Contact, Note, Pitch, Scene, Show, Venue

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


def private(view):
    @wraps(view)
    def wrapped(request, *args, **kwargs):
        who = reader_of(request)
        if who is None:
            signed_in = mood_auth.device_for(request) is not None
            return render(request, 'whirly/closed.html', {'signed_in': signed_in}, status=403)
        request.whirly_reader = who
        return view(request, *args, **kwargs)
    return wrapped


def _date(value):
    try:
        return date.fromisoformat(value) if value else None
    except ValueError:
        return None


def _scene(name):
    name = (name or '').strip()
    return Scene.objects.get_or_create(name=name)[0] if name else None


def _venue(name, city, scene):
    name, city = (name or '').strip(), (city or '').strip()
    if not name:
        return None
    venue, made = Venue.objects.get_or_create(name=name, city=city, defaults={'scene': scene})
    if not made and scene and not venue.scene:
        venue.scene = scene
        venue.save(update_fields=['scene', 'updated_at'])
    return venue


@require_GET
@private
def board(request):
    shows = Show.objects.select_related('venue', 'scene', 'contact').order_by('date', 'created_at')
    columns = [(status, label, [s for s in shows if s.status == status])
               for status, label in Show.STATUSES if status in OPEN]
    closed = [s for s in shows if s.status in CLOSED]
    return render(request, 'whirly/board.html', {
        'here': 'board',
        'columns': columns,
        'closed': closed,
        'scenes': Scene.objects.annotate(n_shows=Count('shows')).order_by('-wanted', 'name'),
        'contacts': Contact.objects.order_by('name'),
        'reader': request.whirly_reader,
        'counts': {'contacts': Contact.objects.count(), 'venues': Venue.objects.count()},
    })


@require_POST
@private
def show_add(request):
    scene = _scene(request.POST.get('scene'))
    venue = _venue(request.POST.get('venue'), request.POST.get('city'), scene)
    if not (scene or venue):
        return HttpResponseBadRequest('A show needs a scene or a venue.')
    contact = Contact.objects.filter(pk=request.POST.get('contact') or None).first()
    show = Show.objects.create(
        scene=scene or (venue.scene if venue else None), venue=venue, contact=contact,
        date=_date(request.POST.get('date')), date_note=(request.POST.get('date_note') or '').strip()[:200],
        notes=(request.POST.get('notes') or '').strip())
    Note.objects.create(show=show, kind=Note.STATUS, written_by=request.whirly_reader, body='wanted: added')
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
        elif form == 'pitch':
            Pitch.objects.create(
                show=show, contact=Contact.objects.filter(pk=request.POST.get('contact') or None).first(),
                epk=EPK.objects.filter(pk=request.POST.get('epk') or None).first(),
                sent_on=_date(request.POST.get('sent_on')) or date.today(),
                notes=(request.POST.get('notes') or '').strip())
        elif form == 'details':
            show.date = _date(request.POST.get('date'))
            show.date_note = (request.POST.get('date_note') or '').strip()[:200]
            show.contact = Contact.objects.filter(pk=request.POST.get('contact') or None).first()
            show.deal = (request.POST.get('deal') or '').strip()
            show.lodging = (request.POST.get('lodging') or '').strip()
            show.wiki_show_title = (request.POST.get('wiki_show_title') or '').strip()[:255]
            show.notes = (request.POST.get('notes') or '').strip()
            show.save()
        else:
            return HttpResponseBadRequest('Which form?')
        return redirect('whirly:show', pk=show.pk)
    return render(request, 'whirly/show.html', {
        'here': 'board',
        'show': show,
        'statuses': Show.STATUSES,
        'onward': show.ONWARD.get(show.status, []),
        'notes': show.whirly_notes.all(),
        'pitches': show.pitches.select_related('contact', 'epk'),
        'contacts': Contact.objects.order_by('name'),
        'epks': EPK.objects.all(),
        'kinds': [k for k in Note.KINDS if k[0] != Note.STATUS],
        'reader': request.whirly_reader,
    })


@require_GET
@private
def contacts(request):
    return render(request, 'whirly/contacts.html', {
        'here': 'contacts',
        'contacts': Contact.objects.prefetch_related('venues', 'scenes').order_by('name'),
        'reader': request.whirly_reader,
    })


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
                return redirect('whirly:board')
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
    """The scenes: which we want (that's public), their PickiPedia page, their region."""
    if request.method == 'POST':
        if request.POST.get('form') == 'add':
            name = (request.POST.get('name') or '').strip()[:200]
            if name:
                Scene.objects.get_or_create(name=name)
        else:
            scene = get_object_or_404(Scene, pk=request.POST.get('pk'))
            scene.wanted = request.POST.get('wanted') == 'yes'
            scene.wiki_title = (request.POST.get('wiki_title') or '').strip()[:255]
            scene.region = (request.POST.get('region') or '').strip()[:200]
            scene.save()
        return redirect('whirly:scenes')
    return render(request, 'whirly/scenes.html', {
        'here': 'scenes',
        'scenes': Scene.objects.annotate(
            n_venues=Count('venues', distinct=True),
            n_open=Count('shows', filter=Q(shows__status__in=OPEN), distinct=True)).order_by('-wanted', 'name'),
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

