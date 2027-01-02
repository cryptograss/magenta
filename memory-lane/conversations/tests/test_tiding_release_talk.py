"""A release on Tidings, talked about by the moment (Justin, 3 Nov: "timecoded comments first ... get that
new video posted as a tiding"): its line in a feed Mood is what's promoted; its page plays it."""

import json
import uuid
from unittest import mock

from django.core.cache import cache
from django.test import Client, TestCase, override_settings

from conversations.models import ConversationParticipant, Message, Mood, ThinkingEntity, Tiding
from conversations.services import links, mood_auth, tiding_links

CID = 'QmbYnW2BpVxwvJZDE3e4iaJcH3xn1QDugRZuofuv1JDkJg'
PAGE = f'https://pickipedia.xyz/wiki/Release:{CID}'


class _Release(TestCase):

    def setUp(self):
        cache.clear()
        links._memo.update(at=0.0, index=None)
        self.justin = ThinkingEntity.objects.create(name='justin', is_biological_human=True)
        self.mood = Mood.objects.create(slug='general', title='general')
        system, _ = ConversationParticipant.objects.get_or_create(name='system', defaults={'participant_type': 'system'})
        self.line = Message.objects.create(
            id=uuid.uuid4(), sender=system, mood=self.mood, source_file='release', timestamp=1,
            content={'type': 'release', 'rcid': 9, 'cid': CID, 'page': f'Release:{CID}',
                     'title': 'Do you use AI subtitiles?', 'by': 'JMyles', 'kind': 'video', 'at': ''})

    def client_for(self, who):
        _, token = mood_auth.enrol_device(who, 'laptop', tier='key')
        client = Client()
        client.cookies[mood_auth.COOKIE] = token
        return client

    def post(self, client, body):
        return client.post('/api/tidings/release/', json.dumps(body), content_type='application/json')


