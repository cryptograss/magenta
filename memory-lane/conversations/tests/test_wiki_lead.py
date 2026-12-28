"""A PickiPedia page on Tidings, drawn as an article's opening (Justin, 11 Nov, #interfaces: "pickipedia pages
posted as tidings need to have a special look ... the first couple paragraphs or so ... as well as a pic")."""

import time
import uuid
from unittest import mock

from django.core.cache import cache
from django.test import TestCase, override_settings

from conversations.models import Message, Mood, ThinkingEntity, Tiding
from conversations.services.wiki_lead import bands, is_post, lead_of, post_of, title_of

BASE = 'https://pickipedia.xyz'
URL = f"{BASE}/wiki/Kuba's_Last_Merged_Commits:_the_story_of_arthel159"

# As the wiki parses "Kuba's Last Merged Commits" (11 Nov), cut down, with what the lead must leave out.
PAGE = '''<div class="mw-content-ltr mw-parser-output" lang="en" dir="ltr"><p><a rel="nofollow" class="external text" href="https://pickipedia.xyz/index.php?title=Template:Latest_News&amp;action=edit">edit</a>
</p><p><i>11 Nov 2026</i>
</p><p>Today, we merge the last open commits of <a href="/wiki/Kuba_Hejhal" title="Kuba Hejhal">Kuba Hejhal</a>, the finest hacker-fiddler of the early bluegrass-as-cypherpunk age.  Kuba left this world two years ago at 27 years of age, and left us with his code and his music, but most of all, with stories that feel timeless and larger-than-life.<sup class="reference"><a href="#cite_note-1">[1]</a></sup>
</p>
<figure class="mw-default-size" typeof="mw:File/Thumb"><a href="/wiki/File:Arthel159_merge_graph.png" class="mw-file-description"><img src="/images/thumb/3/3b/Arthel159_merge_graph.png/300px-Arthel159_merge_graph.png" width="300" height="46" class="mw-file-element" data-file-width="1376" data-file-height="212" /></a><figcaption>the merge graph</figcaption></figure>
<figure class="mw-halign-right" typeof="mw:File/Thumb"><a href="/wiki/File:Kuba_Hejhal_with_his_fiddle_on_a_boat.jpeg" class="mw-file-description"><img src="/images/thumb/b/b5/Kuba.jpeg/200px-Kuba.jpeg" decoding="async" width="200" height="314" class="mw-file-element" srcset="/images/thumb/b/b5/Kuba.jpeg/300px-Kuba.jpeg 1.5x, /images/thumb/b/b5/Kuba.jpeg/400px-Kuba.jpeg 2x" data-file-width="750" data-file-height="1177" /></a><figcaption>Kuba Hejhal 1997-2024</figcaption></figure>
<p>His stature as one of the preeminent European bluegrass fiddlers was and is well-known around the world, but his off-the-damn-charts skill at software engineering was a <b>well-kept open secret</b> &lt;script&gt;alert(1)&lt;/script&gt; <a href="javascript:alert(1)">not a link</a> <a href="/index.php?title=Nope&amp;action=edit&amp;redlink=1">a red link</a>.
</p><p>Kuba was the life of the party everywhere he went; few dared keep up with him in his unending quest to find the main nerve.
</p>
<ul><li>What if we showed the entire ensemble of every bluegrass track, right in the player?</li></ul>
<div class="mw-heading mw-heading2"><h2 id="The_player">The player</h2></div>
<p>Further down.</p></div>'''


class TitleTest(TestCase):

    def test_an_article_and_not_the_rest(self):
        self.assertEqual(title_of(URL, BASE), "Kuba's Last Merged Commits: the story of arthel159")
        self.assertEqual(title_of(f'{BASE}/wiki/Kuba_Hejhal#Music', BASE), 'Kuba Hejhal')
        self.assertEqual(title_of(f'{BASE}/wiki/Doc%20Watson', BASE), 'Doc Watson')
        self.assertEqual(title_of(f'{BASE}/wiki/File:Kuba.jpeg', BASE), 'File:Kuba.jpeg')  # a page too (3 Dec)
        self.assertEqual(title_of(f'{BASE}/wiki/Image:Kuba.jpeg', BASE), 'File:Kuba.jpeg')
        for url in (f'{BASE}/wiki/Special:Search', f'{BASE}/wiki/Release:Qmabc',
                    f'{BASE}/wiki/Kuba_Hejhal?action=edit', 'https://example.com/wiki/Kuba_Hejhal', f'{BASE}/wiki/'):
            self.assertIsNone(title_of(url, BASE), url)


