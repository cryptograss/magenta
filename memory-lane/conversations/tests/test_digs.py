"""What is said in a dig, kept in a thread of #connectome (services/digs.py, views_runner.api_dig_say)."""

import json
import uuid
from unittest import mock

from django.test import TestCase, override_settings

from conversations.models import Message, Mood, ThinkingEntity
from conversations.services import mood_view, settings as knobs, wiki_auth

KEY = 'k' * 64
ONE, TWO, THREE = 'd' + '1' * 19, 'd' + '2' * 19, 'd' + '3' * 19


@override_settings(DIG_KEY=KEY, MAGENTA_PUBLIC_URL='https://magenta.example')
class DigsTest(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.parent = Mood.objects.create(slug='connectome', title='connectome')
        for name in ('blu', 'magent'):
            ThinkingEntity.objects.get_or_create(name=name, defaults={'is_biological_human': False})

    def say(self, text='hey!', dig=ONE, name='Rhonda', key=KEY, **more):
        body = {'id': str(uuid.uuid4()), 'dig': dig, 'name': name, 'text': text, **more}
        return self.client.post('/api/digs/say/', json.dumps(body), content_type='application/json',
                                HTTP_AUTHORIZATION=f'Bearer {key}')

    def test_the_first_message_opens_the_digs_thread_and_the_next_goes_in_it(self):
        self.assertEqual(self.parent.threads.count(), 0)
        first = self.say(song='Shady Grove')
        self.assertEqual(first.status_code, 201, first.content)
        thread = self.parent.threads.get()
        self.assertEqual((thread.slug, first.json()['thread']), ('connectome.rhonda-digging-shady-grove',) * 2)
        self.assertEqual(first.json()['url'], f"https://magenta.example/moods/{thread.slug}/#m-{first.json()['id']}")
        self.assertEqual(self.say('and again', name='Skyler').json()['thread'], thread.slug)
        self.assertEqual(self.parent.threads.count(), 1)
        turns = self.client.get(f'/api/moods/{thread.slug}/turns/').json()['turns']
        self.assertEqual([t['sender'] for t in turns], ['rhonda', 'skyler'])

    def test_two_digs_have_a_thread_each_though_they_would_be_named_alike(self):
        a, b = self.say(song='Loser'), self.say(song='Loser', dig=TWO)
        self.assertNotEqual(a.json()['thread'], b.json()['thread'])

    def test_digs_that_cross_talk_in_the_thread_opened_first_and_go_home_after(self):
        first = self.say(crossing=[TWO]).json()['thread']
        self.assertEqual(self.say('hey yourself', dig=TWO, name='JMyles', crossing=[ONE]).json()['thread'], first)
        self.assertEqual(self.parent.threads.count(), 1)
        apart = self.say('that was fun', dig=TWO, name='JMyles').json()['thread']
        self.assertNotEqual(apart, first)
        self.assertEqual(self.say('again!', dig=TWO, name='JMyles', crossing=[THREE, ONE]).json()['thread'], first)

    def test_the_song_is_written_when_it_changes(self):
        for text, song in (('a', 'Loser'), ('b', 'Loser'), ('c', 'Bertha'), ('d', '')):
            self.assertEqual(self.say(text, song=song).status_code, 201)
        said = [m.content for m in Message.objects.filter(client_version='rabbithole/wiki').order_by('created_at')]
        self.assertEqual(said, ['a\n\n♪ Loser', 'b', 'c\n\n♪ Bertha', 'd'])

    def test_it_wakes_no_emergent_and_none_there_listens_unasked(self):
        thread = Mood.by_slug(self.say('@blu what is this one').json()['thread'])
        message = Message.objects.get(mood=thread, client_version='rabbithole/wiki')
        self.assertTrue(mood_view.wakes_nobody(message))
        for name in ('blu', 'magent'):
            self.assertEqual(knobs.resolve(thread, ThinkingEntity.objects.get(name=name))['listening']['mode'], 'mentions')

    def test_sent_twice_it_is_kept_once_and_nobody_elses_id_is_taken(self):
        id = str(uuid.uuid4())
        self.assertEqual(self.say(id=id).json(), self.say(id=id).json())
        self.assertEqual(Message.objects.filter(client_version='rabbithole/wiki').count(), 1)
        self.assertEqual(self.say(id=id, name='Skyler').status_code, 409)

    def test_only_the_relay_may(self):
        self.assertEqual(self.say(key='x').status_code, 401)
        with override_settings(DIG_KEY=''):
            self.assertEqual(self.say(key='').status_code, 503)
        self.assertEqual(self.parent.threads.count(), 0)

    def test_what_is_refused(self):
        self.assertEqual(self.say('  ').status_code, 400)
        self.assertEqual(self.say('x' * 1001).status_code, 400)
        self.assertEqual(self.say(dig='../..').status_code, 400)
        self.assertEqual(self.say(crossing='all').status_code, 400)
        self.assertEqual(self.say(text=7).status_code, 400)
        self.assertEqual(self.say(id='7').status_code, 400)
        self.assertEqual(self.say(name='blu').status_code, 403)        # an emergent's name is not to be had
        with mock.patch.object(knobs, 'banned', return_value=True):
            self.assertEqual(self.say().status_code, 403)
        with mock.patch.object(knobs, 'scram', return_value={'by': 'justin', 'at': '2026-12-31T22:00:00'}):
            self.assertEqual(self.say().status_code, 423)
        self.assertEqual(self.parent.threads.count(), 0)

    def test_a_mapped_account_speaks_as_who_it_is_here(self):
        ThinkingEntity.objects.get_or_create(name='justin', defaults={'is_biological_human': True})
        with mock.patch.object(wiki_auth, 'aliases', return_value={'jmyles': 'justin'}):
            self.assertEqual(self.say(name='JMyles').status_code, 201)
        self.assertEqual(Message.objects.get(client_version='rabbithole/wiki').sender_id, 'justin')

    def test_nobody_talks_faster_than_twenty_a_minute(self):
        self.assertEqual({self.say(str(n)).status_code for n in range(20)}, {201})
        self.assertEqual(self.say('one more').status_code, 429)
        self.assertEqual(self.say('hey', name='Skyler').status_code, 201)
