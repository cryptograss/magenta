"""Voice: memos transcribed, messages read aloud -- ElevenLabs faked, everything else real."""

import json
import uuid
from unittest import mock, skipUnless

from django.core.cache import cache
from django.test import TestCase, override_settings

from conversations.models import Media, Message, Mood, ThinkingEntity
from conversations.services import voice
from conversations.tests.test_mood_devices import HAS_SSH_KEYGEN, SignedInCase

MP3 = b'ID3\x04\x00\x00\x00\x00\x00\x00' + b'\x00' * 64
WEBM = b'\x1a\x45\xdf\xa3' + b'\x00' * 64
VOICES = {'voices': [{'name': 'Aria', 'voice_id': 'v-aria', 'labels': {'accent': 'american'}},
                     {'name': 'George - warm storyteller', 'voice_id': 'v-george'}]}


class Answer:
    def __init__(self, status=200, body=None, content=b''):
        self.status_code, self._body, self.content = status, body, content
        self.text = json.dumps(body) if body is not None else ''

    def json(self):
        return self._body


class FakeEleven:
    """What ElevenLabs answers, and what it was asked."""

    def __init__(self, stt_status=200):
        self.asked = []
        self.stt_status = stt_status

    def get(self, url, **kw):
        self.asked.append(('GET', url, kw))
        return Answer(body=VOICES)

    def post(self, url, **kw):
        self.asked.append(('POST', url, kw))
        if url.endswith('/speech-to-text'):
            if self.stt_status != 200 and 'keyterms' in kw['data']:
                return Answer(self.stt_status, {'detail': {'message': 'keyterms: invalid'}})
            return Answer(body={'text': 'Bring the capo to soundcheck.', 'audio_duration_secs': 42.0,
                                'language_code': 'eng'})
        return Answer(content=MP3)


class DirectionTest(TestCase):

    def test_a_voice_block_is_split_off_with_its_settings(self):
        text = ('Shipped today.\n\n```voice\nvoice: George\nstability: 0.4\nspeed: 3\nmood: grand\n---\n'
                '[warmly] Shipped today. [pause] Rest well.\n```\n')
        rest, direction = voice.split_voice(text)
        self.assertEqual(rest, 'Shipped today.')
        self.assertEqual(direction['voice'], 'George')
        self.assertEqual(direction['settings'], {'stability': 0.4})  # speed out of range, mood unknown: dropped
        self.assertEqual(direction['script'], '[warmly] Shipped today. [pause] Rest well.')

    def test_a_block_with_no_settings_is_all_script(self):
        rest, direction = voice.split_voice('Hi.\n```voice\n[whispers] hi\n```')
        self.assertEqual((rest, direction['script'], direction['settings']), ('Hi.', '[whispers] hi', {}))
        self.assertEqual(voice.split_voice('no block here'), ('no block here', None))

    def test_plain_reading_drops_markdown_and_names_code_and_links(self):
        said = voice.plain('## Done\n- **Merged** [#69](https://github.com/x/69)\n```py\nx = 1\n```\n'
                           'See https://example.com and `make test`. [[Banjo]] too.')
        self.assertEqual(said, 'Done\nMerged number 69\n (some code) \nSee a link to example.com and make test. Banjo too.')

    def test_a_tag_in_backticks_is_said_as_its_name_not_performed(self):
        said = voice.plain('A tag quoted as `[sighs]` is said as its name; two in one span `[sighs] and [laughs]` '
                           'and a mid-phrase `run [tag] now` read the same way.')
        self.assertEqual(said, 'A tag quoted as sighs is said as its name; two in one span sighs and laughs '
                               'and a mid-phrase run tag now read the same way.')
        # Outside backticks the tag stays for ElevenLabs to perform.
        self.assertEqual(voice.plain('a bare [sighs] stays'), 'a bare [sighs] stays')

    def test_a_double_bracket_page_in_backticks_survives_to_the_wiki_link_strip(self):
        said = voice.plain('Quoting the page `[[Maple Leaf Rag]]` should name it, not drop its brackets to tags.')
        self.assertEqual(said, 'Quoting the page Maple Leaf Rag should name it, not drop its brackets to tags.')

    def test_ids_hashes_paths_and_symbols_are_said_not_spelled(self):
        said = voice.plain('Read /moods/magenta-26-million/#m-b1623e2c-24ba-4f1c-bac1-237ee20110a2 and '
                           'session 7ba09e1d-b666-4416-bf15-c4fb9beddc1e; commit 85d0964, in '
                           'conversations/services/voice.py. Press ▶, or ■ to stop; key AAAAC3NzaC1lZDI1NTE5AAAAINKHaQ2Nt6I.')
        self.assertEqual(said, 'Read a message in magenta-26-million and session an ID ; commit 8 5 d 0 9 , in '
                               'voice.py. Press play , or stop to stop; key a long string')
        self.assertEqual(voice.plain('a decade of bluegrass, 1975 to 1985'), 'a decade of bluegrass, 1975 to 1985')


