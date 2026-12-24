"""An Instagram post linked in a paste is read from Instagram's oEmbed before the paste is read (Justin, 19 Dec 2026)."""

from unittest import mock

import requests
from django.core.cache import cache

from whirly import instagram
from whirly.models import Intake
from whirly.tests.test_front import FOUND, Base, model

CAPTION = 'Sample Valley Fest, 2027: the lineup is out. Bands, submit by 1 March: samplefest.example/apply'


def answering(*answers):
    """requests.get as Instagram's oEmbed: each call the next answer (a dict is a 200 with it, an int that status,
    an exception raised); the calls kept."""
    calls, answers = [], list(answers)

    def get(url, params=None, **kwargs):
        calls.append((url, params))
        answer = answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        r = mock.Mock(status_code=answer if isinstance(answer, int) else 200)
        r.json.return_value = answer if isinstance(answer, dict) else {}
        return r
    return mock.patch('whirly.instagram.requests.get', side_effect=get), calls


class LinksTest(Base):

    def test_posts_reels_and_tv_each_once_and_no_profiles(self):
        text = ('see https://www.instagram.com/p/DgtWgQOG90E/?img_index=1 and instagram.com/samplefest/reel/Cx1abcDE '
                'and https://instagram.com/reels/Cx1abcDE/ and www.instagram.com/tv/Zz9_-yy/ '
                'and https://www.instagram.com/samplefest/ and https://www.instagram.com/p/Third4567/')
        self.assertEqual(instagram.links(text), [
            ('https://www.instagram.com/p/DgtWgQOG90E/', 'DgtWgQOG90E'),
            ('https://www.instagram.com/reel/Cx1abcDE/', 'Cx1abcDE'),
            ('https://www.instagram.com/tv/Zz9_-yy/', 'Zz9_-yy'),
        ])                                                                      # three at most; the profile is no post
        self.assertEqual(instagram.links('Sam Sample, @samplefest on insta'), [])


class CaptionTest(Base):

    def test_the_caption_and_whose_it_is_under_what_was_pasted(self):
        patch, calls = answering({'title': CAPTION, 'author_name': 'samplefest'})
        with patch:
            text = instagram.with_captions('Look: https://www.instagram.com/p/Cx1abcDE/')
        self.assertEqual(calls, [(instagram.OEMBED, {'url': 'https://www.instagram.com/p/Cx1abcDE/'})])
        self.assertTrue(text.startswith('Look: https://www.instagram.com/p/Cx1abcDE/\n\n' + instagram.HEADING))
        self.assertIn('posted by @samplefest:\n' + CAPTION, text)

    def test_one_it_wont_give_is_said_and_asked_again_later(self):
        for answer in (400, requests.ConnectionError(), {'html': 'no title'}):
            cache.clear()
            patch, calls = answering(answer, answer)
            with patch:
                text = instagram.with_captions('https://www.instagram.com/p/Cx1abcDE/')
                instagram.with_captions('https://www.instagram.com/p/Cx1abcDE/')
            self.assertIn("Instagram wouldn't give its caption", text, answer)
            self.assertEqual(len(calls), 1, answer)                              # the miss is kept a while

    def test_none_linked_none_asked(self):
        patch, calls = answering()
        with patch:
            self.assertEqual(instagram.with_captions('Sam Sample, sam@sample.example'), 'Sam Sample, sam@sample.example')
        self.assertEqual(calls, [])

    def test_what_was_pasted_is_never_cut_to_fit(self):
        pasted = 'x' * 95 + ' https://www.instagram.com/p/Cx1abcDE/'
        patch, _ = answering({'title': CAPTION * 10, 'author_name': 'samplefest'})
        with patch:
            text = instagram.with_captions(pasted, room=400)
        self.assertTrue(text.startswith(pasted))
        self.assertEqual(len(text), 400)
        with mock.patch('whirly.instagram.requests.get'):
            self.assertEqual(instagram.with_captions(pasted, room=len(pasted) + 10), pasted)  # no room for a heading


class PastedTest(Base):

    def test_the_private_reader_reads_the_caption_too(self):
        patch, _ = answering({'title': CAPTION, 'author_name': 'samplefest'})
        with mock.patch.dict('os.environ', {'WHIRLY_OPENROUTER_KEY': 'sample-key'}), model(FOUND) as client, patch:
            self.client.post('/whirly/', {'pasted': 'https://www.instagram.com/p/Cx1abcDE/', 'how': 'private'})
        read = client.return_value.messages.create.call_args.kwargs['messages'][0]['content']
        self.assertIn(CAPTION, read)
        self.assertIn(CAPTION, Intake.objects.get().text)                       # kept, so a person sees what was read
