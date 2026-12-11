"""Clips by voice (Justin, #interfaces, 10 Dec 2026: "I'm gonna need a way to do the Tony Clifton clip. And all the
other clips. Via voice."): the 🧭 ("clip huh"), a memo ("slash clip huh"), and a clip heard when read aloud."""

import uuid
from unittest import mock

from django.test import SimpleTestCase, TestCase, override_settings

from conversations.models import Message, Mood, ThinkingEntity
from conversations.services import clips, mood_auth, mood_switch, voice
from conversations.tests.test_mood_switch import go_by_voice

HUH = 'ffb40a1a-a936-49ee-962a-ef53e0cb7237'
PLAYABLE = {
    'huh': {'clip': HUH},
    'interesting': {'clip': '90381564-f164-4add-95f8-5ef1f14d2adf'},
    'kawasaki': {'clip': 'a5a1e9a5-b0af-42ea-b7c3-8208f2a1e9f4'},
    'did-he-tell-you-about-goys-teeth': {'clip': '87f90845-f40b-47c5-84ff-a639375eb996'},
    'all-individuals': {'clip': 'dbb1968d-4b5c-4f11-8437-b834a0f7019b',
                        'link': 'https://magenta.cryptograss.live/clips/dbb1968d-4b5c-4f11-8437-b834a0f7019b'},
    'bird-meat': {'clip': '30ab41f1-4939-4b66-b76f-cbb5d2f2fb93'},
}
USES = {name: clips._said_plain(use, possessive=True) for name, use in {
    'huh': 'Tony Clifton\'s "huh". Fits almost any situation, especially when speaking to Skyler or Fibonacci.',
    'interesting': 'The Dude: "That\'s fucking interesting, man." Only when something is genuinely interesting.',
    'kawasaki': 'Fear and Loathing in Las Vegas. When the conversation delves into the inane or bizarre.',
    'all-individuals': 'From The Life of Brian - "we\'re all individuals!".',
    'bird-meat': 'From Star Trek: TNG. If you ever see Kieran, definitely use it with him.',
}.items()}
HUH_LINE = f'/clips huh https://www.yarn.co/yarn-clip/{HUH}'


class HeardClipTest(SimpleTestCase):

    def heard(self, said, **kw):
        return clips.heard_clip(said, PLAYABLE, USES, **kw)

    def test_by_name(self):
        self.assertEqual(self.heard('Huh?'), 'huh')
        self.assertEqual(self.heard('all individuals'), 'all-individuals')
        self.assertEqual(self.heard("did he tell you about the goy's teeth"), 'did-he-tell-you-about-goys-teeth')
        self.assertEqual(self.heard('kawasaky'), 'kawasaki')  # near enough

    def test_by_what_its_for(self):
        self.assertEqual(self.heard('Tony Clifton'), 'huh')
        self.assertEqual(self.heard("tony clifton's"), 'huh')
        self.assertEqual(self.heard('the dude'), 'interesting')
        self.assertEqual(self.heard('fear and loathing'), 'kawasaki')

    def test_not_caught(self):
        self.assertIsNone(self.heard('lunch'))
        self.assertIsNone(self.heard('from'))  # in several rows' uses
        self.assertIsNone(self.heard('kawasaky', fuzzy=False))


class ClipRequestTest(SimpleTestCase):

    def test_said_as_people_say_it(self):
        ask = mood_switch.clip_request
        self.assertEqual(ask('Clip huh.'), 'huh')
        self.assertEqual(ask('Play the Tony Clifton clip.'), 'tony clifton')
        self.assertEqual(ask('huh clip please'), 'huh')
        self.assertEqual(ask('slash clip, did he tell you about the goys teeth'), 'did he tell you about the goys teeth')
        self.assertEqual(ask('okay drop the bird meat clip'), 'bird meat')
        self.assertIsNone(ask('go to jams'))
        self.assertIsNone(ask('read back two messages ago in general'))
        self.assertIsNone(ask('clip'))


