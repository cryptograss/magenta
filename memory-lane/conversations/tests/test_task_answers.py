"""A task's answer kept off the Mood's stream and shown on /tasks/, with a badge to say it's there (Justin, #ramp,
20 Dec 2026: "journals and Task results to go somewhere else ... with badges and counts to remind us to look")."""

import time
import uuid
from datetime import datetime, timezone
from unittest import mock

from django.core.cache import cache
from django.test import Client, TestCase, override_settings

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
                                      timestamp=1, content={'type': 'task', 'for': 'blu', 'task': 'Weekly',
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

    def test_a_link_straight_to_an_answer_shows_it(self):
        # Search finds a task's answer, and the bell tells of one: both opened on "That message is no longer here"
        # (Justin, #connectome, 2 Jan 2027).
        line = self.task_line()
        mood_view.set_running('connectome', 'blu', time.time() - 5, tasks=[str(line.id)])
        said = self.said(self.blu, 'What do you wish you had shown first?')
        self.said(self.blu, 'And one more line.')
        mood_view.set_running('connectome', 'blu', None)
        self.said(self.justin, 'huh?')
        got = Client().get('/api/moods/connectome/turns/', {'from': str(said.id), 'limit': 150}).json()
        self.assertEqual([t['id'] for t in got['turns']][:1], [str(said.id)])
        self.assertEqual(len(got['turns']), 2)  # it, and what the stream has after it; not the answer's other line
        self.assertEqual(self.shown(), ['huh?'])  # the stream still leaves it out

    def test_a_journals_line_says_journals(self):
        answered = {'answered': {'agent': 'blu', 'from': 1, 'to': 2}}
        say = lambda **c: tasks.line({'type': 'task', 'for': 'blu', 'by': 'schedule', 'state': 'started', **c, **answered})
        self.assertIn('/journals/', say(task='Journal'))
        self.assertIn('/tasks/', say(task='Weekly'))
        self.assertIn('/alarms/', say(task='Weekly', by='jenkins'))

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


class RunPagesTest(TestCase):
    """Each task's answer a page on PickiPedia; a journal's isn't, and isn't on /tasks/ (Justin, #ramp, 21 Dec 2026)."""

    def setUp(self):
        cache.clear()
        self.system, _ = ConversationParticipant.objects.get_or_create(name='system', defaults={'participant_type': 'system'})
        self.blu = ThinkingEntity.objects.get(name='blu')
        self.mood = Mood.objects.create(slug='connectome', title='connectome')

    def run_of(self, task, ago=600):
        line = Message.objects.create(id=uuid.uuid4(), sender=self.system, mood=self.mood, source_file=tasks.SOURCE,
                                      timestamp=1, eth_blockheight=26679423,
                                      content={'type': 'task', 'for': 'blu', 'task': task, 'by': 'schedule',
                                               'state': 'started'})
        mood_view.set_running('connectome', 'blu', time.time() - ago - 5, tasks=[str(line.id)])
        said = Message.objects.create(id=uuid.uuid4(), sender=self.blu, mood=self.mood, timestamp=1,
                                      content=[{'type': 'text', 'text': f'{task}: done, see [[Main Page]].'}])
        mood_view.set_running('connectome', 'blu', None, now=time.time() - ago)
        Message.objects.filter(pk=said.pk).update(
            created_at=datetime.fromtimestamp(time.time() - ago - 2, timezone.utc))
        line.refresh_from_db()
        return line

    @override_settings(PICKIPEDIA_TODO_BOT_USER='bot', PICKIPEDIA_TODO_BOT_PASSWORD='pw')
    def test_an_answer_is_written_to_its_run_page_once_its_turn_is_over(self):
        line = self.run_of('Scene calendars')
        journal = self.run_of('Journal')
        fresh = self.run_of('Connections', ago=10)  # its last words may still be coming
        bot = mock.MagicMock()
        bot.login.return_value = True
        bot.write.return_value = 'written'
        with mock.patch('conversations.services.todo_ticks.Bot', return_value=bot):
            done = task_answers.publish_due()
        self.assertEqual(done, [('Cryptograss:Task runs/Blu/Scene calendars/26,679,423', 'written')])
        title, text = bot.write.call_args.args[:2]
        self.assertIn('Scene calendars: done, see [[Main Page]].', text)
        self.assertIn('[[Cryptograss:Emergents/Blu/Tasks/Scene calendars|Scene calendars]]', text)
        line.refresh_from_db()
        self.assertEqual(line.content['page'], title)
        with mock.patch('conversations.services.todo_ticks.Bot', return_value=bot):
            self.assertEqual(task_answers.publish_due(), [])  # once
        for other in (journal, fresh):
            other.refresh_from_db()
            self.assertNotIn('page', other.content)

    def test_the_tasks_page_leaves_journals_out_and_links_run_pages(self):
        line = self.run_of('Scene calendars')
        self.run_of('Journal')
        line.content = {**line.content, 'page': 'Cryptograss:Task runs/Blu/Scene calendars/26,679,423'}
        line.save()
        with mock.patch.object(tasks, 'listed', return_value=[]):
            board = tasks.board()
        self.assertEqual([r['task'] for r in board['recent']], ['Scene calendars'])
        self.assertTrue(board['recent'][0]['page_url'].endswith('/wiki/Cryptograss:Task_runs/Blu/Scene_calendars/26,679,423'))

    def test_journals_show_their_block_with_commas_and_how_long_ago(self):
        from conversations.services import chain_head, journals
        board = {'entries': [{'title': 'Emergent:Blu/Journal/26679000', 'agent': 'blu', 'block': 26679000,
                              'heading': 'A day', 'opening': 'Words.', 'url': 'https://pickipedia.xyz/wiki/x'}],
                 'counts': [], 'error': ''}
        with mock.patch.object(journals, 'board', return_value=board), \
                mock.patch.object(chain_head, 'height_at', return_value=26679423):
            page = Client().get('/journals/?embed=1').content.decode()
        self.assertIn('26,679,000</a> (423 blocks ago)', page)
