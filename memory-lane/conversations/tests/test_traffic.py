"""The stats section under the ▾: each site's traffic in three windows, counted on its own box.

Justin, #performance, 12 Nov (the section) and 22 Nov (the windows, and what they hold).
"""

from unittest import mock

from django.core.cache import cache
from django.test import TestCase

from conversations.services import mood_cache, traffic


def window(people=120, crawlers=300, ours=40, pages=(('/wiki/Doc_Watson', 90),),
           since='2026-11-22T01:00:00+00:00', hours=2, full=False):
    return {
        'since': since, 'hours': hours, 'full': full,
        'requests': {'people': people, 'crawlers': crawlers, 'ours': ours},
        'visits': {'people': 31, 'crawlers': 4, 'ours': 2}, 'views': 77,
        'bytes': 12345, 'status': {'2xx': 450, '4xx': 10},
        'pages': [{'what': what, 'n': n} for what, n in pages],
        'from': [{'what': 'www.reddit.com/r/bluegrass/comments/1abcd/the_connectome/', 'n': 24}],
        'followed': [{'what': '/wiki/Main_Page', 'n': 12}],
        'missing': [{'what': '/wiki/No_Such_Page', 'n': 3}],
        'clients': [{'what': 'mwclient', 'n': 1675265}, {'what': 'a browser', 'n': 41203}],
    }


def rollup(site='pickipedia'):
    return {'site': site, 'host': f'{site}.example', 'updated': '2026-11-22T01:40:00+00:00',
            'read': 212, 'since': '2026-11-22T01:00:00+00:00', 'catching_up': 3,
            'windows': {'3h': window(full=True, hours=3), '24h': window(people=900),
                        '7d': window(people=6000)}}


class FakeAnswer:
    def __init__(self, body, status=200):
        self._body, self.status_code = body, status

    def json(self):
        return self._body

    def raise_for_status(self):
        if self.status_code >= 400:
            raise AssertionError(f'{self.status_code}')


class FakeHttp:
    """Each host answers as told; `asked` is every URL it was given."""

    def __init__(self, by_host):
        self.by_host, self.asked = by_host, []

    def get(self, url, **kw):
        self.asked.append(url)
        for host, answer in self.by_host.items():
            if f'//{host}/' in url:
                if isinstance(answer, Exception):
                    raise answer
                return answer
        return FakeAnswer({}, 404)