class FileLeadTest(TestCase):
    """A File: page on Tidings: its picture, large, then what its page says."""

    def test_the_picture_then_its_words(self):
        from conversations.services.wiki_lead import _fetch

        class Wiki:
            def get(self, url, params=None, timeout=None, headers=None):
                class A:
                    def __init__(self, body):
                        self.body = body

                    def json(self):
                        return self.body
                if params.get('action') == 'parse':
                    return A({'parse': {'text': '<div class="mw-parser-output"><h2>Summary</h2><p>Saturday night on '
                                                'the porch at the Hillberry, everyone in.</p><h2>Licensing</h2>'
                                                '<p>Released under CC BY-SA 4.0 by its author.</p></div>'}})
                return A({'query': {'pages': [{'imageinfo': [{
                    'mime': 'image/jpeg', 'url': f'{BASE}/images/a/ab/Porch.jpg', 'width': 4000, 'height': 3000,
                    'thumburl': f'{BASE}/images/thumb/a/ab/Porch.jpg/1600px-Porch.jpg', 'thumbwidth': 1600,
                    'thumbheight': 1200}]}]}})

        lead = _fetch('File:Porch.jpg', BASE, Wiki())
        self.assertTrue(lead['file'])
        self.assertEqual((lead['picture']['src'], lead['picture']['width'], lead['picture']['page']),
                         (f'{BASE}/images/thumb/a/ab/Porch.jpg/1600px-Porch.jpg', 1600, f'{BASE}/wiki/File:Porch.jpg'))
        self.assertEqual(len(lead['paragraphs']), 1)
        self.assertIn('the porch at the Hillberry', lead['paragraphs'][0])


class LeadTest(TestCase):

    def setUp(self):
        self.lead = lead_of(PAGE, BASE)

    def test_the_first_couple_paragraphs_whole(self):
        texts = self.lead['paragraphs']
        self.assertEqual(len(texts), 3)  # the dateline, and two of substance: past 500 characters, it stops
        self.assertEqual(texts[0], '<i>11 Nov 2026</i>')
        self.assertTrue(texts[1].startswith('Today, we merge'))
        self.assertTrue(texts[2].startswith('His stature'))
        self.assertTrue(self.lead['more'])

    def test_its_furniture_left_out(self):
        words = ' '.join(self.lead['paragraphs'])
        self.assertNotIn('edit', words.replace('well-kept', ''))  # a template's edit link
        self.assertNotIn('[1]', words)                             # a footnote's mark

    def test_only_links_bold_and_italics_and_the_rest_escaped(self):
        words = ' '.join(self.lead['paragraphs'])
        self.assertIn('<a class="wiki" href="https://pickipedia.xyz/wiki/Kuba_Hejhal" target="_blank" rel="noopener">Kuba Hejhal</a>', words)
        self.assertIn('<b>well-kept open secret</b>', words)
        self.assertIn('&lt;script&gt;', words)
        self.assertNotIn('<script', words)
        self.assertNotIn('javascript:', words)
        self.assertIn(' not a link ', words)
        self.assertNotIn('redlink', words)

    def test_blue_for_a_page_red_for_one_not_written(self):
        # Justin, 12 Nov: "let's show them as blue or red in the tidings preview".
        words = ' '.join(self.lead['paragraphs'])
        self.assertIn('<a class="wiki" href="https://pickipedia.xyz/wiki/Kuba_Hejhal"', words)
        self.assertIn('<a class="wiki new" href="https://pickipedia.xyz/wiki/Nope" target="_blank" rel="noopener">a red link</a>.', words)
        lead = lead_of('<div class="mw-parser-output"><p>An opening that names <a href="/wiki/Bill_Monroe" class="new" '
                       'title="Bill Monroe (page does not exist)">Bill Monroe</a> and <a class="external text" '
                       'href="https://example.com/x">elsewhere</a>, long enough to be counted.</p></div>', BASE)
        self.assertIn('<a class="wiki new" href="https://pickipedia.xyz/wiki/Bill_Monroe"', lead['paragraphs'][0])
        self.assertIn('<a class="ext" href="https://example.com/x"', lead['paragraphs'][0])

    def test_its_picture_not_its_banner(self):
        picture = self.lead['picture']
        self.assertEqual(picture['src'], f'{BASE}/images/thumb/b/b5/Kuba.jpeg/400px-Kuba.jpeg')  # the largest made
        self.assertEqual(picture['caption'], 'Kuba Hejhal 1997-2024')
        self.assertEqual(picture['page'], f'{BASE}/wiki/File:Kuba_Hejhal_with_his_fiddle_on_a_boat.jpeg')
        self.assertEqual((picture['width'], picture['height']), (750, 1177))

    def test_a_short_page_stops_at_its_heading(self):
        lead = lead_of('<div class="mw-parser-output"><p>One paragraph of the opening, long enough to count as one.</p>'
                       '<div class="mw-heading mw-heading2"><h2>Next</h2></div><p>The next section.</p></div>', BASE)
        self.assertEqual(len(lead['paragraphs']), 1)
        self.assertTrue(lead['more'])
        self.assertIsNone(lead['picture'])

    def test_only_a_dateline_is_nothing_to_read(self):
        self.assertEqual(lead_of('<div class="mw-parser-output"><p><i>11 Nov</i></p></div>', BASE)['paragraphs'], [])


# Justin, 12 Nov: "not to show unverified content at all", and "a fully rendered button to play on rabbithole, as
# the first bit of content here". As the wiki renders {{Listen in Rabbithole}}, <proposed> and Bot_proposes.
LISTEN = ('<span class="pp-listen-stack plainlinks" style="float:right"><span class="pp-listen-rh" style="background:#4a7c59">'
          '<a rel="nofollow" class="external text" href="https://pickipedia.xyz/rabbithole/?track=QmTrack">'
          '<span style="color:#fff">▶&#160;Hear Kuba on Reuben\'s Train</span></a><span class="pp-listen-chase">'
          '<span class="pp-rabbit">🐰</span><span class="pp-carrot">🥕</span></span></span><span class="pp-trail-rh">'
          '<a rel="nofollow" class="external text" href="https://pickipedia.xyz/rabbithole/?track=QmTrack&amp;action=trail">'
          '<span>🐇&#160;find a trail here</span></a></span></span>')
