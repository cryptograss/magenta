"""A video sent into a Mood: to delivery-kid from the browser, its ReleaseDraft page made as it starts.

The token is the one delivery-kid checks; the key never leaves this server. The page is made by
magenta's wiki bot, with no PickiPedia round trip (Justin, 1 Dec: fire-and-forget), and the chain
from the person to the page is kept: only for a draft delivery-kid shows to their PickiPedia name,
only if PickiPedia says that name is a person, and naming them as its uploader.
"""

import hashlib
import hmac
import json
import time
from unittest import mock

import yaml
from django.core.cache import cache
from django.test import Client, TestCase, override_settings

from conversations.models import Message, Mood, ThinkingEntity
from conversations.services import delivery_kid, mood_auth

DRAFT = '4377f026-4b91-4b9e-9b89-24166905b7c3'
SETUP = {'PICKIPEDIA_TODO_BOT_USER': 'DrivingThatTrain@magenta-todo', 'PICKIPEDIA_TODO_BOT_PASSWORD': 'bot-pw',
         'DELIVERY_KID_UPLOAD_KEY': 'dk-upload-key', 'DELIVERY_KID_URL': 'https://dk.example/'}
ANALYSED = {'draft_id': DRAFT, 'commit': '6075344a', 'status': 'uploaded', 'files': [{
    'original_filename': 'moos-hallway-water-jam-1.MOV', 'detected_title': 'moos hallway water jam 1',
    'media_type': 'video', 'format': 'MOV', 'duration_seconds': 157.978333, 'width': 1920, 'height': 1080,
    'video_codec': 'hevc', 'audio_codec': 'aac', 'size_bytes': 234668037,
    'creation_time': '2024-08-17T23:35:23.000000Z'}]}


def dk_verify(headers, action='upload'):
    """delivery-kid's own check (pinning-service/app/auth.py: create_upload_token), restated."""
    message = f"{action}:{headers['X-Upload-User']}:{headers['X-Upload-Timestamp']}"
    return hmac.compare_digest(headers['X-Upload-Token'],
                               hmac.new(b'dk-upload-key', message.encode(), hashlib.sha256).hexdigest())


class Answer:
    def __init__(self, body, status=200):
        self.body, self.status_code = body, status

    def json(self):
        return self.body


STUB = {'draft_id': DRAFT, 'commit': '6075344a', 'status': 'awaiting_upload', 'files': []}


class Fakes:
    """PickiPedia's action API as magenta's bot sees it (one page store), and delivery-kid's draft
    endpoint, which shows a draft only to whoever uploaded it."""

    def __init__(self, uploaded_by='JMyles', groups=('user', 'autoconfirmed'), dk=STUB, account='JMyles'):
        self.uploaded_by, self.groups, self.dk, self.account = uploaded_by, list(groups), dk, account
        self.headers, self.edits, self.dk_asked, self.pages, self.blocked = {}, [], [], {}, False

    def get(self, url, params=None, timeout=None, headers=None):
        params = params or {}
        if url.startswith('https://dk.example/draft-content/'):
            self.dk_asked.append(headers)
            if not dk_verify(headers):
                return Answer({'detail': {'error': 'Invalid or expired token'}}, 401)
            if self.dk is None:
                return Answer({'detail': 'Content draft not found'}, 404)
            if headers['X-Upload-User'].lower() != self.uploaded_by.lower():
                return Answer({'detail': 'Not your draft'}, 403)
            return Answer(self.dk)
        if params.get('list') == 'users':
            if params['ususers'].lower() != self.account.lower():
                return Answer({'query': {'users': [{'name': params['ususers'], 'missing': True}]}})
            user = {'name': self.account, 'groups': self.groups, **({'blockid': 7} if self.blocked else {})}
            return Answer({'query': {'users': [user]}})
        if params.get('prop') == 'revisions':
            page = self.pages.get(params['titles'])
            if page is None:
                return Answer({'query': {'pages': [{'title': params['titles'], 'missing': True}]}})
            return Answer({'query': {'pages': [{'revisions': [page]}]}})
        if params.get('type') == 'login':
            return Answer({'query': {'tokens': {'logintoken': 'L'}}})
        return Answer({'query': {'tokens': {'csrftoken': 'C'}}})

    def post(self, url, data=None, files=None, timeout=None, headers=None):
        if data.get('action') == 'login':
            return Answer({'login': {'result': 'Success'}})
        self.edits.append(data)
        title, there = data['title'], self.pages.get(data['title'])
        if data.get('createonly') and there:
            return Answer({'error': {'code': 'articleexists'}})
        if data.get('baserevid') and (not there or there['revid'] != data['baserevid']):
            return Answer({'error': {'code': 'editconflict'}})
        revid = (there or {}).get('revid', 0) + 1
        self.pages[title] = {'revid': revid, 'timestamp': f'2026-12-01T22:{revid:02d}:00Z',
                             'slots': {'main': {'content': data['text']}}}
        return Answer({'edit': {'result': 'Success'}})

    def page(self):
        return yaml.safe_load(self.pages[f'ReleaseDraft:{DRAFT}']['slots']['main']['content'])

    def patched(self):
        stack = __import__('contextlib').ExitStack()
        stack.enter_context(mock.patch('requests.Session', lambda: self))
        stack.enter_context(mock.patch('requests.get', self.get))
        stack.enter_context(mock.patch('requests.post', self.post))
        return stack


