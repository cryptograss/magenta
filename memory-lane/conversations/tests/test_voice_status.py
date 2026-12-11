"""Voice mode's status (Justin, #ramp, 11 Dec 2026): who's at work in every Mood, and how long, or nobody."""

from unittest import mock

from django.test import TestCase
from django.utils import timezone

from conversations.models import Mood
from conversations.services import voice_status


class StatusTest(TestCase):

    def say(self, working):
        now = timezone.now()
        with mock.patch.object(voice_status, 'at_work', lambda now=None: working), \
                mock.patch('conversations.services.chain_head.blocks_since', lambda ts, now=None: None):
            return voice_status.script(now)

    def test_nobody(self):
        self.assertEqual(self.say([]), 'No emergents are awake.')

    def test_each_with_its_kit_and_how_long(self):
        ramp, jams = Mood.objects.create(slug='ramp', title='ramp'), Mood.objects.create(slug='interfaces.threads', title='t')
        t = timezone.now().timestamp()
        said = self.say([
            {'mood': ramp, 'emergent': 'violet', 'doing': 'thinking', 'since': t - 120, 'tools': 'full', 'waiting': ''},
            {'mood': jams, 'emergent': 'indigo', 'doing': 'on PickiPedia', 'since': t - 13, 'tools': 'look', 'waiting': ''},
            {'mood': ramp, 'emergent': 'amber', 'doing': 'held', 'since': t - 5, 'tools': '', 'waiting': 'violet'},
        ])
        self.assertEqual(said, '3 emergents are awake. Violet is thinking in pound ramp, with tools: 10 blocks in. '
                               'Indigo is on PickiPedia in pound interfaces dot threads, look-only: 1 block in. '
                               'Amber is waiting for violet in pound ramp.')

    def test_at_work_reads_the_moods(self):
        ramp = Mood.objects.create(slug='ramp', title='ramp')
        from conversations.models import Message, ThinkingEntity
        import uuid
        violet = ThinkingEntity.objects.create(name='violet', is_biological_human=False)
        Message.objects.create(id=uuid.uuid4(), sender=violet, mood=ramp, content='hi', timestamp=0)
        doing = [{'emergent': 'violet', 'doing': 'thinking', 'since': 1.0, 'tools': 'full'},
                 {'emergent': 'indigo', 'doing': 'held', 'since': 2.0, 'why': 'quiet a while'}]
        with mock.patch('conversations.services.mood_view.activities', lambda mood: doing):
            found = voice_status.at_work()
        self.assertEqual([(a['emergent'], a['mood'].slug, a['tools']) for a in found], [('violet', 'ramp', 'full')])

    def test_the_endpoint(self):
        from conversations.models import ThinkingEntity
        from conversations.services import mood_auth, voice
        justin = ThinkingEntity.objects.get_or_create(name='justin', defaults={'is_biological_human': True})[0]
        Mood.objects.create(slug='general', title='general')
        _, token = mood_auth.enrol_device(justin, 'phone', tier='key')
        self.client.cookies[mood_auth.COOKIE] = token
        with mock.patch.object(voice, 'enabled', lambda: True), \
                mock.patch.object(voice, '_spoken', lambda *a, **k: '/moods/media/x.mp3'), \
                mock.patch.object(voice, 'voice_of', lambda *a, **k: 'v'):
            answer = self.client.post('/api/voice/status/?mood=general')
        self.assertEqual(answer.json(), {'url': '/moods/media/x.mp3', 'said': 'No emergents are awake.'})