@override_settings(ELEVENLABS_API_KEY='test-eleven-key')
class SpeakAndTranscribeTest(TestCase):

    @classmethod
    def setUpTestData(cls):
        cls.magent = ThinkingEntity.objects.create(name='magent', is_biological_human=False)
        ThinkingEntity.objects.create(name='justin', is_biological_human=True)
        cls.mood = Mood.objects.create(slug='m26', title='magenta-interface')

    def setUp(self):
        cache.clear()

    def say(self, text):
        return Message.objects.create(id=uuid.uuid4(), sender=self.magent, mood=self.mood,
                                      content=[{'type': 'text', 'text': text}], timestamp=1)

    def test_spoken_once_then_kept(self):
        fake = FakeEleven()
        message = self.say('Hello **there**.\n```voice\nvoice: george\nstyle: 0.3\n---\n[warmly] Hello there.\n```')
        url = voice.speak(message, 'justin', http=fake)
        self.assertTrue(url.split('#')[0].endswith('.mp3'))
        # How many words it says, and whose: the page plays it at the listener's words a minute (Justin, 22 Oct).
        self.assertEqual(url.split('#')[1], 'words=3.4&who=agent')
        _, where, sent = fake.asked[-1]
        self.assertTrue(where.endswith('/text-to-speech/v-george'))  # "george" matched "George - warm storyteller"
        self.assertEqual(sent['json'], {'text': '[warmly] Hello there.', 'model_id': 'eleven_v4',
                                        'voice_settings': {'style': 0.3}})  # no speed asked: 1.0 by default
        self.assertEqual(sent['headers'], {'xi-api-key': 'test-eleven-key'})
        asked = len(fake.asked)
        self.assertEqual(voice.speak(message, 'justin', http=fake), url)  # the same again: not paid twice
        self.assertEqual(len(fake.asked), asked)
        row = Message.objects.get(source_file='voice')
        self.assertEqual((row.content['type'], row.content['by'], row.content['chars']), ('spoken', 'justin', 21))
        # At 64 kbps, half the size it was (Justin, #ramp, 12 Dec 2026: a thin signal on the road), and how long it
        # runs read at that rate: 8,000 bytes a second.
        self.assertEqual(sent['params'], {'output_format': 'mp3_44100_64'})
        self.assertEqual(row.content['seconds'], round(len(MP3) / 8000, 2))

    def test_each_block_of_several_is_its_own_part(self):
        fake = FakeEleven()
        message = self.say('Two auditions.\n```voice\nvoice: Aria\n---\n[softly] One.\n```\n'
                           'And another.\n```voice\nvoice: George\nspeed: 1.1\n---\n[laughs] Two.\n```')
        voice.speak(message, 'justin', http=fake, part=1)
        self.assertTrue(fake.asked[-1][1].endswith('/v-george'))
        self.assertEqual(fake.asked[-1][2]['json']['text'], '[laughs] Two.')
        voice.speak(message, 'justin', http=fake, part=0)
        self.assertEqual((fake.asked[-1][1][-6:], fake.asked[-1][2]['json']['text']), ('v-aria', '[softly] One.'))
        from conversations.services.mood_view import prose
        self.assertEqual(voice.script_for(prose(message.content), 9)[0], '[laughs] Two.')  # out of range: the last

    def test_two_presses_at_once_pay_once(self):
        from django.core.cache import cache as shared
        fake = FakeEleven()
        message = self.say('Soundcheck at five.')
        first = voice.speak(message, 'justin', http=fake)
        key = Message.objects.get(source_file='voice').content['key']
        Message.objects.filter(source_file='voice').delete()
        shared.add(f'voice:making:{key}', 1, 120)  # someone else's press is mid-way

        def finished(_):
            voice.record(self.mood, 'spoken', 'skyler', message=str(message.id), key=key,
                         media=first.split('/')[-1].split('.')[0], chars=19, usd=0.0015)
        asked = len(fake.asked)
        with mock.patch('conversations.services.voice.time.sleep', side_effect=finished):
            self.assertEqual(voice.speak(message, 'justin', http=fake), first)  # waited for theirs
        self.assertEqual(len(fake.asked), asked)  # and asked ElevenLabs nothing

    def test_the_house_voice_then_the_first(self):
        from conversations.services import settings as knobs
        fake = FakeEleven()
        voice.speak(self.say('One.'), 'justin', http=fake)
        self.assertTrue(fake.asked[-1][1].endswith('/v-aria'))
        knobs.change('voice', 'George', by=None)
        voice.speak(self.say('Two.'), 'justin', http=fake)
        self.assertTrue(fake.asked[-1][1].endswith('/v-george'))

    def test_a_key_that_cant_read_the_list_still_speaks(self):
        from conversations.services import settings as knobs
        class Closed(FakeEleven):  # refused with the key, and without
            def get(self, url, **kw):
                return Answer(403, {'detail': {'message': 'missing voices_read'}})
        fake = Closed()
        voice.speak(self.say('One.'), 'justin', http=fake)
        self.assertTrue(fake.asked[-1][1].endswith('/' + voice.FALLBACK_VOICE_ID))  # George
        knobs.change('voice', 'EXAVITQu4vr4xnSDxMaL', by=None)  # the house voice, by id
        cache.clear()
        voice.speak(self.say('Two.'), 'justin', http=fake)
        self.assertTrue(fake.asked[-1][1].endswith('/EXAVITQu4vr4xnSDxMaL'))
        directed = self.say('Three.\n```voice\nvoice: 21m00Tcm4TlvDq8ikWAM\n---\nThree.\n```')
        voice.speak(directed, 'justin', http=fake)
        self.assertTrue(fake.asked[-1][1].endswith('/21m00Tcm4TlvDq8ikWAM'))  # named by id: used as it is

    def test_refused_the_list_it_reads_the_public_one_and_keeps_why(self):
        class KeyRefused(FakeEleven):
            def get(self, url, **kw):
                self.asked.append(('GET', url, kw))
                if 'headers' in kw:
                    return Answer(403, {'detail': {'status': 'ip_not_allowed', 'message': 'IP 5.78.110.78 not allowed'}})
                return Answer(body=VOICES)
        fake = KeyRefused()
        voice.speak(self.say('Hi.\n```voice\nvoice: george\n---\nHi.\n```'), 'justin', http=fake)
        self.assertTrue(fake.asked[-1][1].endswith('/v-george'))  # named, from the public list
        self.assertEqual(cache.get('voice:refused'),
                         'ElevenLabs answered 403 for the voice list: IP 5.78.110.78 not allowed')

    def test_the_days_budget_holds(self):
        from conversations.services import settings as knobs
        knobs.change('voice_usd_per_day', 0.01)
        with self.assertRaises(voice.VoiceError) as caught:
            voice.speak(self.say('banjo ' * 84), 'justin', http=FakeEleven())  # 503 chars: $0.04
        self.assertEqual(caught.exception.status, 429)

    def test_a_memo_is_transcribed_expecting_the_projects_words(self):
        from conversations.services import media
        fake = FakeEleven()
        memo = media.store(WEBM, audio=True)
        heard = voice.transcribe(memo, self.mood, 'justin', http=fake)
        self.assertEqual(heard, {'text': 'Bring the capo to soundcheck.', 'seconds': 42.0, 'language': 'eng'})
        _, where, sent = fake.asked[-1]
        self.assertEqual(sent['data']['model_id'], 'scribe_v2')
        for term in ('banjo', 'justin', 'magent', 'magenta-interface'):
            self.assertIn(term, sent['data']['keyterms'])
        self.assertEqual(sent['files']['file'][2], 'audio/webm')

    def test_keyterms_refused_it_asks_plainly(self):
        from conversations.services import media
        fake = FakeEleven(stt_status=422)
        heard = voice.transcribe(media.store(WEBM, audio=True), self.mood, 'justin', http=fake)
        self.assertEqual(heard['text'], 'Bring the capo to soundcheck.')
        self.assertNotIn('keyterms', fake.asked[-1][2]['data'])

    def test_no_key_no_voice(self):
        with override_settings(ELEVENLABS_API_KEY=''):
            with self.assertRaises(voice.VoiceError) as caught:
                voice.speak(self.say('hi'), 'justin', http=FakeEleven())
        self.assertEqual(caught.exception.status, 503)

    def test_audio_is_taken_only_where_asked_for(self):
        from conversations.services import media
        self.assertIsNone(media.store(WEBM))  # not an image
        stored = media.store(WEBM, audio=True)
        self.assertEqual((stored.mime, stored.url[-5:]), ('audio/webm', '.webm'))
        self.assertEqual(self.client.get(stored.url)['Content-Type'], 'audio/webm')


    def test_no_mood_speed_is_asked_for(self):
        # Eleven v4 takes a speed and ignores it (23 Oct: the same words at 0.8, 1.0 and 1.2 ran within 1%):
        # a Mood's speed is gone, and nothing is asked unless a voice block asks it.
        from conversations.services import settings as knobs
        fake = FakeEleven()
        voice.speak(self.say('As voiced.'), 'justin', http=fake)
        self.assertNotIn('voice_settings', fake.asked[-1][2]['json'])
        voice.speak(self.say('Hi.\n```voice\nspeed: 0.9\n---\nHi there.\n```'), 'justin', http=fake)
        self.assertEqual(fake.asked[-1][2]['json']['voice_settings'], {'speed': 0.9})
        self.assertNotIn('voice_speed', knobs.MOOD_KEYS)

    def test_a_speed_the_model_refuses_never_loses_a_reading(self):
        from django.core.cache import cache
        from conversations.models import Message as M

        class NoSpeed(FakeEleven):
            def post(self, url, **kw):
                if '/text-to-speech/' in url and 'speed' in (kw['json'].get('voice_settings') or {}):
                    self.asked.append(('POST', url, kw))
                    return Answer(400, {'detail': {'message': 'speed is not supported for this model'}})
                return super().post(url, **kw)
        fake = NoSpeed()
        url = voice.speak(self.say('Hi.\n```voice\nspeed: 1.2\n---\nRead me anyway.\n```'), 'justin', http=fake)
        self.assertTrue(url.split('#')[0].endswith('.mp3'))
        self.assertNotIn('voice_settings', fake.asked[-1][2]['json'])  # asked again without
        row = M.objects.filter(source_file='voice', content__type='spoken').order_by('-created_at').first().content
        self.assertNotIn('speed', row)
        self.assertIn('seconds', row)  # how long it runs: a speed's effect, readable from the record