CHECKED = ('<div class="mw-parser-output"><p>' + LISTEN + '<i>11 Nov 2026</i></p>'
           '<p>Kuba played with <span class="pv-proposed pv-proposed--inline" title="proposed by Blu">Billy Strings '
           '<sup class="pv-proposed__badge">[bot]</sup></span>everyone, a fiddler from Roudnice who never stopped playing.</p>'
           '<div class="pv-proposed pv-proposed--block"><p>A whole proposed paragraph.</p>'
           '<figure><img src="/images/Proposed.jpg" class="mw-file-element" data-file-width="800" data-file-height="600"></figure></div>'
           '<p><span class="bot-proposal">A claim nobody checked.</span></p>'
           '<p>He toured Europe in 2024 <span class="pv-proposed pv-proposed--inline pv-proposed--removal">with the band'
           '<sup class="pv-proposed__badge">[remove?]</sup></span>, and it was legendary.</p>'
           '<figure><img src="/images/Real.jpg" class="mw-file-element" data-file-width="800" data-file-height="600"></figure></div>')


class VerifiedAndListenTest(TestCase):

    def setUp(self):
        self.lead = lead_of(CHECKED, BASE)
        self.words = ' '.join(self.lead['paragraphs'])

    def test_nothing_unverified(self):
        for proposed in ('Billy Strings', '[bot]', 'A whole proposed paragraph', 'A claim nobody checked', 'Proposed.jpg'):
            self.assertNotIn(proposed, self.words + str(self.lead['picture']))
        self.assertIn('Kuba played with everyone, a fiddler from Roudnice', self.words)
        self.assertEqual(self.lead['picture']['src'], f'{BASE}/images/Real.jpg')

    def test_a_proposed_removal_reads_as_the_page_does_now(self):
        self.assertIn('He toured Europe in 2024 with the band, and it was legendary.', self.words)
        self.assertNotIn('remove?', self.words)

    def test_the_listen_button_is_its_own_not_words(self):
        self.assertEqual(self.lead['listen'], {
            'play': {'href': 'https://pickipedia.xyz/rabbithole/?track=QmTrack', 'text': "Hear Kuba on Reuben's Train"},
            'trail': {'href': 'https://pickipedia.xyz/rabbithole/?track=QmTrack&action=trail', 'text': 'find a trail here'}})
        self.assertNotIn('Reuben', self.words)
        self.assertNotIn('🐰', self.words)
        self.assertEqual(self.lead['paragraphs'][0], '<i>11 Nov 2026</i>')

    def test_a_listen_button_in_unverified_words_is_left_out_too(self):
        lead = lead_of('<div class="mw-parser-output"><p><span class="bot-proposal">' + LISTEN + '</span>'
                       'An opening long enough to be counted as a paragraph of the page.</p></div>', BASE)
        self.assertIsNone(lead['listen'])

    def test_no_listen_on_a_page_without_one(self):
        self.assertIsNone(lead_of(PAGE, BASE)['listen'])


@override_settings(PICKIPEDIA_URL=BASE)
class PageTest(TestCase):

    def setUp(self):
        cache.clear()
        self.justin = ThinkingEntity.objects.create(name='justin', is_biological_human=True)
        mood = Mood.objects.create(slug='general', title='general')
        said = Message.objects.create(id=uuid.uuid4(), sender=self.justin, mood=mood, content=URL,
                                      source_file='mood-web', timestamp=1)
        self.tiding = Tiding.objects.create(message=said, url=URL, by=self.justin,
                                            title="Kuba's Last Merged Commits: the story of arthel159")

    def wiki(self, text=PAGE):
        answer = mock.Mock()
        answer.json.return_value = {'parse': {'title': 'x', 'text': text}}
        return mock.patch('requests.get', return_value=answer)

    def test_the_page_opens_as_the_article(self):
        with self.wiki() as got:
            html = self.client.get(f'/tidings/{self.tiding.id}/?embed=1').content.decode()
        self.assertEqual(got.call_args.kwargs['params']['page'], "Kuba's Last Merged Commits: the story of arthel159")
        self.assertIn('<article class="wikilead">', html)
        self.assertIn('Today, we merge the last open commits of', html)
        self.assertIn(f'src="{BASE}/images/thumb/b/b5/Kuba.jpeg/400px-Kuba.jpeg"', html)
        self.assertIn('<figcaption>Kuba Hejhal 1997-2024</figcaption>', html)
        self.assertIn('Read the rest on PickiPedia →', html)
        self.assertNotIn('Further down', html)

    def test_the_listen_button_comes_first(self):
        with self.wiki(CHECKED):
            html = self.client.get(f'/tidings/{self.tiding.id}/?embed=1').content.decode()
        article = html[html.index('<article class="wikilead">'):]
        self.assertLess(article.index('class="play"'), article.index('<p>'))
        self.assertIn('<a class="play" href="https://pickipedia.xyz/rabbithole/?track=QmTrack" target="_blank" rel="noopener">'
                      '<span class="tri" aria-hidden="true">▶</span><span class="words">Hear Kuba on Reuben&#x27;s Train</span>', html)
        self.assertIn('🐇 find a trail here</a>', html)
        self.assertNotIn('Billy Strings', html)

    def test_kept_a_while_and_a_silent_wiki_is_no_lead(self):
        with self.wiki() as got:
            self.client.get(f'/tidings/{self.tiding.id}/?embed=1')
            self.client.get(f'/tidings/{self.tiding.id}/?embed=1')
        self.assertEqual(got.call_count, 1)
        cache.clear()
        with mock.patch('requests.get', side_effect=OSError('down')):
            html = self.client.get(f'/tidings/{self.tiding.id}/?embed=1').content.decode()
        self.assertNotIn('<article class="wikilead">', html)
        self.assertIn("Kuba&#x27;s Last Merged Commits", html)  # the link's page, as before

    def test_an_edit_on_the_wiki_shows_at_once(self):
        from conversations.services import wiki_changes
        with self.wiki() as got:
            self.client.get(f'/tidings/{self.tiding.id}/?embed=1')
            wiki_changes.forget("Kuba's_Last_Merged_Commits:_the_story_of_arthel159")
            self.client.get(f'/tidings/{self.tiding.id}/?embed=1')
        self.assertEqual(got.call_count, 2)

    def test_another_sites_link_asks_the_wiki_nothing(self):
        Tiding.objects.filter(id=self.tiding.id).update(url='https://example.com/a')
        with self.wiki() as got:
            html = self.client.get(f'/tidings/{self.tiding.id}/?embed=1').content.decode()
        self.assertEqual(got.call_count, 0)
        self.assertNotIn('<article class="wikilead">', html)


