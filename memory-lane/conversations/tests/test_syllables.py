"""How fast a voice reads, by syllables (services/syllables.py, voice.own_pace; Justin, #interfaces, 24 Dec 2026)."""

import uuid

from django.core.cache import cache
from django.test import SimpleTestCase, TestCase

from conversations.models import Message, Mood, ThinkingEntity
from conversations.services import syllables, voice

KNOWN = {
    'magenta': 3, 'emergent': 3, 'syllables': 3, 'radio': 3, 'actual': 3, 'going': 2, 'asked': 1, 'wanted': 2, 'times': 1,
    'boxes': 2, "didn't": 2, "isn't": 2, "don't": 1, "it's": 1, "you're": 1, 'people': 2, 'little': 2, 'the': 1, 'API': 3,
    'PR': 2, 'WWW': 9, 'banjo': 2, 'mandolin': 3, 'bluegrass': 2, 'idea': 3, 'being': 2, 'quiet': 2, 'question': 2,
    'station': 2, 'million': 2, 'merged': 1, 'changes': 2, 'pages': 2, 'branches': 2, 'voices': 2, 'messages': 3,
    'pieces': 2, 'tables': 2, 'called': 1, 'needed': 2, 'opportunity': 5, 'conversation': 4, 'time': 1, 'video': 3}


class SyllablesTest(SimpleTestCase):

    def test_words_it_is_likely_to_meet(self):
        self.assertEqual({w: syllables.word(w) for w in KNOWN}, KNOWN)

    def test_numbers_as_they_are_read_out(self):
        for text, n in {'600': 3, '9371': 10, '2026': 5, '1,500': 6, '3.5': 3, '21': 3, '26,703,055': 15}.items():
            self.assertEqual(syllables.count(text)[0], n, text)

    def test_code_is_as_long_as_it_sounds(self):
        # Six words, for ten seconds of talk: it was played at 1.45 times.
        code, plain = 'MEMO_MAX_S = 600 in moods.html:9371 stops', 'We can go out to the'
        self.assertEqual(len(code.split()), len(plain.split()))
        self.assertGreater(syllables.words(code), 2.5 * syllables.words(plain))

    def test_pauses_count_and_tags_do_not(self):
        self.assertGreater(syllables.count('Well. No. Fine.')[1], syllables.count('Well no fine')[1])
        self.assertEqual(syllables.words('[sighs] Hello there'), syllables.words('Hello there'))
        self.assertEqual(syllables.words(''), 0)


class OwnPaceTest(TestCase):

    def setUp(self):
        cache.clear()
        self.justin = ThinkingEntity.objects.get_or_create(name='justin', defaults={'is_biological_human': True})[0]
        self.mood = Mood.objects.create(slug='sample-voice', title='x')

    def made(self, words, seconds, voice_id='v1'):
        Message.objects.create(id=uuid.uuid4(), sender=self.justin, mood=self.mood, source_file=voice.SOURCE, timestamp=1,
                               content={'type': 'spoken', 'voice': voice_id, 'words': words, 'seconds': seconds})

    def test_one_pace_a_voice_from_its_clips(self):
        for seconds in (10.35, 10.35, 12.35):
            self.made(25, seconds)
        self.made(3, 9)                              # too short to say
        self.made(40, 10.35, voice_id='v2')
        self.assertIsNone(voice.own_pace('v1'))      # three isn't enough
        self.made(25, 8.35)
        self.assertEqual(voice.own_pace('v1'), 150)
        self.assertIsNone(voice.own_pace('v2'))

    def test_the_page_plays_a_voice_at_its_own_pace_first(self):
        from pathlib import Path
        page = (Path(__file__).parents[1] / 'templates/conversations/moods.html').read_text()
        pace = page.split('function paceOf(audio) {')[1].split('\n  }')[0]
        self.assertLess(pace.index('return says.own'), pace.index('NATURAL'))
