"""The magic box updates what Whirly has (Justin, 30 Dec 2026: "can the magic box also update objects?")."""

import json
from datetime import date, time, timedelta
from unittest import mock

from whirly import calendar as cal
from whirly import lately, reading, updating
from whirly.models import Appointment, Contact, Intake, MediaItem, Note, Scene, Show, Tag, Venue
from whirly.tests.test_lookup import KEY, Pasting


def nobody(**more):
    return {**{f: ([] if f in reading.LISTS else '') for f in reading.FIELDS}, **more}


class Reader:
    """The model, answering an update with `changes` and `contacts`; what it was told is kept."""

    def __init__(self, contacts=(), stop='end_turn', **changes):
        self.answer, self.stop, self.asked, self.messages = {'changes': changes, 'contacts': list(contacts)}, stop, [], self

    def create(self, **kw):
        self.asked.append(kw)
        return mock.Mock(stop_reason=self.stop, content=[mock.Mock(type='text', text=json.dumps(self.answer))])


class Updating(Pasting):

    def setUp(self):
        super().setUp()
        self.day = cal.today() + timedelta(40)
        self.jo = Contact.objects.create(name='Jo Sample', email='jo@example.org')
        hall = Venue.objects.create(name='Sample Hall', scene=Scene.objects.create(name='Sampleton'))
        self.show = Show.objects.create(venue=hall, scene=hall.scene, date=self.day, status=Show.HELD, contact=self.jo,
                                        deal='Guarantee $300', lodging='The green room, key 4417')

    def send(self, of, thing, reader, text='Something new'):
        with mock.patch('whirly.reading._client', return_value=reader):
            r = self.client.post(f'/whirly/update/{of}/{thing.pk}/', {'pasted': text})
        item = Intake.objects.first()
        self.url = f'/whirly/read/{item.pk}/'
        self.assertRedirects(r, self.url, fetch_redirect_response=False)
        return item

    def press(self, form='save', **more):
        return self.client.post(self.url, {**self.form(**more), 'form': form})