class TrafficServiceTest(TestCase):

    def setUp(self):
        cache.delete(traffic.KEY)

    def test_each_site_is_fetched_once_and_its_windows_carried_whole(self):
        http = FakeHttp({'magenta.pickipedia.xyz': FakeAnswer(rollup('magenta')),
                         'pickipedia.xyz': FakeAnswer(rollup())})
        state = traffic.state(http=http)
        self.assertEqual(len(http.asked), 2)
        self.assertTrue(all(url.endswith('/stats/traffic.json') for url in http.asked), http.asked)
        self.assertEqual([s['name'] for s in state['sites']], ['magenta', 'PickiPedia'])
        self.assertEqual([k for k, _ in state['windows']], ['3h', '24h', '7d'])
        for site in state['sites']:
            self.assertNotIn('error', site)
            self.assertEqual(site['windows']['24h']['requests']['people'], 900)
            self.assertEqual(site['windows']['24h']['from'][0]['n'], 24)

    def test_how_far_back_each_box_reaches_is_carried_too(self):
        """A window holding an hour reads exactly like a quiet week unless it says so (Justin, 22 Nov:
        "I'm not seeing a difference when I click the timeframes")."""
        http = FakeHttp({'magenta.pickipedia.xyz': FakeAnswer(rollup('magenta')),
                         'pickipedia.xyz': FakeAnswer(rollup())})
        for site in traffic.state(http=http)['sites']:
            self.assertEqual(site['since'], '2026-11-22T01:00:00+00:00')
            self.assertEqual(site['catching_up'], 3)
            self.assertIs(site['windows']['3h']['full'], True)
            self.assertIs(site['windows']['24h']['full'], False)
            self.assertEqual(site['windows']['24h']['hours'], 2)

    def test_an_older_rollup_that_says_nothing_about_its_reach_is_still_read(self):
        """The boxes are deployed one after the other; a rollup that hasn't been updated yet carries no
        `since`, and the page simply doesn't claim anything about how far back it goes."""
        old = rollup()
        del old['since'], old['catching_up']
        for w in old['windows'].values():
            del w['since'], w['hours'], w['full']
        http = FakeHttp({'magenta.pickipedia.xyz': FakeAnswer(old), 'pickipedia.xyz': FakeAnswer(old)})
        site = traffic.state(http=http)['sites'][0]
        self.assertEqual(site['since'], '')
        self.assertEqual(site['catching_up'], 0)
        self.assertNotIn('full', site['windows']['24h'])
        self.assertEqual(site['windows']['24h']['requests']['people'], 900)

    def test_a_site_that_cannot_be_read_says_so_rather_than_showing_no_traffic(self):
        http = FakeHttp({'magenta.pickipedia.xyz': FakeAnswer(rollup('magenta')),
                         'pickipedia.xyz': TimeoutError('slow box')})
        with self.assertLogs('conversations.services.traffic', level='WARNING'):
            state = traffic.state(http=http)
        bad = [s for s in state['sites'] if s['name'] == 'PickiPedia'][0]
        self.assertIn('couldn’t read it', bad['error'])
        self.assertNotIn('windows', bad)   # no windows at all: an empty one would read as no traffic
        self.assertNotIn('error', [s for s in state['sites'] if s['name'] == 'magenta'][0])

    def test_a_box_whose_rollup_has_not_run_yet_says_that(self):
        http = FakeHttp({'magenta.pickipedia.xyz': FakeAnswer({}, 404), 'pickipedia.xyz': FakeAnswer({}, 404)})
        state = traffic.state(http=http)
        self.assertTrue(all('hasn’t written its first count' in s['error'] for s in state['sites']))

    def test_nobody_waits_on_two_other_boxes_twice(self):
        http = FakeHttp({'magenta.pickipedia.xyz': FakeAnswer(rollup('magenta')),
                         'pickipedia.xyz': FakeAnswer(rollup())})
        traffic.state(http=http)
        traffic.state(http=http)
        self.assertEqual(len(http.asked), 2)          # kept: the second ask fetched nothing
        spawned = []
        later = mood_cache.time.time() + traffic.KEPT + 1
        with mock.patch.object(mood_cache, 'spawn', lambda fn, *a: spawned.append((fn, a))), \
                mock.patch.object(mood_cache.time, 'time', lambda: later):
            self.assertEqual(len(traffic.state(http=http)['sites']), 2)   # the old copy, at once
        self.assertEqual(len(http.asked), 2)          # ...while one thread fetches again
        self.assertEqual(len(spawned), 1)

    def test_the_first_to_look_after_a_quiet_spell_gets_todays_numbers(self):
        """Justin, #ops.performance, 23 Dec: "it has stats, but then after quite a while (like 2 minutes?) it
        loads new stats, different numbers ... Sometimes the numbers are dramatically different." The copy
        kept from the last time anyone looked was drawn first, however old it was."""
        old, new = rollup(), rollup()
        new['windows']['24h'] = window(people=55)
        http = FakeHttp({'magenta.pickipedia.xyz': FakeAnswer(old), 'pickipedia.xyz': FakeAnswer(old)})
        with mock.patch.object(mood_cache, 'spawn', lambda fn, *a: None):   # the thread behind: not yet done
            def people(): return traffic.state(http=http)['sites'][1]['windows']['24h']['requests']['people']
            self.assertEqual(people(), 900)
            http.by_host = {host: FakeAnswer(new) for host in http.by_host}
            now = mood_cache.time.time()
            with mock.patch.object(mood_cache.time, 'time', lambda: now + traffic.KEPT + 1):
                self.assertEqual(people(), 900)      # a minute old: drawn at once, fetched again behind
            with mock.patch.object(mood_cache.time, 'time', lambda: now + traffic.OLDEST + 1):
                self.assertEqual(people(), 55)       # older than that: never shown