@override_settings(PICKIPEDIA_URL=BASE)
class CardTest(PageTest):
    """Justin, 11 Nov: "what will it take for that link to have a special card on telegram, social media, etc?"
    The link's own address (no ?embed) carries the Open Graph tags a sharing app reads, before any script."""

    def test_a_wiki_pages_card_is_its_opening_and_its_picture(self):
        with self.wiki():
            html = self.client.get(f'/tidings/{self.tiding.id}/').content.decode()
        self.assertIn("<title>Kuba&#x27;s Last Merged Commits: the story of arthel159 · magenta</title>", html)
        self.assertIn('<meta property="og:title" content="Kuba&#x27;s Last Merged Commits: the story of arthel159">', html)
        self.assertIn('<meta property="og:description" content="11 Nov 2026 Today, we merge the last open commits of Kuba Hejhal,', html)
        self.assertIn(f'<meta property="og:image" content="{BASE}/images/thumb/b/b5/Kuba.jpeg/400px-Kuba.jpeg">', html)
        self.assertIn('<meta name="twitter:card" content="summary_large_image">', html)
        self.assertIn(f'<meta property="og:url" content="http://testserver/tidings/{self.tiding.id}/">', html)
        description = html.split('og:description" content="')[1].split('"')[0]
        self.assertLessEqual(len(description), 300)
        self.assertTrue(description.endswith('…'))

    def test_another_link_says_what_was_said_with_it_and_shows_magenta(self):
        Tiding.objects.filter(id=self.tiding.id).update(url='https://example.com/a')
        Message.objects.filter(id=self.tiding.message_id).update(content='https://example.com/a what a find')
        with self.wiki() as got:
            html = self.client.get(f'/tidings/{self.tiding.id}/').content.decode()
        self.assertEqual(got.call_count, 0)
        self.assertIn('<meta property="og:description" content="what a find">', html)
        self.assertIn('<meta property="og:image" content="http://testserver/moods/icon-512.png">', html)
        self.assertIn('<meta name="twitter:card" content="summary">', html)

    def test_the_moods_and_a_missing_link_have_no_card(self):
        self.assertNotIn('og:title', self.client.get(f'/tidings/{uuid.uuid4()}/').content.decode())
        self.assertNotIn('og:title', self.client.get('/tidings/').content.decode())