class ShowTest(Updating):

    def test_what_is_new_is_looked_over_then_saved(self):
        reader = Reader(doors_time='19:00', show_time='20:00', deal='Guarantee now $500', status='confirmed', venue='sample hall',
                        date=self.day.isoformat(), notes='Load in at 4.')
        item = self.send('show', self.show, reader, 'Doors 7, music 8, $500. See you then!')
        told = reader.asked[0]['system']
        self.assertIn(f'date: {self.day.isoformat()}', told)
        self.assertIn('contact: Jo Sample', told)
        for private in ('$300', '4417', 'jo@example.org'):
            self.assertNotIn(private, json.dumps(reader.asked, default=str))
        card, = item.proposals
        self.assertEqual(card['to'], {'status': 'confirmed', 'doors_time': '19:00', 'show_time': '20:00',
                                      'deal': 'Guarantee $300\nGuarantee now $500', 'notes': 'Load in at 4.'})      # what it says already is no change
        self.show.refresh_from_db()
        self.assertEqual((self.show.status, self.show.doors_time), ('held', None))
        page = self.client.get(self.url).content.decode()
        self.assertIn('Now: Held', page)
        self.assertIn('its date goes on our public page', page)
        r = self.press(**{'p0-to-doors_time': '18:30', 'p0-on-show_time': None})
        self.assertRedirects(r, f'/whirly/shows/{self.show.pk}/', fetch_redirect_response=False)
        self.show.refresh_from_db()
        self.assertEqual((self.show.status, self.show.doors_time, self.show.show_time, self.show.deal, self.show.notes),
                         ('confirmed', time(18, 30), None, 'Guarantee $300\nGuarantee now $500', 'Load in at 4.'))
        moved, kept = Note.objects.filter(show=self.show, kind=Note.STATUS).get(), Note.objects.filter(show=self.show, kind=Note.NOTE).get()
        self.assertEqual((moved.body, moved.written_by), ('held → confirmed: from what was pasted', 'justin'))
        self.assertTrue(kept.body.startswith('Doors 7, music 8, $500. See you then!'))
        self.assertIn('[Changed from this: status, doors, deal, notes]', kept.body)
        self.assertIn('pasted an update:', [t.what for t in lately.happened(20)[0]])
        self.assertContains(self.client.get(self.url), 'changed: status, doors, deal, notes')

    def test_somebody_changed_it_meanwhile(self):
        self.send('show', self.show, Reader(deal='$500', doors_time='19:00'))
        form = self.form()
        Show.objects.filter(pk=self.show.pk).update(deal='Guarantee $400')
        r = self.client.post(self.url, {**form, 'form': 'save'})
        self.assertContains(r, 'Deal: somebody changed it while you were looking', status_code=400)
        self.assertContains(r, '$500', status_code=400)
        self.show.refresh_from_db()
        self.assertEqual((self.show.deal, self.show.doors_time), ('Guarantee $400', None))
        self.assertEqual(self.press(**{'p0-to-deal': 'Guarantee $500'}).status_code, 302)              # looked again, and put right
        self.show.refresh_from_db()
        self.assertEqual((self.show.deal, self.show.doors_time), ('Guarantee $500', time(19)))

    def test_with_someone_new(self):
        pat = nobody(name='Pat Sample', email='pat@example.org')
        jo = nobody(name='Jo Sample', email='jo@example.org')
        item = self.send('show', self.show, Reader([jo, pat], contact='Pat Sample'))
        self.assertEqual([p['kind'] for p in item.proposals], ['change', 'contact'])                   # nothing new of Jo
        self.assertEqual(item.proposals[0]['to'], {'contact': 'n1'})
        self.press()
        self.show.refresh_from_db()
        self.assertEqual((self.show.contact.name, self.show.contact.email), ('Pat Sample', 'pat@example.org'))

    def test_it_moved(self):
        other = Venue.objects.create(name='The Far Room', scene=Scene.objects.create(name='Farville'))
        item = self.send('show', self.show, Reader(venue='The Far Room', maybe_dates='2027-03-13 to 2027-03-14'))
        self.assertEqual(item.proposals[0]['to'], {'venue': 'The Far Room', 'scene': 'Farville', 'date': '', 'maybe_dates': '2027-03-13 to 2027-03-14'})
        self.assertContains(self.client.get(self.url), 'not settled after this')
        self.press()
        self.show.refresh_from_db()
        self.assertEqual((self.show.venue, self.show.scene, self.show.date, self.show.maybe_dates),
                         (other, other.scene, None, ['2027-03-13', '2027-03-14']))

    def test_what_cannot_be_read_as_a_day_is_kept_in_the_notes(self):
        item = self.send('show', self.show, Reader(date='the full moon', status='maybe', show_time='late'))
        self.assertEqual(item.proposals[0]['to'], {'notes': 'Date: the full moon\nShow time: late'})

    def test_nothing_new_is_kept_with_what_was_said(self):
        item = self.send('show', self.show, Reader(), 'Thanks, talk soon')
        self.assertEqual(item.proposals[0]['to'], {})
        self.assertContains(self.client.get(self.url), 'Nothing in it changes what Whirly has')
        self.press()
        self.assertEqual(Note.objects.get(show=self.show).body, 'Thanks, talk soon')

    def test_the_model_away(self):
        item = self.send('show', self.show, Reader(stop='refusal', deal='$1'), 'Doors at 7')
        self.assertEqual((item.how, item.proposals[0]['to']), ('plain', {}))
        self.assertIn("didn't read this", item.note)

    def test_the_box(self):
        media = MediaItem.objects.create(outlet='WSMP', contact=self.jo)
        day = Appointment.objects.create(title='Sample Picnic', start=self.day)
        pages = [f'/whirly/shows/{self.show.pk}/', f'/whirly/contacts/{self.jo.pk}/', f'/whirly/media/{media.pk}/', f'/whirly/appointments/{day.pk}/']
        for (of, thing), page in zip([('show', self.show), ('contact', self.jo), ('media', media), ('event', day)], pages):
            self.assertEqual(updating.url(of, thing.pk), page)
            self.assertContains(self.client.get(page), f'action="/whirly/update/{of}/{thing.pk}/"')
        with mock.patch.dict('os.environ', {k: '' for k in KEY}):
            self.assertNotContains(self.client.get(pages[0]), '/whirly/update/')
        self.assertEqual(self.client.post('/whirly/update/show/9999/', {'pasted': 'x'}).status_code, 404)
        self.assertEqual(self.client.post('/whirly/update/mail/1/', {'pasted': 'x'}).status_code, 404)
        self.assertEqual(self.client.get(f'/whirly/update/show/{self.show.pk}/').status_code, 405)

    def test_gone_meanwhile(self):
        self.send('show', self.show, Reader(deal='$500'))
        form = self.form()
        self.show.delete()
        self.assertContains(self.client.get(self.url), "It isn't in Whirly any more", html=False)
        self.assertEqual(self.client.post(self.url, {**form, 'form': 'save'}).status_code, 400)