@override_settings(MOOD_ADMINS=('justin',), PICKIPEDIA_URL='https://pickipedia.xyz')
class ReleaseTalkTest(_Release):

    def test_a_release_line_says_its_title_and_page(self):
        self.assertEqual(tiding_links.said_of(self.line), f'Do you use AI subtitiles? {PAGE}')
        self.assertEqual(tiding_links.links_in(tiding_links.said_of(self.line)), [PAGE])

    def test_a_release_page_plays_as_a_release(self):
        embed = tiding_links.embed_of(PAGE)
        self.assertEqual(embed['kind'], 'release')
        self.assertEqual(embed['hls'], f'https://ipfs.delivery-kid.pickipedia.xyz/ipfs/{CID}/master.m3u8')
        self.assertEqual(tiding_links.embed_of('https://pickipedia.xyz/wiki/Release:Bafybeigdyrzt5sfp7udm7hu76uh7y26nf3efuylqabf3oclgtqy55fbzdi')['cid'],
                         'bafybeigdyrzt5sfp7udm7hu76uh7y26nf3efuylqabf3oclgtqy55fbzdi')
        self.assertIsNone(tiding_links.release_cid('https://pickipedia.xyz/wiki/Some_Page'))
        self.assertIsNone(tiding_links.embed_of('https://pickipedia.xyz/wiki/Release:<script>'))

    def test_promoting_a_release_by_its_cid_once_signed_in(self):
        self.assertEqual(self.post(Client(), {'cid': CID}).status_code, 401)
        client = self.client_for(self.justin)
        first = self.post(client, {'cid': CID})
        self.assertEqual(first.status_code, 201)
        tiding = Tiding.objects.get()
        self.assertEqual((tiding.message_id, tiding.url, tiding.title), (self.line.id, PAGE, 'Do you use AI subtitiles?'))
        self.assertEqual(self.post(client, {'cid': CID}).status_code, 200)  # once
        self.assertEqual(Tiding.objects.count(), 1)
        self.assertEqual(self.post(client, {'cid': 'QmNotAReleaseWeHaveALineFor000000000000000000'}).status_code, 404)
        self.assertEqual(self.post(client, {'cid': '../etc'}).status_code, 400)
        self.assertEqual(tiding_links.released(), {CID: str(tiding.id)})
        listed = tiding_links.listed()
        self.assertEqual((len(listed), listed[0]['release']), (1, CID))

    def test_its_page_plays_it_and_talks_by_the_moment(self):
        client = self.client_for(self.justin)
        mock.patch('conversations.services.tidings.release_info', return_value={}).start()
        self.addCleanup(mock.patch.stopall)
        tid = self.post(client, {'cid': CID}).json()['id']
        said = client.post(f'/api/tidings/{tid}/comments/', json.dumps({'text': '0:12 the subtitles question lands'}),
                           content_type='application/json')
        self.assertIn(said.status_code, (200, 201))
        page = client.get(f'/tidings/{tid}/?embed=1').content.decode()
        self.assertIn(f'data-hls="https://ipfs.delivery-kid.pickipedia.xyz/ipfs/{CID}/master.m3u8"', page)
        self.assertIn('class="moments"', page)
        self.assertIn('class="stamp"', page)
        self.assertIn('0:12 the subtitles question lands', page)
        self.assertNotIn('<div class="post">', page)  # a release line has no words besides its link
        self.assertIn('uploaded by JMyles · promoted by justin', page)  # its uploader's, not the system's

    def test_a_warned_video_plays_behind_its_veil_with_no_picture_anywhere(self):
        # Justin, 13 Nov: masked "with a warning wherever it appears".
        client = self.client_for(self.justin)
        mock.patch('conversations.services.tidings.release_info', return_value={}).start()
        mock.patch('conversations.services.embeds.warning', return_value='Flashing lights').start()
        self.addCleanup(mock.patch.stopall)
        tid = self.post(client, {'cid': CID}).json()['id']
        page = client.get(f'/tidings/{tid}/?embed=1').content.decode()
        self.assertIn('<div class="cw"><button type="button" class="cwveil" aria-label="Content warning: Flashing lights. '
                      'Show it">', page)
        self.assertLess(page.index('class="cwveil"'), page.index(f'data-hls="https://ipfs.delivery-kid.pickipedia.xyz/ipfs/{CID}/master.m3u8"'))
        self.assertIn('poster=""', page)
        self.assertNotIn('poster.jpg', page)
        self.assertEqual(tiding_links.listed()[0]['poster'], '')
        self.assertIsNone(tiding_links.card(tid)['image'] or None)

    def test_tidings_tiles_offer_it_then_point_at_its_talk(self):
        release = {'cid': CID, 'title': 'Do you use AI subtitiles?', 'kind': 'video', 'video': True, 'by': 'JMyles',
                   'at': '2026-11-02T03:08:23Z', 'page': PAGE, 'poster': ''}
        client = self.client_for(self.justin)
        with mock.patch('conversations.services.tidings.release_tidings', return_value=[release]), \
             mock.patch('conversations.services.tidings.picture_tidings', return_value=[]):
            before = client.get('/tidings/?embed=1').content.decode()
            self.assertIn(f'data-cid="{CID}"', before)
            tid = self.post(client, {'cid': CID}).json()['id']
            after = client.get('/tidings/?embed=1').content.decode()
        self.assertNotIn(f'class="chip torel" data-cid="{CID}"', after)
        self.assertIn(f'/tidings/{tid}/?embed=1" title="Its page on Tidings', after)


YAML = f"""blockheight: 26319913
performers:
- Justin Myles Holmes
release_type: video
title: 'Do you use AI subtitiles?  '
description: Asked at the kitchen table.
commentary:
  - by: SkymanJenkins
    role: uploader
    text: The question that started it.
transcode:
  output_width: 1080
  output_height: 1920
upload_blockheight: 26323190
uploaded_by: wiki:JMyles
"""
SRT = """1
00:00:01,600 --> 00:00:04,000
<v Justin>Do you use AI subtitles?
"""


