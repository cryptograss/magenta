"""Jenkins alarms in #ops (services/alarms.py, views_runner.api_alarms)."""

import json
from datetime import datetime, timedelta, timezone

from unittest import mock

from django.test import TestCase, override_settings

from conversations.models import Message, Mood
from conversations.services import alarms, mood_view

KEY = 'a' * 40


@override_settings(MOOD_ALARM_KEY=KEY)
class AlarmsTest(TestCase):
    @classmethod
    def setUpTestData(cls):
        Mood.objects.create(slug='ops', title='ops')
        Mood.objects.create(slug='general', title='general')

    def alarm(self, body, key=KEY):
        return self.client.post('/api/alarms/', json.dumps(body), content_type='application/json',
                                HTTP_AUTHORIZATION=f'Bearer {key}')

    def test_a_red_stage_is_kept_and_no_mood_shows_it(self):
        r = self.alarm({'job': 'cron-health', 'stage': 'maybelle disk', 'state': 'red',
                        'url': 'https://maybelle.pickipedia.xyz/job/cron-health/1/'})
        self.assertEqual(r.status_code, 201)
        self.assertTrue(Message.objects.filter(source_file='alarm', content__stage='maybelle disk').exists())
        self.assertEqual(self.client.get('/api/moods/ops/turns/').json()['events'], [])
        self.assertEqual(self.client.get('/api/moods/ops/turns/').json()['turns'], [])  # not a turn
        self.assertEqual(self.client.get('/api/moods/general/turns/').json()['events'], [])

    def test_an_urgent_one_is_a_line_in_ops_at_once_and_its_green_another(self):
        for state, urgent in (('red', False), ('red', True), ('red', True), ('green', False), ('green', False)):
            self.alarm({'job': 'cron-health', 'stage': 'hunter disk', 'state': state, 'urgent': urgent, 'note': '3 GB free'})
        events = self.client.get('/api/moods/ops/turns/').json()['events']
        self.assertEqual([e['kind'] for e in events], ['urgent', 'green'])  # each once
        self.assertIn('wait: 3 GB free. magent is being woken to look', events[0]['html'])
        self.assertEqual(self.client.get('/api/moods/ops/turns/').json()['turns'], [])

    def test_lines_from_before_are_still_shown(self):
        row = alarms.record('cron-health', 'maybelle disk', 'red')
        Message.objects.filter(id=row.id).update(content={k: v for k, v in row.content.items() if k != 'quiet'})
        [event] = self.client.get('/api/moods/ops/turns/').json()['events']
        self.assertEqual((event['stage'], event['state'], event.get('html')), ('maybelle disk', 'red', None))

    def test_an_alarm_wakes_nobody(self):
        # The pulse's 'newest' is what starts a consider turn; machinery isn't in it.
        self.alarm({'job': 'cron-health', 'stage': 'maybelle disk', 'state': 'red'})
        row = Message.objects.get(source_file='alarm')
        self.assertIn(row.sender_id, mood_view.MACHINERY_SENDERS)
        ops = next(m for m in self.client.get('/api/moods/pulse/').json()['moods'] if m['slug'] == 'ops')
        self.assertIsNone(ops['newest'])

    def test_its_line(self):
        self.assertEqual(mood_view.event_line({'type': 'alarm', 'job': 'cron-health', 'stage': 'maybelle disk',
                                               'state': 'red', 'note': '91%'}),
                         '🚨 cron-health · maybelle disk went red: 91% · on /alarms/')
        self.assertEqual(mood_view.event_line({'type': 'alarm', 'job': 'cron-health', 'stage': 'maybelle disk',
                                               'state': 'green'}),
                         '✓ cron-health · maybelle disk is green again')

    def test_only_the_alarm_key_and_well_formed_alarms(self):
        self.assertEqual(self.alarm({'job': 'j', 'stage': 's', 'state': 'red'}, key='x').status_code, 401)
        self.assertEqual(self.alarm({'job': 'j', 'stage': 's', 'state': 'purple'}).status_code, 400)
        self.assertEqual(self.alarm({'job': '', 'stage': 's', 'state': 'red'}).status_code, 400)
        self.assertEqual(self.alarm({'job': 'j', 'stage': 's'}).status_code, 400)
        self.assertEqual(self.alarm({'job': 'j', 'stage': 's', 'state': 'red',
                                     'url': 'javascript:alert(1)'}).status_code, 400)
        self.assertFalse(Message.objects.filter(source_file='alarm').exists())

    @override_settings(MOOD_ALARM_KEY='')
    def test_without_a_key_nobody_can(self):
        self.assertEqual(self.alarm({'job': 'j', 'stage': 's', 'state': 'red'}, key='').status_code, 503)


