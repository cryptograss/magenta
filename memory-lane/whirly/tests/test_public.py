from datetime import date, timedelta

from django.core.cache import cache
from django.test import Client, TestCase

from conversations.models import ThinkingEntity
from conversations.services import mood_auth
from whirly.models import EPK, Contact, Note, Pitch, Scene, Show, Venue
from whirly.tests import DATABASES, places


class PublicPageTest(TestCase):
    """What the world sees: scenes wanted, venues sought, confirmed dates, public EPKs. Nothing else."""

    databases = DATABASES

    def setUp(self):
        cache.clear()
        wiki = places(('scene', 'Tampa Bay', {'region': 'Tampa Bay Area', 'state': 'Florida'}),
                      ('venue', 'The Sample Room', {'city': 'Sampletown', 'state': 'Florida'}))
        wiki.start()
        self.addCleanup(wiki.stop)
        soon, later = date.today() + timedelta(days=30), date.today() + timedelta(days=60)
        self.tampa = Scene.objects.create(name='Tampa Bay', wiki_title='Tampa Bay')
        Scene.objects.create(name='Somewhere Else', wanted=False)
        room = Venue.objects.create(name='The Sample Room', scene=self.tampa, wiki_title="The Sample Room")
        hall = Venue.objects.create(name='Sample Hall', scene=self.tampa)
        barn = Venue.objects.create(name='The Sample Barn', scene=self.tampa)
        pat = Contact.objects.create(name='Pat Sample', email='pat@example.com', phone='555-0100')
        self.confirmed = Show.objects.create(scene=self.tampa, venue=room, status=Show.CONFIRMED, date=soon,
                                             contact=pat, deal='$300 guarantee', lodging='the green couch',
                                             wiki_show_title='Show:Sample-1', notes='load in at 6')
        Show.objects.create(scene=self.tampa, venue=hall, status=Show.HELD, date=later, contact=pat,
                            deal='door split')
        Show.objects.create(scene=self.tampa, venue=barn, status=Show.DECLINED, date=later)
        Note.objects.create(show=self.confirmed, kind=Note.EMAIL, body='a private email body')
        self.bluegrass = EPK.objects.create(name='Bluegrass', url='https://epk.example/bg', meant_for='bluegrass rooms',
                                            public=True, notes='private epk note')
        EPK.objects.create(name='Cypherpunk', url='https://epk.example/cp')
        Pitch.objects.create(show=self.confirmed, contact=pat, epk=self.bluegrass)
        self.soon, self.later = soon, later

    def test_anyone_may_read_it(self):
        response = Client().get('/whirly/public/')
        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, 'noindex')
        self.assertNotContains(response, '/whirly/contacts/')

    def test_what_is_public(self):
        response = Client().get('/whirly/public/')
        self.assertContains(response, 'Tampa Bay')
        self.assertContains(response, 'https://pickipedia.xyz/wiki/Tampa_Bay')
        self.assertContains(response, 'The Sample Room')
        self.assertContains(response, self.soon.strftime('%-d %b %Y'))
        self.assertContains(response, 'https://pickipedia.xyz/wiki/Show:Sample-1')
        self.assertContains(response, 'Sample Hall')              # a venue sought is public from 'wanted'
        self.assertContains(response, 'https://epk.example/bg')
        self.assertContains(response, 'Sampletown, Florida')        # read from the venue's page
        self.assertContains(response, 'Tampa Bay Area, Florida')    # and the scene's

    def test_what_is_not(self):
        body = Client().get('/whirly/public/').content.decode()
        for secret in ['Pat Sample', 'pat@example.com', '555-0100', '$300', 'green couch', 'door split',
                       'load in', 'a private email body', 'private epk note', 'Cypherpunk', 'epk.example/cp',
                       'The Sample Barn', 'Somewhere Else', self.later.strftime('%-d %b %Y'), '>Held<', 'class="pill']:
            self.assertNotIn(secret, body, secret)

    def test_played_shows(self):
        self.confirmed.date = date.today() - timedelta(days=3)
        self.confirmed.save()
        body = Client().get('/whirly/public/').content.decode()
        self.assertIn('Nothing confirmed just yet', body)
        self.assertIn('<h2>Played</h2>', body)
        self.assertIn('setlist and more', body)


class ScenesAndEPKsTest(TestCase):
    databases = DATABASES

    def setUp(self):
        cache.clear()
        skyler = ThinkingEntity.objects.create(name='skyler', is_biological_human=True)
        _, token = mood_auth.enrol_device(skyler, 'laptop', tier='wiki')
        self.client = Client()
        self.client.cookies[mood_auth.COOKIE] = token

    def test_private(self):
        for url in ['/whirly/scenes/', '/whirly/epks/']:
            self.assertEqual(Client().get(url).status_code, 403, url)
            self.assertEqual(Client().post(url, {'form': 'add', 'name': 'X'}).status_code, 403, url)
        self.assertFalse(Scene.objects.exists() or EPK.objects.exists())

    def test_a_scene_added_and_set(self):
        self.client.post('/whirly/scenes/', {'form': 'add', 'name': 'Asheville'})
        scene = Scene.objects.get()
        self.assertTrue(scene.wanted)
        self.client.post('/whirly/scenes/', {'pk': scene.pk, 'wiki_title': 'Asheville'})
        scene.refresh_from_db()
        self.assertEqual((scene.wanted, scene.wiki_title), (False, 'Asheville'))
        self.assertContains(self.client.get('/whirly/scenes/'), 'Asheville')
        self.assertNotContains(Client().get('/whirly/public/'), 'Asheville')

    def test_an_epk_added_then_made_public(self):
        self.client.post('/whirly/epks/', {'name': 'Bluegrass', 'url': 'https://epk.example/bg', 'meant_for': 'rooms'})
        epk = EPK.objects.get()
        self.assertFalse(epk.public)
        self.assertNotContains(Client().get('/whirly/public/'), 'epk.example')
        self.client.post('/whirly/epks/', {'pk': epk.pk, 'name': 'Bluegrass', 'url': 'https://epk.example/bg',
                                           'public': 'yes'})
        self.assertContains(Client().get('/whirly/public/'), 'https://epk.example/bg')

    def test_an_epk_link_is_a_web_link(self):
        response = self.client.post('/whirly/epks/', {'name': 'Bad', 'url': 'javascript:alert(1)'})
        self.assertContains(response, 'starts with https://')
        self.assertFalse(EPK.objects.exists())
        self.assertContains(self.client.post('/whirly/epks/', {'name': ''}), 'needs a name')