class FakeWiki:
    def __init__(self, pages):
        self.pages, self.asked = pages, []

    def get(self, url, params=None, **kw):
        self.asked.append(params)
        titles = params['titles'].split('|')
        found = [{'title': t, 'revisions': [{'slots': {'main': {'content': self.pages[t]}}}]} if t in self.pages
                 else {'title': t, 'missing': True} for t in titles]
        return mock.Mock(json=lambda: {'query': {'pages': found}})


@override_settings(MOOD_ADMINS=('justin',), PICKIPEDIA_URL='https://pickipedia.xyz')
class OneTidingPerReleaseTest(_Release):
    """However a release is promoted -- its tile, its feed line, its link said in any Mood -- it's one Tiding,
    with one page and one set of comments (Justin, 3 Nov)."""

    def setUp(self):
        super().setUp()
        self.elsewhere = Mood.objects.create(slug='elsewhere', title='elsewhere')
        self.said = Message.objects.create(id=uuid.uuid4(), sender=self.justin, mood=self.elsewhere,
                                           timestamp=2, content=f'look at this {PAGE}')
        mock.patch('conversations.services.tidings.release_info', return_value={}).start()
        self.addCleanup(mock.patch.stopall)

    def test_its_link_said_elsewhere_lands_on_the_same_tiding(self):
        first, new = tiding_links.promote_release(CID, self.justin)
        again, new_again = tiding_links.promote(self.said, self.justin, url=PAGE, with_news=True)
        self.assertTrue(new)
        self.assertEqual((again.id, new_again), (first.id, False))
        self.assertEqual(Tiding.objects.count(), 1)

    def test_its_link_said_first_is_what_the_tile_finds(self):
        Message.objects.filter(id=self.line.id).delete()  # older than the feed: no line at all
        said, new = tiding_links.promote(self.said, self.justin, url=PAGE, with_news=True)
        found, new_again = tiding_links.promote_release(CID, self.justin)
        self.assertEqual((found.id, new, new_again), (said.id, True, False))
        self.assertEqual(tiding_links.released(), {CID: str(said.id)})

    def test_a_cidv1_line_is_found_from_its_pinned_form(self):
        v1 = 'bafybeigdyrzt5sfp7udm7hu76uh7y26nf3efuylqabf3oclgtqy55fbzdi'
        titled = 'B' + v1[1:]  # as the wiki titles it
        line = Message.objects.create(id=uuid.uuid4(), sender=self.line.sender, mood=self.mood, source_file='release',
                                      timestamp=3, content={'type': 'release', 'cid': titled, 'page': f'Release:{titled}',
                                                            'title': 'v1', 'by': 'JMyles'})
        tiding, new = tiding_links.promote_release(v1, self.justin)
        self.assertEqual((tiding.message_id, new), (line.id, True))
        self.assertEqual(tiding_links.release_tiding(titled).id, tiding.id)
        self.assertEqual(tiding_links.released()[v1], str(tiding.id))


class ReleaseInfoTest(TestCase):

    def setUp(self):
        cache.clear()

    @override_settings(PICKIPEDIA_URL='https://pickipedia.xyz')
    def test_what_its_release_page_says(self):
        from conversations.services import tidings
        wiki = FakeWiki({f'Release:{CID}': YAML, f'Release:{CID}/captions': SRT})
        info = tidings.release_info(CID, http=wiki)
        self.assertEqual(info['title'], 'Do you use AI subtitiles?')
        self.assertEqual((info['by'], info['upload_block_s'], info['portrait']), ('JMyles', '26,323,190', True))
        self.assertEqual(info['performers'][0]['name'], 'Justin Myles Holmes')
        self.assertEqual(info['description'], 'Asked at the kitchen table.')
        self.assertEqual(info['commentary'], [{'by': 'SkymanJenkins', 'role': 'uploader', 'text': 'The question that started it.'}])
        self.assertTrue(info['captions'].startswith('WEBVTT\n\n1\n00:00:01.600 --> 00:00:04.000'))
        self.assertEqual(tidings.release_info(CID, http=FakeWiki({})), info)  # kept
        self.assertEqual(len(wiki.asked), 1)

    def test_no_wiki_no_details_but_it_plays(self):
        from conversations.services import tidings

        class Down:
            def get(self, *a, **k):
                raise OSError('down')
        self.assertEqual(tidings.release_info(CID, http=Down()), {})
        self.assertEqual(tidings.to_webvtt('no cues here'), '')
        self.assertEqual(tidings.to_webvtt('WEBVTT\n\n00:01.000 --> 00:02.000\nhi'), 'WEBVTT\n\n00:01.000 --> 00:02.000\nhi\n')


