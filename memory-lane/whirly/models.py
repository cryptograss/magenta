"""Whirly: booking and touring, kept in magenta.

The design is on PickiPedia, at Cryptograss/Whirly (contemplation). In short:

- The public half is PickiPedia's own pages. A scene, a venue and (once confirmed)
  a show each name their page by title (`wiki_title`); Whirly keeps the title, not
  a copy of what the page says: a venue's town, state, website and place on a map are
  read from its page (whirly/wiki.py), never typed in here (Justin, 16 Dec 2026).
- The private half is these tables: contacts we were given privately, what was said
  with venues and talent buyers, deal terms, and where we sleep. Private means
  moderated, not secret: the emergents read it too. The branch-preview database role
  is kept out of these tables (maybelle-config: magent/whirly-private).
- Setlists and lineups never go here. They go on the Show page after the show.
"""

import re
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import date, datetime, time, timedelta, timezone
from urllib.parse import quote

from django.conf import settings
from django.db import models


def wiki_url(title):
    """A PickiPedia page's address, from its title; '' for no title."""
    title = (title or '').strip()
    if not title:
        return ''
    base = getattr(settings, 'PICKIPEDIA_URL', 'https://pickipedia.xyz').rstrip('/')
    return f"{base}/wiki/{quote(title.replace(' ', '_'), safe='/:_,()')}"


_at_it = ContextVar('whirly_at_it', default='')


@contextmanager
def done_by(name):
    """Whatever is added to Whirly inside this is `name`'s doing. Every page of Whirly's is (views.private)."""
    was = _at_it.set(name or '')
    try:
        yield
    finally:
        _at_it.reset(was)


class Added(models.Model):
    """Keeps who added it, however it came to be added: typed in, pasted, imported, or made along with something else
    (Justin, #interfaces.whirly, 30 Dec 2026: "let's start keeping the who and when of data additions"). Blank for
    what was here before, and for what no person at Whirly's pages added. When is each one's created_at."""

    added_by = models.CharField(max_length=100, blank=True, editable=False)

    class Meta:
        abstract = True

    def save(self, *args, **kwargs):
        if self._state.adding and not self.added_by:
            self.added_by = _at_it.get()
        super().save(*args, **kwargs)


class Scene(Added):
    """A place we want to play in: a town's or a region's music, as people there know it."""

    name = models.CharField(max_length=200, unique=True)
    wiki_title = models.CharField(max_length=255, blank=True,
                                  help_text="Its PickiPedia page, e.g. 'St. Pete': its region and state are read from there.")
    wanted = models.BooleanField(default=True, help_text='Do we want to play here? Public.')
    town = models.PositiveIntegerField(null=True, blank=True,
                                       help_text="Which town it is, by GeoNames' number, when it was named on a tour's map "
                                                 "(whirly/atlas.py). Its PickiPedia page, once it has one, is asked first.")
    notes = models.TextField(blank=True, help_text='Private.')
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['name']

    def __str__(self):
        return self.name

    @property
    def wiki_url(self):
        return wiki_url(self.wiki_title)

    @property
    def where(self):
        """Its region and state, from its PickiPedia page; '' without one."""
        from . import wiki
        return wiki.where(self.wiki_title, 'scene')

    @classmethod
    def named(cls, name):
        """The scene of that name, made if new, and linked to its PickiPedia page if one has that title."""
        from . import wiki
        name = (name or '').strip()[:200]
        if not name:
            return None, False
        scene, made = cls.objects.get_or_create(name=name)
        if not scene.wiki_title:
            found = wiki.page(name, 'scene')
            if found:
                scene.wiki_title = found['title']
                scene.save(update_fields=['wiki_title', 'updated_at'])
        return scene, made


class Venue(Added):
    """A room, a festival or an event; and, since a contact is from one, a station, a podcast or a paper. What it is
    (its town, its website, where it is) lives on its PickiPedia page; here, only which page, which scene, and what
    we think of it."""

    name = models.CharField(max_length=200)
    wiki_title = models.CharField(max_length=255, blank=True,
                                  help_text="Its PickiPedia page, e.g. \"Dee's Country Cocktail Lounge\".")
    scene = models.ForeignKey(Scene, null=True, blank=True, on_delete=models.SET_NULL, related_name='venues')
    notes = models.TextField(blank=True, help_text='Private.')
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['name']
        constraints = [
            models.UniqueConstraint(fields=['name', 'scene'], name='whirly_venue_name_scene'),
        ]

    def __str__(self):
        return self.name

    @property
    def wiki_url(self):
        return wiki_url(self.wiki_title)

    @property
    def where(self):
        """Its town and state, from its PickiPedia page; '' without one."""
        from . import wiki
        return wiki.where(self.wiki_title, wiki.PLACES)

    @property
    def page(self):
        """What its PickiPedia page says (whirly/wiki.py), also when the page was made after we named the place."""
        from . import wiki
        return wiki.page(self.wiki_title, wiki.PLACES) if self.wiki_title else wiki.find(self.name, wiki.PLACES)

    @property
    def page_url(self):
        return self.wiki_url or wiki_url((self.page or {}).get('title'))

    @property
    def new_page_url(self):
        """Where to start its PickiPedia page, titled as we name it."""
        return wiki_url(self.name) + '?action=edit'

    @classmethod
    def named(cls, name, scene=None):
        """The venue of that name (in that scene, if one is given), made if new, and linked to its
        PickiPedia page if one has that title. A venue known with no scene takes the scene given, or else the one its
        page names, if that's a scene of ours."""
        from . import wiki
        name = (name or '').strip()[:200]
        if not name:
            return None, False
        found = wiki.find(name, wiki.PLACES)
        if found and not cls.objects.filter(name__iexact=name).exists():
            name = found['title'][:200]                       # 'Ale and the Witch' is the page's 'The Ale and The Witch'
        if found and not scene and found.get('scene'):
            scene = Scene.objects.filter(models.Q(name__iexact=found['scene']) | models.Q(wiki_title__iexact=found['scene'])).first()
        same = cls.objects.filter(name__iexact=name)
        venue = (same.filter(scene=scene).first() or same.filter(scene__isnull=True).first()) if scene else same.first()
        made = venue is None
        if made:
            venue = cls.objects.create(name=name, scene=scene)
        elif scene and not venue.scene:
            venue.scene = scene
            venue.save(update_fields=['scene', 'updated_at'])
        if found and not venue.wiki_title:
            venue.wiki_title = found['title']
            venue.save(update_fields=['wiki_title', 'updated_at'])
        return venue, made


