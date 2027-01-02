"""Going to a Mood by voice (Justin, 22 Oct): "go to jams", heard and matched, never posted."""

from types import SimpleNamespace
from unittest import mock

from django.test import SimpleTestCase, TestCase, override_settings

from conversations.models import Message, Mood, ThinkingEntity
from conversations.services import mood_auth, mood_switch
from conversations.tests.test_voice import Answer, FakeEleven

MOODS = [SimpleNamespace(slug=s, title=t) for s, t in (
    ('general', 'general'), ('jams', 'jams'), ('magenta-interface', 'magenta-interface'),
    ('magent-self', 'magent-self'), ('the-summer-festival', 'The summer festival setlists, carpools and camping'),
    ('gospels-and-project-30m', 'Gospels and Project 30M'))]


class MatchTest(SimpleTestCase):

    def go(self, heard):
        return mood_switch.match(heard, MOODS)

    def test_said_as_people_say_it(self):
        self.assertEqual(self.go('Go to jams.'), 'jams')
        self.assertEqual(self.go('switch to magenta interface'), 'magenta-interface')
        self.assertEqual(self.go('Okay, take me to pound general, please.'), 'general')
        self.assertEqual(self.go('go to the jams mood'), 'jams')
        self.assertEqual(self.go('Gospels and project thirty M'), 'gospels-and-project-30m')  # numbers said as words
        self.assertEqual(self.go('gospels and project 30m'), 'gospels-and-project-30m')

    def test_a_little_misheard_is_still_found(self):
        self.assertEqual(self.go('go to magenta interfaces'), 'magenta-interface')
        self.assertEqual(self.go('go to genral'), 'general')

    def test_nothing_like_a_mood_or_two_alike_goes_nowhere(self):
        self.assertIsNone(self.go('go to lunch'))
        self.assertIsNone(self.go(''))
        self.assertIsNone(self.go('go to'))
        self.assertIsNone(self.go('magenta'))  # magent-self or magenta-interface: rather ask again


class GoByVoiceTest(TestCase):
    """POST /api/voice/go/: the audio heard, the Mood matched, the narrator saying where -- never a post."""

    def setUp(self):
        from django.core.cache import cache
        cache.clear()
        self.justin = ThinkingEntity.objects.create(name='justin', is_biological_human=True)
        for slug in ('general', 'jams', 'magenta-interface'):
            Mood.objects.create(slug=slug, title=slug)
        _, token = mood_auth.enrol_device(self.justin, 'phone', tier='key')
        self.client.cookies[mood_auth.COOKIE] = token

    def go(self, heard, mood='general', key=''):
        class Heard(FakeEleven):
            def post(self, url, **kw):
                if url.endswith('/speech-to-text'):
                    self.asked.append(('POST', url, kw))
                    return Answer(body={'text': heard, 'audio_duration_secs': 2.0, 'language_code': 'eng'})
                return super().post(url, **kw)
        fake = Heard()
        with override_settings(ELEVENLABS_API_KEY='test-eleven-key'), \
                mock.patch('requests.get', fake.get), mock.patch('requests.post', fake.post):
            answer = self.client.post(f'/api/voice/go/?mood={mood}' + (f'&key={key}' if key else ''), b'\x1aE\xdf\xa3 a few seconds',
                                      content_type='audio/webm;codecs=opus')
        said = [kw['json']['text'] for method, url, kw in fake.asked if method == 'POST' and 'json' in kw]
        return answer, said

    def test_heard_matched_and_said_back(self):
        before = Message.objects.filter(sender=self.justin).count()
        answer, said = self.go('Go to jams.')
        self.assertEqual((answer.status_code, answer.json()['slug']), (200, 'jams'))
        self.assertEqual(said, ['Now in pound jams.'])
        self.assertEqual(Message.objects.filter(sender=self.justin).count(), before)  # nothing posted

    def test_not_caught_stays_put_and_says_where(self):
        answer, said = self.go('go to lunch', mood='magenta-interface')
        self.assertIsNone(answer.json()['slug'])
        self.assertEqual(said, ["I didn't catch which Mood. Still in pound magenta interface."])

    def test_signed_in_only(self):
        from django.test import Client
        self.assertEqual(Client().post('/api/voice/go/', b'x', content_type='audio/webm').status_code, 401)

    def test_asked_again_with_its_key_is_answered_as_the_first_was(self):
        # The page tries once more when the first didn't come back (Justin, #ramp, 12 Dec 2026, 01:23Z: "Go by voice:
        # Failed to fetch", a minute after the press). If the first did arrive, it isn't heard or acted on twice.
        first, said = self.go('Go to jams.', key='k-1')
        again, said_again = self.go('go to lunch', key='k-1')
        self.assertEqual((again.status_code, again.json()), (200, first.json()))
        self.assertEqual(said_again, [])  # nothing heard, nothing said: the first's answer
        other, _ = self.go('go to lunch', key='k-2')
        self.assertIsNone(other.json()['slug'])