class SpokenClipsTest(SimpleTestCase):

    def spoken(self, words):
        return clips.spoken_clips(words, PLAYABLE, USES)

    def test_where_it_was_said(self):
        self.assertEqual(self.spoken('Slash clip, huh.'), HUH_LINE)
        self.assertEqual(self.spoken('So that broke again. Slash clip huh. Anyway, Sky, can you look?'),
                         f'So that broke again.\n\n{HUH_LINE}\n\nAnyway, Sky, can you look?')
        self.assertEqual(self.spoken('/clip all individuals'),
                         '/clips all-individuals https://magenta.cryptograss.live/clips/dbb1968d-4b5c-4f11-8437-b834a0f7019b')

    def test_its_first_words_when_the_sentence_goes_on(self):
        self.assertEqual(self.spoken('slash clip the dude and then we talked about it'),
                         f'/clips interesting https://www.yarn.co/yarn-clip/{PLAYABLE["interesting"]["clip"]}\n\n'
                         'and then we talked about it')

    def test_two_in_one(self):
        out = self.spoken('Slash clip huh. Slash clip kawasaki.')
        self.assertEqual(out.split('\n\n'), [HUH_LINE, f'/clips kawasaki https://www.yarn.co/yarn-clip/{PLAYABLE["kawasaki"]["clip"]}'])

    def test_not_caught_stays_words(self):
        self.assertEqual(self.spoken('Slash clip lunch.'), 'Slash clip lunch.')
        self.assertEqual(self.spoken('That clip of the Dude was great.'), 'That clip of the Dude was great.')

    def test_a_memo_gets_its_clip(self):
        with mock.patch.object(clips, 'every', lambda: PLAYABLE), mock.patch.object(clips, '_uses', lambda: USES):
            text = voice.with_transcript('🎙 [voice memo · 0:04](/moods/media/' + 'a' * 64 + '.webm)',
                                         {'text': 'Slash clip, Tony Clifton.'})
        self.assertTrue(text.endswith('\n\n' + HUH_LINE))


class HeardWhenReadTest(SimpleTestCase):
    """Read aloud, a clip is its own sound, not "slash clips huh, a link to yarn.co"."""

    def test_a_clip_is_a_piece_of_its_own(self):
        script, _, _ = voice.script_for(f'Well.\n\n{HUH_LINE}\n\nThat says it.')
        parts = voice.pieces(script)
        self.assertEqual(len(parts), 3)
        self.assertEqual(voice.clip_piece(parts[1]), ('huh', f'https://www.yarn.co/yarn-clip/{HUH}'))
        self.assertNotIn('yarn', parts[0] + parts[2])

    def test_a_clip_alone_has_something_to_hear(self):
        msg = mock.Mock(content=HUH_LINE)
        self.assertTrue(voice.has_words(msg))

    def test_its_sound_is_the_kept_video(self):
        msg = mock.Mock(content=f'Well.\n\n{HUH_LINE}', sender_id='justin', mood=None, id='x')
        with mock.patch('conversations.services.yarn_kept.kept', lambda clip: f'/moods/media/{clip}.mp4'):
            got = voice.speak_piece(msg, 'skyler', piece=1)
        self.assertEqual(got, {'url': f'/moods/media/{HUH}.mp4', 'pieces': 2})


class ClipByCompassTest(TestCase):

    def setUp(self):
        from django.core.cache import cache
        cache.clear()
        self.justin = ThinkingEntity.objects.create(name='justin', is_biological_human=True)
        self.general = Mood.objects.create(slug='general', title='general')
        _, token = mood_auth.enrol_device(self.justin, 'phone', tier='key')
        self.client.cookies[mood_auth.COOKIE] = token

    def ask(self, heard, kept=True):
        said = []
        with mock.patch.object(clips, 'every', lambda: PLAYABLE), mock.patch.object(clips, '_uses', lambda: USES), \
                mock.patch.object(voice, '_spoken', lambda mood, by, vid, body, script, http, **kw: said.append(script) or 'u'), \
                mock.patch.object(voice, 'voice_of', lambda *a, **k: 'v'), \
                mock.patch('conversations.services.yarn_kept.kept', lambda clip: f'/moods/media/{clip}.mp4' if kept else None), \
                mock.patch('conversations.services.yarn_kept.keep', lambda clip: None), \
                mock.patch('conversations.services.yarn_kept.keep_later', lambda text: None):
            answer = go_by_voice(self.client, heard, 'general')
        return answer.json(), said

    def test_posted_here_and_heard_by_whoever_asked(self):
        answer, said = self.ask('play the Tony Clifton clip')
        posted = Message.objects.get(id=answer['clip']['id'])
        self.assertEqual((posted.content, posted.mood.slug, posted.sender_id), (HUH_LINE, 'general', 'justin'))
        self.assertEqual(answer['clip']['sound'], f'/moods/media/{HUH}.mp4')
        self.assertEqual(said, [])  # the clip itself is the answer

    def test_not_kept_the_narrator_says_so(self):
        answer, said = self.ask('clip huh', kept=False)
        self.assertIsNone(answer['clip']['sound'])
        self.assertEqual(said, ['Posted huh.'])

    def test_not_caught_posts_nothing(self):
        answer, said = self.ask('clip lunch')
        self.assertIsNone(answer['clip'])
        self.assertEqual(said, ["I didn't catch which clip."])
        self.assertFalse(Message.objects.filter(source_file='mood-web').exists())
