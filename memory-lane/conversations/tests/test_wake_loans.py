"""/lend: someone signed in with an SSH key lends waking to a PickiPedia sign-in, for a day at most, look-only or with
tools (Justin, #ops, 14 Dec 2026). A lent post's @emergent wakes it; nothing else about the wiki tier changes."""

import json
from datetime import timedelta

from django.test import Client, TestCase, override_settings
from django.utils import timezone

from conversations.models import Message, Mood, ThinkingEntity, WakeLoan
from conversations.services import mood_auth, wake_loans

from .test_wiki_tier import WIKI


class ParseTest(TestCase):

    def test_the_forms(self):
        self.assertIsNone(wake_loans.parse('lend me a fiver'))
        self.assertEqual(wake_loans.parse('/lend skyler'), ('skyler', 24.0, False))
        self.assertEqual(wake_loans.parse('/lend @Skyler 3'), ('skyler', 3.0, False))
        self.assertEqual(wake_loans.parse('/lend skyler 1.5h'), ('skyler', 1.5, False))
        self.assertEqual(wake_loans.parse('/lend skyler tools'), ('skyler', 24.0, True))
        self.assertEqual(wake_loans.parse('/lend skyler tools 6'), ('skyler', 6.0, True))
        self.assertEqual(wake_loans.parse('/lend skyler off'), ('skyler', None, False))

    def test_a_day_at_most_and_nothing_odd(self):
        for text in ('/lend', '/lend skyler 25', '/lend skyler 48h', '/lend skyler -1', '/lend skyler forever',
                     '/lend skyler 3 extra', '/lend sky<script> 3', '/lend skyler tools 30', '/lend skyler 3 tools',
                     '/lend skyler tools off'):
            with self.subTest(text=text), self.assertRaises(wake_loans.Refused):
                wake_loans.parse(text)