class Tag(models.Model):
    """What sort of contact someone is: talent-buyer, radio-dj, podcast-host... (Justin, 17 Dec 2026). A contact may
    have several. Rows, not code, so the band can add its own."""

    name = models.SlugField(max_length=40, unique=True, help_text="Lower case, hyphens: 'radio-dj'.")

    class Meta:
        ordering = ['name']

    def __str__(self):
        return self.name

    @classmethod
    def names(cls, text):
        """The tags named in 'radio-dj, Podcast host' (made if new), as rows."""
        import re
        out = []
        for piece in re.split(r'[,\n]+', text or ''):
            slug = re.sub(r'[^a-z0-9]+', '-', piece.strip().lower()).strip('-')[:40]
            if slug:
                out.append(cls.objects.get_or_create(name=slug)[0])
        return out


class Contact(Added):
    """Someone we work with: a talent buyer, a radio DJ, a podcast host, a writer. Their tags say which; `venues` is
    every place they book, play records for or write for, each a reference to its PickiPedia page where it has one
    (Justin, 24 Dec 2026: a role field and a typed-in station or venue said the same things twice). Private."""

    name = models.CharField(max_length=200)
    email = models.EmailField(blank=True)
    phone = models.CharField(max_length=50, blank=True)
    venues = models.ManyToManyField(Venue, blank=True, related_name='contacts')
    scenes = models.ManyToManyField(Scene, blank=True, related_name='contacts')
    website = models.URLField(blank=True)
    instagram = models.CharField(max_length=30, blank=True, help_text='Their Instagram handle, without the @.')
    socials = models.TextField(blank=True, help_text='Their other profiles (TikTok, Facebook, Bluesky, YouTube...), one link a line.')
    tags = models.ManyToManyField(Tag, blank=True, related_name='contacts')
    how_we_know_them = models.TextField(blank=True, help_text='Who introduced us, or where the details came from.')
    notes = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['name']

    def __str__(self):
        return f'{self.name}, {self.at}' if self.at else self.name

    @classmethod
    def listed(cls):
        """Everyone by name, their places fetched with them: for a list to pick from."""
        return cls.objects.prefetch_related('venues').order_by('name')

    @property
    def places(self):
        """The names of where they work, one for each box of the form."""
        return [v.name for v in self.venues.all()] if self.pk else []

    @property
    def at(self):
        """The same, in words: 'Sample Hall, WSMP'."""
        return ', '.join(self.places)

    @property
    def scene_names(self):
        return ', '.join(s.name for s in self.scenes.all())

    @property
    def instagram_url(self):
        return f'https://www.instagram.com/{self.instagram}/' if self.instagram else ''

    @property
    def social_links(self):
        """[(label, url)] for the other profiles: the label is the site's name where it's one we know."""
        out = []
        for line in self.socials.splitlines():
            url = line.strip()
            if not url:
                continue
            if not url.startswith(('https://', 'http://')):
                url = 'https://' + url
            host = re.sub(r'^https?://(www\.|m\.)?', '', url).split('/')[0].lower()
            out.append((SOCIAL_SITES.get(host, host), url))
        return out


SOCIAL_SITES = {'tiktok.com': 'TikTok', 'facebook.com': 'Facebook', 'fb.com': 'Facebook', 'bsky.app': 'Bluesky',
                'youtube.com': 'YouTube', 'youtu.be': 'YouTube', 'x.com': 'X', 'twitter.com': 'X',
                'threads.net': 'Threads', 'threads.com': 'Threads', 'soundcloud.com': 'SoundCloud',
                'bandcamp.com': 'Bandcamp', 'linkedin.com': 'LinkedIn', 'instagram.com': 'Instagram'}

# What Instagram allows in a handle: letters, digits, dots and underscores, at most 30.
INSTAGRAM_HANDLE = re.compile(r'[A-Za-z0-9._]{1,30}')
NOT_A_HANDLE = {'p', 'reel', 'reels', 'stories', 'explore', 'tv', 'accounts'}


def instagram_handle(text):
    """A handle from whatever was typed or pasted: '@jo.sample', 'jo.sample', 'instagram.com/jo.sample',
    'https://www.instagram.com/jo.sample/?hl=en'. '' if it isn't one."""
    text = (text or '').strip()
    found = re.search(r'instagram\.com/([^/?#\s]+)', text, re.I)
    if found:
        text = found.group(1)
    text = text.lstrip('@').strip()
    if text.lower() in NOT_A_HANDLE or not INSTAGRAM_HANDLE.fullmatch(text):
        return ''
    return text


class EPK(Added):
    """An electronic press kit. Several, for different rooms: one for bluegrass venues and
    festivals, one for crypto, AI and cypherpunk events (Justin, 14 Dec 2026)."""

    name = models.CharField(max_length=200, unique=True)
    url = models.URLField(blank=True)
    meant_for = models.CharField(max_length=200, blank=True, help_text='Which rooms it is for.')
    public = models.BooleanField(default=False, help_text='Listed on the public page. Off: only sent to whom we pitch.')
    notes = models.TextField(blank=True, help_text='Private.')
    created_at = models.DateTimeField(auto_now_add=True, null=True, help_text='Unknown for one from before 30 Dec 2026.')

    class Meta:
        ordering = ['name']
        verbose_name = 'EPK'
        verbose_name_plural = 'EPKs'

    def __str__(self):
        return self.name


