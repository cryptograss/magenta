"""What is said in a dig, kept in a thread of #connectome (services/digs.py, views_runner.api_dig_say)."""

import json
import threading
import time
import uuid
from unittest import mock

import requests
from django.test import TestCase, override_settings

from conversations.models import Message, Mood, ThinkingEntity
from conversations.services import digs, mood_view, settings as knobs, wiki_auth

KEY = 'k' * 64
ONE, TWO, THREE = 'd' + '1' * 19, 'd' + '2' * 19, 'd' + '3' * 19


@override_settings(DIG_KEY=KEY, MAGENTA_PUBLIC_URL='https://magenta.example', PICKIPEDIA_URL='https://pickipedia.xyz')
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
        first = self.say(song='Shady Grove', rabbithole='Barely Crooked Badger')
        self.assertEqual(first.status_code, 201, first.content)
        thread = self.parent.threads.get()
        self.assertEqual(thread.title, 'Digging Barely Crooked Badger')  # nothing of who or what (Justin, 1 Jan, 18:05Z and 21:33Z)
        self.assertEqual((thread.slug, first.json()['thread']), ('connectome.digging-barely-crooked-badger',) * 2)
        self.assertIn('Opened by Rhonda, over Shady Grove.', thread.description)
        for mood in (self.parent, thread):                               # the line that says so, in both, has the rabbit
            events = [e for e in self.client.get(f'/api/moods/{mood.slug}/turns/').json()['events'] if e['type'] in ('thread', 'created')]
            self.assertEqual([e.get('dig') for e in events], [ONE], mood.slug)
        self.assertEqual(first.json()['url'], f"https://magenta.example/moods/{thread.slug}/#m-{first.json()['id']}")
        self.assertEqual(self.say('and again', name='Skyler').json()['thread'], thread.slug)
        self.assertEqual(self.parent.threads.count(), 1)
        turns = self.client.get(f'/api/moods/{thread.slug}/turns/').json()['turns']
        self.assertEqual([t['sender'] for t in turns], ['rhonda', 'skyler'])

    def test_a_rabbithole_has_one_thread_whoever_digs_it_and_whenever(self):
        first = self.say(rabbithole='Barely Crooked Badger').json()['thread']
        self.assertEqual(self.say(dig=TWO, name='JMyles', rabbithole='Barely Crooked Badger').json()['thread'], first)       # dug again, by another
        self.assertEqual(set(digs.digs_of(Mood.by_slug(first))), {ONE, TWO})                 # who hears what is written there
        kettle = 'connectome.digging-mostly-humming-kettle'
        self.assertEqual(self.say(rabbithole='Mostly Humming Kettle').json()['thread'], kettle)      # the same dig, down another
        self.assertEqual(self.say(rabbithole='Barely Crooked Badger').json()['thread'], first)
        self.assertEqual(self.say(dig=THREE, crossing=[ONE], rabbithole='Yearly Steely Chickpea').json()['thread'], first)   # met on a song
        self.assertEqual(self.say(dig=THREE, rabbithole='Yearly Steely Chickpea').json()['thread'], 'connectome.digging-yearly-steely-chickpea')

    def test_a_thread_opened_before_rabbitholes_had_names_is_gone_on_with(self):
        first = self.say().json()['thread']
        self.assertEqual(self.say(rabbithole='Barely Crooked Badger').json()['thread'], first)

    def test_one_with_no_name_or_none_that_could_be_has_a_thread_all_the_same(self):
        for n, said in enumerate(('', None, 'Buy My <b>Thing</b>', 'two words')):
            self.assertEqual(self.say(dig='d' + str(n) * 19, rabbithole=said).json()['thread'], 'connectome.digging-a-rabbithole' + (f'-{n + 1}' if n else ''))
        self.assertEqual(self.say(rabbithole=7).status_code, 400)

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

    @mock.patch.object(mood_view, 'mood_description', lambda mood: mood.description)      # no look at the wiki
    def test_the_page_is_told_it_is_a_digs_thread_and_which(self):
        first = self.say(crossing=[TWO]).json()['thread']
        with mock.patch.object(digs.time, 'time', return_value=digs.time.time() + 300):
            self.say('hey', dig=TWO, name='JMyles', crossing=[ONE])
        self.assertEqual(mood_view.mood_payload(Mood.by_slug(first))['digs'], [TWO, ONE])           # the latest to talk, first
        plain = Mood.objects.create(slug='connectome.cards', title='cards', thread_of=self.parent)
        self.assertNotIn('digs', mood_view.mood_payload(plain))
        self.assertNotIn('digs', mood_view.mood_payload(self.parent))

    def wrote(self, content, mood, sender='Rhonda', **more):
        """What is said to the relay of this, written in `mood`: its body, or None."""
        who, _ = ThinkingEntity.objects.get_or_create(name=sender.lower(), defaults={'is_biological_human': True})
        with mock.patch.object(digs, '_tell') as tell, self.captureOnCommitCallbacks(execute=True):
            message = Message.objects.create(id=uuid.uuid4(), sender=who, content=content, mood=mood, **{'source_file': 'mood-web', **more})
        for _ in range(100):
            if tell.called or threading.active_count() == 1:
                break
            time.sleep(0.01)
        if not tell.called:
            return None
        body, key = tell.call_args.args
        self.assertEqual((key, body['id']), (KEY, str(message.id)))
        return body

    def test_what_is_written_in_the_thread_is_said_to_the_dig(self):
        thread = Mood.by_slug(self.say().json()['thread'])
        with mock.patch.object(wiki_auth, 'names', return_value={'justin': 'JMyles'}):
            body = self.wrote('hey\nall', thread, sender='justin')
            self.assertEqual({k: body[k] for k in ('name', 'text', 'digs')}, {'name': 'JMyles', 'text': 'hey\nall', 'digs': [ONE]})
            self.assertEqual(body['url'], f"https://magenta.example/moods/{thread.slug}/#m-{body['id']}")
        self.say('hey', dig=TWO, name='Skyler', crossing=[ONE])
        self.assertEqual(self.wrote('both of you', thread)['digs'], [ONE, TWO])
        with mock.patch.object(digs.time, 'time', return_value=digs.time.time() + 700):
            self.assertEqual(self.wrote('just you', thread)['digs'], [ONE])                          # they parted a while ago
        self.assertEqual(self.wrote('x' * 3000, thread)['text'], 'x' * 699 + '…')
        self.assertEqual(self.wrote('on it <merge to="pickipedia:blu/x" deploy="none"/>', thread, sender='blu')['text'], 'on it')

    def test_what_is_not_said_to_it(self):
        thread = Mood.by_slug(self.say().json()['thread'])
        for content, mood, more in (
                ('from there', thread, {'client_version': 'rabbithole/wiki'}), ('elsewhere', self.parent, {}),
                ('<silent>nothing to add</silent>', thread, {'sender': 'blu'}), ({'type': 'redeploy'}, thread, {}),
                ('an aside', thread, {'is_sidechain': True}), ('  ', thread, {})):
            self.assertIsNone(self.wrote(content, mood, **more), content)
        with override_settings(DIG_KEY=''):
            self.assertIsNone(self.wrote('hey', thread))

    def test_the_relay_is_asked_again_while_it_is_away_and_not_when_it_says_no(self):
        answers, waits = [], []

        class Http:
            @staticmethod
            def post(url, **more):
                self.assertEqual((url, more['headers']['Authorization'], more['allow_redirects']),
                                 ('https://pickipedia.xyz/together/here/thread', f'Bearer {KEY}', False))
                came = answers.pop(0)
                if isinstance(came, Exception):
                    raise came
                return mock.Mock(status_code=came)
        for given, came, left in (([200], 200, 0), ([requests.ConnectionError(), 502, 200], 200, 0), ([404, 200], 404, 1), ([502, 502, 502], 502, 0)):
            answers[:] = given
            self.assertEqual((digs._tell({}, KEY, http=Http, wait=waits.append), len(answers)), (came, left), given)