@override_settings(PICKIPEDIA_URL=BASE)
class PreviewerCardTest(PageTest):
    """Justin, 13 Nov: Telegram drew PickiPedia's cards but not magenta's. A previewer is sent the card alone,
    not the whole page (most of a megabyte), and may ask HEAD first."""

    def test_a_previewer_gets_the_card_alone(self):
        with self.wiki():
            got = self.client.get(f'/tidings/{self.tiding.id}/', HTTP_USER_AGENT='TelegramBot (like TwitterBot)')
        html = got.content.decode()
        self.assertIn('<meta property="og:title" content="Kuba&#x27;s Last Merged Commits: the story of arthel159">', html)
        self.assertIn(f'<meta property="og:image" content="{BASE}/images/thumb/b/b5/Kuba.jpeg/400px-Kuba.jpeg">', html)
        self.assertLess(len(html), 4000)
        self.assertNotIn('<script', html)

    def test_a_person_gets_the_page(self):
        with self.wiki():
            html = self.client.get(f'/tidings/{self.tiding.id}/', HTTP_USER_AGENT='Mozilla/5.0').content.decode()
        self.assertIn('og:title', html)
        self.assertGreater(len(html), 50000)

    def test_head_is_answered(self):
        with self.wiki():
            self.assertEqual(self.client.head(f'/tidings/{self.tiding.id}/').status_code, 200)
        self.assertEqual(self.client.head('/').status_code, 200)

    def test_a_previewer_given_the_frames_address_is_sent_to_the_card(self):
        # Justin, 13 Nov: a link pasted with ?embed=1 showed no card in Telegram.
        got = self.client.get(f'/tidings/{self.tiding.id}/?embed=1', HTTP_USER_AGENT='TelegramBot (like TwitterBot)')
        self.assertEqual((got.status_code, got['Location']), (302, f'/tidings/{self.tiding.id}/'))
        with self.wiki():
            framed = self.client.get(f'/tidings/{self.tiding.id}/?embed=1').content.decode()
        self.assertIn('<article class="wikilead">', framed)  # the one page's frame still gets its page

    def test_its_page_offers_its_own_address_to_share(self):
        # Justin, 13 Nov: "an easier way to harvest the permalink without the ?embed=1".
        with self.wiki():
            framed = self.client.get(f'/tidings/{self.tiding.id}/?embed=1').content.decode()
        self.assertIn(f'<a class="share" href="/tidings/{self.tiding.id}/" target="_top"', framed)
        self.assertIn("navigator.clipboard.writeText(url)", framed)



POST_URL = f'{BASE}/wiki/User:JMyles/My_Long_Forgotten_Dream'
# As the wiki's api.php?action=pagecard answers for a post (PickiPedia's Posts/PageCard.php).
POST_CARD = {'asked': 'User:JMyles/My Long Forgotten Dream', 'kind': 'post', 'title': 'My Long Forgotten Dream',
             'url': POST_URL, 'text': 'On May 1, 2022 (my birthday), I awoke in St. Augustine', 'image': None,
             'post': {'headline': 'My Long Forgotten Dream', 'kicker': '', 'dek': '',
                      'author': {'name': 'Justin Holmes', 'url': f'{BASE}/wiki/User:JMyles',
                                 'avatar': f'{BASE}/images/thumb/a/ab/Justin.jpg/96px-Justin.jpg'},
                      'published': '2026-01-29T04:05:06Z', 'minutes': 8}}


# A post that writes the line over its headline and the line under it in its own body, as the wiki parses it
# (PickiPedia's Posts/Post::sourced reads them into its masthead, and its stylesheet hides them where they stand).
DEK_PAGE = ('<div class="mw-content-ltr mw-parser-output" lang="en" dir="ltr">'
            '<p class="pp-kicker-source">Field notes\n</p>'
            '<p class="pp-dek-source">What the piece is about, in a line, with '
            '<a href="/wiki/Main_Page" title="Main Page">a link</a>.\n</p>'
            '<div class="mw-heading mw-heading2"><h2 id="One">One</h2></div>\n'
            '<p>' + 'There are two ways to go about it, and this is the first paragraph of the piece itself. ' * 2
            + '\n</p><p>And the second.\n</p></div>')


class MastheadWordsTest(TestCase):
    """What a post's masthead says isn't its opening's first paragraph as well. Seen on the page of a post with
    a dek, 13 Nov: the dek stood under the headline and again as the first of the words."""

    def test_any_article_keeps_every_paragraph(self):
        lead = lead_of(DEK_PAGE, BASE)
        self.assertEqual(lead['paragraphs'][0], 'Field notes')
        self.assertTrue(lead['paragraphs'][1].startswith('What the piece is about, in a line, with <a class="wiki"'))

    def test_under_its_masthead_the_kicker_and_the_dek_are_not_said_again(self):
        lead = lead_of(DEK_PAGE, BASE, post=True)
        self.assertEqual(len(lead['paragraphs']), 2)
        self.assertTrue(lead['paragraphs'][0].startswith('There are two ways to go about it'))
        self.assertEqual(lead['paragraphs'][1], 'And the second.')
        self.assertFalse(lead['more'])


LONG = 'Words enough to be a paragraph and not a line. ' * 3


def cap_of(inside):
    """The words the paragraph with the large first letter opens with, in a post whose body is this."""
    lead = lead_of(f'<div class="mw-content-ltr mw-parser-output" lang="en" dir="ltr">{inside}</div>', BASE, post=True)
    return None if lead['cap'] is None else lead['paragraphs'][lead['cap']][:12]


