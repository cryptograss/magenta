"""What's been happening in Whirly: the foot of the front page, and its own page (Justin, 30 Dec 2026)."""

from datetime import datetime, timedelta, timezone

from django.db import connection, connections
from django.test import Client
from django.test.utils import CaptureQueriesContext

from whirly import lately
from whirly.models import (EPK, Access, Appointment, Cell, Column, Contact, Intake, Mail, MediaItem, Money, Note, Pitch,
                           PressImage, PressRelease, Pref, Scene, Show, Text, Tour, Venue, done_by)
from whirly.routers import has_own
from whirly.tests.test_front import Base

NOW = datetime.now(timezone.utc)


def said(things):
    return [(t.who, t.what, t.name) for t in things]


class LatelyTest(Base):

    def setUp(self):
        super().setUp()
        # What migrations made (tags' scenes, who's in) is older than anything here.
        for model in (Access, Scene, Note, Contact, EPK, Venue):
            model.objects.update(created_at=NOW - timedelta(900))
        self.show = Show.objects.create(venue=Venue.objects.create(name='Sample Hall'), date=NOW.date(), status=Show.WANTED)

    def mail(self, n, ago, **kw):
        return Mail.objects.create(**{'jmap_id': f'm{n}', 'subject': f'Mail {n}', 'received_at': NOW - ago, **kw})

    def test_who_did_what_newest_first(self):
        sam = Contact.objects.create(name='Sam Sample')
        Note.objects.create(show=self.show, kind=Note.STATUS, written_by='auntrhonda', body='wanted: added')
        self.show.move_to(Show.HELD, said_by='justin', note='Sam said yes')
        self.mail(1, timedelta(hours=2), direction=Mail.OUT, sent_by='auntrhonda', contact=sam)
        self.mail(2, timedelta(hours=3), sender='Jo <jo@sample.example>')
        self.mail(3, timedelta(hours=1), trashed_at=NOW)
        things = lately.happened(20)[0]
        self.assertEqual([t.at for t in things], sorted((t.at for t in things), reverse=True))
        got = [t for t in said(things) if t[1] != 'let in']                     # the first people, by a migration
        where = lately._show_name(self.show)
        self.assertEqual(got[:2], [('justin', 'moved', where), ('auntrhonda', 'added a show,', where)])
        self.assertEqual(got[-2:], [('auntrhonda', 'sent', 'Mail 1'), ('', 'Mail in:', 'Mail 2')])
        self.assertNotIn('Mail 3', [t.name for t in things])                     # deleted
        page = self.client.get('/whirly/').content.decode().split('id="lately"')[1]
        self.assertIn('<b>justin</b> moved', page)
        self.assertIn('wanted → held: Sam said yes', page)
        for count in ('<strong>1</strong> email in', '<strong>1</strong> email sent', '<strong>1</strong> show moved'):
            self.assertIn(count, page)

    def test_every_source_is_said_and_its_page_opens(self):
        sam = Contact.objects.create(name='Sam Sample')
        Scene.objects.create(name='Sampleton')
        for kind, _ in Note.KINDS:
            Note.objects.create(show=self.show, kind=kind, body='x', written_by='justin')
        Note.objects.create(contact=sam, body='on a person')
        Note.objects.create(venue=self.show.venue, body='on a venue')
        self.mail(1, timedelta(1))
        Text.objects.create(telnyx_id='t1', theirs='+16155550100', at=NOW)
        Text.objects.create(telnyx_id='t2', theirs='+16155550100', at=NOW, direction=Text.OUT, sent_by='justin')
        Pitch.objects.create(show=self.show, contact=sam)
        Appointment.objects.create(title='SampleFest', start=NOW.date(), added_by='justin', hush=True)
        Cell.objects.create(column=Column.objects.create(name='Van'), day=NOW.date(), text='oil', written_by='justin')
        MediaItem.objects.create(contact=sam)
        release = PressRelease.objects.create(title='News', saved_at=NOW, saved_by='justin', published_at=NOW)
        PressImage.objects.create(release=release, n=1, full=b'', shown=b'', uploaded_by='justin')
        tour = Tour.objects.create(name='Spring', made_by='justin')
        EPK.objects.create(name='Sample kit')
        Money.objects.create(show=self.show, kind='guarantee', low=300, high=500, added_by='justin')
        Money.objects.create(tour=tour, kind='travel', low=80, high=80)
        with done_by('justin'):
            PressRelease.objects.create(title='More news')
        Intake.objects.create(text='  \n', by='justin')
        Access.objects.create(name='jo', by='justin')
        Access.objects.create(name='jo', allowed=False, by='justin')
        Pref.objects.create(key='reader', value='re', by='justin')
        things = lately.happened(100)[0]
        whats = {t.what for t in things}
        self.assertEqual(len(lately.SOURCES), 20)
        self.assertLessEqual({'Mail in:', 'Text in from', 'texted', 'Pitched:', 'New contact:', 'New scene:', 'put in the calendar:',
                              'wrote under', 'New in media:', 'saved the press release', 'Published:', 'added a picture to',
                              'started a tour,', 'pasted something to read:', 'let in', 'took off the list:',
                              'New venue:', 'New EPK:', 'put money on', 'Money on', 'started the press release',
                              'changed a setting:', 'moved', 'noted a call about'}, whats)
        for url in {t.url.partition('#')[0] for t in things if t.url}:
            self.assertEqual(self.client.get(url).status_code, 200, url)
        page = self.client.get('/whirly/lately/').content.decode()
        self.assertIn('(not announced)', page)

    def test_many_contacts_at_once_are_one_line(self):
        for n in range(12):
            Contact.objects.create(name=f'Person {n}')
        thing = lately.happened(5)[0][0]
        self.assertEqual(([t.name for t in thing.names], thing.others), (['Person 11', 'Person 10', 'Person 9'], 9))
        self.assertIn('and 9 more', self.client.get('/whirly/lately/').content.decode())

    # --- who added it, kept since 30 Dec 2026 ---

    def test_whoever_is_at_the_page_added_it(self):
        self.client.post('/whirly/contacts/', {'name': 'Pat Sample', 'place': 'Sample Tavern'})
        pat = Contact.objects.get()
        self.assertEqual((pat.added_by, pat.venues.get().added_by), ('justin', 'justin'))   # and what came with it
        self.client.post(f'/whirly/shows/{self.show.pk}/', {'form': 'pitch', 'contact': pat.pk})
        self.assertEqual(Pitch.objects.get().added_by, 'justin')
        self.client.post('/whirly/epks/', {'name': 'Sample kit', 'url': ''})
        got = said(lately.happened(20)[0])
        for one in (('justin', 'added to contacts:', 'Pat Sample'), ('justin', 'added to venues:', 'Sample Tavern'),
                    ('justin', 'pitched', lately._show_name(self.show)), ('justin', 'added to EPKs:', 'Sample kit')):
            self.assertIn(one, got)
        for url in (f'/whirly/contacts/{pat.pk}/', f'/whirly/venues/{pat.venues.get().pk}/'):
            self.assertIn(' by justin</p>', self.client.get(url).content.decode())

    def test_the_first_to_add_it_stays_and_nobody_is_left_over(self):
        with done_by('sample-a'):
            sam = Contact.objects.create(name='Sam Sample')
        with done_by('sample-b'):
            sam.phone = '6155550100'
            sam.save()
        sam.refresh_from_db()
        self.assertEqual(sam.added_by, 'sample-a')
        self.client.get('/whirly/')
        self.assertEqual(Contact.objects.create(name='Jo').added_by, '')                    # after a page, nobody
        self.assertNotIn(' by ', self.client.get('/whirly/lately/').content.decode().split('Jo</a>')[1].split('</div>')[0])

    def test_a_sheet_of_contacts_and_their_venues_is_a_line_of_each(self):
        with done_by('justin'):
            for n in range(6):
                Venue.objects.create(name=f'Room {n}')
                Contact.objects.create(name=f'Person {n}')
        things = lately.happened(5)[0]
        self.assertEqual([(t.what, len(t.more)) for t in things[:2]], [('added to contacts:', 5), ('added to venues:', 5)])

    def test_older_pages_miss_nothing_and_repeat_nothing(self):
        # Mail runs out of its share of rows before notes do: what's older than its last row waits for the next page.
        for n in range(60):
            self.mail(n, timedelta(hours=n))
        for n in range(4):
            note = Note.objects.create(show=self.show, body=f'Note {n}')
            Note.objects.filter(pk=note.pk).update(created_at=NOW - timedelta(hours=16 * n + 0.5))
        seen, before, pages = [], None, 0
        while True:
            things, before = lately.happened(7, before)
            seen += [(t.name, t.gist) for t in things]
            pages += 1
            if not before:
                break
            self.assertLess(pages, 40)
        mine = [s for s in seen if s[0].startswith('Mail ') or s[1].startswith('Note ')]
        self.assertEqual(len(mine), 64)
        self.assertEqual(len(set(mine)), 64)

    def test_the_page_goes_back_in_time(self):
        for n in range(130):
            self.mail(n, timedelta(minutes=n))
        first = self.client.get('/whirly/lately/')
        self.assertContains(first, 'older →')
        second = self.client.get('/whirly/lately/', {'before': first.context['older']}).content.decode()
        self.assertIn('Mail 129<', second)
        self.assertNotIn('Mail 5<', second)
        for odd in ('nonsense', '2026-13-45T00:00:00', '2026-12-01T00:00:00'):
            self.assertEqual(self.client.get('/whirly/lately/', {'before': odd}).status_code, 200)

    def test_as_many_questions_for_many_as_for_few(self):
        def asked():
            with CaptureQueriesContext(connections['whirly'] if has_own() else connection) as q:
                lately.by_day(lately.happened(50)[0])
            return len(q)

        def more(n):
            sam = Contact.objects.create(name=f'Sam {n}')
            Note.objects.create(show=Show.objects.create(venue=Venue.objects.create(name=f'Hall {n}')), body='x')
            Pitch.objects.create(show=self.show, contact=sam)
            MediaItem.objects.create(contact=sam)
            self.mail(n, timedelta(0), contact=sam)
        more(0)
        few = asked()
        for n in range(1, 8):
            more(n)
        self.assertEqual(asked(), few)

    def test_an_older_year_is_said(self):
        self.mail(1, timedelta(800))
        year = (NOW - timedelta(800)).year
        days = self.client.get('/whirly/lately/').content.decode().split('class="day">')[1:]
        self.assertTrue(any(day.split('</div>')[0].endswith(f' {year}') for day in days))
        self.assertFalse(days[0].split('</div>')[0].endswith(str(NOW.year)))             # nor is this one

    def test_private(self):
        r = Client().get('/whirly/lately/')
        self.assertEqual(r.status_code, 403)
        self.assertNotIn('Sample Hall', r.content.decode())
