"""An old link to one of our servers under cryptograss.live (lapsed 13 Dec 2026) is drawn to its pickipedia.xyz name,
its words left as written (Justin, #ops, 14 Dec 2026)."""

from django.test import SimpleTestCase, TestCase, override_settings

from conversations.services.mood_view import moved, render_html


class MovedTest(SimpleTestCase):

    def test_our_servers_move(self):
        for old, new in (
                ('https://magenta.cryptograss.live/moods/ops/', 'https://magenta.pickipedia.xyz/moods/ops/'),
                ('https://memory-lane.maybelle.cryptograss.live/api/x', 'https://memory-lane.maybelle.pickipedia.xyz/api/x'),
                ('https://maybelle.cryptograss.live:8081/build-previews/a', 'https://maybelle.pickipedia.xyz:8081/build-previews/a'),
                ('https://folders.hunter.cryptograss.live/ops/a.png', 'https://folders.hunter.pickipedia.xyz/ops/a.png'),
                ('http://justin1.hunter.cryptograss.live', 'https://justin1.hunter.pickipedia.xyz'),
                ('https://ipfs.delivery-kid.cryptograss.live/ipfs/Qm', 'https://ipfs.delivery-kid.pickipedia.xyz/ipfs/Qm'),
                ('https://MAGENTA.cryptograss.live/?a=1#b', 'https://MAGENTA.pickipedia.xyz/?a=1#b')):
            with self.subTest(old=old):
                self.assertEqual(moved(old), new)

    def test_everything_else_stays(self):
        for url in ('https://cryptograss.live/blox-office/', 'https://www.cryptograss.live/',
                    'https://pickipedia.cryptograss.live/wiki/Doc_Watson', 'https://magenta.pickipedia.xyz/moods/ops/',
                    'https://magenta.cryptograss.live.evil.example/x', 'https://evilmagenta.cryptograss.live.example/',
                    'https://example.com/?u=https://magenta.cryptograss.live/'):
            with self.subTest(url=url):
                self.assertEqual(moved(url), url)


class DrawnTest(TestCase):

    def test_a_bare_link_goes_to_the_new_host_and_reads_as_written(self):
        out = render_html('see https://folders.hunter.cryptograss.live/ops/ for the pictures', set())
        self.assertIn('href="https://folders.hunter.pickipedia.xyz/ops/"', out)
        self.assertIn('>https://folders.hunter.cryptograss.live/ops/</a>', out)
        self.assertNotIn('href="https://folders.hunter.cryptograss.live', out)

    def test_a_markdown_link_too(self):
        out = render_html('[the ramp](https://magenta.cryptograss.live/ramp/)', set())
        self.assertIn('href="https://magenta.pickipedia.xyz/ramp/"', out)

    def test_the_band_site_is_left(self):
        out = render_html('https://cryptograss.live/blox-office/', set())
        self.assertIn('href="https://cryptograss.live/blox-office/"', out)


@override_settings(MAGENTA_PUBLIC_URL='https://magenta.example')
class DayReportTest(SimpleTestCase):

    def test_its_mood_links_are_magentas_public_address(self):
        from conversations.services import day_report
        self.assertEqual(day_report._magenta(), 'https://magenta.example')