@override_settings(MOOD_ADMINS=('justin',), PICKIPEDIA_URL='https://pickipedia.xyz')
class ReleaseStageTest(_Release):

    def test_its_page_is_a_stage(self):
        from conversations.services import tidings
        info = tidings._release_info(CID, http=FakeWiki({f'Release:{CID}': YAML, f'Release:{CID}/captions': SRT}))
        client = self.client_for(self.justin)
        with mock.patch('conversations.services.tidings.release_info', return_value=info):
            tid = self.post(client, {'cid': CID}).json()['id']
            page = client.get(f'/tidings/{tid}/?embed=1').content.decode()
        self.assertIn('class="stage portrait"', page)
        self.assertIn('id="captionsVtt"', page)
        self.assertIn('Justin Myles Holmes</a>', page)
        self.assertIn('Asked at the kitchen table.', page)
        self.assertIn('The question that started it.', page)
        self.assertIn('at block 26,323,190', page)
        self.assertIn('class="momentsec"', page)
        self.assertIn('captions on · <a', page)

    def test_its_row_on_tidings_shows_its_still(self):
        client = self.client_for(self.justin)
        with mock.patch('conversations.services.tidings.release_tidings', return_value=[]), \
             mock.patch('conversations.services.tidings.picture_tidings', return_value=[]):
            tid = self.post(client, {'cid': CID}).json()['id']
            listing = client.get('/tidings/?embed=1').content.decode()
        self.assertIn(f'<a class="rthumb" href="/tidings/{tid}/?embed=1"', listing)
        self.assertIn(f'src="https://ipfs.delivery-kid.pickipedia.xyz/ipfs/{CID}/poster.jpg"', listing)