SCENES = {'query': {'results': {
    'St. Pete': {'printouts': {'Has latitude': [27.76], 'Has longitude': [-82.64]}},
    'Nashville': {'printouts': {'Has latitude': [36.17], 'Has longitude': [-86.79]}}}}}


def towns():
    """A rollup from a box that counts visits by town."""
    body = rollup()
    rows = [{'what': 'Raleigh, North Carolina', 'n': 40, 'lat': 35.8, 'lon': -78.6},
            {'what': 'Tampa, Florida', 'n': 90, 'lat': 27.9, 'lon': -82.5},
            {'what': 'a data centre or a VPN', 'n': 300}]
    for w in body['windows'].values():
        w['places'] = rows
    return dict(body, where={'since': '2026-12-20', 'days': 9, 'places': rows})


class WhereTest(TestCase):
    """Justin, #interfaces, 29 Dec 2026: "can we keep stats somewhere about where people are and thus figure out
    what scenes are most needed?"""

    def setUp(self):
        cache.delete(traffic.KEY)

    def site(self, scenes):
        # The scenes' answer is by its path: both it and the wiki's rollup are on pickipedia.xyz.
        http = FakeHttp({'magenta.pickipedia.xyz': FakeAnswer(rollup('magenta'))})
        answers = {'https://pickipedia.xyz/stats/traffic.json': FakeAnswer(towns()), traffic.SCENES: scenes}
        plain = http.get
        http.get = lambda url, **kw: answers[url] if url in answers else plain(url, **kw)
        return traffic.state(http=http)['sites']

    def test_a_town_far_from_every_scene_wants_one_and_a_town_near_one_does_not(self):
        magenta, wiki = self.site(FakeAnswer(SCENES))
        self.assertEqual(wiki['where']['wanted'],
                         [{'what': 'Raleigh, North Carolina', 'n': 40, 'scene': 'Nashville', 'miles': 458}])
        self.assertIsNone(magenta['where'])      # a box that counts no towns says nothing of where

    def test_no_scenes_read_is_not_every_town_wanting_one(self):
        for answer in (FakeAnswer({}, 500), FakeAnswer({'query': {'results': []}})):
            cache.delete(traffic.KEY)
            with self.assertLogs('conversations.services.traffic', level='WARNING'):
                wiki = self.site(answer)[1]
            self.assertIsNone(wiki['where']['wanted'])
            self.assertEqual(wiki['where']['days'], 9)

    def test_the_page_credits_db_ip(self):
        """Their license asks for the link on a page that shows what they say."""
        with mock.patch.object(traffic, 'state', lambda: {'sites': [], 'windows': []}):
            self.assertContains(self.client.get('/traffic/', {'embed': '1'}), 'href="https://db-ip.com"')