@override_settings(**WIKI)
class LendTest(TestCase):

    @classmethod
    def setUpTestData(cls):
        for name, human in (('justin', True), ('skyler', True), ('magent', False)):
            ThinkingEntity.objects.create(name=name, is_biological_human=human)
        Mood.objects.create(slug='m26', title='magenta-interface')

    def client_for(self, name, tier):
        _, token = mood_auth.enrol_device(ThinkingEntity.objects.get(name=name), 'test', tier=tier)
        client = Client()
        client.cookies[mood_auth.COOKIE] = token
        client.get('/moods/')  # a CSRF cookie
        return client

    def say(self, client, text):
        return client.post('/api/moods/m26/say/', json.dumps({'text': text}), content_type='application/json',
                           HTTP_X_CSRFTOKEN=client.cookies['csrftoken'].value)

    def woken(self):
        return Client().get('/api/mentions/magent/').json()['mentions']

    def test_lent_a_wiki_post_wakes_look_only(self):
        sky = self.client_for('skyler', 'wiki')
        self.say(sky, '@magent before the loan')
        self.assertEqual(self.woken(), [])

        lent = self.say(self.client_for('justin', 'key'), '/lend skyler 2')
        self.assertEqual(lent.status_code, 201)
        self.assertIn('skyler may wake emergents, look-only, until', lent.json()['note'])
        # The Mood shows it, and what it did (Justin, 20 Dec: "needs some kind of confirmation").
        self.assertEqual(Message.objects.get(id=lent.json()['id']).content,
                         '/lend skyler 2\n🔑 ' + lent.json()['note'])

        said = self.say(sky, '@magent soundcheck at five?')
        self.assertEqual(said.status_code, 201)
        self.assertEqual(Message.objects.get(id=said.json()['id']).client_version.split('/')[1:], ['wiki', 'lent'])
        woken = self.woken()
        self.assertEqual([m['turn']['id'] for m in woken], [said.json()['id']])  # the earlier post still wakes nobody
        turn = woken[0]['turn']
        self.assertEqual((turn['tier'], turn['lent'], turn['lent_by']), ('wiki', 'look', 'justin'))
        # Look-only: the poller gives full tools only to an SSH-key sign-in, someone it names, or a loan of tools.
        from poller import mood_poller
        self.assertFalse(mood_poller.signed_in_with_key(turn))
        self.assertFalse(mood_poller.lent_tools(turn))
        self.assertIn('data-who="magent"', turn['html'])  # drawn as a mention

    def test_judged_by_the_moment_it_was_posted(self):
        sky = self.client_for('skyler', 'wiki')
        self.say(self.client_for('justin', 'key'), '/lend skyler 1')
        under = self.say(sky, '@magent while lent').json()['id']
        WakeLoan.objects.update(created_at=timezone.now() - timedelta(hours=2),
                                until=timezone.now() - timedelta(hours=1))  # it ran out an hour ago
        after = self.say(sky, '@magent after it ran out').json()['id']
        self.assertEqual([m['turn']['id'] for m in self.woken()], [under])
        self.assertEqual(Message.objects.get(id=after).client_version.split('/')[1:], ['wiki'])

    def test_taken_back(self):
        justin, sky = self.client_for('justin', 'key'), self.client_for('skyler', 'wiki')
        self.say(justin, '/lend skyler')
        self.assertIsNotNone(wake_loans.lent('skyler'))
        self.assertIn('no longer', self.say(justin, '/lend skyler off').json()['note'])
        self.assertIsNone(wake_loans.lent('skyler'))
        self.say(sky, '@magent anyone?')
        self.assertEqual(self.woken(), [])

    def test_only_a_key_lends_and_only_to_a_person(self):
        sky = self.client_for('skyler', 'wiki')
        refused = self.say(sky, '/lend skyler 3')  # a wiki sign-in can't lend, itself or anyone
        self.assertEqual(refused.status_code, 400)
        self.assertIn('SSH key', refused.json()['error'])
        justin = self.client_for('justin', 'key')
        for text in ('/lend magent 3', '/lend nobody 3', '/lend justin 3', '/lend skyler 30'):
            with self.subTest(text=text):
                self.assertEqual(self.say(justin, text).status_code, 400)
        self.assertFalse(WakeLoan.objects.exists())
        self.assertEqual(Message.objects.filter(content__startswith='/lend').count(), 0)  # refused: never posted

    def test_a_day_at_most_even_by_hand(self):
        row = wake_loans.lend('skyler', 'justin', 100)
        self.assertLessEqual(row.until - timezone.now(), timedelta(hours=24))

    def test_lent_a_pin_wakes_too_and_the_page_knows(self):
        sky = self.client_for('skyler', 'wiki')
        pin = lambda: sky.post('/api/moods/m26/pins/', json.dumps({'emergent': 'magent', 'on': True}),
                               content_type='application/json', HTTP_X_CSRFTOKEN=sky.cookies['csrftoken'].value)
        self.assertIn('viewerLent = false', sky.get('/moods/m26/').content.decode())
        self.say(self.client_for('justin', 'key'), '/lend skyler 3')
        self.assertIn('viewerLent = true', sky.get('/moods/m26/').content.decode())
        answer = pin()
        self.assertEqual(answer.status_code, 200, answer.content)

    def test_lent_tools_a_wiki_post_wakes_with_them(self):
        sky = self.client_for('skyler', 'wiki')
        lent = self.say(self.client_for('justin', 'key'), '/lend skyler tools 2')
        self.assertIn('with their full tools', lent.json()['note'])
        said = self.say(sky, '@magent fix the player?').json()['id']
        self.assertEqual(Message.objects.get(id=said).client_version.split('/')[1:], ['wiki', 'lent', 'tools'])
        turn = self.woken()[0]['turn']
        self.assertEqual((turn['tier'], turn['lent'], turn['lent_by']), ('wiki', 'tools', 'justin'))
        from poller import mood_poller
        self.assertFalse(mood_poller.signed_in_with_key(turn))  # still not a key
        self.assertTrue(mood_poller.lent_tools(turn))
        poller = mood_poller.MoodPoller.__new__(mood_poller.MoodPoller)
        poller.full_tools_for = ('justin',)
        self.assertTrue(poller.trusted(turn))
        # A PickiPedia sign-in's tools come from a loan of them, never from its name (re's review):
        self.assertFalse(poller.trusted({**turn, 'sender': 'justin', 'lent': 'look'}))
        self.assertTrue(poller.trusted({**turn, 'sender': 'justin', 'lent': 'tools'}))
        self.assertFalse(poller.trusted({**turn, 'lent': 'look'}))
        self.assertFalse(poller.trusted({**turn, 'lent': ''}))

    def test_tools_are_lent_only_when_said_and_a_new_loan_replaces_the_old(self):
        justin, sky = self.client_for('justin', 'key'), self.client_for('skyler', 'wiki')
        self.say(justin, '/lend skyler tools 2')
        self.say(justin, '/lend skyler 2')  # now look-only
        said = self.say(sky, '@magent look only now').json()['id']
        self.assertEqual(Message.objects.get(id=said).client_version.split('/')[1:], ['wiki', 'lent'])
        self.assertEqual(self.woken()[0]['turn']['lent'], 'look')