@override_settings(MOOD_ADMINS=('justin',), PICKIPEDIA_URL='https://pickipedia.xyz')
class FollowAndTidyTest(_Release):
    """Justin, 3 Nov: a deleted comment nothing answered is gone, not '[deleted]'; a quality row like the
    Moods'; and the video follows you out of the page (the one page's small player)."""

    def setUp(self):
        super().setUp()
        mock.patch('conversations.services.tidings.release_info', return_value={}).start()
        self.addCleanup(mock.patch.stopall)
        self.tiding, _ = tiding_links.promote_release(CID, self.justin)

    def say(self, text, parent=None, deleted=False):
        from conversations.models import TidingComment
        return TidingComment.objects.create(tiding=self.tiding, by=self.justin, text='[deleted]' if deleted else text,
                                            parent=parent, changed='deleted' if deleted else '')

    def test_a_deleted_comment_nothing_answers_is_gone(self):
        self.say('1:00 alone, then deleted', deleted=True)
        answered = self.say('0:30 answered, then deleted', deleted=True)
        self.say('0:31 the answer', parent=answered)
        self.say('0:40 kept')
        tree = tiding_links.discussion(self.tiding.id)['comments']
        self.assertEqual([(n['changed'], [r['text'] for r in n['replies']]) for n in tree],
                         [('deleted', ['0:31 the answer']), ('', [])])
        self.assertEqual(tiding_links.listed()[0]['comments'], 2)  # the two that still say something

    def test_its_page_has_a_quality_row_and_hands_off(self):
        page = self.client_for(self.justin).get(f'/tidings/{self.tiding.id}/?embed=1').content.decode()
        self.assertIn('<div class="quality" aria-label="Quality" hidden></div>', page)
        self.assertIn('id="tidingTitle"', page)
        self.assertIn('window.magentaHandoff', page)
        self.assertIn('mini.take(tidingId)', page)

    def test_the_one_page_has_the_small_player(self):
        from django.template.loader import get_template
        source = get_template('conversations/moods.html').template.source
        self.assertIn('window.magentaMini = {', source)
        self.assertIn('w.magentaHandoff()', source)  # leaving Tidings hands it over
        self.assertIn("if (name === 'tidings' && left !== 'tidings') miniHome();", source)

    def test_a_mood_makes_room_for_the_small_player(self):
        """Justin, 4 Nov: "can the text wrap around the video instead of underlapping it?" The Mood's column
        moves over beside it (the side it's on), and it's measured again whenever it, or the Mood, moves."""
        from django.template.loader import get_template
        source = get_template('conversations/moods.html').template.source
        self.assertIn('function miniDodge()', source)
        self.assertIn("main.style[onRight ? 'paddingRight' : 'paddingLeft']", source)
        self.assertIn("observe(main, { box: 'border-box' })", source)  # not woken by the room it makes
        self.assertIn('body:not(.in-section) .miniplayer.dodged:not(.moved) { bottom: 16px; }', source)
        self.assertIn("if (!bar || e.target.closest('.miniclose')) return;", source)  # its title drags it too

    def test_signed_out_it_follows_too_and_its_title_is_its_own_page(self):
        """Justin, 4 Nov: "even if the user is not signed in, I still want the video to follow them", and "the
        title of the tiding needs to be a link to the tiding, not to the release page"."""
        page = self.client.get(f'/tidings/{self.tiding.id}/?embed=1').content.decode()  # nobody signed in
        self.assertIn('window.magentaPlaying', page)
        self.assertIn('window.magentaHandoff', page)
        self.assertIn(f'<h1><a class="title" href="/tidings/{self.tiding.id}/"', page)
        self.assertIn('>its Release page</a>', page)  # the Release page keeps its own link

    def test_it_follows_across_a_whole_page_load(self):
        """The logo, signing in and coming back, a reload: what's playing waits in the tab, and plays on; back
        at that very tiding, its own player takes it."""
        from django.template.loader import get_template
        source = get_template('conversations/moods.html').template.source
        self.assertIn("addEventListener('pagehide', () => {", source)
        self.assertIn('sessionStorage.setItem(MINI_CARRY', source)
        self.assertIn('w.magentaPlaying()', source)
        self.assertIn('if (mini.carried && mini.carried.id === id)', source)
        self.assertIn('if (v.readyState < 1) return { ...mini.state };', source)  # not loaded yet: still where it was
        # Back to a tiding's own page is Tidings at that page, not a Mood called "tidings".
        self.assertIn("const tidingAt = location.pathname.match(/^\\/tidings\\/([0-9a-f-]{36})\\/?$/);", source)
        # ☰ on a phone, from a section, is the Moods.
        self.assertIn("if (document.body.classList.contains('in-section')) {\n      showSection('moods', true);", source)


TORRENT_YAML = YAML + """bittorrent_infohash: 2F1BEA2EB182412CD2612E13CE06B83C11DDBCC6
bittorrent_trackers:
- udp://tracker.opentrackr.org:1337/announce
bittorrent_webseeds:
- https://ipfs.delivery-kid.pickipedia.xyz/ipfs/QmbYnW2BpVxwvJZDE3e4iaJcH3xn1QDugRZuofuv1JDkJg
bittorrent_torrent_url: https://delivery-kid.pickipedia.xyz/torrent/2f1bea2eb182412cd2612e13ce06b83c11ddbcc6.torrent
"""