class TrafficSectionTest(TestCase):

    def setUp(self):
        cache.delete(traffic.KEY)
        self.http = FakeHttp({'magenta.pickipedia.xyz': FakeAnswer(rollup('magenta')),
                              'pickipedia.xyz': FakeAnswer(rollup())})
        patch = mock.patch.object(traffic, 'requests', self.http)
        patch.start()
        self.addCleanup(patch.stop)

    def test_framed_it_shows_both_sites_windows_and_links_their_dashboards(self):
        framed = self.client.get('/traffic/', {'embed': '1'})
        self.assertEqual(framed.status_code, 200)
        self.assertEqual(framed['X-Frame-Options'], 'SAMEORIGIN')
        for host in ('magenta.pickipedia.xyz', 'pickipedia.xyz'):
            self.assertContains(framed, f'href="https://{host}/stats/" target="_blank"')
            self.assertContains(framed, f'data-host="{host}"')
        for words in ('the last 3 hours', 'the last 24 hours', 'the last 7 days'):
            self.assertContains(framed, words)
        # Drawn from what the page was rendered with, so the first look waits on nothing.
        self.assertContains(framed, 'id="trafficNow"')
        self.assertContains(framed, 'the_connectome')

    def test_every_description_says_what_it_counts(self):
        """Justin, 22 Nov: "add some tooltips, so it's obvious what the descriptions mean (eg 'our own
        machinery')". The words are in the page, for a screen reader as well as a pointer."""
        html = self.client.get('/traffic/', {'embed': '1'}).content.decode()
        for described in ('visits by people', 'pages they opened', 'of it crawlers',
                          'our own machinery', 'Most read', 'They came from',
                          'Links they followed here', 'Asked for, not there', 'Who asked'):
            self.assertIn(described, html)
        self.assertIn('TIPS = {', html)
        for words in ('half an hour goes by', 'never draws a page here', 'each emergent’s',
                      'invisible to a server', 'keeps its title',
                      'by the name each gives itself'):      # who asked: the programs, named
            self.assertIn(words, html)

    def test_a_person_is_a_browser_that_drew_a_page(self):
        """Justin, #performance, 2 Dec: "almost 25k visitors in the past 24 hours -- is that accurate?" No:
        a browser was a person on its word, and on PickiPedia most things that say so never draw a page.
        The rollup now counts a person only once their browser does, and the page says so -- and draws the
        pages they opened (`views`), not every ask they made, under "pages they opened"."""
        html = self.client.get('/traffic/', {'embed': '1'}).content.decode()
        self.assertIn('A person is a browser that draws one of the site', html)
        self.assertIn('why its visitors run so much higher', html)       # the whole dashboard's count
        self.assertIn('w.views == null ? req.people : w.views', html)     # an older rollup still draws
        self.assertIn('"views": 77', html)
        self.assertNotIn('every open tab asking for news', html)         # a person with a tab open is one
        self.assertIn('class="tip word"', html)                     # the underlined descriptions
        self.assertEqual(html.count('button type="button" class="tip"'), 3)   # and the three windows

    def test_the_page_names_the_programs_and_never_a_person(self):
        """Justin, 23 Nov, looking at a million api.php asks: "any notions". The answer was a program's
        name, so the page carries it. A client is a name and not somewhere to go, so its row doesn't
        link; a person is never named one at a time."""
        html = self.client.get('/traffic/', {'embed': '1'}).content.decode()
        self.assertIn("list(site.host, 'Who asked', 'clients', null, w.clients", html)
        self.assertIn('"what": "mwclient"', html)
        self.assertIn('"what": "a browser"', html)
        self.assertIn('<span class="name" title=', html)      # named, not linked

    def test_the_page_can_say_how_far_back_a_box_has_counted(self):
        html = self.client.get('/traffic/', {'embed': '1'}).content.decode()
        self.assertIn('Counted here only since', html)
        self.assertIn('rolled log', html)
        self.assertIn('"catching_up": 3', html)      # rendered with it, so the first look says it too

    def test_the_api_carries_what_each_box_counted(self):
        body = self.client.get('/api/traffic/').json()
        self.assertEqual([s['host'] for s in body['sites']], ['magenta.pickipedia.xyz', 'pickipedia.xyz'])
        self.assertEqual(body['sites'][0]['windows']['7d']['requests']['people'], 6000)

    def test_back_on_screen_it_asks_at_once(self):
        """...and not when a minute's timer next comes round (Justin, #ops.performance, 23 Dec)."""
        html = self.client.get('/traffic/', {'embed': '1'}).content.decode()
        self.assertIn('setInterval(look, 1000)', html)
        self.assertIn("addEventListener('visibilitychange', look)", html)
        self.assertIn('box && box.hidden', html)      # a Mood on screen: the section isn't

    def test_it_is_a_section_of_the_one_page_under_the_chevron(self):
        page = self.client.get('/traffic/')
        self.assertEqual(page.status_code, 200)
        html = page.content.decode()
        more = html[html.index('id="sectionsMoreMenu"'):]
        more = more[:more.index('</div>')]
        self.assertIn('href="/traffic/" data-section="traffic"', more)