class FirstLetterTest(TestCase):
    """A post's large first letter stands where its own page sets it. The same cases, in the same order, as
    PickiPedia's tests/check-posts.php ("Where the large first letter stands"): one rule, kept in two places."""

    def test_on_the_paragraph_a_post_opens_with(self):
        self.assertEqual(cap_of(f'<p>A {LONG}</p><p>B {LONG}</p>'), 'A Words enou')

    def test_not_on_a_line_above_it(self):
        self.assertEqual(cap_of(f'<p>Work-in-progress</p><p>B {LONG}</p>'), 'B Words enou')

    def test_nor_on_a_note_set_off_by_a_rule_however_long(self):
        self.assertEqual(cap_of(f'<p><i>N {LONG}</i></p><hr><p>B {LONG}</p>'), 'B Words enou')

    def test_nor_on_what_the_masthead_says(self):
        self.assertEqual(cap_of(f'<div class="pp-kicker-source">K</div><p class="pp-dek-source">D {LONG}</p><p>B {LONG}</p>'),
                         'B Words enou')

    def test_a_post_of_one_line_has_none(self):
        self.assertIsNone(cap_of('<p>or: in defense of something</p>'))

    def test_nor_one_that_opens_with_a_video_and_a_heading(self):
        self.assertIsNone(cap_of('<div class="hls-video-player"></div><div class="mw-heading mw-heading2"><h2>One</h2></div>'
                                 f'<p>B {LONG}</p>'))

    def test_a_list_or_a_picture_between_is_no_heading(self):
        self.assertEqual(cap_of(f'<p>A line.</p><ul><li>{LONG}</li></ul><figure><img src="x"></figure><p>B {LONG}</p>'),
                         'B Words enou')

    def test_a_paragraph_inside_something_else_is_not_the_posts_own(self):
        self.assertEqual(cap_of(f'<blockquote><p>Q {LONG}</p></blockquote><p>B {LONG}</p>'), 'B Words enou')

    def test_what_is_in_a_comment_or_a_style_is_not_markup(self):
        self.assertEqual(cap_of(f'<!-- <p>C {LONG}</p> --><style>p > a {{ color: red }}</style><p>B {LONG}</p>'), 'B Words enou')

    def test_the_last_paragraph_can_be_it(self):
        self.assertEqual(cap_of(f'<p>A line.</p><p>B {LONG}</p>'), 'B Words enou')

    def test_a_style_between_a_note_and_its_rule_changes_nothing(self):
        # The wiki's rule blanks styles and scripts before it looks, so it never sees one: nor does this.
        self.assertEqual(cap_of(f'<p>N {LONG}</p><style>.x {{ color: red }}</style><hr><p>B {LONG}</p>'), 'B Words enou')

    def test_one_that_is_not_shown_here_takes_it_and_no_other_does(self):
        # Three paragraphs are shown at most: a letter the page sets further down isn't moved up to one of them.
        self.assertIsNone(cap_of('<p>One short line of words, forty and more.</p>' * 4 + f'<p>B {LONG}</p>'))

    def test_any_article_is_told_nothing_of_it(self):
        self.assertNotIn('cap', lead_of(PAGE, BASE))


class PostOfTest(TestCase):
    """A post's masthead, read from the wiki's card of it (Justin, 13 Nov, #pickipedia-style-and-main-page)."""

    def test_which_titles_are_posts(self):
        for title in ('User:JMyles/My Long Forgotten Dream', 'user:JMyles/letters-to-emergents/13'):
            self.assertTrue(is_post(title), title)
        for title in ('User:JMyles', 'User:JMyles/', 'Kuba Hejhal', 'Song:August', 'AC/DC', ''):
            self.assertFalse(is_post(title), title)

    def test_the_masthead_as_the_wiki_says_it(self):
        self.assertEqual(post_of(POST_CARD, BASE), {
            'headline': 'My Long Forgotten Dream', 'kicker': '', 'dek': '',
            'author': {'name': 'Justin Holmes', 'url': f'{BASE}/wiki/User:JMyles',
                       'avatar': f'{BASE}/images/thumb/a/ab/Justin.jpg/96px-Justin.jpg'},
            'published': '29 January 2026', 'poster': False, 'reads': "8 minutes' read"})
        short = {**POST_CARD, 'post': {**POST_CARD['post'], 'minutes': 1, 'kicker': '  Letters to\nemergents ',
                                       'published': 'when'}}
        got = post_of(short, BASE)
        self.assertEqual((got['reads'], got['kicker'], got['published']), ("a minute's read", 'Letters to emergents', ''))

    def test_only_the_wikis_own_addresses(self):
        card = {**POST_CARD, 'post': {**POST_CARD['post'], 'author': {
            'name': 'Justin Holmes', 'url': 'javascript:alert(1)', 'avatar': 'https://example.com/face.jpg'}}}
        self.assertEqual(post_of(card, BASE)['author'], {'name': 'Justin Holmes', 'url': '', 'avatar': ''})

    def test_anything_else_is_no_masthead(self):
        for card in ({**POST_CARD, 'kind': 'page'}, {'kind': 'post'}, {'kind': 'post', 'post': {'headline': ' '}},
                     {'error': {'code': 'badvalue'}}, None, 'post'):
            self.assertIsNone(post_of(card, BASE), card)


