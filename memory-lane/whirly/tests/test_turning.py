"""A thing on the calendar that is a show of ours after all, or a show that isn't (Justin, 30 Dec 2026)."""

from datetime import date, timedelta
from unittest import TestCase as Plain

from django.test import Client

from whirly import calendar as cal
from whirly import lately, turning
from whirly.models import Appointment, Contact, Intake, Show
from whirly.tests.test_front import Base


class OverTest(Plain):

    def test_the_place_in_a_title(self):
        for title, kind, place in [('Sample Band at Sample Hall', 'show', 'Sample Hall'), ('Sample Band @ The Far Room', 'show', 'The Far Room'),
                                   ('Live at Five at Sample Hall', 'show', 'Sample Hall'), ('Sample Band', 'show', ''),
                                   ('SampleFest', 'festival', 'SampleFest'), ('Matt Sample', 'other', ''), ('', 'show', '')]:
            self.assertEqual(turning.place_in(title, kind), place, title)

    def test_an_event_as_a_show_and_back(self):
        event = {'kind': 'event', 'title': 'Sample Band at Sample Hall', 'start': '2027-03-13', 'end': '', 'what': 'show',
                 'url': 'https://sample.example', 'hush': True, 'notes': 'Pat told us.', 'left_out': True}
        show = turning.over(event)
        self.assertEqual((show['kind'], show['venue'], show['date'], show['maybe_dates'], show['status'], show['show_type']),
                         ('show', 'Sample Hall', '2027-03-13', '', 'held', ''))
        self.assertEqual(show['notes'], 'Sample Band at Sample Hall\nhttps://sample.example\nNot announced yet.\nPat told us.')
        self.assertNotIn('left_out', show)
        back = turning.over(show)
        for key in ('kind', 'title', 'start', 'end', 'what', 'url', 'hush'):
            self.assertEqual(back[key], event[key], key)
        self.assertEqual(turning.over(back)['notes'], show['notes'])                    # nothing piles up

    def test_days(self):
        fest = turning.over({'kind': 'event', 'title': 'SampleFest', 'start': '2027-06-11', 'end': '2027-06-13', 'what': 'festival'})
        self.assertEqual((fest['venue'], fest['date'], fest['maybe_dates'], fest['show_type'], fest['notes']),
                         ('SampleFest', '', '2027-06-11 to 2027-06-13', 'festival', ''))
        back = turning.over(fest)
        self.assertEqual((back['start'], back['end'], back['what']), ('2027-06-11', '2027-06-13', 'festival'))
        apart = turning.over({'kind': 'show', 'venue': 'Sample Hall', 'maybe_dates': '2027-06-11, 2027-06-20'})
        self.assertEqual((apart['start'], apart['end'], apart['notes']), ('2027-06-11', '', 'Maybe 2027-06-11, 2027-06-20'))
        words = turning.over({'kind': 'show', 'scene': 'Sampleton', 'maybe_dates': 'whenever', 'date_note': 'in May', 'notes': 'Hm.'})
        self.assertEqual((words['title'], words['start'], words['notes']), ('Sampleton', '', 'Hm.\nwhenever\nin May'))