RED_TASK = ('{{Emergent task|mood=ops|cap=3|tools=look}}\n'
            'Jenkins says {job} · {stage} has been red since {since}: {url}. Find out why.')


def wiki(pages):
    return lambda title: pages.get(title, [])


class EpisodesBase(TestCase):
    """Jenkins' posts, wakes and answers at times of our choosing."""

    now = datetime(2026, 11, 5, 20, 0, tzinfo=timezone.utc)

    @classmethod
    def setUpTestData(cls):
        from conversations.models import ThinkingEntity
        ThinkingEntity.objects.update_or_create(name='magent', defaults={'is_biological_human': False})
        ThinkingEntity.objects.update_or_create(name='justin', defaults={'is_biological_human': True})
        cls.ops = Mood.objects.create(slug='ops', title='ops')

    def setUp(self):
        from django.core.cache import cache
        from conversations.services import tasks
        cache.clear()
        self.pages = {tasks.title(*alarms.WAKES): [(70, 'JMyles', RED_TASK)]}

    def says(self, stage, minutes_ago, state='red', **more):
        """Jenkins' post, as if made that many minutes before self.now."""
        row = alarms.record('cron-health', stage, state, url='https://maybelle.pickipedia.xyz/job/cron-health/9/', **more)
        self.aged(row, self.now - timedelta(minutes=minutes_ago))
        return row

    @staticmethod
    def aged(row, at):
        Message.objects.filter(id=row.id).update(created_at=at)

    def still(self, pages=None, at=None):
        got = alarms.still_red(now=at or self.now, get=wiki(self.pages if pages is None else pages))
        for _, line in got:
            if not isinstance(line, str):
                self.aged(line, at or self.now)
        return got

    def speak(self, at=None):
        before = set(Message.objects.filter(source_file='alarm-line').values_list('id', flat=True))
        got = alarms.speak(now=at or self.now)
        Message.objects.filter(source_file='alarm-line').exclude(id__in=before).update(created_at=at or self.now)
        return got

    def answer(self, task_line, text, at=None):
        """magent's answer to that wake, over by `at`."""
        import uuid
        from conversations.models import ThinkingEntity
        at = at or self.now + timedelta(minutes=2)
        msg = Message.objects.create(id=uuid.uuid4(), sender=ThinkingEntity.objects.get(name='magent'), mood=self.ops,
                                     timestamp=1, content=[{'type': 'text', 'text': text}])
        self.aged(msg, at)
        task_line.refresh_from_db()
        task_line.content = {**task_line.content, 'answered': {'agent': 'magent', 'from': at.timestamp() - 60, 'to': at.timestamp()}}
        task_line.save()

    def words(self):
        return [m.content['words'] for m in Message.objects.filter(source_file='alarm-line').order_by('created_at')]