@override_settings(MOOD_ADMINS=('justin',), PICKIPEDIA_URL='https://pickipedia.xyz')
class ReleaseTorrentTest(_Release):
    """Justin, 8 Nov: a release's tiding showed IPFS and no BitTorrent; BitTorrent is the bigger pick."""

    def test_the_magnet_is_built_as_the_release_page_builds_it(self):
        from conversations.services import tidings
        info = tidings._release_info(CID, http=FakeWiki({f'Release:{CID}': TORRENT_YAML}))
        t = info['torrent']
        self.assertEqual(t['infohash'], '2f1bea2eb182412cd2612e13ce06b83c11ddbcc6')
        self.assertEqual(t['magnet'],
                         'magnet:?xt=urn:btih:2f1bea2eb182412cd2612e13ce06b83c11ddbcc6'
                         '&dn=Do%20you%20use%20AI%20subtitiles%3F'
                         '&tr=udp%3A%2F%2Ftracker.opentrackr.org%3A1337%2Fannounce'
                         f'&ws=https%3A%2F%2Fipfs.delivery-kid.pickipedia.xyz%2Fipfs%2F{CID}')
        self.assertEqual(t['file'], 'https://delivery-kid.pickipedia.xyz/torrent/2f1bea2eb182412cd2612e13ce06b83c11ddbcc6.torrent')

    def test_no_infohash_no_torrent(self):
        from conversations.services import tidings
        self.assertIsNone(tidings._release_info(CID, http=FakeWiki({f'Release:{CID}': YAML}))['torrent'])
        self.assertIsNone(tidings.torrent_of({'bittorrent_infohash': 'not-a-hash'}))
        self.assertEqual(tidings.torrent_of({'bittorrent_infohash': 'ab' * 20,
                                             'bittorrent_torrent_url': 'javascript:alert(1)'})['file'], '')

    def page_with(self, yaml_text):
        from conversations.services import tidings
        info = tidings._release_info(CID, http=FakeWiki({f'Release:{CID}': yaml_text}))
        client = self.client_for(self.justin)
        with mock.patch('conversations.services.tidings.release_info', return_value=info):
            tid = self.post(client, {'cid': CID}).json()['id']
            return client.get(f'/tidings/{tid}/?embed=1').content.decode()

    def test_a_video_goes_into_rabbithole_playing_on_its_own_page_there(self):
        # Justin, #rabbithole, 15 Dec 2026: "what if you play a video from a tiding? Do we want to arrive at the
        # same ultimate state?" The address is the one Rabbithole has once that video is playing on its page.
        from conversations.services import tidings
        self.assertEqual(tidings.rabbithole_of(CID, video=True),
                         f'https://pickipedia.xyz/rabbithole/?v={CID}&track={CID}&play=1')
        # What was never transcoded is not a video: its page there, and nothing told to play.
        self.assertEqual(tidings.rabbithole_of(CID), f'https://pickipedia.xyz/rabbithole/?v={CID}')
        self.assertEqual(tidings._release_info(CID, http=FakeWiki({f'Release:{CID}': YAML}))['rabbithole'],
                         f'https://pickipedia.xyz/rabbithole/?v={CID}&track={CID}&play=1')
        page = self.page_with(YAML)
        self.assertIn(f'<div class="inrabbit"><a href="https://pickipedia.xyz/rabbithole/?v={CID}&amp;track={CID}&amp;play=1" '
                      'target="_blank" rel="noopener"', page)
        self.assertIn('Watch in Rabbithole', page)
        # Above the downloads: watching is the first thing to do with a video.
        self.assertLess(page.index('Watch in Rabbithole'), page.index('BitTorrent download'))
        # And this page's own player stops as it goes, so there is one sound.
        self.assertIn("inRabbit.addEventListener('click', () => v.pause())", page)

    def test_bittorrent_comes_first_and_loud(self):
        page = self.page_with(TORRENT_YAML)
        self.assertIn('class="bt" href="magnet:?xt=urn:btih:2f1bea2eb182412cd2612e13ce06b83c11ddbcc6', page)
        self.assertIn('⬇ Download with BitTorrent', page)
        self.assertIn('.torrent file</a>', page)
        self.assertLess(page.index('Download with BitTorrent'), page.index('>on IPFS</a>'))
        self.assertNotIn('still being made', page)

    def test_before_its_torrent_ipfs_is_the_way(self):
        page = self.page_with(YAML)
        self.assertNotIn('Download with BitTorrent', page)
        self.assertIn('The BitTorrent download is still being made.', page)
        self.assertIn(f'href="https://ipfs.delivery-kid.pickipedia.xyz/ipfs/{CID}', page)
