"""Voice mode's pills (Justin, #ramp, 11 Dec 2026): an emergent pinned wakes on everything its presser posts in
that Mood, no @ said; and a turn at work says whether it has its tools or only looks."""

import json
import tempfile
from datetime import timedelta
from pathlib import Path
from unittest import mock

from django.test import TestCase
from django.utils import timezone

from conversations.models import Message, Mood, ThinkingEntity, WakePin
from conversations.services import mood_auth, wake_pins
from conversations.tests.test_mood_poller import T0, FakeAPI, FakeWaker, mention, turn


class PinsTest(TestCase):

    def setUp(self):
        from django.core.cache import cache
        cache.clear()
        self.justin = ThinkingEntity.objects.get_or_create(name='justin', defaults={'is_biological_human': True})[0]
        self.skyler = ThinkingEntity.objects.get_or_create(name='skyler', defaults={'is_biological_human': True})[0]
        self.violet = ThinkingEntity.objects.create(name='violet', is_biological_human=False)
        ThinkingEntity.objects.create(name='indigo', is_biological_human=False)
        self.ramp = Mood.objects.create(slug='ramp', title='ramp')
        Mood.objects.create(slug='jams', title='jams')
        _, token = mood_auth.enrol_device(self.justin, 'phone', tier='key')
        self.client.cookies[mood_auth.COOKIE] = token

    def say(self, text, mood='ramp'):
        r = self.client.post(f'/api/moods/{mood}/say/', json.dumps({'text': text}), content_type='application/json')
        self.assertEqual(r.status_code, 201)
        return r.json()['id']

    def press(self, emergent, on, mood='ramp'):
        return self.client.post(f'/api/moods/{mood}/pins/', json.dumps({'emergent': emergent, 'on': on}),
                                content_type='application/json')

    def mentions(self, name='violet'):
        return self.client.get(f'/api/mentions/{name}/').json()['mentions']

    def test_pressed_everything_said_there_wakes_it(self):
        self.say('before it was pinned')
        self.assertEqual(self.press('violet', True).json(), {'pinned': ['violet']})
        said = self.say('Matt Violet, can you look at the ramp?')  # a memo's words, the @ misheard
        self.say('elsewhere', mood='jams')
        found = self.mentions()
        self.assertEqual([m['turn']['id'] for m in found], [said])
        self.assertTrue(found[0]['turn']['summoned'])
        self.assertEqual(found[0]['turn']['sender'], 'justin')
        self.assertEqual(self.mentions('indigo'), [])  # only the one pinned

    def test_unpinned_it_stops_and_what_came_while_pinned_stays(self):
        self.press('violet', True)
        while_on = self.say('one')
        self.assertEqual(self.press('violet', False).json(), {'pinned': []})
        self.say('two')
        self.assertEqual([m['turn']['id'] for m in self.mentions()], [while_on])

    def test_an_at_mention_is_a_mention_as_ever(self):
        self.press('violet', True)
        said = self.say('@violet look')
        found = self.mentions()
        self.assertEqual([m['turn']['id'] for m in found], [said])
        self.assertNotIn('summoned', found[0]['turn'])

    def test_only_its_presser_wakes_it(self):
        self.press('violet', True)
        Message.objects.create(id=__import__('uuid').uuid4(), sender=self.skyler, mood=self.ramp, content='hi',
                               timestamp=0, source_file='mood-web')
        self.assertEqual(self.mentions(), [])

    def test_a_day_at_most(self):
        self.press('violet', True)
        later = timezone.now() + wake_pins.PINNED_FOR + timedelta(minutes=1)
        self.assertEqual(wake_pins.pinned('justin', 'ramp', now=later), [])
        pins = wake_pins.Pins('violet')
        self.assertFalse(pins.at('justin', 'ramp', later))
        self.assertTrue(pins.at('justin', 'ramp', timezone.now()))

    def test_refused(self):
        self.assertEqual(self.press('justin', True).status_code, 404)  # a person isn't pinned
        self.client.cookies.clear()
        self.assertEqual(self.press('violet', True).status_code, 401)
        self.assertEqual(WakePin.objects.count(), 0)


class WakeSaysPinnedTest(TestCase):

    def test_the_wake_says_why_no_at_was_needed(self):
        from poller.mood_poller import MoodPoller
        owed = dict(turn('ask', 'justin', 100, 'can you look at the ramp'), via='web', summoned=True)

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
        self.assertIn('justin pinned you in voice mode here, so everything they post here wakes you, @ or not.',
                      waker.woken[0][1])


class ThinkingSaysItsKitTest(TestCase):

    def test_with_tools_or_look_only(self):
        from conversations.services import voice
        said = []
        mood = mock.Mock(slug='ramp')
        with mock.patch.object(voice, '_spoken', lambda mood, by, vid, body, script, http, **kw: said.append(script) or 'u'), \
                mock.patch.object(voice, 'voice_of', lambda *a, **k: 'v'):
            voice.narrate_thinking(mood, 'magent', 'justin', tools='full')
            voice.narrate_thinking(mood, 'magent', 'justin', tools='look')
            voice.narrate_thinking(mood, 'magent', 'justin')
            voice.narrate_thinking(mood, 'magent', 'justin', still=(4, 2), tools='look')
        self.assertEqual(said, ['Magent is thinking, with tools.', 'Magent is thinking, look-only.', 'Magent is thinking.',
                                'Magent is still thinking, look-only: 4 blocks in, 2 steps so far.'])