class EpisodesTest(EpisodesBase):
    """What wakes magent, and what #ops hears: once per problem, and only what needs someone."""

    # --- waking ---

    def test_a_check_red_past_a_blip_wakes_the_task_once(self):
        row = self.says('maybelle disk', 16)
        [(stage, line)] = self.still()
        row.refresh_from_db()
        self.assertEqual(row.content['woke'], str(line.id))  # the red row holds the line it woke
        self.assertEqual((stage, line.content['state'], line.content['by'], line.mood.slug),
                         ('maybelle disk', 'asked', 'jenkins', 'ops'))
        self.assertEqual(line.content['text'], 'Jenkins says cron-health · maybelle disk has been red since '
                                               '2026-11-05 19:44Z: https://maybelle.pickipedia.xyz/job/cron-health/9/. '
                                               'Find out why.')
        self.assertEqual(self.still(at=self.now + timedelta(minutes=5)), [])
        self.assertEqual(self.client.get('/api/moods/ops/turns/').json()['events'], [])  # the wake isn't news

    def test_the_wake_still_reaches_the_poller(self):
        from conversations.services import tasks
        self.says('maybelle disk', 16)
        [(_, line)] = self.still()
        self.assertEqual(tasks.mention(Message.objects.get(id=line.id), 'magent')['via'], 'task')

    def test_a_blip_wakes_nobody_and_is_not_counted(self):
        self.says('arthel rsync (NFS deploy)', 20)
        self.says('arthel rsync (NFS deploy)', 8, state='green')
        self.says('maybelle disk', 14)
        self.assertEqual(self.still(), [])
        self.assertEqual(alarms.red_count(self.now), 0)
        self.assertEqual([c['stage'] for c in alarms.board(self.now)['settling']], ['maybelle disk'])

    def test_red_again_within_a_day_is_the_same_alarm(self):
        """23 and 24 Dec 2026: one full disk, red nine times, woke magent eight."""
        self.says('maybelle disk', 200)
        self.assertEqual(len(self.still(at=self.now - timedelta(minutes=180))), 1)
        self.says('maybelle disk', 150, state='green')
        self.says('maybelle disk', 60)
        self.assertEqual(self.still(), [])
        [card] = alarms.board(self.now)['red']
        self.assertEqual((card['times'], card['since']), (2, self.now - timedelta(minutes=200)))

    def test_red_again_after_a_day_is_a_new_alarm(self):
        self.says('maybelle disk', 60 * 27)
        self.still(at=self.now - timedelta(hours=26))
        self.says('maybelle disk', 60 * 25, state='green')
        self.says('maybelle disk', 20)
        self.assertEqual(len(self.still()), 1)

    def test_a_check_that_keeps_flipping_is_looked_at_though_each_red_is_a_blip(self):
        for n in range(alarms.FLAPS):
            self.assertEqual(self.still(at=self.now - timedelta(minutes=300 - n * 20)), [])
            self.says('githouse', 299 - n * 20)
            if n < alarms.FLAPS - 1:
                self.says('githouse', 290 - n * 20, state='green')
        self.assertEqual(len(self.still(at=self.now - timedelta(minutes=195))), 1)

    def test_an_urgent_red_wakes_at_once_and_again_if_the_first_wake_was_before_it(self):
        self.says('hunter disk', 30)
        self.assertEqual(len(self.still(at=self.now - timedelta(minutes=10))), 1)
        self.says('hunter disk', 1, urgent=True, note='3 GB free')
        self.assertEqual(len(self.still()), 1)
        self.assertEqual(self.still(at=self.now + timedelta(minutes=1)), [])
        self.says('nfs deploy', 0, urgent=True)
        self.assertEqual([s for s, _ in self.still()], ['nfs deploy'])

    def test_without_a_trusted_page_nothing_starts_and_it_tries_again(self):
        self.says('maybelle disk', 16)
        [(_, why)] = self.still(pages={})
        self.assertIn('there is no page', why)
        self.assertFalse(Message.objects.filter(source_file='task').exists())
        [(_, line)] = self.still()  # the page saved: the same red wakes now
        self.assertEqual(line.content['state'], 'asked')

    def test_the_page_takes_only_the_blanks_it_has(self):
        from conversations.services import tasks
        self.says('maybelle disk', 16)
        [(_, line)] = self.still(pages={tasks.title(*alarms.WAKES): [(71, 'JMyles', '{{Emergent task|mood=ops}}\nLook at {stage}.')]})
        self.assertEqual(line.content['text'], 'Look at maybelle disk.')

    # --- what #ops hears ---

    def woken(self, stage='maybelle disk'):
        self.says(stage, 16)
        [(_, line)] = self.still()
        return line

    def test_an_answer_that_needs_a_person_is_one_line_and_one_reminder(self):
        line = self.woken()
        self.assertEqual(self.speak(), [])  # still looking
        self.answer(line, 'It is the old images.\n\n@justin, merge `maybelle-config:magent/maybelle-disk`.\n\nMore about it.')
        self.assertEqual(self.speak(at=self.now + timedelta(minutes=3)), [])  # its last words may still land
        soon = self.now + timedelta(minutes=10)
        self.assertEqual(self.speak(at=soon), [('maybelle disk', 'ask')])
        self.assertIn('@justin, merge `maybelle-config:magent/maybelle-disk`. ·', self.words()[0])
        [event] = self.client.get('/api/moods/ops/turns/').json()['events']
        self.assertIn('/alarms/"', event['html'])  # a link, to the rest of the answer
        self.assertEqual(self.speak(at=soon + timedelta(hours=23)), [])
        self.assertEqual(self.speak(at=soon + timedelta(hours=25)), [('maybelle disk', 'reminder')])
        self.assertIn('@justin, merge', self.words()[1])
        self.assertFalse([w for w in self.words() if '_page' in w])
        self.assertEqual(self.speak(at=soon + timedelta(days=5)), [])

    def test_the_reminder_rings_the_bell_and_the_ask_does_not_ring_it_twice(self):
        from conversations.views_moods import notices_for
        line = self.woken()
        self.answer(line, '@justin, merge it.')
        self.speak(at=self.now + timedelta(minutes=10))
        since = self.now - timedelta(days=1)
        self.assertEqual(alarms.notices('justin', since), [])  # the answer's own mention rang
        self.speak(at=self.now + timedelta(days=2))
        [notice] = alarms.notices('justin', since)
        self.assertIn('still red a day on', notice['turn']['text'])
        self.assertIn(notice['turn']['id'], [n['turn']['id'] for n in notices_for('justin', since)])
        self.assertEqual(alarms.notices('skyler', since), [])

    def test_an_answer_that_needs_nobody_says_nothing_till_a_day_has_passed(self):
        line = self.woken()
        self.answer(line, 'A long build. It clears by itself.')
        self.assertEqual(self.speak(at=self.now + timedelta(hours=20)), [])
        self.assertEqual(self.speak(at=self.now + timedelta(hours=25)), [('maybelle disk', 'reminder')])

    def test_nobody_looking_is_said(self):
        self.woken()
        self.assertEqual(self.speak(at=self.now + timedelta(minutes=44)), [])
        self.assertEqual(self.speak(at=self.now + timedelta(minutes=46)), [('maybelle disk', 'unlooked')])
        self.assertEqual(self.speak(at=self.now + timedelta(minutes=50)), [])

    def test_a_wake_that_was_refused_is_said_with_why(self):
        line = self.woken()
        line.content = {**line.content, 'state': 'refused', 'reason': 'its cap is $3.00'}
        line.save()
        self.assertEqual(self.speak(), [('maybelle disk', 'unlooked')])
        self.assertIn('its cap is $3.00', self.words()[0])

    def test_nobody_could_even_be_woken(self):
        self.says('maybelle disk', 50)
        self.still(pages={})
        self.assertEqual(self.speak(), [('maybelle disk', 'unlooked')])

    def test_a_red_from_before_these_rules_says_nothing_now(self):
        row = self.says('hunter disk', 60 * 30)
        Message.objects.filter(id=row.id).update(content={**{k: v for k, v in row.content.items() if k != 'quiet'}, 'woke': 'x'})
        self.assertEqual((self.still(), self.speak()), ([], []))
        self.assertEqual(alarms.red_count(self.now), 1)

    # --- known ---

    def known(self, row, until, at=None, note='the Sunday prune'):
        got = alarms.mark_known(str(row.id), until, 'justin', note, now=at or self.now)
        self.aged(got, at or self.now)
        from django.core.cache import cache
        cache.clear()
        return got

    def test_known_is_off_the_badge_and_silent_until_it_runs_out(self):
        row = self.says('hunter disk', 30)
        self.known(row, self.now + timedelta(days=2))
        self.assertEqual((self.still(), self.speak(), alarms.red_count(self.now)), ([], [], 0))
        [card] = alarms.board(self.now)['known']
        self.assertEqual((card['known']['by'], card['known']['note']), ('justin', 'the Sunday prune'))
        later = self.now + timedelta(days=2, minutes=1)
        self.assertEqual(self.speak(at=later), [('hunter disk', 'known-over')])
        self.assertIn('the Sunday prune', self.words()[0])
        self.assertEqual(self.speak(at=later + timedelta(minutes=1)), [])
        self.assertEqual(len(self.still(at=later + timedelta(minutes=1))), 1)  # never looked at: it is now

    def test_known_holds_through_green_and_red_again(self):
        row = self.says('hunter disk', 60)
        self.known(row, self.now + timedelta(days=2), at=self.now - timedelta(minutes=50))
        self.says('hunter disk', 40, state='green')
        self.says('hunter disk', 30)
        self.assertEqual((self.still(), alarms.red_count(self.now)), ([], 0))

    def test_getting_worse_ends_known(self):
        row = self.says('hunter disk', 30)
        self.known(row, self.now + timedelta(days=2), at=self.now - timedelta(minutes=20))
        self.says('hunter disk', 1, urgent=True)
        self.assertEqual((len(self.still()), alarms.red_count(self.now)), (1, 1))

    def test_known_can_be_taken_back_without_a_word(self):
        row = self.says('hunter disk', 30)
        self.known(row, self.now + timedelta(days=2), at=self.now - timedelta(minutes=2))
        self.known(row, self.now, at=self.now)
        self.assertEqual((self.speak(), alarms.red_count(self.now)), ([], 1))

    def test_only_a_red_check_can_be_known(self):
        self.assertIsNone(alarms.mark_known('nope', self.now, 'justin', now=self.now))