@override_settings(PICKIPEDIA_URL=BASE)
class PostPageTest(TestCase):
    """On its tiding's page a post opens under the masthead its own page has."""

    def setUp(self):
        cache.clear()
        justin = ThinkingEntity.objects.create(name='justin', is_biological_human=True)
        mood = Mood.objects.create(slug='general', title='general')
        said = Message.objects.create(id=uuid.uuid4(), sender=justin, mood=mood, content=POST_URL,
                                      source_file='mood-web', timestamp=1)
        self.tiding = Tiding.objects.create(message=said, url=POST_URL, by=justin, title='My Long Forgotten Dream')

    def wiki(self, page=PAGE):
        answer = mock.Mock()
        answer.json.return_value = {'parse': {'title': 'x', 'text': page}}
        return mock.patch('requests.get', return_value=answer)

    def wiki_with_cards(self, card=POST_CARD, page=PAGE):
        def answer(url, **asked):
            got = mock.Mock()
            got.json.return_value = ({'pagecard': [card]} if asked['params']['action'] == 'pagecard'
                                     else {'parse': {'title': 'x', 'text': page}})
            return got
        return mock.patch('requests.get', side_effect=answer)

    def article(self, html, opens):
        start = html.index(opens)
        return html[start:html.index('</article>', start)]

    def test_a_post_opens_under_its_masthead(self):
        with self.wiki_with_cards() as got:
            html = self.client.get(f'/tidings/{self.tiding.id}/?embed=1').content.decode()
        self.assertEqual([c.kwargs['params']['action'] for c in got.call_args_list], ['parse', 'pagecard'])
        self.assertEqual(got.call_args.kwargs['params']['titles'], 'User:JMyles/My Long Forgotten Dream')
        article = html[html.index('<article class="wikilead broadside more">'):]
        self.assertIn(f'<h2 class="bs-title"><a href="{POST_URL}" target="_blank" rel="noopener">My Long Forgotten Dream</a></h2>', article)
        self.assertIn(f'<img class="bs-face" src="{BASE}/images/thumb/a/ab/Justin.jpg/96px-Justin.jpg" alt=""', article)
        self.assertIn(f'<a class="bs-author" href="{BASE}/wiki/User:JMyles" target="_blank" rel="noopener">Justin Holmes</a>', article)
        self.assertIn('<div class="bs-meta">29 January 2026 · 8 minutes&#x27; read</div>', article)
        self.assertLess(article.index('class="bs-byline"'), article.index('Today, we merge the last open commits of'))
        # The large first letter: not on the dateline, on the first paragraph long enough to stand beside it.
        self.assertIn('<p><i>11 Nov 2026</i></p>', article)
        self.assertIn('<p class="cap">Today, we merge the last open commits of', article)
        self.assertEqual(article.count('class="cap"'), 1)
        self.assertIn('Keep reading on PickiPedia →', article)
        self.assertNotIn('bs-kicker', article)

    def test_a_wiki_with_no_cards_yet_opens_it_as_any_article(self):
        with self.wiki():  # an older wiki: it answers the same to whatever is asked, and has no pagecard
            html = self.client.get(f'/tidings/{self.tiding.id}/?embed=1').content.decode()
        self.assertIn('<article class="wikilead">', html)
        self.assertIn('Read the rest on PickiPedia →', html)
        self.assertNotIn('bs-byline', html[html.index('<article class="wikilead">'):])
        self.assertNotIn('class="cap"', html)

    def test_nothing_the_wiki_says_is_markup_here(self):
        card = {**POST_CARD, 'post': {**POST_CARD['post'], 'headline': '<script>alert(1)</script>', 'dek': '<b>dek</b>'}}
        with self.wiki_with_cards(card):
            html = self.client.get(f'/tidings/{self.tiding.id}/?embed=1').content.decode()
        self.assertIn('&lt;script&gt;alert(1)&lt;/script&gt;</a></h2>', html)
        self.assertIn('<p class="bs-dek">&lt;b&gt;dek&lt;/b&gt;</p>', html)

    def test_what_the_masthead_says_is_said_once(self):
        card = {**POST_CARD, 'post': {**POST_CARD['post'], 'kicker': 'Field notes',
                                      'dek': 'What the piece is about, in a line, with a link.'}}
        with self.wiki_with_cards(card, DEK_PAGE):
            html = self.client.get(f'/tidings/{self.tiding.id}/?embed=1').content.decode()
        article = self.article(html, '<article class="wikilead broadside">')
        self.assertIn('<p class="bs-kicker">Field notes</p>', article)
        self.assertIn('<p class="bs-dek">What the piece is about, in a line, with a link.</p>', article)
        self.assertEqual(article.count('What the piece is about'), 1)
        self.assertEqual(article.count('Field notes'), 1)
        # The words under it are the piece's own; and no large letter past a heading, here as on its own page.
        self.assertIn('<p>There are two ways to go about it', article)
        self.assertNotIn('class="cap"', article)

    def test_with_no_masthead_its_dek_is_still_among_its_words(self):
        with self.wiki(DEK_PAGE):  # an older wiki, with no card to give: nothing here says the dek but the words
            html = self.client.get(f'/tidings/{self.tiding.id}/?embed=1').content.decode()
        article = self.article(html, '<article class="wikilead">')
        self.assertIn('<p>What the piece is about, in a line, with <a class="wiki"', article)

    def test_its_links_are_underlined_as_its_own_page_underlines_them(self):
        with self.wiki_with_cards():
            html = self.client.get(f'/tidings/{self.tiding.id}/?embed=1').content.decode()
        rule = html[html.index('.wikilead.broadside a.wiki, .wikilead.broadside a.ext {'):]
        self.assertIn('text-decoration: underline;', rule[:rule.index('}')])


SHORT = ('<div class="mw-parser-output"><p>One of the few rights I believe is absolute is the right to copy ideas/sounds/'
         'energies to which you are <a href="/wiki/A/B" title="x">otherwise</a> privy.</p><p>You can learn our tradition - and '
         'make it your own.</p><p>The <b>core</b> of peace &amp; justice.</p>\n<!-- limit report --></div>')
