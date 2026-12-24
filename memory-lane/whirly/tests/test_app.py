"""Whirly as an app of its own (whirly/app.py; Justin, #interfaces, 24 Dec 2026)."""

import re
from unittest import mock
from urllib.parse import parse_qs, urlsplit

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client, override_settings

from conversations.models import Device, ThinkingEntity
from conversations.services import mood_auth
from whirly import app
from whirly.models import Intake, PressRelease
from whirly.tests.test_card import KEY, photo
from whirly.tests.test_front import FOUND, Base, model

HOST = 'whirly.example.org'
MAGENTA = 'magenta.example.org'


@override_settings(WHIRLY_APP_HOST=HOST, MAGENTA_URL=f'https://{MAGENTA}', ALLOWED_HOSTS=[HOST, MAGENTA, 'testserver'])
class AppBase(Base):

    def setUp(self):
        super().setUp()
        # One browser, two hostnames, and a cookie jar for each, as a browser keeps them.
        self.phone, self.magenta = Client(headers={'host': HOST}), self.client
        self.magenta.defaults['HTTP_HOST'] = MAGENTA

    def asked(self, path='/whirly/'):
        """The phone, signed out, asks for a page: where at magenta it's sent."""
        r = self.phone.get(path)
        self.assertEqual(r.status_code, 302)
        to = urlsplit(r['Location'])
        self.assertEqual((to.netloc, to.path), (MAGENTA, '/whirly/app/hand/'))
        return f'{to.path}?{to.query}'

    def word(self, at, client=None):
        page = (client or self.magenta).get(at)
        self.assertEqual(page.status_code, 200)
        self.assertIn(f'action="https://{HOST}/whirly/app/enter/"', page.content.decode())
        return re.search(r'name="word" value="([^"]+)"', page.content.decode())[1]

    def sign_in(self, path='/whirly/'):
        at = self.asked(path)
        return self.phone.post('/whirly/app/enter/', {'word': self.word(at), 'next': parse_qs(urlsplit(at).query)['next'][0]})


class SigningInTest(AppBase):

    def test_by_way_of_magenta_and_back_to_the_page_asked_for(self):
        r = self.sign_in('/whirly/contacts/?tag=festival')
        self.assertRedirects(r, '/whirly/contacts/?tag=festival', fetch_redirect_response=False)
        self.assertEqual(self.phone.get('/whirly/').status_code, 200)
        made = Device.objects.order_by('-created_at').first()
        self.assertEqual((made.entity_id, made.tier, made.label), ('justin', 'key', 'Whirly app (laptop)'))

    def test_a_pickipedia_sign_in_stays_one(self):
        Device.objects.update(tier='wiki')
        self.sign_in()
        self.assertEqual(set(Device.objects.values_list('tier', flat=True)), {'wiki'})

    def test_the_word_is_good_once_and_only_in_the_browser_that_asked(self):
        word = self.word(self.asked())
        other = Client(headers={'host': HOST})
        self.assertEqual(other.post('/whirly/app/enter/', {'word': word}).status_code, 400)
        state = self.phone.cookies[app.STATE_COOKIE].value
        self.assertEqual(self.phone.post('/whirly/app/enter/', {'word': word}).status_code, 302)
        self.phone.cookies[app.STATE_COOKIE] = state
        self.assertEqual(self.phone.post('/whirly/app/enter/', {'word': word}).status_code, 400)
        self.assertEqual(Device.objects.count(), 2)

    def test_stale_made_up_or_revoked_since_is_refused(self):
        word = self.word(self.asked())
        with mock.patch.object(app, 'GOOD_FOR', -1):
            self.assertEqual(self.phone.post('/whirly/app/enter/', {'word': word}).status_code, 400)
        self.assertEqual(self.phone.post('/whirly/app/enter/', {'word': 'made-up'}).status_code, 400)
        from django.utils import timezone
        Device.objects.update(revoked_at=timezone.now())
        self.assertEqual(self.phone.post('/whirly/app/enter/', {'word': word}).status_code, 400)

    def test_only_for_those_whirly_is_open_to(self):
        at = self.asked()
        out = Client(headers={'host': MAGENTA}).get(at)                                    # signed out there too
        self.assertEqual(out.status_code, 403)
        self.assertIn(f'<a href="https://{HOST}/whirly/">open Whirly', out.content.decode())
        stranger = ThinkingEntity.objects.create(name='stranger', is_biological_human=True)
        client = Client(headers={'host': MAGENTA})
        client.cookies[mood_auth.COOKIE] = mood_auth.enrol_device(stranger, 'x')[1]
        page = client.get(at)
        self.assertEqual(page.status_code, 403)
        self.assertNotIn('name="word"', page.content.decode())

    def test_never_on_to_another_site(self):
        at = self.asked()
        for bad in ('https://elsewhere.example/', '//elsewhere.example/', '/moods/', '/whirly/app/hand/'):
            self.assertEqual(app._next(bad), '/whirly/')
        r = self.phone.post('/whirly/app/enter/', {'word': self.word(at), 'next': '//elsewhere.example/'})
        self.assertEqual(r['Location'], '/whirly/')