@override_settings(**SETUP)
class DeliveryKidTest(TestCase):

    def setUp(self):
        cache.clear()
        self.justin = ThinkingEntity.objects.create(name='justin', is_biological_human=True)
        self.skyler = ThinkingEntity.objects.create(name='skyler', is_biological_human=True)
        self.magent = ThinkingEntity.objects.create(name='magent', is_biological_human=False)
        self.mood = Mood.objects.create(slug='uploads-and-embeds', title='uploads-and-embeds')
        names = mock.patch('conversations.services.wiki_auth.names', return_value={'justin': 'JMyles'})
        names.start()
        self.addCleanup(names.stop)
        no_chain = mock.patch('conversations.services.delivery_kid._block_now', return_value=25300000)
        no_chain.start()
        self.addCleanup(no_chain.stop)

    def client_for(self, who, tier='key', label='phone'):
        _, token = mood_auth.enrol_device(who, label, tier=tier)
        client = Client()
        client.cookies[mood_auth.COOKIE] = token
        return client

    def ticket(self, client):
        return client.post(f'/api/moods/{self.mood.slug}/video/ticket/')

    def draft(self, client, draft=DRAFT, file=None):
        body = {'draft': draft, **({'file': file} if file else {})}
        return client.post(f'/api/moods/{self.mood.slug}/video/draft/', json.dumps(body),
                           content_type='application/json')

    # -- the token -------------------------------------------------------------------------

    def test_the_token_is_the_one_delivery_kid_checks_and_the_key_stays_here(self):
        answer = self.ticket(self.client_for(self.justin))
        self.assertEqual(answer.status_code, 200)
        body = answer.json()
        self.assertEqual(body['url'], 'https://dk.example/draft-content')
        self.assertEqual(body['headers']['X-Upload-User'], 'JMyles')
        self.assertTrue(dk_verify(body['headers']))
        self.assertFalse(dk_verify(body['headers'], action='finalize'), 'an upload token must not finalize')
        self.assertLess(abs(int(body['headers']['X-Upload-Timestamp']) - time.time() * 1000), 5000)
        self.assertNotIn('dk-upload-key', answer.content.decode())

    def test_a_pickipedia_sign_in_uploads_under_its_own_name(self):
        client = self.client_for(self.skyler, 'wiki', 'PickiPedia sign-in (SkymanJenkins, Firefox on Android)')
        self.assertEqual(self.ticket(client).json()['headers']['X-Upload-User'], 'SkymanJenkins')

    def test_no_name_no_sign_in_or_not_set_up_means_no_token(self):
        self.assertEqual(self.ticket(Client()).status_code, 401)
        self.assertEqual(self.ticket(self.client_for(self.skyler)).status_code, 403)  # key device, no mapped name
        with override_settings(DELIVERY_KID_UPLOAD_KEY=''):
            self.assertEqual(self.ticket(self.client_for(self.justin)).status_code, 503)
        with override_settings(PICKIPEDIA_TODO_BOT_PASSWORD=''):  # no bot to write its page
            self.assertEqual(self.ticket(self.client_for(self.justin)).status_code, 503)

    # -- the page --------------------------------------------------------------------------

    def test_the_draft_page_reads_as_the_wikis_own(self):
        text = delivery_kid.draft_yaml(DRAFT, ANALYSED, 'Title: with "quotes" & a colon', 'JMyles', 25300000)
        page = yaml.safe_load(text)
        self.assertEqual(page['draft_id'], DRAFT)
        self.assertEqual(page['type'], 'video')
        self.assertEqual(page['source'], 'magenta')
        self.assertEqual(page['uploader'], 'JMyles')
        self.assertEqual(page['upload_blockheight'], 25300000)
        self.assertIsNone(page['blockheight'])
        self.assertEqual(page['content']['title'], 'Title: with "quotes" & a colon')
        self.assertEqual(page['files'][0]['original_filename'], 'moos-hallway-water-jam-1.MOV')
        self.assertEqual(page['files'][0]['size_bytes'], 234668037)
        self.assertEqual(page['files'][0]['creation_time'], '2024-08-17T23:35:23.000000Z')
        self.assertNotIn('status', page)  # files are in: a plain draft, as the wiki writes it after upload

    def test_made_as_it_starts_then_filled_in_once_its_up(self):
        fakes = Fakes()
        client = self.client_for(self.justin)
        with fakes.patched():
            started = self.draft(client, file={'name': 'IMG_4410.MOV', 'size': 234668037})
        self.assertEqual(started.status_code, 200)
        self.assertEqual(started.json()['did'], 'made')
        self.assertTrue(started.json()['page'].endswith(f'/wiki/ReleaseDraft:{DRAFT}'))
        edit = fakes.edits[0]
        self.assertEqual((edit['title'], edit['createonly'], edit['bot']), (f'ReleaseDraft:{DRAFT}', 1, 1))
        self.assertIn('[[User:JMyles]]', edit['summary'])  # the history says whose it is
        page = fakes.page()
        self.assertEqual(page['status'], 'awaiting_upload')
        self.assertEqual(page['uploader'], 'JMyles')
        self.assertEqual(page['content']['title'], 'IMG_4410')  # the file's name, until someone gives it one
        self.assertEqual(page['files'], [{'original_filename': 'IMG_4410.MOV', 'media_type': 'video',
                                          'format': 'MOV', 'size_bytes': 234668037}])
        self.assertEqual(fakes.dk_asked[0]['X-Upload-User'], 'JMyles')  # asked as its sender: the ownership check
        # The 🎬 line is in the Mood from the start.
        line = Message.objects.get(source_file='release-draft')
        self.assertEqual((line.content['by'], line.content['draft'], line.content['as']), ('justin', DRAFT, 'JMyles'))
        events = self.client.get(f'/api/moods/{self.mood.slug}/turns/').json().get('events', [])
        self.assertTrue(any(e.get('type') == 'release-draft' and e.get('draft') == DRAFT for e in events))

        # Meanwhile someone gives it a venue on the wiki; then it's all up.
        text = fakes.pages[f'ReleaseDraft:{DRAFT}']['slots']['main']['content']
        fakes.pages[f'ReleaseDraft:{DRAFT}'] = {'revid': 5, 'timestamp': 't',
                                                'slots': {'main': {'content': text.replace('venue: ""', 'venue: "The 5 Spot"')}}}
        fakes.dk = {**ANALYSED, 'files': [{**ANALYSED['files'][0], 'original_filename': 'IMG_4410.MOV'}]}
        with fakes.patched():
            done = self.draft(client)
        self.assertEqual(done.json()['did'], 'updated')
        page = fakes.page()
        self.assertNotIn('status', page)
        self.assertEqual(page['content']['venue'], 'The 5 Spot')  # what a person wrote stays
        self.assertEqual(page['content']['title'], 'moos hallway water jam 1')  # delivery-kid's better title
        self.assertEqual(page['files'][0]['duration_seconds'], 157.978333)
        self.assertEqual(page['files'][0]['creation_time'], '2024-08-17T23:35:23.000000Z')
        self.assertEqual(page['uploader'], 'JMyles')
        self.assertEqual(Message.objects.filter(source_file='release-draft').count(), 1)
        # Once it has its files, the bot leaves it be.
        with fakes.patched():
            self.assertEqual(self.draft(client).json()['did'], 'same')
        self.assertEqual(len(fakes.edits), 2)

    def test_a_title_someone_gave_it_stays(self):
        fakes = Fakes()
        client = self.client_for(self.justin)
        with fakes.patched():
            self.draft(client, file={'name': 'IMG_4410.MOV', 'size': 1})
        key = f'ReleaseDraft:{DRAFT}'
        fakes.pages[key]['slots']['main']['content'] = fakes.pages[key]['slots']['main']['content'].replace(
            'title: "IMG_4410"', 'title: "Shady Grove, at the 5 Spot"')
        fakes.dk = ANALYSED
        with fakes.patched():
            self.draft(client)
        self.assertEqual(fakes.page()['content']['title'], 'Shady Grove, at the 5 Spot')

    def test_one_call_after_its_up_makes_the_whole_page(self):
        fakes = Fakes(dk=ANALYSED)  # a delivery-kid with no /init: the page comes after the bytes
        with fakes.patched():
            done = self.draft(self.client_for(self.justin))
        self.assertEqual(done.json()['did'], 'made')
        page = fakes.page()
        self.assertNotIn('status', page)
        self.assertEqual(page['files'][0]['width'], 1920)
        self.assertEqual(page['content']['title'], 'moos hallway water jam 1')

    def test_stopped_while_going_up_says_so_on_its_page(self):
        fakes = Fakes()
        client = self.client_for(self.justin)
        with fakes.patched():
            self.draft(client, file={'name': 'IMG_4410.MOV', 'size': 1})
        fakes.dk = None  # cancelled: delivery-kid deleted it
        with fakes.patched():
            self.assertEqual(self.draft(client).json()['did'], 'updated')
        self.assertIs(fakes.page()['abandoned'], True)

    def test_only_their_own_draft(self):
        # Someone else's draft: delivery-kid won't show it to them, so no page is written.
        fakes = Fakes(uploaded_by='SkymanJenkins')
        with fakes.patched():
            refused = self.draft(self.client_for(self.justin))
        self.assertEqual(refused.status_code, 403)
        self.assertIn("someone else", refused.json()['error'])
        self.assertEqual((fakes.edits, fakes.pages), ([], {}))
        # A page already there for that draft, naming someone else: left alone.
        fakes = Fakes()
        fakes.pages[f'ReleaseDraft:{DRAFT}'] = {'revid': 1, 'timestamp': 't', 'slots': {'main': {
            'content': delivery_kid.draft_yaml(DRAFT, STUB, 'x', 'SkymanJenkins', status='awaiting_upload')}}}
        with fakes.patched():
            self.assertEqual(self.draft(self.client_for(self.justin)).status_code, 403)
        self.assertEqual(fakes.edits, [])
        self.assertFalse(Message.objects.filter(source_file='release-draft').exists())

    def test_not_a_draft_id_or_signed_out(self):
        client = self.client_for(self.justin)
        self.assertEqual(self.draft(client, draft='../../etc/passwd').status_code, 400)
        self.assertEqual(self.draft(Client()).status_code, 401)
        fakes = Fakes(dk=None)
        with fakes.patched():
            self.assertEqual(self.draft(client).status_code, 404)  # nothing on delivery-kid, no page to make
        self.assertEqual(fakes.edits, [])

    def test_people_only(self):
        # An agent's device: no token, no page, whatever name it has.
        with mock.patch('conversations.services.wiki_auth.names', return_value={'justin': 'JMyles', 'magent': 'Magent'}):
            agent = self.client_for(self.magent)
            self.assertEqual(self.ticket(agent).status_code, 403)
            self.assertIn('people', self.ticket(agent).json()['error'])
            self.assertEqual(self.draft(agent).status_code, 403)
        client = self.client_for(self.justin)
        # PickiPedia says the account is a bot's, or blocked, or isn't there: no page, delivery-kid not asked.
        for fakes, said in ((Fakes(groups=('user', 'bot')), 'bot account'), (Fakes(), 'blocked'),
                            (Fakes(account='SomeoneElse'), 'no account')):
            fakes.blocked = said == 'blocked'
            with fakes.patched():
                refused = self.draft(client)
            self.assertEqual(refused.status_code, 403)
            self.assertIn(said, refused.json()['error'])
            self.assertEqual((fakes.edits, fakes.dk_asked), ([], []))

    def test_the_page_says_whether_videos_can_go(self):
        client = self.client_for(self.justin)
        self.assertIn('const dkUpload = true;', client.get(f'/moods/{self.mood.slug}/').content.decode())
        with override_settings(DELIVERY_KID_UPLOAD_KEY=''):
            self.assertIn('const dkUpload = false;', client.get(f'/moods/{self.mood.slug}/').content.decode())


