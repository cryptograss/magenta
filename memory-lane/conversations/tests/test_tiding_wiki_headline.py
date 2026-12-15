"""A PickiPedia page on Tidings is titled as it titles itself, not by its name with its namespace (Justin,
#interfaces, 15 Dec 2026: "I still see 'User:' in the listings here ... only the headline shows"): a post by its
headline, a song by its name without "Song:". Tidings titled the old way take the new title at the front page's
next look; a title someone gave one stays."""

import uuid
from unittest import mock

from django.core.cache import cache
from django.test import TestCase, override_settings

from conversations.models import Message, Mood, ThinkingEntity, Tiding
from conversations.services import front_page, tiding_links

POST = 'https://pickipedia.xyz/wiki/User:JMyles/How_to_Fight_Vagueposting_With_Wild_Speculation'
HEADLINE = 'How to Fight Vagueposting With Wild Speculation'
CARDS = {
    POST: {'title': HEADLINE},
    'https://pickipedia.xyz/wiki/Song:August': {'title': 'August'},
    'https://pickipedia.xyz/wiki/Song:August#Lyrics': {'title': 'August'},
    'https://pickipedia.xyz/wiki/Rabbithole': {'title': 'Rabbithole'},
}


def card(url, http=None):
    return CARDS.get(url)


@override_settings(PICKIPEDIA_URL='https://pickipedia.xyz', INTERFACE_WORDS_FROM_WIKI=False)
class TidingWikiHeadlineTest(TestCase):

    def setUp(self):
        cache.clear()
        self.justin = ThinkingEntity.objects.create(name='justin', is_biological_human=True)
        self.mood = Mood.objects.create(slug='general', title='general')
        patch = mock.patch('conversations.services.unfurl.card', side_effect=card)
        self.card = patch.start()
        self.addCleanup(patch.stop)

    def tiding(self, url, title):
        said = Message.objects.create(id=uuid.uuid4(), sender=self.justin, mood=self.mood, content=f'look: {url}',
                                      source_file='mood-web', timestamp=1)
        return Tiding.objects.create(message=said, url=url, by=self.justin, title=title)

    def test_a_page_is_titled_as_it_titles_itself(self):
        self.assertEqual(tiding_links.title_for(POST), HEADLINE)
        self.assertEqual(tiding_links.title_for('https://pickipedia.xyz/wiki/Song:August'), 'August')
        self.assertEqual(tiding_links.title_for('https://pickipedia.xyz/wiki/Song:August#Lyrics'), 'August § Lyrics')

    def test_by_its_name_when_the_wiki_doesnt_answer(self):
        self.assertEqual(tiding_links.title_for('https://pickipedia.xyz/wiki/Tony_Rice'), 'Tony Rice')

    def test_tidings_titled_the_old_way_take_the_new_title(self):
        post = self.tiding(POST, 'User:JMyles/How to Fight Vagueposting With Wild Speculation')
        song = self.tiding('https://pickipedia.xyz/wiki/Song:August#Lyrics', 'Song:August § Lyrics')
        given = self.tiding('https://pickipedia.xyz/wiki/Song:August', 'the one about the month')
        plain = self.tiding('https://pickipedia.xyz/wiki/Rabbithole', 'Rabbithole')
        quiet = self.tiding('https://pickipedia.xyz/wiki/Tony_Rice', 'Tony Rice')
        self.assertEqual(tiding_links.headline_wiki_tidings(), 2)
        for made in (post, song, given, plain, quiet):
            made.refresh_from_db()
        self.assertEqual([t.title for t in (post, song, given, plain, quiet)],
                         [HEADLINE, 'August § Lyrics', 'the one about the month', 'Rabbithole', 'Tony Rice'])
        self.assertEqual(tiding_links.headline_wiki_tidings(), 0)  # once is enough

    def test_the_front_page_names_the_page_by_its_headline(self):
        # and links its tiding, as every row of the front page's tidings does (#interfaces, 15 Dec 2026)
        post = self.tiding(POST, 'User:JMyles/How to Fight Vagueposting With Wild Speculation')
        tiding_links.headline_wiki_tidings()
        post.refresh_from_db()
        text = front_page.tidings_wikitext([{'id': str(post.id), 'url': post.url, 'title': post.title}])
        self.assertIn(f'/tidings/{post.id}/ <nowiki>{HEADLINE}</nowiki>]', text)
        self.assertNotIn('<nowiki>User:', text)