class WeekOf20DecTest(EpisodesBase):
    """The six days Justin called alarm fatigue, as Jenkins posted them: 21 reds."""

    now = datetime(2026, 12, 26, 6, 40, tzinfo=timezone.utc)
    REDS = [  # stage, red, green
        ('hunter disk', '20 20:41', '21 02:22'), ('arthel', '20 20:51', '20 21:02'), ('hunter disk', '21 21:16', None),
        ('maybelle disk', '23 13:21', '23 13:25'), ('maybelle disk', '23 13:32', '23 14:21'),
        ('maybelle disk', '23 14:27', '23 15:34'), ('maybelle disk', '23 16:46', '23 22:12'),
        ('maybelle disk', '23 23:07', '24 11:42'), ('maybelle disk', '24 12:02', '24 16:03'),
        ('maybelle disk', '24 16:11', '24 18:02'), ('maybelle disk', '24 18:07', '24 18:47'),
        ('maybelle disk', '24 18:52', '25 04:03'), ('arthel', '24 22:31', '24 22:39'), ('pickipedia', '24 22:31', '24 22:35'),
        ('arthel', '25 00:31', '25 00:43'), ('pickipedia', '25 00:31', '25 00:35'), ('arthel', '25 04:03', '25 04:04'),
        ('pickipedia', '25 04:03', '25 04:04'), ('maybelle volume', '25 04:52', '25 05:17'),
        ('maybelle volume', '25 17:18', '25 21:07'), ('arthel', '25 18:30', '25 18:37')]

    def test_21_reds_wake_magent_three_times(self):
        def at(s):
            return datetime.strptime(f'2026-12-{s}', '%Y-%m-%d %H:%M').replace(tzinfo=timezone.utc)
        posts = sorted([(at(r), stage, 'red') for stage, r, g in self.REDS]
                       + [(at(g), stage, 'green') for stage, r, g in self.REDS if g])
        woke, t = [], at('20 20:30')
        while t <= self.now:
            while posts and posts[0][0] <= t:
                when, stage, state = posts.pop(0)
                self.aged(alarms.record('cron-health', stage, state), when)
            woke += [stage for stage, _ in self.still(at=t)]
            t += timedelta(minutes=5)
        self.assertEqual(woke, ['hunter disk', 'maybelle disk', 'maybelle volume'])