class OwnHostTest(AppBase):

    def test_only_whirly_is_there(self):
        self.assertEqual(self.phone.get('/')['Location'], '/whirly/')
        self.assertEqual(self.phone.get('/moods/general/?x=1')['Location'], f'https://{MAGENTA}/moods/general/?x=1')
        self.assertEqual(self.phone.post('/api/moods/general/say/').status_code, 404)

    def test_the_manifest_the_worker_and_the_icons(self):
        body = self.phone.get('/whirly/manifest.webmanifest').json()
        self.assertEqual((body['id'], body['scope'], body['share_target']['action']), ('/whirly/', '/whirly/', '/whirly/share/'))
        for i in body['icons']:
            self.assertEqual(self.phone.get(i['src'])['Content-Type'], 'image/png')
        self.assertIn("'/whirly/share/'", self.phone.get('/whirly/sw.js').content.decode())
        self.assertEqual(self.phone.post('/whirly/share/', {'text': 'x'})['Location'], '/whirly/?shared=lost')
        self.sign_in()
        page = self.phone.get('/whirly/').content.decode()
        self.assertIn('rel="manifest"', page)
        self.assertNotIn('Whirly is an app too', page)
        self.assertNotIn('class="getapp"', page)
        for path in ('/whirly/calendar/', '/whirly/contacts/'):      # installable from any of its pages
            self.assertEqual(self.phone.get(path).content.decode().count('rel="manifest"'), 1)

    def test_magenta_points_to_it_and_has_none_of_it(self):
        page = self.magenta.get('/whirly/').content.decode()
        self.assertIn(f'<p class="getapp"><a href="https://{HOST}/whirly/">', page)
        self.assertNotIn('rel="manifest"', self.magenta.get('/whirly/calendar/').content.decode())
        self.assertNotIn('rel="manifest"', page)
        self.assertEqual(self.magenta.get('/whirly/manifest.webmanifest').status_code, 404)

    def test_without_a_hostname_there_is_no_app(self):
        with override_settings(WHIRLY_APP_HOST=''):
            page = self.magenta.get('/whirly/').content.decode()
            self.assertNotIn('Whirly is an app too', page)
            self.assertNotIn('class="getapp"', page)
            self.assertEqual(self.magenta.get('/whirly/app/hand/?state=' + 'a' * 32).status_code, 404)

    def test_a_press_releases_address_is_magentas_from_either(self):
        release = PressRelease.objects.create(title='Sample', body='Words.', token='t' * 24)
        self.sign_in()
        self.assertIn(f'https://{MAGENTA}/whirly/pr/{release.token}/',
                      self.phone.get(f'/whirly/press/{release.pk}/').content.decode())


class SharedTest(AppBase):

    def test_one_sent_twice_is_read_once(self):
        self.sign_in()
        said = {'pasted': 'Sam Sample, sam@samplefest.example', 'how': 'private', 'shared': 'a1b2c3d4-e5f6'}
        with mock.patch.dict('os.environ', KEY), model(FOUND) as client:
            first, again = self.phone.post('/whirly/', said), self.phone.post('/whirly/', said)
            self.assertEqual(client.return_value.messages.create.call_count, 1)
            self.assertEqual(first['Location'], again['Location'])
            for _ in range(2):
                self.phone.post('/whirly/', {'pasted': '', 'how': 'private', 'shared': 'a1b2c3d4-0000',
                                             'card': SimpleUploadedFile('c.jpg', photo(), content_type='image/jpeg')})
        self.assertEqual(Intake.objects.count(), 2)

    def test_a_link_read_in_private_can_be_opened_in_public_by_a_press(self):
        self.sign_in()
        link = Intake.objects.create(text='Sample Hall\nhttps://samplehall.example/', by='justin')
        self.assertIn('open the link', self.phone.get(f'/whirly/read/{link.pk}/').content.decode())
        for item in (Intake.objects.create(text='no link', by='justin'),
                     Intake.objects.create(text='https://samplehall.example/', by='justin', public=True)):
            self.assertNotIn('open the link', self.phone.get(f'/whirly/read/{item.pk}/').content.decode())