class PastedTest(Base):

    def setUp(self):
        super().setUp()
        self.day = (cal.today() + timedelta(40)).isoformat()
        self.item = Intake.objects.create(text='x', by='justin', proposals=[
            {'kind': 'contact', 'name': 'Sam Sample', 'tags': [], 'places': []},
            {'kind': 'event', 'title': 'Sample Band at Sample Hall', 'start': self.day, 'end': '', 'what': 'show', 'url': '', 'hush': False, 'notes': ''}])
        self.url = f'/whirly/read/{self.item.pk}/'
        self.form = {'p0-kind': 'contact', 'p0-take': 'yes', 'p0-name': 'Samuel Sample', 'p1-kind': 'event', 'p1-take': 'yes',
                     'p1-title': 'Sample Band at Sample Hall', 'p1-start': self.day, 'p1-what': 'show', 'p1-notes': 'Load in at 4.'}

    def test_it_is_ours(self):
        self.assertContains(self.client.get(self.url), 'name="form" value="turn-1"')
        r = self.client.post(self.url, {**self.form, 'form': 'turn-1'})
        self.assertRedirects(r, self.url + '#p-1', fetch_redirect_response=False)
        page = self.client.get(self.url).content.decode()
        self.assertIn('Samuel Sample', page)                                            # what was typed elsewhere is kept
        self.assertIn('Load in at 4.', page)
        self.assertIn('<option value="held" selected>', page)
        self.assertFalse(Show.objects.exists() or Appointment.objects.exists() or Contact.objects.exists())
        self.client.post(self.url, {**self.form, 'form': 'turn-1'})                     # pressed twice: turned once
        self.item.refresh_from_db()
        self.assertEqual(self.item.proposals[1]['kind'], 'show')
        self.client.post(self.url, {'form': 'save', 'p0-kind': 'contact', 'p0-take': 'yes', 'p0-name': 'Samuel Sample',
                                    'p1-kind': 'show', 'p1-take': 'yes', 'p1-venue': 'Sample Hall', 'p1-date': self.day,
                                    'p1-status': 'confirmed', 'p1-show_type': 'opener', 'p1-contact': 'n0'})
        show = Show.objects.get()
        self.assertEqual((show.status, show.venue.name, show.date.isoformat(), show.show_type, show.contact.name),
                         ('confirmed', 'Sample Hall', self.day, 'opener', 'Samuel Sample'))
        self.assertEqual(show.whirly_notes.get().body, 'confirmed: added from what was pasted')
        self.assertFalse(Appointment.objects.exists())
        self.assertContains(self.client.get(self.url), 'a show of ours')
        self.assertEqual(self.client.post(self.url, {**self.form, 'form': 'turn-1'}).status_code, 400)

    def test_it_is_not_ours(self):
        self.client.post(self.url, {**self.form, 'form': 'turn-1'})
        self.client.post(self.url, {'form': 'turn-1', 'p1-kind': 'show', 'p1-take': 'yes', 'p1-venue': 'Sample Hall', 'p1-date': self.day})
        self.assertContains(self.client.get(self.url), 'On the calendar, not a show of ours')

    def test_only_a_card_that_can_turn(self):
        for form in ('turn-0', 'turn-7', 'turn-x', 'turn-'):
            self.assertEqual(self.client.post(self.url, {**self.form, 'form': form}).status_code, 400, form)
        self.assertEqual(Client().post(self.url, {**self.form, 'form': 'turn-1'}).status_code, 403)

    def test_a_status_we_never_heard_of_is_wanted(self):
        self.client.post(self.url, {**self.form, 'form': 'turn-1'})
        self.client.post(self.url, {'form': 'save', 'p1-kind': 'show', 'p1-take': 'yes', 'p1-venue': 'Sample Hall', 'p1-status': 'played'})
        self.assertEqual(Show.objects.get().status, 'wanted')


class CalendarEntryTest(Base):

    def setUp(self):
        super().setUp()
        self.day = cal.today() + timedelta(40)
        self.item = Appointment.objects.create(title='Sample Band at Sample Hall', kind='show', start=self.day, added_by='auntrhonda',
                                               url='https://sample.example', notes='Pat plays in it.')
        self.url = f'/whirly/appointments/{self.item.pk}/'

    def test_asked_to_open(self):
        page = self.client.get(self.url).content.decode()
        self.assertIn('Are we playing it?', page)
        self.assertIn('name="venue" value="Sample Hall"', page)
        self.assertIn('<option value="held" selected>', page)
        r = self.client.post(self.url, {'form': 'ours', 'venue': 'Sample Hall', 'scene': 'Sampleton', 'date': self.day.isoformat(),
                                        'show_type': 'opener', 'status': 'held'})
        show = Show.objects.get()
        self.assertRedirects(r, f'/whirly/shows/{show.pk}/')
        self.assertEqual((show.venue.name, show.scene.name, show.date, show.show_type, show.status),
                         ('Sample Hall', 'Sampleton', self.day, 'opener', 'held'))
        self.assertEqual(show.notes, 'Sample Band at Sample Hall\nhttps://sample.example\nPat plays in it.')
        self.assertFalse(Appointment.objects.exists())                                  # on the calendar once
        self.assertNotIn(self.day.isoformat(), Client().get('/whirly/public/').content.decode())
        did = next(t for t in lately.happened(5)[0] if t.what == 'added a show,')
        self.assertEqual((did.who, did.gist), ('justin', 'held, from the calendar, where it was “Sample Band at Sample Hall”'))

    def test_what_is_missing_is_said_and_nothing_changes(self):
        good = {'form': 'ours', 'venue': 'Sample Hall', 'date': self.day.isoformat(), 'status': 'held', 'show_type': 'opener'}
        for wrong, said in (({'venue': ''}, 'needs a venue or a scene'), ({'date': ''}, 'Which day'), ({'status': 'played'}, 'Is it wanted')):
            r = self.client.post(self.url, {**good, **wrong})
            self.assertContains(r, said, status_code=400)
            self.assertContains(r, '<option value="opener" selected>', status_code=400)
        self.assertTrue(Appointment.objects.exists())
        self.assertFalse(Show.objects.exists())
        self.assertEqual(Client().post(self.url, good).status_code, 403)

    def test_a_birthday_is_never_a_show(self):
        pat = Appointment.objects.create(title="Pat's birthday", kind='birthday', start=date(2027, 3, 3))
        self.assertNotContains(self.client.get(f'/whirly/appointments/{pat.pk}/'), 'Are we playing it?')

    def test_one_not_announced_says_so(self):
        Appointment.objects.update(hush=True)
        self.assertContains(self.client.get(self.url), "this one isn't announced yet")