class ListeningTest(TestCase):
    """Who's listening by voice, for everyone to see, and said by the switcher (Justin, 22 Oct)."""

    def setUp(self):
        from django.core.cache import cache
        cache.clear()
        self.people = {n: ThinkingEntity.objects.create(name=n, is_biological_human=True) for n in ('justin', 'skyler', 'rj')}
        for slug in ('general', 'jams'):
            Mood.objects.create(slug=slug, title=slug)

    def client_for(self, name):
        from django.test import Client
        _, token = mood_auth.enrol_device(self.people[name], 'phone', tier='key')
        client = Client()
        client.cookies[mood_auth.COOKIE] = token
        return client

    def test_a_listening_page_says_so_as_it_asks_and_everyone_sees_it(self):
        import json
        self.client_for('skyler').get('/api/moods/recent/', {'listening': 'here', 'mood': 'jams'})
        self.client_for('rj').get('/api/moods/recent/', {'listening': 'everywhere'})
        live = self.client.get('/api/moods/live/').json()['moods']
        self.assertEqual(live['jams']['listening'], [{'name': 'skyler', 'everywhere': False}, {'name': 'rj', 'everywhere': True}])
        self.assertEqual(live['general']['listening'], [{'name': 'rj', 'everywhere': True}])
        off = self.client_for('skyler').post('/api/voice/listening/', json.dumps({'mode': 'off'}), content_type='application/json')
        self.assertNotIn('skyler', off.json()['listening'])
        self.assertEqual(self.client.get('/api/moods/live/').json()['moods']['jams']['listening'],
                         [{'name': 'rj', 'everywhere': True}])  # gone at once, not in a few minutes

    def test_the_switcher_says_who_else_is_listening_and_already_there(self):
        from conversations.services import listening
        listening.note('skyler', 'here', 'jams')
        listening.note('justin', 'everywhere')
        said = []
        with mock.patch.object(voice_mod(), '_spoken', lambda mood, by, vid, body, script, http, **kw: said.append(script) or 'u'), \
                mock.patch.object(voice_mod(), 'voice_of', lambda *a, **k: 'v'):
            go_by_voice(self.client_for('justin'), 'go to jams', 'general')
            go_by_voice(self.client_for('justin'), 'go to jams', 'jams')
        self.assertEqual(said, ['Now in pound jams. Skyler is listening too.', 'Already in pound jams. Skyler is listening too.'])


def voice_mod():
    from conversations.services import voice
    return voice


def go_by_voice(client, heard, mood):
    class Heard(FakeEleven):
        def post(self, url, **kw):
            return Answer(body={'text': heard, 'audio_duration_secs': 2.0, 'language_code': 'eng'})
    fake = Heard()
    with override_settings(ELEVENLABS_API_KEY='test-eleven-key'), \
            mock.patch('requests.get', fake.get), mock.patch('requests.post', fake.post):
        return client.post(f'/api/voice/go/?mood={mood}', b'\x1aE\xdf\xa3 a few seconds', content_type='audio/webm')


