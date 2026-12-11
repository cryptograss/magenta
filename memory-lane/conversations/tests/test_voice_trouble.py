"""Voice mode's failures wake magent where they happened, once in a few minutes; and the voice log reads them
(Justin, #ramp, 11 Dec 2026, driving)."""

import json
from datetime import timedelta
from unittest import mock

from django.test import TestCase
from django.utils import timezone

from conversations.models import Message, Mood, ThinkingEntity
from conversations.services import mood_auth, voice_trouble


class TroubleTest(TestCase):

    def setUp(self):
        from django.core.cache import cache
        cache.clear()
        self.justin = ThinkingEntity.objects.get_or_create(name='justin', defaults={'is_biological_human': True})[0]
        ThinkingEntity.objects.get_or_create(name='magent', defaults={'is_biological_human': False})
        ThinkingEntity.objects.get_or_create(name='re', defaults={'is_biological_human': False})
        self.ramp = Mood.objects.create(slug='ramp', title='ramp')
        _, token = mood_auth.enrol_device(self.justin, 'phone', tier='key')
        self.client.cookies[mood_auth.COOKIE] = token

    def tell(self, error='The microphone: it didn\'t open in 8 seconds.', **more):
        body = {'mood': 'ramp', 'message': '', 'clip': 'trouble', 'outcome': 'failed', 'error': error,
                'doing': 'reading everywhere; 2 queued; opening the microphone; in #ramp', 'button': 'memo',
                'at': '2026-12-11T20:41:07.000Z', **more}
        return self.client.post('/api/voice/heard/', json.dumps(body), content_type='application/json')

    def mentions(self, name='magent'):
        return self.client.get(f'/api/mentions/{name}/').json()['mentions']

    def test_a_failure_wakes_magent_with_what_and_when(self):
        self.assertEqual(self.tell().json(), {'kept': True, 'woke': 'magent'})
        found = self.mentions()
        self.assertEqual(len(found), 1)
        turn = found[0]['turn']
        self.assertEqual((found[0]['mood'], turn['via'], turn['sender'], turn['full_tools']), ('ramp', 'trouble', 'justin', True))
        self.assertIn("reported a failure at 20:41:07Z, pressing memo: The microphone didn't work: it didn't open in 8 seconds.", turn['text'])
        self.assertIn('What the app was doing: reading everywhere; 2 queued; opening the microphone', turn['text'])
        self.assertIn('"There was a failure at 20:41:07Z when you pressed memo. Here\'s what I found."', turn['text'])
        self.assertEqual(self.mentions('re'), [])  # magent's to look into

    def test_with_nothing_pressed_it_opens_with_what_was_being_read(self):
        # 22:14Z: "Read aloud: Failed to fetch", a piece that didn't come, with nothing pressed.
        self.tell(error='Read aloud: Failed to fetch', button='',
                  doing='reading everywhere; reading magent in #ramp; 2 queued; in #ramp')
        text = self.mentions()[0]['turn']['text']
        self.assertIn('reported a failure at 20:41:07Z, with nothing pressed:', text)
        self.assertIn('"There was a failure at 20:41:07Z while reading magent in #ramp. Here\'s what I found."', text)

    def test_once_in_a_few_minutes(self):
        self.tell()
        self.assertEqual(self.tell(error='Send: it failed').json(), {'kept': True})
        self.assertEqual(len(self.mentions()), 1)
        Message.objects.filter(content__type='trouble').update(created_at=timezone.now() - timedelta(minutes=6))
        self.assertEqual(self.tell().json()['woke'], 'magent')

    def test_a_wiki_sign_in_wakes_it_look_only(self):
        _, token = mood_auth.enrol_device(self.justin, 'tablet', tier='wiki')
        self.client.cookies[mood_auth.COOKIE] = token
        self.tell()
        self.assertFalse(self.mentions()[0]['turn']['full_tools'])

    def test_heard_rows_keep_the_wait_and_what_was_doing(self):
        self.client.post('/api/voice/heard/', json.dumps({'mood': 'ramp', 'message': 'x', 'clip': 'intro', 'outcome': 'ended',
                                                          'waited': 4.2}), content_type='application/json')
        row = Message.objects.filter(content__type='heard').get()
        self.assertEqual(row.content['waited'], 4.2)
        self.assertEqual(self.mentions(), [])

    def test_the_voice_log(self):
        from conversations.mcp.tools import voice_log_text
        self.tell()
        log = voice_log_text(who='justin')
        self.assertIn('2 voice rows, oldest first:', log)
        self.assertIn('#ramp heard justin', log)
        self.assertIn('clip=trouble outcome=failed', log)
        self.assertIn('#ramp trouble justin what=The microphone', log)
        self.assertEqual(voice_log_text(who='justin', kinds='trouble').count('\n'), 1)
        self.assertEqual(voice_log_text(who='skyler'), 'No voice rows there.')


class WakeSaysTroubleTest(TestCase):

    def test_the_wake_says_nobody_typed_it(self):
        import tempfile
        from pathlib import Path
        from poller.mood_poller import MoodPoller
        from conversations.tests.test_mood_poller import T0, FakeAPI, FakeWaker, mention, turn
        owed = dict(turn('t1', 'justin', 100, '@magent: voice mode reported a failure'), via='trouble', is_human=False, full_tools=True)

        class API(FakeAPI):
            def recent(inner, slug, limit=40):
                return {'turns': [owed]}
        api = API([mention('m26', owed)], sessions={'m26': ['s-local']})
        state = Path(tempfile.mkdtemp()) / 'state.json'
        state.write_text(json.dumps({'since': (T0 - timedelta(hours=1)).isoformat(), 'handled': [], 'wakes': []}))
        waker = FakeWaker()
        poller = MoodPoller(api, waker, state_path=state, now=lambda: T0 + timedelta(minutes=101), consider=False)
        poller.settings = {'m26': {}}
        poller.poll_once()
        self.assertIn('voice mode reported a failure here; nobody typed this', waker.woken[0][1])


class TookTest(TestCase):

    def test_spoken_rows_say_how_long_eleven_took(self):
        from conversations.services import voice
        mood = Mood.objects.create(slug='ramp', title='ramp')

        class Answer:
            status_code = 200
            content = b'ID3' + b'\0' * 16000
            headers = {}

        class HTTP:
            def post(self, *a, **k):
                return Answer()
        with mock.patch('conversations.services.media.store', lambda data, audio=True: mock.Mock(sha256='a' * 64, url='/u')), \
                mock.patch.object(voice, 'check_budget', lambda usd: None), \
                mock.patch.object(voice, '_headers', lambda: {}):
            voice._make(mood, 'justin', 'k', 'v', {'text': 'hi'}, 'hi', HTTP(), {})
        row = Message.objects.get(content__type='spoken')
        self.assertIn('took', row.content)