class PageTest(TestCase):

    def test_a_voice_block_is_performed_not_shown(self):
        magent = ThinkingEntity.objects.create(name='magent', is_biological_human=False)
        mood = Mood.objects.create(slug='m26')
        Message.objects.create(id=uuid.uuid4(), sender=magent, mood=mood, timestamp=1, stop_reason='end_turn',
                               content=[{'type': 'text', 'text': 'Done.\n```voice\n[sighs] Done.\n```'}])
        turn = self.client.get('/api/moods/m26/turns/').json()['turns'][0]
        self.assertEqual((turn['text'], turn['voiced']), ('Done.', True))
        self.assertNotIn('sighs', turn['html'])

    def test_several_blocks_each_get_a_play_button_named_for_its_voice(self):
        magent = ThinkingEntity.objects.create(name='magent', is_biological_human=False)
        mood = Mood.objects.create(slug='m26')
        Message.objects.create(id=uuid.uuid4(), sender=magent, mood=mood, timestamp=1, stop_reason='end_turn',
                               content=[{'type': 'text', 'text': 'Auditions:\n```voice\nvoice: River\n---\nHi.\n```\n'
                                                                 '```voice\n---\nHello.\n```\nPick one.'}])
        turn = self.client.get('/api/moods/m26/turns/').json()['turns'][0]
        self.assertEqual((turn['text'], turn['voices']), ('Auditions:\n\nPick one.', ['River', 'the house voice']))

    def test_a_memo_is_a_player_and_other_local_links_are_not(self):
        from conversations.services.mood_view import render_html
        sha = 'a' * 64
        self.assertEqual(render_html(f'🎙 [voice memo · 0:42](/moods/media/{sha}.webm)\n\nBring the capo.'),
                         f'<p>🎙 <span class="memo">voice memo · 0:42</span><audio controls preload="none" src="/moods/media/{sha}.webm" '
                         f'title="voice memo · 0:42"></audio></p>\n<p>Bring the capo.</p>')
        self.assertNotIn('<audio', render_html(f'[x](/moods/media/{sha}.exe)'))
        self.assertNotIn('<audio', render_html('[x](javascript:alert(1)) [y](/moods/media/zz.mp3)'))


