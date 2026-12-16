from datetime import date

from django.core.cache import cache
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client, TestCase

from conversations.models import ThinkingEntity
from conversations.services import mood_auth
from whirly.models import EPK, Access, Contact, Note, Scene, Show, Venue
from whirly.tests import DATABASES

SHEET = b'Name,Venue,City,Email,Scene\nPat Sample,The Sample Room,Tampa,pat@example.com,Tampa Bay\n'


class PagesTest(TestCase):
    databases = DATABASES

    def setUp(self):
        cache.clear()
        self.skyler = ThinkingEntity.objects.create(name='skyler', is_biological_human=True)
        self.stranger = ThinkingEntity.objects.create(name='visitor', is_biological_human=True)
        self.client = self.client_for(self.skyler, tier='wiki')     # any tier: it's its own list, not SSH keys

    def client_for(self, who, tier='key'):
        _, token = mood_auth.enrol_device(who, 'laptop', tier=tier)
        client = Client()
        client.cookies[mood_auth.COOKIE] = token
        return client

    def test_private_to_the_people_named(self):
        Contact.objects.create(name='Pat Sample', email='pat@example.com')
        for client, why in [(Client(), 'signed out'), (self.client_for(self.stranger), 'not named')]:
            for url in ['/whirly/', '/whirly/board/', '/whirly/columns/', '/whirly/contacts/', '/whirly/import/']:
                response = client.get(url)
                self.assertEqual(response.status_code, 403, (why, url))
                self.assertNotIn(b'pat@example.com', response.content)
            response = client.post('/whirly/shows/new/', {'scene': 'Tampa Bay'})
            self.assertEqual(response.status_code, 403)
        self.assertEqual(Show.objects.count(), 0)
        self.assertContains(self.client.get('/whirly/contacts/'), 'pat@example.com')

    def test_a_show_from_wanted_to_confirmed(self):
        response = self.client.post('/whirly/shows/new/', {
            'scene': 'Tampa Bay', 'venue': 'The Sample Room', 'city': 'Tampa', 'date_note': 'a weekend in March'})
        show = Show.objects.get()
        self.assertRedirects(response, f'/whirly/shows/{show.pk}/')
        self.assertEqual((show.status, show.scene.name, show.venue.scene.name), ('wanted', 'Tampa Bay', 'Tampa Bay'))

        board = self.client.get('/whirly/board/')
        self.assertContains(board, 'The Sample Room')
        self.assertContains(board, 'a weekend in March')

        self.client.post(f'/whirly/shows/{show.pk}/', {'form': 'move', 'status': 'pitched', 'note': 'sent the EPK'})
        self.client.post(f'/whirly/shows/{show.pk}/', {
            'form': 'details', 'date': '2027-03-13', 'deal': '$300 guarantee', 'lodging': 'a couch'})
        self.client.post(f'/whirly/shows/{show.pk}/', {'form': 'move', 'status': 'confirmed'})
        self.client.post(f'/whirly/shows/{show.pk}/', {'form': 'note', 'kind': 'email', 'body': 'See you then!'})
        show.refresh_from_db()
        self.assertEqual((show.status, show.date, show.public_date), ('confirmed', date(2027, 3, 13), date(2027, 3, 13)))
        self.assertEqual(show.deal, '$300 guarantee')
        self.assertEqual(list(show.whirly_notes.order_by('pk').values_list('body', 'written_by')), [
            ('wanted: added', 'skyler'), ('wanted → pitched: sent the EPK', 'skyler'),
            ('pitched → confirmed', 'skyler'), ('See you then!', 'skyler')])
        page = self.client.get(f'/whirly/shows/{show.pk}/')
        self.assertContains(page, 'See you then!')
        self.assertContains(page, 'a couch')

    def test_a_show_needs_a_place(self):
        self.assertEqual(self.client.post('/whirly/shows/new/', {'date_note': 'sometime'}).status_code, 400)
        self.assertEqual(self.client.post('/whirly/shows/1/', {'form': 'move', 'status': 'booked'}).status_code, 404)

    def test_a_pitch(self):
        show = Show.objects.create(scene=Scene.objects.create(name='Nashville'))
        pat = Contact.objects.create(name='Pat Sample')
        epk = EPK.objects.create(name='Bluegrass')
        self.client.post(f'/whirly/shows/{show.pk}/', {'form': 'pitch', 'contact': pat.pk, 'epk': epk.pk, 'sent_on': '2026-12-16'})
        self.assertEqual(str(show.pitches.get()), 'Bluegrass to Pat Sample')
        self.assertEqual(show.pitches.get().sent_on, date(2026, 12, 16))

    def test_import_tries_then_imports(self):
        tried = self.client.post('/whirly/import/', {'go': 'try', 'sheet': SimpleUploadedFile('list.csv', SHEET)})
        self.assertContains(tried, 'nothing written')
        self.assertContains(tried, 'It would make 1 contacts')
        self.assertEqual(Contact.objects.count(), 0)
        done = self.client.post('/whirly/import/', {'go': 'import', 'sheet': SimpleUploadedFile('list.csv', SHEET)})
        self.assertContains(done, 'Imported list.csv')
        self.assertEqual(Contact.objects.get().venues.get().name, 'The Sample Room')
        self.assertEqual(Venue.objects.get().scene.name, 'Tampa Bay')

    def test_import_without_a_file(self):
        self.assertContains(self.client.post('/whirly/import/', {'go': 'try'}), 'Choose the sheet first')


