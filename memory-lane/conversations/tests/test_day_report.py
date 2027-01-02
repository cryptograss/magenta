"""A day on magenta, in numbers (Justin, #interfaces, 12 Dec 2026, 05:03Z): services/day_report.py, /api/day/."""

import uuid
from datetime import datetime, timedelta

from django.core.cache import cache
from django.test import TestCase

from conversations.models import ConversationParticipant, Message, Mood, ThinkingEntity
from conversations.services import day_report


class DayReportTest(TestCase):

    def setUp(self):
        cache.clear()
        self.ann = ThinkingEntity.objects.create(name='ann', is_biological_human=True)
        self.bot = ThinkingEntity.objects.create(name='botty', is_biological_human=False)
        self.system, _ = ConversationParticipant.objects.get_or_create(name='system', defaults={'participant_type': 'system'})
        self.ramp = Mood.objects.create(slug='ramp', title='ramp')
        self.jams = Mood.objects.create(slug='jams', title='jams')
        self.noon = datetime(2026, 12, 11, 12, 0, tzinfo=day_report.DAY_ZONE)

    def at(self, msg, when):
        Message.objects.filter(pk=msg.pk).update(created_at=when)
        return msg

    def say(self, who, mood, content, when=None, **kw):
        msg = Message.objects.create(id=uuid.uuid4(), sender=who, mood=mood, content=content, timestamp=1, **kw)
        return self.at(msg, when or self.noon)

    def test_the_day_counted(self):
        asked = self.say(self.ann, self.ramp, 'Three words here')
        self.say(self.ann, self.ramp, '🎙 [voice memo · 2:33](/moods/media/' + 'a' * 64 + '.webm)\n\nhello there magent')
        self.say(self.ann, self.jams, 'not today', when=self.noon + timedelta(days=1))  # the next day
        answer = self.say(self.bot, self.ramp, 'An answer.', stop_reason='end_turn',
                          model_backend='claude-opus-5-5', input_tokens=100, output_tokens=40)
        handed = self.say(self.bot, self.jams, 'a handoff, as a line', stop_reason='end_turn')
        self.say(self.system, self.ramp, {'type': 'turn-result', 'agent': 'botty', 'answers': [str(asked.id)]})
        self.say(self.system, self.jams, {'type': 'turn-result', 'agent': 'botty', 'answers': [str(handed.id)]})
        n = day_report.numbers('2026-12-11')
        self.assertEqual(n['people'], {'ann': {'messages': 2, 'words': 6, 'memos': 1, 'memo_seconds': 153}})
        self.assertEqual(n['wakes']['total'], 2)
        self.assertEqual(n['wakes']['by_prompter'], {'ann': 1, 'botty': 1})
        self.assertEqual((n['wakes']['prompted_by_people'], n['wakes']['prompted_by_emergents']), (1, 1))
        self.assertEqual(n['moods']['ramp']['messages'], 3)
        self.assertEqual(n['moods']['ramp']['most_active'], ['ann', 'botty'])
        self.assertNotIn('jams', [s for s, m in n['moods'].items() if m['by'].get('ann')])  # the next day's isn't here
        model = next(iter(n['models'].values()))
        self.assertEqual((model['calls'], model['output'], model['emergents']), (1, 40, {'botty': 1}))
        from unittest import mock
        with mock.patch('conversations.services.wiki_auth.names', lambda: {'ann': 'AnnOnWiki'}):
            self.assertIn('| [[User:AnnOnWiki|ann]] || 2 || 6 || 1 || 2:33', day_report.wikitext(n))
        self.assertTrue(answer)

    def test_a_wake_nobody_asked_for_is_a_self_awakening(self):
        """A look the poller took on its own (no "answers") is a self-awakening, not "unknown" (Justin, 18 Dec);
        answers whose post is gone stay "unknown"."""
        self.say(self.system, self.ramp, {'type': 'turn-result', 'agent': 'botty'})
        self.say(self.system, self.ramp, {'type': 'turn-result', 'agent': 'botty', 'answers': [str(uuid.uuid4())]})
        n = day_report.numbers('2026-12-11')
        self.assertEqual(n['wakes']['by_prompter'], {'self-awakening': 1, 'unknown': 1})
        self.assertEqual((n['wakes']['prompted_by_people'], n['wakes']['prompted_by_emergents']), (0, 0))
        self.assertIn('0 by emergents, 1 self-awakenings.', day_report.wikitext(n))

    def test_the_endpoint(self):
        self.say(self.ann, self.ramp, 'hi')
        got = self.client.get('/api/day/2026-12-11/').json()
        self.assertEqual((got['day'], got['totals']['messages']), ('2026-12-11', 1))
        self.assertIn('=== People ===', got['wikitext'])
        self.assertIn('Messages, by Mood', got['charts'])
        self.assertIn('title="#ramp: 1 message; most active ann"', got['charts'])
        self.assertEqual(self.client.get('/api/day/someday/').status_code, 400)

    def test_a_day_is_eastern_midnight_to_midnight(self):
        start, end = day_report.window('2026-12-11')
        self.assertEqual((start.utcoffset(), end - start), (timedelta(hours=-5), timedelta(days=1)))
        self.assertEqual(day_report.yesterday(datetime(2026, 12, 12, 0, 30, tzinfo=day_report.DAY_ZONE)).isoformat(), '2026-12-11')
