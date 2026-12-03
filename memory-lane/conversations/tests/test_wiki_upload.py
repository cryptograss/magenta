"""A picture from a Mood onto PickiPedia: by magenta's wiki bot, for whoever pressed, credited to whoever
shared it, under the license they gave it (Justin, 3 Dec: "magenta bot it is").

Never twice, never over another, never for an agent or a PickiPedia bot, never under another license; and
the file page and its history say who shared it and who sent it up.
"""

import hashlib
import json
import uuid
from unittest import mock

from django.core.cache import cache
from django.test import Client, TestCase, override_settings

from conversations.models import Media, Message, Mood, ThinkingEntity
from conversations.services import media, mood_auth, wiki_upload

PNG = b'\x89PNG\r\n\x1a\n' + b'\x00' * 64
CONSUMER = {'PICKIPEDIA_TODO_BOT_USER': 'DrivingThatTrain@magenta-todo', 'PICKIPEDIA_TODO_BOT_PASSWORD': 'bot-pw'}


class Answer:
    def __init__(self, body, status=200):
        self.body, self.status_code = body, status

    def json(self):
        return self.body


class FakePickiPedia:
    """As much of its action API as the bot's uploading asks: signing in, who an account is, whether it has
    a picture or a name, and the upload."""

    def __init__(self, holding=None, taken=(), upload=None, accounts=('JMyles', 'SkymanJenkins'), bots=()):
        self.holding, self.taken, self.accounts, self.bots = holding or {}, set(taken), set(accounts), set(bots)
        self.headers, self.uploads, self.signed_in = {}, [], 0
        self.answer = upload or (lambda name: {'result': 'Success', 'filename': name.replace(' ', '_')})

    def get(self, url, params=None, timeout=None, headers=None):
        params = params or {}
        if params.get('type') == 'login':
            return Answer({'query': {'tokens': {'logintoken': 'L'}}})
        if params.get('list') == 'users':
            name = params['ususers']
            if name not in self.accounts:
                return Answer({'query': {'users': [{'name': name, 'missing': True}]}})
            return Answer({'query': {'users': [{'name': name, 'groups': ['user', *(['bot'] if name in self.bots else [])]}]}})
        if params.get('list') == 'allimages':
            name = self.holding.get(params['aisha1'])
            return Answer({'query': {'allimages': [{'name': name}] if name else []}})
        if 'titles' in params:
            title = params['titles']
            return Answer({'query': {'pages': {'1' if title in self.taken else '-1':
                                               {'title': title} if title in self.taken else {'title': title, 'missing': ''}}}})
        return Answer({'query': {'tokens': {'csrftoken': 'C'}}})

    def post(self, url, data=None, files=None, timeout=None, headers=None):
        if data.get('action') == 'login':
            self.signed_in += 1
            return Answer({'login': {'result': 'Success'}})
        self.uploads.append({'data': data, 'files': files})
        return Answer({'upload': self.answer(data['filename'])})