class DeployTestsTest(TestCase):
    """main or production failing its tests after a merge: an alarm once, and a green once it passes."""

    HEADS = {'main': 'a' * 40, 'production': 'b' * 40, 'release/1': 'c' * 40}

    @classmethod
    def setUpTestData(cls):
        Mood.objects.create(slug='ops', title='ops')

    def look(self, **states):
        """deploy_tests() with these runs, {head's letter: state}."""
        from conversations.services import githouse, ramp
        runs = {('magenta', letter * 40): {'state': state, 'number': 7,
                                           'url': 'https://maybelle.pickipedia.xyz/job/branch-tests/7/'}
                for letter, state in states.items()}
        with mock.patch.object(ramp, 'test_runs', return_value=runs), \
                mock.patch.object(githouse, 'repositories', return_value=['magenta']), \
                mock.patch.object(githouse, 'repository', return_value='magenta.git'), \
                mock.patch.object(githouse, 'owned_branches', return_value=self.HEADS):
            return alarms.deploy_tests()

    def test_red_once_then_green_once(self):
        self.assertEqual(self.look(a='failed'), [('magenta main', 'red')])
        self.assertEqual(self.look(a='failed'), [])
        self.assertEqual(self.look(a='testing'), [])  # the fix merged, its run not over: still red
        self.assertEqual(self.look(a='passed'), [('magenta main', 'green')])
        self.assertEqual(self.look(a='passed'), [])
        row = Message.objects.filter(source_file='alarm').order_by('created_at').first()
        self.assertEqual(mood_view.event_line(row.content),
                         '🚨 branch-tests · magenta main went red: at aaaaaaaa · on /alarms/')

    def test_each_branch_on_its_own_and_only_machines_and_main(self):
        self.assertEqual(self.look(a='passed', b='failed', c='failed'), [('magenta production', 'red')])

    def test_nothing_known_says_nothing(self):
        for states in ({}, {'a': 'no ci/test'}, {'a': 'stopped'}, {'d': 'failed'}):  # d: a branch's head, not main's
            self.assertEqual(self.look(**states), [])
        self.assertFalse(Message.objects.filter(source_file='alarm').exists())

    def test_the_minute_s_command_looks(self):
        from io import StringIO
        from django.core.management import call_command
        with mock.patch.object(alarms, 'deploy_tests', return_value=[('magenta main', 'red')]) as looked:
            out = StringIO()
            call_command('run_due_tasks', stdout=out)
        looked.assert_called_once_with()
        self.assertIn('tests magenta main: red', out.getvalue())
