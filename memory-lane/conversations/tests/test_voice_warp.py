"""Voice mode's warp pad (Justin, #ramp, 11 Dec 2026): the narrator says the Mood he's now in; nothing records."""

from unittest import mock

from django.test import TestCase

from conversations.models import Mood, ThinkingEntity
from conversations.services import mood_auth, voice


class WarpTest(TestCase):

    def setUp(self):
        from django.core.cache import cache
        cache.clear()
        justin = ThinkingEntity.objects.get_or_create(name='justin', defaults={'is_biological_human': True})[0]
        Mood.objects.create(slug='ramp', title='ramp')
        _, token = mood_auth.enrol_device(justin, 'phone', tier='key')
        self.client.cookies[mood_auth.COOKIE] = token

    def warp(self, query):
        said = []
        with mock.patch.object(voice, 'enabled', lambda: True), \
                mock.patch.object(voice, '_spoken', lambda mood, by, vid, body, script, http, **kw: said.append(script) or '/u'), \
                mock.patch.object(voice, 'voice_of', lambda *a, **k: 'v'):
            answer = self.client.post(f'/api/voice/warp/?{query}')
        return answer, said

    def test_says_where_he_is_now(self):
        answer, said = self.warp('mood=ramp')
        self.assertEqual((answer.json(), said), ({'url': '/u'}, ['Now in pound ramp.']))
        _, said = self.warp('mood=ramp&already=1')
        self.assertEqual(said, ['Already in pound ramp.'])

    def test_no_such_mood(self):
        self.assertEqual(self.warp('mood=lunch')[0].status_code, 404)

    def test_the_pad_is_there_and_records_nothing(self):
        html = open('conversations/templates/conversations/moods.html').read()
        self.assertIn("warp: ['↪', 'go there'", html)
        warp = html[html.index('async function warp()'):html.index('// Heard over what')]
        self.assertNotIn('memoBtn.click', warp)  # "Let's have Warp, but just Warp."