@skipUnless(HAS_SSH_KEYGEN, 'needs ssh-keygen')
@override_settings(ELEVENLABS_API_KEY='test-eleven-key')
class VoiceEndpointsTest(SignedInCase):

    def post(self, client, url, body=b'', content_type='application/octet-stream'):
        return client.post(url, body, content_type=content_type, HTTP_X_CSRFTOKEN=client.cookies['csrftoken'].value)

    def test_memo_and_speak_need_a_signed_in_device(self):
        self.assertEqual(self.client.post('/api/moods/m26/memo/', WEBM, content_type='audio/webm').status_code, 401)
        self.assertEqual(self.client.post(f'/api/moods/m26/speak/{uuid.uuid4()}/').status_code, 401)

    def test_a_memo_comes_back_as_audio_at_once_and_is_heard_meanwhile(self):
        client = self.sign_in()
        with mock.patch('requests.post', FakeEleven().post), mock.patch('requests.get', FakeEleven().get), \
                mock.patch('conversations.services.voice._in_background', lambda fn, *a: fn(*a)):
            self.assertEqual(self.post(client, '/api/moods/m26/memo/', b'not audio').status_code, 400)
            back = self.post(client, '/api/moods/m26/memo/', WEBM).json()
        self.assertEqual(set(back), {'url', 'sha', 'mime'})  # its sha: the page asks for words by it (api_hear)
        self.assertTrue(back['url'].endswith('.webm'))
        sha = Media.objects.get(mime='audio/webm').sha256
        self.assertEqual((back['sha'], back['mime']), (sha, 'audio/webm'))
        self.assertEqual(voice.heard(sha)['text'], 'Bring the capo to soundcheck.')

    def test_speak_reads_a_message_of_this_mood_only(self):
        client = self.sign_in()
        magent = ThinkingEntity.objects.get(name='magent')
        here = Message.objects.create(id=uuid.uuid4(), sender=magent, mood=Mood.objects.get(slug='m26'), timestamp=1,
                                      content=[{'type': 'text', 'text': 'Soundcheck at five.'}])
        with mock.patch('requests.post', FakeEleven().post), mock.patch('requests.get', FakeEleven().get):
            spoken = self.post(client, f'/api/moods/m26/speak/{here.id}/').json()
            Mood.objects.create(slug='other')
            elsewhere = self.post(client, f'/api/moods/other/speak/{here.id}/')
        self.assertTrue(spoken['url'].split('#')[0].endswith('.mp3'))
        self.assertEqual(elsewhere.status_code, 404)

    def test_a_message_with_nothing_to_say_is_passed_over_before_its_narrator(self):
        """A picture alone, or words only in [brackets]: "Magent, with tools, says:" and then nothing, again on every
        retry (Justin, 8 Nov). Asked with ?check=1, the narrator's line isn't made; asked for its words, it says so."""
        client = self.sign_in()
        magent = ThinkingEntity.objects.get(name='magent')
        m26 = Mood.objects.get(slug='m26')
        said = lambda text: Message.objects.create(id=uuid.uuid4(), sender=magent, mood=m26, timestamp=1,
                                                   content=[{'type': 'text', 'text': text}])
        picture = said('![image](/moods/media/abc.png)')
        tags = said('[Image: original 1206x2622, displayed at 920x2000.]')
        words = said('[sighs] Soundcheck at five.')
        eleven = FakeEleven()
        with mock.patch('requests.post', eleven.post), mock.patch('requests.get', eleven.get):
            for quiet in (picture, tags):
                intro = self.post(client, f'/api/moods/m26/speak/{quiet.id}/?intro=1&only=intro&check=1')
                self.assertEqual((intro.status_code, intro.json().get('nothing')), (400, True))
                spoken = self.post(client, f'/api/moods/m26/speak/{quiet.id}/')
                self.assertEqual((spoken.status_code, spoken.json().get('nothing')), (400, True))
            made = sum(1 for how, url, _ in eleven.asked if how == 'POST' and 'text-to-speech' in url)
            self.assertEqual(made, 0, 'nothing was made for a message with nothing to say')
            fine = self.post(client, f'/api/moods/m26/speak/{words.id}/?intro=1&only=intro&check=1')
        self.assertEqual(fine.status_code, 200)
        self.assertIn('intro', fine.json())

    def test_voices_listed_with_todays_spend(self):
        with mock.patch('requests.get', FakeEleven().get):
            listed = self.client.get('/api/voice/voices/').json()
        self.assertEqual([v['name'] for v in listed['voices']], ['Aria', 'George - warm storyteller'])
        self.assertEqual((listed['model'], listed['spent_today_usd']), ('eleven_v4', 0))
        with override_settings(ELEVENLABS_API_KEY=''):
            self.assertEqual(self.client.get('/api/voice/voices/').json(), {'enabled': False, 'voices': []})