class AccessTest(TestCase):
    databases = DATABASES

    def setUp(self):
        cache.clear()
        self.skyler = ThinkingEntity.objects.create(name='skyler', is_biological_human=True)
        self.visitor = ThinkingEntity.objects.create(name='visitor', is_biological_human=True)
        _, token = mood_auth.enrol_device(self.skyler, 'laptop', tier='wiki')
        self.client = Client()
        self.client.cookies[mood_auth.COOKIE] = token

    def visitor_client(self):
        _, token = mood_auth.enrol_device(self.visitor, 'phone', tier='key')
        client = Client()
        client.cookies[mood_auth.COOKIE] = token
        return client

    def test_the_first_people(self):
        self.assertEqual(Access.people(), ['auntrhonda', 'justin', 'rj', 'skyler'])

    def test_an_ssh_key_alone_is_not_enough(self):
        self.assertEqual(self.visitor_client().get('/whirly/').status_code, 403)

    def test_let_in_and_taken_off_with_the_history_kept(self):
        visitor = self.visitor_client()
        self.client.post('/whirly/people/', {'name': 'Visitor', 'allowed': 'yes', 'note': 'helps with booking'})
        self.assertEqual(visitor.get('/whirly/').status_code, 200)
        self.client.post('/whirly/people/', {'name': 'visitor', 'allowed': 'no'})
        self.assertEqual(visitor.get('/whirly/').status_code, 403)
        page = self.client.get('/whirly/people/')
        self.assertContains(page, 'helps with booking')
        self.assertEqual(list(Access.objects.filter(name='visitor').order_by('created_at', 'id')
                              .values_list('allowed', 'by')), [(True, 'skyler'), (False, 'skyler')])

    def test_only_people_in_it_change_it(self):
        response = self.visitor_client().post('/whirly/people/', {'name': 'visitor', 'allowed': 'yes'})
        self.assertEqual(response.status_code, 403)
        self.assertFalse(Access.may_open('visitor'))

    def test_names_must_be_people_in_magenta(self):
        ThinkingEntity.objects.create(name='botty', is_biological_human=False)
        for name in ['nobody-here', 'botty']:
            self.assertContains(self.client.post('/whirly/people/', {'name': name, 'allowed': 'yes'}), 'nobody called')
            self.assertFalse(Access.may_open(name))

    def test_never_empty(self):
        for name in ['justin', 'auntrhonda', 'rj']:
            ThinkingEntity.objects.get_or_create(name=name, defaults={'is_biological_human': True})
            self.client.post('/whirly/people/', {'name': name, 'allowed': 'no'})
        self.assertContains(self.client.post('/whirly/people/', {'name': 'skyler', 'allowed': 'no'}), 'leave nobody')
        self.assertEqual(Access.people(), ['skyler'])

    def test_a_settings_row_lets_nobody_in(self):
        from conversations.models import Setting
        Setting.objects.create(key='whirly_people', value=['visitor'])
        self.assertEqual(self.visitor_client().get('/whirly/').status_code, 403)
