"""A tip on a scene's page wakes blu to read it, once a day per tip (services/scene_tips.py)."""

from datetime import datetime, timedelta, timezone

from django.test import TestCase

from conversations.models import Message, Mood, ThinkingEntity
from conversations.services import scene_tips, tasks

TASK = '{{Emergent task|mood=jams-and-events|cap=3|tools=full}}\nRead these {count} tips: {tips}.'
# The clock's own now: a task line is stamped by the clock (tasks.start), and "a day on" is counted from that. A fixed
# date here passed on the day it was written and failed from the next (20 Dec 2026, on main).
NOW = datetime.now(timezone.utc)


class SceneTipWakeTest(TestCase):

    @classmethod
    def setUpTestData(cls):
        ThinkingEntity.objects.get_or_create(name='blu', defaults={'is_biological_human': False})
        Mood.objects.create(slug='jams-and-events', title='jams-and-events')

    def setUp(self):
        self.pages = {tasks.title('blu', 'Scene tip'): [(90, 'JMyles', TASK)]}
        self.tips = ['Scene tip/1', 'Scene tip/2']

    def run_at(self, now=NOW, pages=None):
        return scene_tips.due(now=now, members=lambda: list(self.tips),
                              get=lambda t: (self.pages if pages is None else pages).get(t, []))

    def test_new_tips_wake_blu_once_in_one_wake(self):
        [(tips, line)] = self.run_at()
        self.assertEqual(tips, ['Scene tip/1', 'Scene tip/2'])
        self.assertEqual((line.mood_slug, line.content['for'], line.content['state'], line.content['tools']),
                         ('jams-and-events', 'blu', 'asked', 'full'))
        self.assertEqual(line.content['text'], 'Read these 2 tips: Scene tip/1, Scene tip/2.')
        self.assertEqual(self.run_at(now=NOW + timedelta(minutes=1)), [])     # told already

    def test_a_new_tip_is_told_alone(self):
        self.run_at()
        self.tips.append('Scene tip/3')
        [(tips, line)] = self.run_at(now=NOW + timedelta(minutes=1))
        self.assertEqual(tips, ['Scene tip/3'])

    def test_a_tip_still_unread_a_day_on_is_told_again(self):
        self.run_at()
        self.assertEqual(self.run_at(now=NOW + timedelta(hours=23)), [])
        [(tips, _)] = self.run_at(now=NOW + timedelta(hours=25))
        self.assertEqual(tips, ['Scene tip/1', 'Scene tip/2'])

    def test_nothing_without_tips_or_a_trusted_page(self):
        self.tips = []
        self.assertEqual(self.run_at(), [])
        self.tips = ['Scene tip/1']
        [(_, why)] = self.run_at(pages={tasks.title('blu', 'Scene tip'): [(91, 'Blu', TASK)]})
        self.assertIn('no revision by a trusted editor', why)
        self.assertFalse(Message.objects.filter(source_file=tasks.SOURCE).exists())
        [(_, line)] = self.run_at()                                            # once it's saved, the tip is told
        self.assertEqual(line.content['state'], 'asked')

    def test_the_wiki_down_starts_nothing(self):
        def down():
            raise OSError('no route')
        [(tips, why)] = scene_tips.due(now=NOW, members=down, get=lambda t: self.pages.get(t, []))
        self.assertEqual(tips, [])
        self.assertIn("couldn't read Category:Scene tips to read", why)

    def test_the_category_is_read_oldest_first(self):
        got = {'query': {'categorymembers': [{'pageid': 9, 'title': 'Scene tip/8'}, {'pageid': 3, 'title': 'Scene tip/1'}]}}
        self.assertEqual(scene_tips.waiting(get=lambda params: got), ['Scene tip/1', 'Scene tip/8'])
