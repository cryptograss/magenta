"""A task's answer kept off the Mood's stream and shown on /tasks/, with a badge to say it's there (Justin, #ramp,
20 Dec 2026: "journals and Task results to go somewhere else ... with badges and counts to remind us to look")."""

import time
import uuid
from datetime import datetime, timezone
from unittest import mock

from django.core.cache import cache
from django.test import Client, TestCase

from conversations.models import ConversationParticipant, Message, Mood, ThinkingEntity
from conversations.services import mood_view, task_answers, tasks


class TaskAnswersTest(TestCase):

    def setUp(self):
        cache.clear()
        self.system, _ = ConversationParticipant.objects.get_or_create(name='system', defaults={'participant_type': 'system'})
        self.blu = ThinkingEntity.objects.get(name='blu')  # made by migration 0033
        self.justin = ThinkingEntity.objects.create(name='justin', is_biological_human=True)
        self.mood = Mood.objects.create(slug='connectome', title='connectome')

    def task_line(self):
        return Message.objects.create(id=uuid.uuid4(), sender=self.system, mood=self.mood, source_file=tasks.SOURCE,
                                      timestamp=1, content={'type': 'task', 'for': 'blu', 'task': 'Journal',
                                                            'by': 'schedule', 'state': 'started'})

    def said(self, who, text):
        content = text if who.is_biological_human else [{'type': 'text', 'text': text}]
        return Message.objects.create(id=uuid.uuid4(), sender=who, mood=self.mood, timestamp=1, content=content)

    def shown(self):
        return [text for kind, _, text in mood_view.timeline(self.mood) if kind == 'turn']

    def test_a_tasks_answer_leaves_the_stream_and_its_line_says_where(self):
        line = self.task_line()
        began = time.time() - 5
        mood_view.set_running('connectome', 'blu', began, tasks=[str(line.id)])
        self.said(self.blu, 'Journal written: three new connections.')
        self.assertEqual(self.shown(), [])  # still running: already left out
        mood_view.set_running('connectome', 'blu', None)
        line.refresh_from_db()
        self.assertEqual(line.content['answered']['agent'], 'blu')
        self.assertIn('/tasks/', tasks.line(line.content))
        self.said(self.justin, 'nice')
        self.assertEqual(self.shown(), ['nice'])
        self.assertEqual([s['text'] for s in task_answers.said(line)], ['Journal written: three new connections.'])

    def test_an_ordinary_turn_stays(self):
        mood_view.set_running('connectome', 'blu', time.time() - 5)
        self.said(self.blu, 'Answering Justin.')
        mood_view.set_running('connectome', 'blu', None)
        self.assertEqual(self.shown(), ['Answering Justin.'])

    def test_only_that_agents_words_in_that_window(self):
        line = self.task_line()
        line.content = {**line.content, 'answered': {'agent': 'blu', 'from': time.time() - 600, 'to': time.time() - 300}}
        line.save()
        old = self.said(self.blu, 'Before the task.')
        Message.objects.filter(pk=old.pk).update(created_at=datetime.fromtimestamp(time.time() - 900, timezone.utc))
        inside = self.said(self.blu, 'The journal.')
        Message.objects.filter(pk=inside.pk).update(created_at=datetime.fromtimestamp(time.time() - 400, timezone.utc))
        self.said(self.blu, 'After it.')
        self.assertEqual(self.shown(), ['Before the task.', 'After it.'])

    def test_a_task_line_for_another_agent_is_not_stamped(self):
        line = self.task_line()
        self.assertEqual(task_answers.stamp('connectome', 're', 0, 1, [str(line.id)]), [])

    def test_the_badge_counts_answers_since_the_last_look(self):
        line = self.task_line()
        now = time.time()
        task_answers.stamp('connectome', 'blu', now - 60, now - 30, [str(line.id)])
        cache.delete(task_answers.SEEN_KEY)
        since = datetime.fromtimestamp(now - 86400, timezone.utc).isoformat()
        with mock.patch('conversations.services.tiding_links.badges', return_value={'tidings': 0, 'comments': 0}):
            got = Client().get('/api/tidings/badges/', {'since': since, 'tasks_since': now - 3600}).json()
            self.assertEqual(got['tasks'], 1)
            cache.delete(task_answers.SEEN_KEY)
            got = Client().get('/api/tidings/badges/', {'since': since, 'tasks_since': now}).json()
            self.assertEqual(got['tasks'], 0)
            self.assertNotIn('tasks', Client().get('/api/tidings/badges/', {'since': since}).json())

    def test_the_tasks_page_shows_what_it_answered(self):
        line = self.task_line()
        mood_view.set_running('connectome', 'blu', time.time() - 5, tasks=[str(line.id)])
        self.said(self.blu, 'Journal written.')
        mood_view.set_running('connectome', 'blu', None)
        with mock.patch.object(tasks, 'listed', return_value=[]):
            board = tasks.board()
        [run] = [r for r in board['recent'] if r['id'] == str(line.id)]
        self.assertEqual([s['text'] for s in run['said']], ['Journal written.'])