class OthersTest(Updating):

    def test_a_contact(self):
        self.jo.tags.set(Tag.names('talent-buyer'))
        self.jo.venues.add(Venue.objects.get())
        item = self.send('contact', self.jo, Reader([nobody(name='Jo Sample', email='jo@example.org')], phone='615-555-0100',
                                                    places='The Far Room', tags='talent-buyer\npodcast-host', website='far.example'))
        self.assertEqual([p['kind'] for p in item.proposals], ['change'])
        self.press()
        self.jo.refresh_from_db()
        self.assertEqual((self.jo.phone, self.jo.places, self.jo.website, self.jo.email), ('615-555-0100', ['The Far Room'], 'https://far.example', 'jo@example.org'))
        self.assertEqual({t.name for t in self.jo.tags.all()}, {'talent-buyer', 'podcast-host'})
        self.assertEqual(Contact.objects.count(), 1)
        self.send('contact', self.jo, Reader(email='new@example.org'))
        self.assertContains(self.press(**{'p0-to-email': 'not an email'}), "look like an email address", status_code=400)

    def test_a_calendar_entry_moves_with_its_length(self):
        fest = Appointment.objects.create(title='SampleFest', kind='festival', start=self.day, end=self.day + timedelta(2), hush=True)
        week = self.day + timedelta(7)
        item = self.send('event', fest, Reader(start=week.isoformat(), hush='no'))
        self.assertEqual(item.proposals[0]['to'], {'start': week.isoformat(), 'end': (week + timedelta(2)).isoformat(), 'hush': 'no'})
        self.press()
        fest.refresh_from_db()
        self.assertEqual((fest.start, fest.end, fest.hush), (week, week + timedelta(2), False))
        self.send('event', fest, Reader(end=self.day.isoformat()))
        self.assertContains(self.press(), 'The last day is before the first', status_code=400)
        self.assertEqual(self.send('event', fest, Reader(title='SampleFest')).proposals, [])            # nowhere to keep what changes nothing
        self.assertContains(self.client.get(self.url), 'Nothing in it changes SampleFest')

    def test_a_media_item(self):
        one = MediaItem.objects.create(outlet='WSMP', contact=self.jo)
        self.send('media', one, Reader(status='booked', date='2027-01-14', title='Live at noon'))
        self.press()
        one.refresh_from_db()
        self.assertEqual((one.status, one.date, one.title), ('booked', date(2027, 1, 14), 'Live at noon'))


class InsteadTest(Updating):
    """Pasted on the front page, and like something Whirly has."""

    def pasted(self, *cards):
        item = Intake.objects.create(text='Sample Hall: doors 7', by='justin', proposals=list(cards))
        self.url = f'/whirly/read/{item.pk}/'
        return item

    def test_update_that_one(self):
        item = self.pasted({'kind': 'contact', 'name': 'Pat Sample', 'email': 'pat@example.org', 'tags': [], 'places': []},
                           {'kind': 'show', 'venue': 'The Sample Hall', 'scene': '', 'date': '', 'date_note': '', 'show_type': 'headline', 'contact': 'Pat Sample', 'notes': 'doors 7'})
        press = f'onto-1-show-{self.show.pk}'
        self.assertContains(self.client.get(self.url), press)
        with mock.patch('whirly.reading._client', return_value=Reader(doors_time='19:00')):
            r = self.press(press, **{'p0-name': 'Patricia Sample'})
        self.assertRedirects(r, self.url + '#p-1', fetch_redirect_response=False)
        item.refresh_from_db()
        self.assertEqual(item.proposals[0]['name'], 'Patricia Sample')
        self.assertEqual(item.proposals[1]['to'], {'show_type': 'headline', 'doors_time': '19:00', 'contact': 'n0'})
        self.press()
        self.show.refresh_from_db()
        self.assertEqual((self.show.doors_time, self.show.contact.name, self.show.show_type), (time(19), 'Patricia Sample', 'headline'))
        self.assertEqual(Show.objects.count(), 1)

    def test_the_model_away(self):
        new = (self.day + timedelta(1)).isoformat()
        item = self.pasted({'kind': 'show', 'venue': 'Sample Hall', 'scene': '', 'date': new, 'date_note': '', 'show_type': '', 'contact': '', 'notes': 'doors 7'})
        with mock.patch('whirly.reading._client', return_value=Reader(stop='refusal')):
            self.press(f'onto-0-show-{self.show.pk}')
        item.refresh_from_db()
        self.assertEqual(item.proposals[0]['to'], {'date': new, 'notes': 'doors 7'})
        self.assertEqual(self.client.post(self.url, {'p0-kind': 'change', 'form': f'onto-0-show-{self.show.pk}'}).status_code, 400)

    def test_what_is_like_it(self):
        day, soon = self.day.isoformat(), (self.day + timedelta(1)).isoformat()
        fest = Appointment.objects.create(title='SampleFest', start=self.day, place='Sample Park')
        Show.objects.create(venue=self.show.venue, date=cal.today() - timedelta(9), status=Show.HELD)
        Show.objects.create(venue=self.show.venue, date=self.day, status=Show.CANCELLED)
        for card, found in [
                ({'kind': 'show', 'venue': 'sample hall', 'date': soon}, [('show', self.show)]),
                ({'kind': 'show', 'venue': 'Elsewhere', 'date': day}, []), ({'kind': 'show', 'venue': '', 'date': day}, []),
                ({'kind': 'event', 'title': 'Band at Sample Hall', 'start': day}, [('show', self.show)]),
                ({'kind': 'event', 'title': 'Band at Sample Hall', 'start': soon}, []),
                ({'kind': 'event', 'title': 'samplefest', 'start': soon}, [('event', fest)]),
                ({'kind': 'event', 'title': 'Picnic', 'place': 'Sample Park', 'start': day}, [('event', fest)]),
                ({'kind': 'contact', 'name': 'Sample Hall'}, [])]:
            self.assertEqual(updating.like(card), found, card)