@override_settings(**CONSUMER)
class WikiUploadTest(TestCase):

    def setUp(self):
        cache.clear()
        self.justin = ThinkingEntity.objects.create(name='justin', is_biological_human=True)
        self.skyler = ThinkingEntity.objects.create(name='skyler', is_biological_human=True)
        self.mood = Mood.objects.create(slug='general', title='general')
        self.picture = media.store(PNG, added_by=self.justin)
        self.message = Message.objects.create(id=uuid.uuid4(), sender=self.justin, mood=self.mood, timestamp=1,
                                              content=f'look ![image]({self.picture.url})', source_file='mood-web')
        names = mock.patch('conversations.services.wiki_auth.names',
                           return_value={'justin': 'JMyles', 'skyler': 'SkymanJenkins'})
        names.start()
        self.addCleanup(names.stop)

    def send(self, wiki, by=None, name='Hillberry jam', license='cc-by-sa-4.0'):
        device, _ = mood_auth.enrol_device(by or self.justin, 'phone')
        return wiki_upload.send(self.picture, name, 'Saturday night, the porch', license, device, self.mood,
                                self.message.id, http=wiki)

    def test_it_goes_up_at_once_for_them_under_their_license_and_the_mood_says_so(self):
        wiki = FakePickiPedia()
        done = self.send(wiki, license='cc0')
        self.assertEqual((done['file'], done['new']), ('Hillberry jam.png', True))
        self.assertEqual(wiki.signed_in, 1)  # as the bot: no PickiPedia round trip
        self.assertEqual(Media.objects.get(pk=self.picture.pk).license, 'cc0')
        sent = wiki.uploads[0]
        self.assertEqual((sent['data']['filename'], sent['files']['file'][2]), ('Hillberry jam.png', 'image/png'))
        self.assertIn('[[User:JMyles]]', sent['data']['comment'])  # the file's history says for whom
        text = sent['data']['text']
        self.assertIn('Saturday night, the porch', text)
        self.assertIn(f'https://magenta.cryptograss.live/moods/general/#m-{self.message.id}', text)
        self.assertIn('Author: [[User:JMyles|JMyles]], who shared it in magenta.', text)
        self.assertIn('Put on PickiPedia from magenta by [[User:JMyles|JMyles]].', text)
        self.assertIn('CC0', text)
        self.assertIn('[[Category:From magenta]]', text)
        events = Client().get('/api/moods/general/turns/').json()['events']
        event = next(e for e in events if e['type'] == 'wiki-upload')
        self.assertEqual((event['by'], event['file'], event['sha'], event['already'], event['as']),
                         ('justin', 'Hillberry jam.png', self.picture.sha256, None, 'JMyles'))
        self.assertEqual(event['page'], 'https://pickipedia.xyz/wiki/File:Hillberry_jam.png')

    def test_anyone_may_put_someones_picture_up_credited_to_them_under_their_license(self):
        wiki = FakePickiPedia()
        self.send(wiki, by=self.skyler, license='cc0')  # not skyler's to change
        self.assertEqual(Media.objects.get(pk=self.picture.pk).license, 'cc-by-sa-4.0')
        text = wiki.uploads[0]['data']['text']
        self.assertIn('Author: [[User:JMyles|JMyles]], who shared it in magenta.', text)
        self.assertIn('Put on PickiPedia from magenta by [[User:SkymanJenkins|SkymanJenkins]].', text)
        self.assertIn('CC BY-SA 4.0', text)
        self.assertNotIn('CC0', text)
        event = next(e for e in Client().get('/api/moods/general/turns/').json()['events'] if e['type'] == 'wiki-upload')
        self.assertEqual((event['by'], event['author']), ('skyler', 'justin'))

    def test_not_a_picture_an_agent_brought_in_nor_sent_up_by_one(self):
        magent = ThinkingEntity.objects.create(name='magent', is_biological_human=False)
        with self.assertRaises(wiki_upload.UploadError) as caught:
            self.send(FakePickiPedia(), by=magent)
        self.assertEqual(caught.exception.status, 403)
        Media.objects.filter(pk=self.picture.pk).update(added_by=magent)
        self.picture.refresh_from_db()
        with self.assertRaises(wiki_upload.UploadError) as caught:
            self.send(FakePickiPedia())
        self.assertEqual(caught.exception.status, 403)

    def test_only_for_a_person_on_pickipedia(self):
        for wiki, why in ((FakePickiPedia(bots={'JMyles'}), 'bot account'), (FakePickiPedia(accounts=()), 'no account')):
            with self.assertRaises(wiki_upload.UploadError) as caught:
                self.send(wiki)
            self.assertEqual(caught.exception.status, 403)
            self.assertIn(why, str(caught.exception))
            self.assertEqual(wiki.uploads, [])
        stranger = ThinkingEntity.objects.create(name='stranger', is_biological_human=True)
        with self.assertRaises(wiki_upload.UploadError) as caught:  # no PickiPedia name known for them
            self.send(FakePickiPedia(), by=stranger)
        self.assertIn('PickiPedia name', str(caught.exception))

    def test_never_twice(self):
        wiki = FakePickiPedia()
        self.send(wiki)
        again = self.send(wiki, name='Another name')
        self.assertEqual((again['file'], again['new'], len(wiki.uploads)), ('Hillberry jam.png', False, 1))

    def test_the_very_same_picture_on_the_wiki_already_is_that_one(self):
        wiki = FakePickiPedia(holding={hashlib.sha1(PNG).hexdigest(): 'Old_jam.png'})
        found = self.send(wiki)
        self.assertEqual((found['file'], found['page'], found['new']),
                         ('Old jam.png', 'https://pickipedia.xyz/wiki/File:Old_jam.png', False))
        self.assertEqual(wiki.uploads, [])
        self.assertTrue(Message.objects.get(source_file='wiki-upload').content['already'])

    def test_a_taken_name_is_refused_and_never_overwritten(self):
        with self.assertRaises(wiki_upload.UploadError) as caught:
            self.send(FakePickiPedia(taken={'File:Hillberry jam.png'}))
        self.assertEqual(caught.exception.status, 409)
        wiki = FakePickiPedia(upload=lambda name: {'result': 'Warning', 'warnings': {'exists': name}})
        with self.assertRaises(wiki_upload.UploadError) as caught:  # taken between asking and sending
            self.send(wiki)
        self.assertEqual(caught.exception.status, 409)
        self.assertFalse(Message.objects.filter(source_file='wiki-upload').exists())

    def test_two_licenses_only(self):
        with self.assertRaises(wiki_upload.UploadError):
            self.send(FakePickiPedia(), license='cc-by-4.0')

    def test_a_name_pickipedia_will_take(self):
        self.assertEqual(wiki_upload.file_name('  jam: [Saturday] / porch.JPG ', 'image/jpeg'), 'Jam Saturday porch.jpg')
        with self.assertRaises(wiki_upload.UploadError):
            wiki_upload.file_name('', 'image/png')
        with self.assertRaises(wiki_upload.UploadError):
            wiki_upload.file_name('memo', 'audio/webm')