class ReadRequestTest(SimpleTestCase):
    """The 🧭 heard asking to read back (Justin, #interfaces, 9 Dec 2026): from where, and whether only there."""

    def asked(self, heard):
        return mood_switch.read_request(heard)

    def test_from_how_far_back_and_where(self):
        self.assertEqual(self.asked('Start read back two messages ago in general.'), {'back': 2, 'blocks': None, 'only': False, 'where': 'general'})
        self.assertEqual(self.asked('read back the last five messages in pound jams'), {'back': 5, 'blocks': None, 'only': False, 'where': 'jams'})
        self.assertEqual(self.asked('Start read back ten messages ago in #general.')['back'], 10)
        self.assertEqual(self.asked('read back a couple of messages in the summer festival'),
                         {'back': 2, 'blocks': None, 'only': False, 'where': 'summer festival'})

    def test_only_one_mood_when_they_say_so(self):
        self.assertEqual(self.asked('Start read back 2 messages ago only in general'), {'back': 2, 'blocks': None, 'only': True, 'where': 'general'})
        self.assertEqual(self.asked('Read aloud from three messages back, just general.'), {'back': 3, 'blocks': None, 'only': True, 'where': 'general'})
        self.assertFalse(self.asked('readback in magenta interface, every mood')['only'])

    def test_unsaid_is_the_last_message_where_they_are(self):
        self.assertEqual(self.asked('start reading'), {'back': 1, 'blocks': None, 'only': False, 'where': ''})
        self.assertEqual(self.asked('read back two messages ago here')['where'], '')
        self.assertEqual(self.asked('Start read back n number of messages ago only in general'),
                         {'back': 1, 'blocks': None, 'only': True, 'where': 'general'})

    def test_a_name_keeps_its_and_and_is_found(self):
        asked = self.asked('Okay, start read back in the gospels and project thirty M mood')
        self.assertEqual(mood_switch.match(asked['where'], MOODS), 'gospels-and-project-30m')

    def test_going_somewhere_is_not_reading(self):
        self.assertIsNone(self.asked('Go to jams.'))
        self.assertIsNone(self.asked('switch to magenta interface'))
        self.assertIsNone(self.asked('go to the thread mood'))  # "thread" isn't "read"

    def test_far_back_is_capped(self):
        self.assertEqual(self.asked('read back 900 messages in general')['back'], mood_switch.MOST_BACK)
        self.assertEqual(self.asked('read back 90000 blocks ago')['blocks'], mood_switch.MOST_BLOCKS)

    def test_blocks_ago(self):
        # Justin, #interfaces, 9 Dec 2026: "Read aloud starting three hundred blocks ago" -- every Mood,
        # or "...only in general" for one.
        self.assertEqual(self.asked('Read aloud starting three hundred blocks ago.'),
                         {'back': None, 'blocks': 300, 'only': False, 'where': ''})
        self.assertEqual(self.asked('Read aloud starting three hundred blocks ago, only in general.'),
                         {'back': None, 'blocks': 300, 'only': True, 'where': 'general'})
        self.assertEqual(self.asked('start read back 1,200 blocks ago in pound jams')['blocks'], 1200)
        self.assertEqual(self.asked('read back the last fifty blocks')['blocks'], 50)
        self.assertEqual(self.asked('read back from a hundred blocks back just jams'),
                         {'back': None, 'blocks': 100, 'only': True, 'where': 'jams'})
        self.assertEqual(self.asked('readback fifteen hundred blocks ago')['blocks'], 1500)
        self.assertEqual(self.asked('read aloud from two thousand three hundred and fifty blocks ago')['blocks'], 2350)
        self.assertEqual(self.asked('read aloud from twenty five blocks ago')['blocks'], 25)