class Tour(models.Model):
    """A run of shows planned together, on a map (Justin, #interfaces.other-web, 24 Dec 2026: "make a constellation of the
    scenes and cities that i want to plan on a tour with different dates"). Its stars are shows, most of them only
    wanted at first: a scene, and the days it might be. So whatever is on a tour is on the calendar and the board too.
    Private."""

    name = models.CharField(max_length=200, unique=True)
    notes = models.TextField(blank=True)
    made_by = models.CharField(max_length=100, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-created_at']

    def __str__(self):
        return self.name


class Show(models.Model):
    """A show, from the moment we want it.

    The scene and the venue are public from 'wanted'; the date only at 'confirmed', so a
    date is never announced before the buyer announces it. Deal terms and lodging are
    always private.
    """

    WANTED = 'wanted'
    PITCHED = 'pitched'
    HELD = 'held'
    CONFIRMED = 'confirmed'
    PLAYED = 'played'
    DECLINED = 'declined'
    CANCELLED = 'cancelled'
    STATUSES = [
        (WANTED, 'Wanted'),
        (PITCHED, 'Pitched'),
        (HELD, 'Held'),
        (CONFIRMED, 'Confirmed'),
        (PLAYED, 'Played'),
        (DECLINED, 'Declined'),
        (CANCELLED, 'Cancelled'),
    ]
    LIVE = [WANTED, PITCHED, HELD, CONFIRMED]         # still ahead of us
    # Where a show goes next, in the usual run of things. Any status can still be set by hand.
    ONWARD = {
        WANTED: [PITCHED, CANCELLED],
        PITCHED: [HELD, CONFIRMED, DECLINED, CANCELLED],
        HELD: [CONFIRMED, DECLINED, CANCELLED],
        CONFIRMED: [PLAYED, CANCELLED],
        PLAYED: [],
        DECLINED: [WANTED],
        CANCELLED: [WANTED],
    }
    # What sort of show (Justin, 17 Dec 2026). Blank: not said yet.
    FESTIVAL = 'festival'
    HEADLINE = 'headline'
    OPENER = 'opener'
    SIT_IN = 'sit-in'
    TYPES = [(FESTIVAL, 'Festival'), (HEADLINE, 'Headline'), (OPENER, 'Opener'), (SIT_IN, 'Sit-in')]
    # Whether we run our own sound, and our own lights (Justin, 17 Dec 2026). Blank: not known yet.
    OURS = 'ours'
    THEIRS = 'theirs'
    RUNS = [(OURS, 'We run our own'), (THEIRS, 'The venue runs it')]

    scene = models.ForeignKey(Scene, null=True, blank=True, on_delete=models.SET_NULL, related_name='shows')
    venue = models.ForeignKey(Venue, null=True, blank=True, on_delete=models.SET_NULL, related_name='shows')
    tour = models.ForeignKey(Tour, null=True, blank=True, on_delete=models.SET_NULL, related_name='shows')
    status = models.CharField(max_length=20, choices=STATUSES, default=WANTED, db_index=True)
    show_type = models.CharField(max_length=20, choices=TYPES, blank=True, help_text='Festival, headline, opener or sit-in.')
    sound = models.CharField(max_length=10, choices=RUNS, blank=True, help_text='Who runs sound.')
    lights = models.CharField(max_length=10, choices=RUNS, blank=True, help_text='Who runs lights.')
    date = models.DateField(null=True, blank=True, help_text='Public only once confirmed.')
    date_note = models.CharField(max_length=200, blank=True, help_text="A window, if no date yet: 'a weekend in March'.")
    maybe_dates = models.JSONField(default=list, blank=True,
                                   help_text='Days it might be, ISO, until one is settled: a range, or several apart.')
    contact = models.ForeignKey(Contact, null=True, blank=True, on_delete=models.SET_NULL, related_name='shows',
                                help_text='Who we are booking it with.')
    deal = models.TextField(blank=True, help_text='Guarantee, split, door: private.')
    lodging = models.TextField(blank=True, help_text='Where we sleep: private.')
    wiki_show_title = models.CharField(max_length=255, blank=True,
                                       help_text="Its Show page once confirmed, e.g. 'Show:JustinHolmes-26985417'.")
    # When the doors open and the music starts, on the venue's clock: they go on the Show page, and the show time
    # is what the page's block is counted from (whirly/showpage.py).
    doors_time = models.TimeField(null=True, blank=True)
    show_time = models.TimeField(null=True, blank=True)
    time_zone = models.CharField(max_length=64, blank=True,
                                 help_text="The venue's time zone, e.g. 'America/New_York'; blank: the band's.")
    # What we'll be minting and selling there (Justin, 19 Dec 2026).
    ticket_stubs = models.BooleanField(default=False)
    set_stones = models.BooleanField(default=False)
    notes = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['date', 'created_at']

    def __str__(self):
        where = self.venue or self.scene or 'somewhere'
        when = self.date.isoformat() if self.date else (self.date_note or 'no date')
        return f'{where}, {when} [{self.status}]'

    @property
    def public_date(self):
        """The date, if it may be shown to the world; else None."""
        return self.date if self.status in (self.CONFIRMED, self.PLAYED) else None

    def days(self):
        """The day it is, once settled; else every day it might be."""
        if self.date:
            return [self.date]
        out = []
        for d in self.maybe_dates or []:
            try:
                out.append(date.fromisoformat(d))
            except (TypeError, ValueError):
                pass
        return sorted(out)

    def people_ids(self):
        """Whose mail is about this show: who we're booking it with, whom it was pitched to, and the venue's people."""
        ids = set(self.pitches.exclude(contact=None).values_list('contact', flat=True))
        if self.contact_id:
            ids.add(self.contact_id)
        if self.venue_id:
            ids.update(self.venue.contacts.values_list('pk', flat=True))
        return ids

    def over_since(self):
        """When it was played, declined or cancelled, as near as we know."""
        last = self.whirly_notes.filter(kind=Note.STATUS).order_by('-created_at').values_list('created_at', flat=True).first()
        ends = [last or self.updated_at]
        if self.date:
            ends.append(datetime.combine(self.date, time(12), tzinfo=timezone.utc))
        return max(ends)

    @property
    def is_sketch(self):
        """Nothing but a place and maybe some days: put on a tour's map, and nobody has done anything about it yet."""
        said = (self.venue_id, self.contact_id, self.date_note, self.deal, self.lodging, self.wiki_show_title, self.show_type,
                self.sound, self.lights, self.doors_time, self.show_time, self.ticket_stubs, self.set_stones, self.notes)
        return (self.status == self.WANTED and not any(said) and not self.pitches.exists() and not self.mail.exists()
                and not self.texts.exists() and not self.money.exists() and not self.whirly_notes.exclude(kind=Note.STATUS).exists())

    @property
    def maybe_text(self):
        """The possible dates as typed back: '2027-03-12 to 2027-03-14, 2027-03-20'."""
        from .calendar import format_dates
        days = []
        for d in self.maybe_dates or []:
            try:
                days.append(date.fromisoformat(d))
            except (TypeError, ValueError):
                pass
        return format_dates(days)

    @property
    def settled(self):
        return self.date is not None

    @property
    def confirmed(self):
        """Confirmed, or played: its date is settled and public, and it may have a Show page."""
        return self.status in (self.CONFIRMED, self.PLAYED)

    @property
    def merch(self):
        """What we mint and sell there, in words: ['ticket stubs', 'set stones']."""
        return [words for words, on in (('ticket stubs', self.ticket_stubs), ('set stones', self.set_stones)) if on]

    @property
    def place(self):
        return (self.venue.name if self.venue else '') or (self.scene.name if self.scene else '') or 'somewhere'

    @property
    def show_url(self):
        return wiki_url(self.wiki_show_title)

    @property
    def production(self):
        """What we bring, in a few words: 'our sound and lights', 'our sound'; '' if nothing of ours is known."""
        ours = [what for what, who in (('sound', self.sound), ('lights', self.lights)) if who == self.OURS]
        return f"our {' and '.join(ours)}" if ours else ''

    def set_kind_from(self, data):
        """Set the type, sound and lights from a form's values; anything not one of the choices is left blank."""
        self.show_type = data.get('show_type') if data.get('show_type') in dict(self.TYPES) else ''
        self.sound = data.get('sound') if data.get('sound') in dict(self.RUNS) else ''
        self.lights = data.get('lights') if data.get('lights') in dict(self.RUNS) else ''

    def set_times_from(self, data):
        """Set the doors and show times and the time zone from a form's values. Returns '' or what was wrong."""
        from datetime import time
        from zoneinfo import ZoneInfo
        for field in ('doors_time', 'show_time'):
            typed = (data.get(field) or '').strip()
            if not typed:
                setattr(self, field, None)
                continue
            try:
                setattr(self, field, time.fromisoformat(typed))
            except ValueError:
                return f"'{typed}' isn't a time (HH:MM)"
        zone = (data.get('time_zone') or '').strip()
        if zone:
            try:
                ZoneInfo(zone)
            except (KeyError, ValueError, OSError):
                return f"'{zone}' isn't a time zone (like America/New_York)"
        self.time_zone = zone[:64]
        return ''

    def can_go_to(self, status):
        return status in self.ONWARD.get(self.status, [])

    def move_to(self, status, said_by='', note=''):
        """Change the status, and keep a Note of the change. Returns the Note."""
        if status not in dict(self.STATUSES):
            raise ValueError(f'no such status: {status}')
        before = self.status
        self.status = status
        self.save(update_fields=['status', 'updated_at'])
        return Note.objects.create(
            show=self, kind=Note.STATUS, written_by=said_by,
            body=f'{before} → {status}' + (f': {note}' if note else ''),
        )


class Money(models.Model):
    """One thing a show or a tour brings in or costs (whirly/money.py). A range until it's known; `came_to` once it is.
    Private, as the deal is."""

    INS = [('guarantee', 'Guarantee'), ('door', 'Door or tickets'), ('merch', 'Merch'), ('tips', 'Tips'), ('in', 'Other money in')]
    OUTS = [('travel', 'Getting there'), ('lodging', 'Lodging'), ('food', 'Food'), ('players', 'Players'),
            ('production', 'Sound and lights'), ('commission', 'Commission'), ('out', 'Other cost')]
    KINDS = INS + OUTS

    show = models.ForeignKey(Show, null=True, blank=True, on_delete=models.CASCADE, related_name='money')
    tour = models.ForeignKey(Tour, null=True, blank=True, on_delete=models.CASCADE, related_name='money')
    kind = models.CharField(max_length=20, choices=KINDS)
    what = models.CharField(max_length=200, blank=True)
    low = models.DecimalField(max_digits=10, decimal_places=2)
    high = models.DecimalField(max_digits=10, decimal_places=2)
    times = models.PositiveIntegerField(default=1, help_text='How many of it: nights, players, tanks.')
    came_to = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True, help_text='What it really was, in all.')
    added_by = models.CharField(max_length=100, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['created_at', 'id']
        verbose_name_plural = 'money'
        constraints = [models.CheckConstraint(
            condition=models.Q(show=None, tour__isnull=False) | models.Q(show__isnull=False, tour=None),
            name='whirly_money_show_or_tour')]

    def __str__(self):
        return f'{self.get_kind_display()}: {self.amount}'

    @property
    def comes_in(self):
        return self.kind in dict(self.INS)

    @property
    def counted(self):
        """(least, most) of it, in all."""
        return (self.came_to,) * 2 if self.came_to is not None else (self.low * self.times, self.high * self.times)

    @property
    def amount(self):
        from .money import span
        return span(self.low, self.high) + (f' × {self.times}' if self.times > 1 else '')

    @property
    def came_to_shown(self):
        from .money import shown
        return shown(self.came_to) if self.came_to is not None else ''


class Pitch(Added):
    """Which EPK went to which talent buyer, for which show, and when."""

    show = models.ForeignKey(Show, on_delete=models.CASCADE, related_name='pitches')
    contact = models.ForeignKey(Contact, null=True, blank=True, on_delete=models.SET_NULL, related_name='pitches')
    epk = models.ForeignKey(EPK, null=True, blank=True, on_delete=models.SET_NULL, related_name='pitches')
    sent_on = models.DateField(null=True, blank=True)
    notes = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-sent_on', '-created_at']
        verbose_name_plural = 'pitches'

    def __str__(self):
        return f'{self.epk or "no EPK"} to {self.contact or "nobody named"}'


class Note(models.Model):
    """What was said: an email or a text pasted in, a call, a thought. Private."""

    EMAIL = 'email'
    TEXT = 'text'
    CALL = 'call'
    MEETING = 'meeting'
    NOTE = 'note'
    STATUS = 'status'
    APPLICATION = 'application'
    KINDS = [
        (EMAIL, 'Email'),
        (TEXT, 'Text'),
        (CALL, 'Call'),
        (MEETING, 'In person'),
        (APPLICATION, 'Filled out an online application'),   # auntrhonda, #interfaces.other-web, 20 Dec 2026
        (NOTE, 'Note'),
        (STATUS, 'Status change'),
    ]

    show = models.ForeignKey(Show, null=True, blank=True, on_delete=models.CASCADE, related_name='whirly_notes')
    contact = models.ForeignKey(Contact, null=True, blank=True, on_delete=models.CASCADE, related_name='whirly_notes')
    venue = models.ForeignKey(Venue, null=True, blank=True, on_delete=models.CASCADE, related_name='whirly_notes')
    kind = models.CharField(max_length=20, choices=KINDS, default=NOTE)
    body = models.TextField()
    written_by = models.CharField(max_length=100, blank=True, help_text='A person or an emergent, by name.')
    happened_at = models.DateTimeField(null=True, blank=True, help_text='When it was said, if not when it was typed in.')
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-created_at']

    def __str__(self):
        return f'{self.get_kind_display()}: {self.body[:60]}'


class Access(models.Model):
    """Who may open Whirly: a person added, or taken off, by someone who could already open it.

    Rows are only ever added; the newest row for a name says whether they're in now, and the rest are the
    history, who let whom in, and when. It's its own category, not SSH access (Justin, 16 Dec 2026): someone
    signed in to magenta with any device may be in, a key-holder may not. In Whirly's own tables, not
    magenta's settings, so a branch preview (which may add settings rows) can't let anyone in.
    """

    name = models.CharField(max_length=100, db_index=True, help_text="Their name in magenta, as 'skyler'.")
    allowed = models.BooleanField(default=True)
    by = models.CharField(max_length=100, blank=True)
    note = models.CharField(max_length=200, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-created_at', '-id']
        verbose_name_plural = 'access'

    def __str__(self):
        return f"{self.name} {'in' if self.allowed else 'out'}, by {self.by or 'nobody named'}"

    @classmethod
    def people(cls):
        """The names that may open Whirly now, sorted."""
        newest = {}
        for row in cls.objects.order_by('created_at', 'id').values('name', 'allowed'):
            newest[row['name']] = row['allowed']
        return sorted(name for name, allowed in newest.items() if allowed)

    @classmethod
    def may_open(cls, name):
        row = cls.objects.filter(name=(name or '').lower()).order_by('-created_at', '-id').first()
        return bool(row and row.allowed)


class Appointment(models.Model):
    """Not a show of ours, but in the calendar: a festival we're going to, a birthday, somebody's appointment, a flight,
    someone else's show we want to know about. A birthday comes round every year from its first. Private, as everything here is; `hush` marks one that isn't announced, so
    whoever sees it knows not to pass it on (Justin, #interfaces.other-web, 28 Dec 2026)."""

    FESTIVAL = 'festival'
    SHOW = 'show'
    BIRTHDAY = 'birthday'
    APPOINTMENT = 'appointment'
    FAMILY = 'family'
    TRAVEL = 'travel'
    OTHER = 'other'
    KINDS = [(BIRTHDAY, 'Birthday'), (APPOINTMENT, 'Appointment'), (SHOW, "Someone else's show"), (FESTIVAL, 'Festival'),
             (FAMILY, 'Family'), (TRAVEL, 'Travel'), (OTHER, 'Other')]

    title = models.CharField(max_length=200)
    kind = models.CharField(max_length=20, choices=KINDS, default=OTHER)
    start = models.DateField()
    end = models.DateField(null=True, blank=True, help_text='The last day, if more than one.')
    place = models.CharField(max_length=200, blank=True, help_text='Where: a room, a school, a park.')
    scene = models.CharField(max_length=200, blank=True, help_text='The town or region it is in.')
    url = models.URLField(blank=True)
    hush = models.BooleanField(default=False, help_text="Not announced yet: not to be passed on.")
    notes = models.TextField(blank=True)
    added_by = models.CharField(max_length=100, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['start', 'title']

    def __str__(self):
        return self.title

    @property
    def yearly(self):
        return self.kind == self.BIRTHDAY

    def times(self, first, last):
        """[(first day, last day)] each time it falls in those days: once, but a birthday every year from its start.
        One on 29 February is on the 28th in a year without it."""
        length = (self.end or self.start) - self.start
        years = range(max(self.start.year, first.year - 1), last.year + 1) if self.yearly else [self.start.year]
        out = []
        for year in years:
            try:
                start = self.start.replace(year=year)
            except ValueError:
                start = self.start.replace(year=year, day=28)
            if start <= last and start + length >= first:
                out.append((start, start + length))
        return out

    @classmethod
    def during(cls, first, last):
        """[(entry, first day, last day)] for everything that falls in those days, a birthday once for each year."""
        found = cls.objects.filter(start__lte=last).filter(
            models.Q(kind=cls.BIRTHDAY) | models.Q(end__gte=first) | models.Q(end__isnull=True, start__gte=first))
        return [(item, start, end) for item in found for start, end in item.times(first, last)]


class Column(models.Model):
    """A column of the band's own in the calendar: anything worth a note a day (Justin, 16 Dec 2026:
    "custom for our band", so they're rows here, not code)."""

    name = models.CharField(max_length=60, unique=True)
    position = models.PositiveIntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['position', 'id']

    def __str__(self):
        return self.name


class Cell(models.Model):
    """What a band's column says on a day."""

    column = models.ForeignKey(Column, on_delete=models.CASCADE, related_name='cells')
    day = models.DateField(db_index=True)
    text = models.CharField(max_length=300)
    written_by = models.CharField(max_length=100, blank=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=['column', 'day'], name='whirly_cell_column_day')]

    def __str__(self):
        return f'{self.column}, {self.day}: {self.text}'


class PressRelease(Added):
    """A press release: what we said, and when. Who it went to is the media items pitched with it.

    Written together in Whirly, in markdown (whirly/marks.py), by whoever is let in (Justin, #interfaces.other-web,
    19 Dec 2026: "It makes sense for it to be collaborative"). Each save says who and when, and a save made from an
    older copy than the one now kept is refused, with both texts shown. Published, it has a page anyone with its
    link can read, at an address nobody can guess (`token`); unpublished, that address is gone for good, and
    publishing again makes a new one."""

    title = models.CharField(max_length=200)
    issued_on = models.DateField(null=True, blank=True)
    url = models.URLField(blank=True, help_text='Where it lives, if anywhere.')
    body = models.TextField(blank=True, help_text='Markdown.')
    notes = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    version = models.PositiveIntegerField(default=0, help_text='How many times it has been saved.')
    saved_by = models.CharField(max_length=100, blank=True)
    saved_at = models.DateTimeField(null=True, blank=True)
    token = models.CharField(max_length=40, blank=True, db_index=True,
                             help_text='Its public address, /whirly/pr/<token>/; blank while unpublished.')
    published_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ['-issued_on', '-created_at']

    def __str__(self):
        return self.title


class PressImage(models.Model):
    """A picture with a press release (Justin, #interfaces.other-web, 20 Dec 2026: "we're going to want to be able to
    attach images"). Kept in Whirly's own database, as the release is, so it is as private as its release: seen
    by Whirly's people, and by anyone else only through a published release's address, and only while it is
    published. Kept twice: `full`, for the press to print (upright, 4000 px at most, with no location or camera
    metadata), and `shown`, for the page (1600 px). Placed in the words as ![its caption](img:<n>); every one is
    also offered under the release to download."""

    FULL_EDGE = 4000
    SHOWN_EDGE = 1600
    MAX_BYTES = 25 * 1024 * 1024        # what may be uploaded

    release = models.ForeignKey(PressRelease, on_delete=models.CASCADE, related_name='images')
    n = models.PositiveIntegerField(help_text="Its number in the release, as the words name it: img:<n>.")
    caption = models.CharField(max_length=300, blank=True)
    credit = models.CharField(max_length=200, blank=True, help_text='Who took it.')
    mime = models.CharField(max_length=40, default='image/jpeg')
    full = models.BinaryField()
    shown = models.BinaryField()
    width = models.PositiveIntegerField(default=0)
    height = models.PositiveIntegerField(default=0)
    uploaded_by = models.CharField(max_length=100, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['n']
        constraints = [models.UniqueConstraint(fields=['release', 'n'], name='whirly_press_image_n')]

    def __str__(self):
        return f'img:{self.n} of {self.release}'

    @property
    def ext(self):
        return 'png' if self.mime == 'image/png' else 'jpg'


class MediaItem(Added):
    """Radio play, a podcast appearance, an article, a video: anything but a show that puts the music in front of
    people, from the moment we pitch it (Justin, 17 Dec 2026). A press release sent to someone is one of these,
    pitched, with the release named."""

    RADIO = 'radio'
    PODCAST = 'podcast'
    PRESS = 'press'
    VIDEO = 'video'
    SOCIAL = 'social'
    OTHER = 'other'
    KINDS = [(RADIO, 'Radio play'), (PODCAST, 'Podcast'), (PRESS, 'Press'), (VIDEO, 'TV or video'),
             (SOCIAL, 'Social post'), (OTHER, 'Other')]

    APPROACHED = 'approached'        # they came to us (auntrhonda, 23 Dec 2026)
    PITCHED = 'pitched'
    BOOKED = 'booked'
    OUT = 'out'
    DECLINED = 'declined'
    QUIET = 'quiet'
    STATUSES = [(PITCHED, 'Pitched'), (APPROACHED, 'Approached by press'), (BOOKED, 'Booked'), (OUT, 'Aired or out'),
                (DECLINED, 'Declined'), (QUIET, 'No answer')]
    OPEN = [PITCHED, APPROACHED, BOOKED]

    kind = models.CharField(max_length=20, choices=KINDS, default=PRESS)
    status = models.CharField(max_length=20, choices=STATUSES, default=PITCHED, db_index=True)
    outlet = models.CharField(max_length=200, blank=True, help_text='The station, the show, the podcast, the paper.')
    title = models.CharField(max_length=200, blank=True, help_text='The episode, the article, the song played.')
    contact = models.ForeignKey(Contact, null=True, blank=True, on_delete=models.SET_NULL, related_name='media')
    press_release = models.ForeignKey(PressRelease, null=True, blank=True, on_delete=models.SET_NULL, related_name='sent')
    date = models.DateField(null=True, blank=True, help_text='When it airs or came out; when pitched, until then.')
    url = models.URLField(blank=True)
    notes = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-date', '-created_at']
        verbose_name = 'media item'

    def __str__(self):
        return self.label

    @property
    def label(self):
        who = self.outlet or (self.contact.at if self.contact else '') \
            or (self.contact.name if self.contact else '') or 'somewhere'
        return f'{who}: {self.title}' if self.title else who

    @staticmethod
    def kind_for(contact):
        """What a pitch to this contact most likely is, from their tags."""
        names = {t.name for t in contact.tags.all()} if contact else set()
        if names & {'radio-dj', 'radio'}:
            return MediaItem.RADIO
        if names & {'podcast-host', 'podcast'}:
            return MediaItem.PODCAST
        return MediaItem.PRESS


class MailFolder(models.Model):
    """A folder for Whirly's mail (auntrhonda, #interfaces.other-web, 23 Dec 2026). An email is in one folder or in
    none, which is the inbox. Folders are Whirly's own: at Fastmail the email stays where it was."""

    name = models.CharField(max_length=60, unique=True)
    created_by = models.CharField(max_length=100, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['name']

    def __str__(self):
        return self.name


class MailQuerySet(models.QuerySet):
    # What comes first (Justin, #interfaces.whirly, 29 Dec 2026: "some kind of spam protection / priority mail marking"):
    # what someone starred; and, unless someone took the star off, mail from a contact (their newsletters aside), an
    # answer to something we sent, and whatever is filed under a show. Mail.why says which, by the same rule.
    FIRST = models.Q(priority=True) | models.Q(priority=None) & (
        models.Q(contact__isnull=False, bulk=False) | models.Q(answers=True) | models.Q(show__isnull=False))

    def here(self):
        """What hasn't been deleted, and isn't junk."""
        return self.filter(trashed_at=None, junked_at=None)

    def came(self):
        """What came in, newsletters and the like left out."""
        return self.here().filter(direction=Mail.IN).filter(self.FIRST | models.Q(bulk=False))

    def first_class(self):
        return self.here().filter(self.FIRST, direction=Mail.IN)

    def newsletters(self):
        return self.here().filter(direction=Mail.IN, bulk=True).exclude(pk__in=self.model.objects.first_class().values('pk'))

    def about(self, show):
        """The mail that belongs on a show's page: what's filed under it, and what its people wrote, or we wrote them,
        that isn't filed under another. A show that's over takes no more of theirs after a month."""
        theirs = models.Q(show=None, contact__in=show.people_ids())
        if show.status not in Show.LIVE:
            theirs &= models.Q(received_at__lte=show.over_since() + timedelta(30))
        return self.here().filter(models.Q(show=show) | theirs)

    def with_venue(self, venue):
        """The same for a venue: its shows' mail, and its people's that isn't filed under a show somewhere else."""
        return self.here().filter(models.Q(show__venue=venue)
                                  | models.Q(show=None, contact__in=venue.contacts.values('pk')))


class Mail(models.Model):
    """An email in Whirly's own Fastmail mailbox (the `whirly` user: booking@, media@, and anything@booking. or
    @media.justinholmes.com), read over JMAP as it arrives, or one Whirly sent from there (Justin,
    #interfaces.other-web, 17 Dec 2026). The mailbox keeps the email itself; this is what Whirly needs to show it,
    answer it and file it: who, to which of our addresses, when, the words, and each attachment's name, type and
    size (mail.files; before 22 Dec 2026, only its name)."""

    IN = 'in'
    OUT = 'out'
    DIRECTIONS = [(IN, 'Received'), (OUT, 'Sent')]

    jmap_id = models.CharField(max_length=100, unique=True)
    thread_id = models.CharField(max_length=100, blank=True, db_index=True)
    blob_id = models.CharField(max_length=200, blank=True)
    direction = models.CharField(max_length=3, choices=DIRECTIONS, default=IN)
    ours = models.CharField(max_length=254, blank=True, db_index=True,
                            help_text='Which of our addresses: the one it was sent to, or sent from.')
    sender = models.CharField(max_length=500, blank=True)
    sender_email = models.CharField(max_length=254, blank=True, db_index=True)
    reply_to = models.CharField(max_length=254, blank=True)
    to = models.TextField(blank=True)
    cc = models.TextField(blank=True)
    subject = models.CharField(max_length=500, blank=True)
    message_id = models.CharField(max_length=500, blank=True)
    references = models.JSONField(default=list, blank=True, help_text='Message-IDs this answers, oldest first.')
    text = models.TextField(blank=True)
    attachments = models.JSONField(default=list, blank=True)
    received_at = models.DateTimeField(null=True, blank=True, db_index=True)
    contact = models.ForeignKey(Contact, null=True, blank=True, on_delete=models.SET_NULL, related_name='mail')
    show = models.ForeignKey(Show, null=True, blank=True, on_delete=models.SET_NULL, related_name='mail')
    folder = models.ForeignKey(MailFolder, null=True, blank=True, on_delete=models.SET_NULL, related_name='mail')
    trashed_at = models.DateTimeField(null=True, blank=True, db_index=True,
                                      help_text="When it was deleted: it's in the trash, here and at Fastmail.")
    trashed_by = models.CharField(max_length=100, blank=True)
    junked_at = models.DateTimeField(null=True, blank=True, db_index=True, help_text="When it was put in junk, here and at Fastmail.")
    junked_by = models.CharField(max_length=100, blank=True,
                                 help_text="Who called it junk; blank: Fastmail's own filter. A person's word holds for whatever "
                                           "else comes from that address.")
    bulk = models.BooleanField(default=False, help_text='Sent to a list: a newsletter, an announcement (mail.is_bulk).')
    answers = models.BooleanField(default=False, help_text='In a thread we had written in when it came.')
    priority = models.BooleanField(null=True, blank=True, help_text="Starred by hand, or the star taken off; blank: by the rule.")
    seen = models.BooleanField(default=False)
    sent_by = models.CharField(max_length=100, blank=True, help_text='Who sent it from Whirly, if Whirly did.')
    created_at = models.DateTimeField(auto_now_add=True)

    objects = MailQuerySet.as_manager()

    class Meta:
        ordering = ['-received_at', '-id']
        verbose_name_plural = 'mail'

    def __str__(self):
        return f'{self.sender_email or self.ours}: {self.subject or "(no subject)"}'

    @property
    def files(self):
        """The attachments, as {name, type, size}; one kept when only names were has no type or size."""
        return [a if isinstance(a, dict) else {'name': a, 'type': '', 'size': None} for a in self.attachments]

    @property
    def why(self):
        """Why it comes first, in a few words; '' if it doesn't. The same rule as MailQuerySet.FIRST."""
        if self.direction != self.IN or self.priority is False:
            return ''
        if self.priority:
            return 'starred by one of us'
        if self.show_id:
            return 'filed under a show'
        if self.answers:
            return 'an answer to us'
        return 'from a contact' if self.contact_id and not self.bulk else ''

    @property
    def answer_to(self):
        """Where an answer goes: Reply-To if it gave one, else who sent it; for one we sent, whom we sent it to."""
        if self.direction == self.OUT:
            return self.to.split(',')[0].strip()
        return self.reply_to or self.sender_email


class MailState(models.Model):
    """Where reading the mailbox got to: JMAP's state string for Email, so the next read asks only what changed."""

    name = models.CharField(max_length=50, unique=True)
    value = models.CharField(max_length=200, blank=True)
    checked_at = models.DateTimeField(null=True, blank=True)
    error = models.TextField(blank=True)

    def __str__(self):
        return f'{self.name}: {self.value}'


class Text(models.Model):
    """A text to or from Whirly's own number, at Telnyx (Justin, #interfaces.other-web, 23 Dec 2026). A conversation
    is every text with one number (`theirs`)."""

    IN = 'in'
    OUT = 'out'
    DIRECTIONS = [(IN, 'Received'), (OUT, 'Sent')]

    telnyx_id = models.CharField(max_length=100, unique=True)
    direction = models.CharField(max_length=3, choices=DIRECTIONS, default=IN)
    theirs = models.CharField(max_length=40, db_index=True, help_text='Their number, as +16155550100, or a short code.')
    ours = models.CharField(max_length=40, blank=True)
    others = models.JSONField(default=list, blank=True, help_text='Who else a group text went to.')
    text = models.TextField(blank=True)
    status = models.CharField(max_length=40, blank=True, help_text="Where one we sent got to, in Telnyx's words.")
    error = models.CharField(max_length=500, blank=True)
    at = models.DateTimeField(db_index=True)
    contact = models.ForeignKey(Contact, null=True, blank=True, on_delete=models.SET_NULL, related_name='texts')
    show = models.ForeignKey(Show, null=True, blank=True, on_delete=models.SET_NULL, related_name='texts')
    seen = models.BooleanField(default=False)
    sent_by = models.CharField(max_length=100, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-at', '-id']

    def __str__(self):
        return f'{self.theirs}: {self.text[:60]}'

    @property
    def number(self):
        from .texts import shown
        return shown(self.theirs)

    @property
    def others_shown(self):
        from .texts import shown
        return ', '.join(shown(n) for n in self.others)

    @property
    def failed(self):
        return self.status in ('delivery_failed', 'sending_failed')


class TextFile(models.Model):
    """A picture (or another file) that came with a text. Telnyx's address for it lasts thirty days, so it's kept here."""

    text = models.ForeignKey(Text, on_delete=models.CASCADE, related_name='files')
    n = models.PositiveIntegerField(default=0)
    url = models.TextField(blank=True)
    mime = models.CharField(max_length=100, blank=True)
    data = models.BinaryField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['n']

    @property
    def is_picture(self):
        return self.mime in ('image/jpeg', 'image/png', 'image/gif', 'image/webp')


class Pref(models.Model):
    """One of Whirly's own settings, set on its settings page by whoever may open Whirly: which model reads what's
    pasted in public, whose name goes on a Show page (whirly/prefs.py lists them, with what each is when unset)."""

    key = models.CharField(max_length=50, unique=True)
    value = models.TextField(blank=True)
    by = models.CharField(max_length=100, blank=True)
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        return f'{self.key}: {self.value}'


class Intake(models.Model):
    """Something pasted into the box on Whirly's front page, and what was read out of it (Justin, 19 Dec 2026).

    Private (the default): a small model reads it from Whirly's own server, and it never leaves Whirly but for
    that one call. Public: an emergent reads it in a Mood, on the record, with its tools (it can open the
    websites named), and answers there with a ```whirly block (whirly/intake.py). Either way what was read is
    proposals: a contact, a wanted show. Each becomes real only when a person looks it over and saves it."""

    READ = 'read'            # private, read at once
    ASKED = 'asked'          # public, the emergent has been asked
    ANSWERED = 'answered'    # public, its answer is in
    REFUSED = 'refused'      # public, and it couldn't be asked: `note` says why
    STATES = [(READ, 'Read'), (ASKED, 'Asked'), (ANSWERED, 'Answered'), (REFUSED, 'Not asked')]

    text = models.TextField()
    public = models.BooleanField(default=False)
    state = models.CharField(max_length=10, choices=STATES, default=READ)
    how = models.CharField(max_length=100, blank=True, help_text="'model', 'plain', or the emergent that read it.")
    proposals = models.JSONField(default=list, blank=True)
    note = models.TextField(blank=True, help_text='What the reader said beside its proposals, or why it was not asked.')
    mood = models.CharField(max_length=200, blank=True)
    line = models.CharField(max_length=40, blank=True, help_text="The task line's message id, in the Mood.")
    about_kind = models.CharField(max_length=10, blank=True, help_text='Pasted on the page of something we have, to update it: its kind (updating.KINDS).')
    about_pk = models.PositiveIntegerField(null=True, blank=True)
    by = models.CharField(max_length=100, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    answered_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ['-created_at', '-id']

    def __str__(self):
        return f"{'public' if self.public else 'private'}, {self.state}: {self.text[:60]}"

    @property
    def open_proposals(self):
        """How many proposals nobody has saved or dropped yet."""
        return sum(1 for p in self.proposals or [] if not p.get('saved') and not p.get('dropped'))

    @property
    def first_line(self):
        return next((line.strip() for line in self.text.splitlines() if line.strip()), '')[:120]
