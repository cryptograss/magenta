"""The alarms section: each check that went red, with its build, where it's written, what woke whom and what was
found; a red badge in the bar while any is red (Justin, #ramp, 20 Dec 2026: "Somewhere urgent, but with very clear
context and links to docs reminding us what caused the wake")."""

import time
import uuid
from datetime import datetime, timezone
from unittest import mock

from django.core.cache import cache
from django.test import Client, TestCase

from conversations.models import ConversationParticipant, Message, Mood, ThinkingEntity
from conversations.services import alarms, mood_view, tasks


class AlarmsPageTest(TestCase):

    def setUp(self):
        cache.clear()
        self.ops = Mood.objects.create(slug='ops', title='ops')
        self.system, _ = ConversationParticipant.objects.get_or_create(name='system', defaults={'participant_type': 'system'})
        self.magent, _ = ThinkingEntity.objects.get_or_create(name='magent', defaults={'is_biological_human': False})

    def woke(self, alarm):
        line = Message.objects.create(id=uuid.uuid4(), sender=self.system, mood=self.ops, source_file=tasks.SOURCE,
                                      timestamp=1, content={'type': 'task', 'for': 'magent', 'task': 'Jenkins red',
                                                            'by': 'jenkins', 'state': 'started'})
        alarm.content = {**alarm.content, 'woke': str(line.id)}
        alarm.save()
        return line

    def test_a_red_check_is_a_card_with_its_context_and_what_was_found(self):
        red = alarms.record('cron-health', 'hunter disk', 'red', url='https://jenkins/job/cron-health/9/', note='92%')
        line = self.woke(red)
        mood_view.set_running('ops', 'magent', time.time() - 5, tasks=[str(line.id)])
        Message.objects.create(id=uuid.uuid4(), sender=self.magent, mood=self.ops, timestamp=1,
                               content=[{'type': 'text', 'text': 'The rebuild, not a filling disk.'}])
        mood_view.set_running('ops', 'magent', None)
        board = alarms.board()
        [card] = board['red']
        self.assertEqual((card['job'], card['stage'], board['red_count']), ('cron-health', 'hunter disk', 1))
        self.assertTrue(card['source'].endswith('/maybelle/jobs/cron-health.groovy'))
        self.assertIn('Tasks/Jenkins_red', card['task_page'])
        self.assertEqual([s['text'] for s in card['said']], ['The rebuild, not a filling disk.'])
        line.refresh_from_db()
        self.assertIn('/alarms/', tasks.line(line.content))  # the task line says where its answer is
        self.assertEqual([t for k, _, t in mood_view.timeline(self.ops) if k == 'turn'], [])  # not in #ops
        page = Client().get('/alarms/?embed=1').content.decode()
        for words in ('hunter disk', 'cron-health.groovy', 'Jenkins red', 'services/alarms.py', 'The rebuild'):
            self.assertIn(words, page)

    def test_green_again_moves_it_down_and_the_badge_counts_what_is_red(self):
        for stage in ('hunter disk', 'nfs deploy'):
            self.woke(alarms.record('cron-health', stage, 'red'))
        alarms.record('cron-health', 'hunter disk', 'green')
        board = alarms.board()
        self.assertEqual([c['stage'] for c in board['red']], ['nfs deploy'])
        self.assertEqual([c['stage'] for c in board['green']], ['hunter disk'])
        since = datetime.fromtimestamp(time.time() - 86400, timezone.utc).isoformat()
        with mock.patch('conversations.services.tiding_links.badges', return_value={'tidings': 0, 'comments': 0}):
            got = Client().get('/api/tidings/badges/', {'since': since, 'tasks_since': time.time() - 60}).json()
        self.assertEqual(got['alarms'], 1)

    def test_a_person_marks_one_known_and_takes_it_back(self):
        from datetime import timedelta
        from conversations.services import mood_auth
        red = alarms.record('cron-health', 'hunter disk', 'red')
        self.woke(red)
        day = (datetime.now(timezone.utc) + timedelta(days=2)).date().isoformat()

        def say(client, until=day, **more):
            return client.post('/api/alarms/known/', {'id': str(red.id), 'until': until, 'note': 'Sunday', **more},
                               content_type='application/json')

        def signed_in(name, human=True, tier='key'):
            who, _ = ThinkingEntity.objects.get_or_create(name=name, defaults={'is_biological_human': human})
            _, token = mood_auth.enrol_device(who, 'laptop', tier=tier)
            client = Client()
            client.cookies[mood_auth.COOKIE] = token
            return client
        self.assertEqual(say(Client()).status_code, 401)
        self.assertEqual(say(signed_in('skyler', tier='wiki')).status_code, 403)
        self.assertEqual(say(signed_in('magent', human=False)).status_code, 403)
        justin = signed_in('justin')
        for bad in ('soon', '2020-01-01', '2099-01-01'):
            self.assertEqual(say(justin, until=bad).status_code, 400, bad)
        self.assertEqual(say(justin, id='nope').status_code, 404)
        self.assertEqual(alarms.red_count(), 1)
        self.assertEqual(say(justin).status_code, 201)
        self.assertEqual(alarms.red_count(), 0)
        page = Client().get('/alarms/?embed=1').content.decode()
        for words in ('justin says: Sunday', 'Nothing is red that needs a look', 'count it again'):
            self.assertIn(words, page)
        self.assertEqual(say(justin, until='').status_code, 201)
        self.assertEqual(alarms.red_count(), 1)
        self.assertIn('class="know"', Client().get('/alarms/?embed=1').content.decode())

    def test_nothing_red(self):
        self.assertIn('Nothing is red', Client().get('/alarms/?embed=1').content.decode())