class ReadBackByVoiceTest(TestCase):
    """POST /api/voice/go/ asked to read back: the message to start from, and the narrator saying so."""

    def setUp(self):
        import uuid
        from datetime import timedelta
        from django.core.cache import cache
        from django.utils import timezone
        cache.clear()
        self.justin = ThinkingEntity.objects.create(name='justin', is_biological_human=True)
        self.skyler = ThinkingEntity.objects.create(name='skyler', is_biological_human=True)
        self.agent = ThinkingEntity.objects.create(name='violet', is_biological_human=False)
        self.general = Mood.objects.create(slug='general', title='general')
        Mood.objects.create(slug='jams', title='jams')
        self.said = []
        for i, (who, text, stop) in enumerate([(self.skyler, 'one', None), (self.justin, 'two', None),
                                               (self.agent, 'working on it', 'tool_use'), (self.agent, 'three', 'end_turn'),
                                               (self.skyler, 'four', None)]):
            row = Message.objects.create(id=uuid.uuid4(), sender=who, mood=self.general, timestamp=i,
                                         content=text if who.is_biological_human else [{'type': 'text', 'text': text}],
                                         stop_reason=stop)
            Message.objects.filter(id=row.id).update(created_at=timezone.now() - timedelta(minutes=10 - i))
            self.said.append(Message.objects.get(id=row.id))
        _, token = mood_auth.enrol_device(self.justin, 'phone', tier='key')
        self.client.cookies[mood_auth.COOKIE] = token

    def test_nth_back_counts_what_reading_aloud_reads(self):
        self.assertEqual(mood_switch.nth_back(self.general, 1).id, self.said[4].id)
        self.assertEqual(mood_switch.nth_back(self.general, 2).id, self.said[3].id)  # the answer, not its working
        self.assertEqual(mood_switch.nth_back(self.general, 3).id, self.said[1].id)
        self.assertEqual(mood_switch.nth_back(self.general, 50).id, self.said[0].id)  # fewer: the oldest
        self.assertIsNone(mood_switch.nth_back(Mood.by_slug('jams'), 1))

    def ask(self, heard, mood='jams'):
        said = []
        with mock.patch.object(voice_mod(), '_spoken', lambda mood, by, vid, body, script, http, **kw: said.append(script) or 'u'), \
                mock.patch.object(voice_mod(), 'voice_of', lambda *a, **k: 'v'):
            answer = go_by_voice(self.client, heard, mood)
        return answer.json(), said

    def test_read_back_starts_there_in_every_mood(self):
        answer, said = self.ask('start read back two messages ago in general')
        self.assertEqual(answer['slug'], 'general')
        self.assertEqual(answer['read'], {'from': self.said[3].created_at.isoformat(), 'id': str(self.said[3].id),
                                          'back': 2, 'blocks': None, 'everywhere': True})
        self.assertEqual(said, ['Reading from two messages back in pound general, then every Mood.'])

    def test_only_there_and_where_they_are(self):
        answer, said = self.ask('read back the last message only', mood='general')
        self.assertEqual((answer['slug'], answer['read']['everywhere'], answer['read']['id']),
                         ('general', False, str(self.said[4].id)))
        self.assertEqual(said, ['Reading from the last message in pound general, only there.'])

    def test_a_mood_not_caught_reads_nothing(self):
        answer, said = self.ask('read back two messages in lunch')
        self.assertIsNone(answer['slug'])
        self.assertIsNone(answer['read'])
        self.assertEqual(said, ["I didn't catch which Mood to read. Still in pound jams."])

    def blocks_back(self, blocks):
        from datetime import timedelta
        from django.utils import timezone
        return timezone.now() - timedelta(seconds=blocks * 12)

    def test_blocks_ago_reads_every_mood_from_then(self):
        # 12 s a block: 32 blocks is 6.4 minutes, and "four", 6 minutes ago, is the first since.
        with mock.patch.object(mood_switch, 'blocks_ago', lambda n: self.blocks_back(n)):
            answer, said = self.ask('read aloud starting thirty two blocks ago')
        self.assertEqual(answer['slug'], 'jams')  # nothing named: they stay where they are
        self.assertEqual((answer['read']['blocks'], answer['read']['back'], answer['read']['everywhere']), (32, None, True))
        self.assertEqual(answer['read']['id'], str(self.said[4].id))
        self.assertEqual(said, ['Reading every Mood from 32 blocks back.'])

    def test_blocks_ago_only_there(self):
        with mock.patch.object(mood_switch, 'blocks_ago', lambda n: self.blocks_back(n)):
            answer, said = self.ask('read aloud starting three hundred blocks ago only in general')
        self.assertEqual((answer['slug'], answer['read']['everywhere'], answer['read']['id']),
                         ('general', False, str(self.said[0].id)))
        self.assertEqual(said, ['Reading pound general from 300 blocks back, only there.'])

    def test_blocks_ago_with_nothing_since(self):
        with mock.patch.object(mood_switch, 'blocks_ago', lambda n: self.blocks_back(n)):
            answer, said = self.ask('read aloud from five blocks ago, only here')
        self.assertIsNone(answer['read']['id'])
        self.assertTrue(answer['read']['from'])  # still read from then: what comes, as it comes
        self.assertEqual(said, ['Reading pound jams from 5 blocks back, only there. Nothing said since; reading as it comes.'])

    def test_blocks_ago_finds_the_block(self):
        from datetime import datetime, timezone as tz
        from conversations.models import ChainHead
        from django.utils import timezone
        now = timezone.now()
        head = int(now.timestamp())
        for i in range(5):
            ChainHead.objects.create(number=1000 - i, timestamp=head - 13 * i, seen_at=now, via='socket')
        self.assertEqual(mood_switch.blocks_ago(3, now=now), datetime.fromtimestamp(head - 39, tz.utc))
        self.assertEqual(mood_switch.blocks_ago(3000, now=now).timestamp() // 1, now.timestamp() // 1 - 36000)

    def test_go_to_still_goes(self):
        answer, _ = self.ask('go to general')
        self.assertEqual(answer['slug'], 'general')
        self.assertNotIn('read', answer)


class LastFromTest(TestCase):
    """The 🧭 asked for someone's last message (Justin, #ramp, 11 Dec 2026): theirs, the newest, wherever it is."""

    def test_heard_as_people_say_it(self):
        ask = mood_switch.from_request
        self.assertEqual(ask('Read me the last message from Skyler.'), 'skyler')
        self.assertEqual(ask('play the latest post from magent please'), 'magent')
        self.assertEqual(ask('read the most recent message by sky in any mood'), 'sky')
        self.assertIsNone(ask('read back two messages ago in general'))
        self.assertIsNone(ask('go to the last mood'))

    def test_who_is_named(self):
        names = ['justin', 'skyler', 'magent', 're', 'blu', 'skymanjenkins']
        self.assertEqual(mood_switch.who_named('skyler', names), 'skyler')
        self.assertEqual(mood_switch.who_named('Magent', names), 'magent')
        self.assertEqual(mood_switch.who_named('justine', names), 'justin')
        self.assertIsNone(mood_switch.who_named('lunch', names))

    def test_found_said_and_read_next(self):
        import uuid
        from conversations.tests.test_mood_switch import go_by_voice as _go
        from conversations.services import voice as voice_service
        justin = ThinkingEntity.objects.create(name='justin', is_biological_human=True)
        skyler = ThinkingEntity.objects.create(name='skyler', is_biological_human=True)
        ramp, jams = Mood.objects.create(slug='ramp', title='ramp'), Mood.objects.create(slug='jams', title='jams')
        Message.objects.create(id=uuid.uuid4(), sender=skyler, mood=jams, content='older', timestamp=1)
        newest = Message.objects.create(id=uuid.uuid4(), sender=skyler, mood=ramp, content='the newest one', timestamp=2)
        _, token = mood_auth.enrol_device(justin, 'phone', tier='key')
        self.client.cookies[mood_auth.COOKIE] = token
        said = []
        with mock.patch.object(voice_service, '_spoken', lambda mood, by, vid, body, script, http, **kw: said.append(script) or 'u'), \
                mock.patch.object(voice_service, 'voice_of', lambda *a, **k: 'v'), \
                mock.patch('conversations.services.chain_head.blocks_since', lambda ts, now=None: 40):
            answer = _go(self.client, 'read me the last message from skyler', 'jams').json()
        self.assertEqual((answer['one']['id'], answer['one']['mood'], answer['one']['who']), (str(newest.id), 'ramp', 'skyler'))
        self.assertEqual(said, ['The last from Skyler, in pound ramp, 40 blocks back.'])


@override_settings(ELEVENLABS_API_KEY='test-eleven-key')
class PeoplePillsTest(TestCase):
    """Voice mode's pills for people (Justin, #ramp, 12 Dec 2026, 01:36Z: "the pills for the last couple people are a
    good idea"): the last two people to post, not the listener; pressed, that one's newest is read next."""

    def setUp(self):
        import uuid
        from django.core.cache import cache
        cache.clear()
        self.listener = ThinkingEntity.objects.create(name='listener', is_biological_human=True)
        ann, bo, cy = (ThinkingEntity.objects.create(name=n, is_biological_human=True) for n in ('ann', 'bo', 'cy'))
        bot = ThinkingEntity.objects.create(name='botty', is_biological_human=False)
        ramp, jams = Mood.objects.create(slug='ramp', title='ramp'), Mood.objects.create(slug='jams', title='jams')
        say = lambda who, mood, text, ts: Message.objects.create(id=uuid.uuid4(), sender=who, mood=mood, content=text, timestamp=ts)
        say(cy, ramp, 'the oldest', 1)
        say(bo, jams, 'an older one from bo', 2)
        self.ann_last = say(ann, ramp, 'from ann', 3)
        say(bo, ramp, 'the newest from bo', 4)
        say(bot, ramp, 'an emergent is no person', 5)
        say(self.listener, jams, 'the listener is never a pill', 6)
        _, token = mood_auth.enrol_device(self.listener, 'phone', tier='key')
        self.client.cookies[mood_auth.COOKIE] = token

    def test_the_last_two_people(self):
        people = self.client.get('/api/voice/people/').json()['people']
        self.assertEqual([(p['who'], p['mood']) for p in people], [('bo', 'ramp'), ('ann', 'ramp')])

    def test_pressed_their_newest_is_read_next_with_where_said(self):
        from conversations.services import voice as voice_service
        said = []
        with mock.patch.object(voice_service, '_spoken', lambda mood, by, vid, body, script, http, **kw: said.append(script) or 'u'), \
                mock.patch.object(voice_service, 'voice_of', lambda *a, **k: 'v'), \
                mock.patch('conversations.services.chain_head.blocks_since', lambda ts, now=None: 7):
            answer = self.client.post('/api/voice/last/?who=ann&mood=jams').json()
        self.assertEqual((answer['one']['id'], answer['one']['mood']), (str(self.ann_last.id), 'ramp'))
        self.assertEqual(said, ['The last from Ann, in pound ramp, 7 blocks back.'])
        self.assertEqual(self.client.post('/api/voice/last/?mood=jams').status_code, 400)