@override_settings(**CONSUMER)
class EndpointsTest(TestCase):

    def setUp(self):
        cache.clear()
        self.skyler = ThinkingEntity.objects.create(name='skyler', is_biological_human=True)
        self.justin = ThinkingEntity.objects.create(name='justin', is_biological_human=True)
        Mood.objects.create(slug='general', title='general')
        self.picture = media.store(PNG, added_by=self.skyler)
        names = mock.patch('conversations.services.wiki_auth.names', return_value={'skyler': 'SkymanJenkins'})
        names.start()
        self.addCleanup(names.stop)

    def client_for(self, who, tier, label='phone'):
        _, token = mood_auth.enrol_device(who, label, tier=tier)
        client = Client()
        client.cookies[mood_auth.COOKIE] = token
        return client

    def ask(self, client):
        return client.post(f'/api/media/{self.picture.sha256}/pickipedia/', json.dumps(
            {'mood': 'general', 'message': str(uuid.uuid4()), 'name': 'Jam', 'description': ''}),
            content_type='application/json')

    def test_a_wiki_sign_in_puts_its_own_picture_up_at_once(self):
        wiki = FakePickiPedia()
        client = self.client_for(self.skyler, 'wiki')
        with mock.patch('requests.Session', lambda: wiki):
            asked = self.ask(client)
        self.assertEqual(asked.status_code, 200)
        self.assertEqual(asked.json(), {'file': 'Jam.png', 'page': 'https://pickipedia.xyz/wiki/File:Jam.png', 'new': True})
        self.assertIn('[[User:SkymanJenkins]]', wiki.uploads[0]['data']['comment'])
        self.assertTrue(Message.objects.filter(source_file='wiki-upload', content__by='skyler').exists())

    def test_signed_out_or_not_set_up(self):
        wiki = FakePickiPedia()
        with mock.patch('requests.Session', lambda: wiki):
            self.assertEqual(self.ask(Client()).status_code, 401)
            # justin, by a PickiPedia sign-in of his own: skyler's picture, which anyone may put up.
            justin = self.client_for(self.justin, 'wiki', 'PickiPedia sign-in (JMyles, Firefox on Linux)')
            self.assertEqual(self.ask(justin).status_code, 200)
            with override_settings(PICKIPEDIA_TODO_BOT_PASSWORD=''):
                self.assertEqual(self.ask(justin).status_code, 503)

    def test_a_pictures_license_is_its_sharers_to_choose(self):
        skyler, justin = self.client_for(self.skyler, 'wiki'), self.client_for(self.justin, 'key')
        url = f'/api/media/{self.picture.sha256}/license/'
        self.assertEqual(Client().get(url).json(), {'license': 'cc-by-sa-4.0', 'mine': False})
        set_to = lambda client, license: client.post(url, json.dumps({'license': license}), content_type='application/json')
        self.assertEqual(set_to(justin, 'cc0').status_code, 403)
        self.assertEqual(set_to(skyler, 'cc-by-4.0').status_code, 400)
        self.assertEqual(set_to(skyler, 'cc0').json(), {'license': 'cc0', 'mine': True})
        self.assertEqual(Media.objects.get(pk=self.picture.pk).license, 'cc0')

    def test_attaching_one_says_its_license(self):
        client = self.client_for(self.justin, 'key')
        said = client.post('/api/moods/general/media/', PNG + b'\x01', content_type='application/octet-stream').json()
        self.assertEqual((said['license'], said['mine']), ('cc-by-sa-4.0', True))
        again = client.post('/api/moods/general/media/', PNG, content_type='application/octet-stream').json()
        self.assertFalse(again['mine'])  # skyler shared these bytes first

    def test_the_page_offers_it_only_when_set_up(self):
        self.assertIn('const wikiUpload = true;', Client().get('/moods/').content.decode())
        with override_settings(PICKIPEDIA_TODO_BOT_PASSWORD=''):
            self.assertIn('const wikiUpload = false;', Client().get('/moods/').content.decode())