CARD = {'kind': 'post', 'post': {'headline': 'The Right To Copy', 'kicker': '', 'dek': '', 'minutes': 1, 'poster': True,
                                 'published': '2026-12-28T01:27:20Z',
                                 'author': {'name': 'Some Picker', 'url': f'{BASE}/wiki/User:Picker', 'avatar': None}}}


class BandsTest(TestCase):

    def test_every_paragraph_is_a_band_its_words_as_written(self):
        found = bands(SHORT, BASE)
        self.assertEqual(len(found), 3)
        self.assertIn('ideas/<wbr>sounds/<wbr>energies', found[0]['html'])
        self.assertIn(f'href="{BASE}/wiki/A/B"', found[0]['html'])  # an address is not broken
        self.assertNotIn('<a', found[0]['plain'])
        self.assertIn('otherwise privy.', found[0]['plain'])
        self.assertEqual(found[2]['html'], 'The <b>core</b> of peace &amp; justice.')
        self.assertLess(float(found[2]['n']), float(found[0]['n']))  # shorter is louder
        self.assertEqual([b['w'] for b in found], [9, 9, 8])

    def test_a_paragraph_that_is_one_link_is_a_band_too(self):
        self.assertEqual(len(bands('<div class="mw-parser-output"><p>A line.</p><p><a href="/wiki/A">A</a></p></div>', BASE)), 2)

    def test_not_a_poster_after_all(self):
        for html in ('<p>A line.</p><h2>Next</h2><p>More.</p>', '<p>A line.</p>' * 9, '<p>' + 'word ' * 260 + '</p>', ''):
            self.assertEqual(bands(f'<div class="mw-parser-output">{html}</div>', BASE), [])


class PosterPageTest(TestCase):
    """A short post marked __POSTER__, on Tidings: its first band on the list, all of it on its page."""

    def setUp(self):
        cache.clear()
        self.justin, _ = ThinkingEntity.objects.get_or_create(name='justin', defaults={'is_biological_human': True})
        self.url = f'{BASE}/wiki/User:Picker/The_Right_To_Copy'
        said = Message.objects.create(id=uuid.uuid4(), sender=self.justin, mood=Mood.objects.create(slug='general', title='general'),
                                      content=self.url, source_file='mood-web', timestamp=1)
        self.tiding = Tiding.objects.create(message=said, url=self.url, by=self.justin, title='User:Picker/The Right To Copy')
        # A reading made behind the page is made at once here.
        spawn = mock.patch('conversations.services.mood_cache.spawn', side_effect=lambda fn, *args: fn(*args))
        spawn.start()
        self.addCleanup(spawn.stop)

    def wiki(self, text=SHORT, card=CARD):
        def get(url, params=None, **kwargs):
            answer = mock.Mock()
            answer.json.return_value = {'parse': {'text': text}} if params['action'] == 'parse' else {'pagecard': [card]}
            return answer
        return mock.patch('requests.get', side_effect=get)

    def page(self, path=''):
        return self.client.get(f'/tidings/{path}?embed=1').content.decode()

    def test_its_page_is_the_poster(self):
        with self.wiki():
            html = self.page(f'{self.tiding.id}/')
        self.assertEqual(html.count('<p class="band"'), 3)
        self.assertNotIn('<article class="wikilead', html)
        self.assertNotIn('<a class="title"', html)
        self.assertIn('Some Picker', html)
        self.assertIn('28 December 2026', html)

    def test_the_list_never_waits_for_the_wiki_and_draws_it_at_the_next_look(self):
        with self.wiki():
            first, second = self.page(), self.page()
        self.assertIn('>User:Picker/The Right To Copy</a>', first)
        self.assertIn('<span class="band">One of the few rights', second)
        self.assertEqual(second.count('<span class="band stripe"'), 2)
        self.assertNotIn('<a class="title"', second)

    def test_a_silent_wiki_leaves_what_was_drawn(self):
        with self.wiki():
            self.page()
        with mock.patch('requests.get', side_effect=OSError('down')), \
             mock.patch('conversations.services.wiki_lead.time.time', return_value=time.time() + 3600):
            self.page()
            self.assertIn('<span class="band">', self.page())

    def test_an_edit_is_on_the_list_at_the_next_look(self):
        from conversations.services import wiki_changes
        with self.wiki():
            self.page()
        with self.wiki(SHORT.replace('One of the few', 'One of the many')):
            wiki_changes.forget('User:Picker/The_Right_To_Copy')
            self.assertIn('One of the many', self.page())
        with self.wiki(card={**CARD, 'post': {**CARD['post'], 'poster': False}}):
            wiki_changes.forget('User:Picker/The_Right_To_Copy')
            self.assertNotIn('<span class="band">', self.page())

    def test_a_post_that_is_no_poster_opens_as_posts_do(self):
        with self.wiki(card={**CARD, 'post': {**CARD['post'], 'poster': False}}):
            html = self.page(f'{self.tiding.id}/')
        self.assertIn('<article class="wikilead broadside', html)
        self.assertNotIn('class="band"', html)

    def test_its_type_is_served(self):
        got = self.client.get('/moods/caprasimo.woff2')
        self.assertEqual((got.status_code, got['Content-Type'], got.content[:4]), (200, 'font/woff2', b'wOF2'))