ENCODING = {**ANALYSED, 'status': 'finalizing', 'queue_ahead': 0, 'finalize_log': [
    {'ts': '2026-10-15T17:00:00Z', 'stage': 'queued', 'message': 'Queued', 'progress': 0},
    {'ts': '2026-10-15T17:01:00Z', 'stage': 'transcode', 'message': 'Encoding 720p AV1', 'progress': 42}]}


@override_settings(**SETUP)
class VideoProgressTest(TestCase):
    """The 🎬 line shows how its video is coming along: read-only, asked as its sender, from this Mood only."""

    def setUp(self):
        cache.clear()
        self.mood = Mood.objects.create(slug='uploads-and-embeds', title='uploads-and-embeds')
        delivery_kid._record(self.mood, 'justin', title='MOOS', page='p', draft=DRAFT, **{'as': 'JMyles'})
        self.asked = []

    def dk(self, body, status=200):
        def get(url, params=None, timeout=None, headers=None):
            self.asked.append((url, headers))
            return Answer(body, status)
        return mock.patch('requests.get', get)

    def progress(self, draft=DRAFT, mood='uploads-and-embeds'):
        return Client().get(f'/api/moods/{mood}/video/{draft}/progress/')

    def test_encoding_with_its_stage_and_percent_for_anyone_reading(self):
        with self.dk(ENCODING):
            answer = self.progress()
        self.assertEqual(answer.status_code, 200)
        self.assertEqual(answer.json(), {'status': 'finalizing', 'stage': 'transcode', 'message': 'Encoding 720p AV1',
                                         'progress': 42, 'queue_ahead': 0, 'release': None})
        url, headers = self.asked[0]
        self.assertEqual(url, f'https://dk.example/draft-content/{DRAFT}')
        self.assertEqual(headers['X-Upload-User'], 'JMyles')  # as its sender
        self.assertTrue(dk_verify(headers))  # an upload token: nothing that could finalize

    def test_pinned_links_its_release_page(self):
        with self.dk({'draft_id': DRAFT, 'status': 'finalized', 'final_cid': 'QmZLS8'}):
            answer = self.progress().json()
        self.assertEqual(answer['status'], 'finalized')
        self.assertTrue(answer['release'].endswith('/wiki/Release:QmZLS8'))

    def test_abandoned_is_gone(self):
        with self.dk({'detail': 'Content draft not found'}, 404):
            self.assertEqual(self.progress().json()['status'], 'gone')

    def test_delivery_kid_is_asked_once_however_many_watch(self):
        with self.dk(ENCODING):
            for _ in range(5):
                self.progress()
        self.assertEqual(len(self.asked), 1)

    def test_only_videos_sent_from_this_mood(self):
        Mood.objects.create(slug='elsewhere', title='elsewhere')
        other = 'aaaaaaaa-4b91-4b9e-9b89-24166905b7c3'
        with self.dk(ENCODING):
            self.assertEqual(self.progress(mood='elsewhere').status_code, 404)
            self.assertEqual(self.progress(draft=other).status_code, 404)
            self.assertEqual(self.progress(draft='not-a-draft').status_code, 400)
        self.assertEqual(self.asked, [])

    def test_older_lines_find_their_sender_in_the_names_list(self):
        Message.objects.all().delete()
        delivery_kid._record(self.mood, 'justin', title='MOOS', page='p', draft=DRAFT)
        with mock.patch('conversations.services.wiki_auth.names', return_value={'justin': 'JMyles'}), \
                self.dk(ENCODING):
            self.assertEqual(self.progress().status_code, 200)
        self.assertEqual(self.asked[0][1]['X-Upload-User'], 'JMyles')
