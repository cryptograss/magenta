"""Tours on a map (whirly/tours.py, atlas.py). Justin, #interfaces.other-web, 24 Dec 2026."""

import gzip
import json
from datetime import date, timedelta

from django.core.cache import cache
from django.test import Client, SimpleTestCase, TestCase

from conversations.models import ThinkingEntity
from conversations.services import mood_auth
from whirly import atlas, tours
from whirly import calendar as cal
from whirly.models import Appointment, Contact, Note, Scene, Show, Tour, Venue
from whirly.tests import DATABASES, places

AFTER = date(2026, 12, 24)


class AtlasTest(SimpleTestCase):
    def test_the_town_meant(self):
        for typed, meant in [
            ('New York', 'New York City, New York'), ('NYC', 'New York City, New York'),
            ('St. Pete', 'St. Petersburg, Florida'), ('saint petersburg', 'St. Petersburg, Florida'),   # not Russia's
            ('London', 'London, United Kingdom'), ('Paris', 'Paris, France'), ('Paris, TX', 'Paris, Texas'),
            ('Asheville NC', 'Asheville, North Carolina'), ('Springfield, Missouri', 'Springfield, Missouri'),
            ('Mt. Airy, NC', 'Mount Airy, North Carolina'), ('Prague, Czech Republic', 'Prague, Czechia'),
            ('Floyd, Virginia', 'Floyd, Virginia'),
        ]:
            town = atlas.find(typed)
            self.assertEqual(town and atlas.label(town), meant, typed)
        for nowhere in ('', 'Nowhere Atall', 'Asheville, Texas'):
            self.assertIsNone(atlas.find(nowhere), nowhere)

    def test_what_people_call_a_region(self):
        for typed, meant in [('Triangle', 'Durham, North Carolina'), ('the Triangle', 'Durham, North Carolina'),
                             ('Triangle, Virginia', 'Triangle, Virginia'), ('Bay Area', 'San Francisco, California')]:
            self.assertEqual(atlas.label(atlas.find(typed)), meant, typed)

    def test_a_town_spelled_nearly_right(self):
        self.assertEqual(atlas.label(atlas.nearly('Baltimroe')), 'Baltimore, Maryland')
        self.assertIsNone(atlas.nearly('Nowhere Atall'))

    def test_miles_and_clicks(self):
        asheville, floyd = atlas.find('Asheville, NC'), atlas.find('Floyd, VA')
        self.assertAlmostEqual(atlas.miles(asheville[6:8], floyd[6:8]), 155, delta=5)
        self.assertEqual(atlas.nearest((35.75, -78.7)).name, 'Raleigh')      # not the smaller towns round it
        self.assertIsNone(atlas.nearest((30, -60)))                          # at sea
        self.assertEqual(atlas.label(atlas.like('ashev')[0]), 'Asheville, North Carolina')


class ReadingTest(SimpleTestCase):
    def test_a_star_as_people_say_it(self):
        for line, place, first, last in [
            ("New York sometime between July 15th and July 27th", 'New York', '2027-07-15', '2027-07-27'),
            ('New York, July 15 to 27', 'New York', '2027-07-15', '2027-07-27'),
            ('Asheville, NC, July 5-8', 'Asheville, NC', '2027-07-05', '2027-07-08'),
            ('Floyd, Virginia, on Sat July 10', 'Floyd, Virginia', '2027-07-10', '2027-07-10'),
            ('Raleigh 7/10/2027', 'Raleigh', '2027-07-10', '2027-07-10'),
            ('Burlington, VT, early August', 'Burlington, VT', '2027-08-01', '2027-08-10'),
            ('Memphis in May', 'Memphis', '2027-05-01', '2027-05-31'),
            ('Prague, late February 2028', 'Prague', '2028-02-21', '2028-02-29'),
        ]:
            got, days = tours.read_line(line, AFTER)
            self.assertEqual((got, days[0].isoformat(), days[-1].isoformat()), (place, first, last), line)
        self.assertEqual(tours.read_line('Philadelphia', AFTER), ('Philadelphia', []))

    def test_one_or_the_other(self):
        place, days = tours.read_line('Baltimore mid-May or early June', AFTER)
        self.assertEqual((place, len(days), tours.say_days(days)), ('Baltimore', 20, '11–20 May or 1–10 Jun'))
        self.assertEqual([d.isoformat() for d in tours.read_line('Floyd, Virginia, July 3 or July 10', AFTER)[1]],
                         ['2027-07-03', '2027-07-10'])

    def test_what_is_in_brackets(self):
        self.assertEqual(tours.aside("St. Pete (a friend's house) May 1")[1], "a friend's house")
        self.assertEqual(tours.aside('New York (July 15 to 27)'), ('New York (July 15 to 27)', ''))     # days, not a note
        self.assertEqual(tours.aside('New York'), ('New York', ''))

    def test_days_it_cant_read_are_said_not_dropped(self):
        for line in ('Boston, July 35', 'Boston, June 1 to September 5', 'Boston, 13/13'):
            with self.assertRaises(tours.TourError, msg=line):
                tours.read_line(line, AFTER)


class MapTest(TestCase):
    databases = DATABASES

    def setUp(self):
        cache.clear()
        wiki = places(('scene', 'Asheville', {'state': 'North Carolina', 'lat': '35.57', 'lon': '-82.55'}),
                      ('venue', 'The Sample Room', {'city': 'Richmond', 'state': 'Virginia', 'lat': '', 'lon': ''}))
        wiki.start()
        self.addCleanup(wiki.stop)
        who = ThinkingEntity.objects.create(name='skyler', is_biological_human=True)
        _, token = mood_auth.enrol_device(who, 'laptop', tier='wiki')
        self.client.cookies[mood_auth.COOKIE] = token
        self.tour = Tour.objects.create(name='Up the coast')
        self.url = f'/whirly/tours/{self.tour.pk}/'

    def post(self, form, **data):
        return self.client.post(self.url, {'form': form, **data})


class ToursTest(MapTest):
    def star(self, name, *days, **more):
        show = tours.add(self.tour, name, [date(2027, 7, d) for d in days])
        for k, v in more.items():
            setattr(show, k, v)
        show.save()
        return show

    def path(self):
        return tours.path(list(self.tour.shows.all()))

    def test_private(self):
        for url in ('/whirly/tours/', self.url, '/whirly/tours/land.json', '/whirly/tours/towns/?q=ash'):
            self.assertEqual(Client().get(url).status_code, 403, url)
            self.assertEqual(self.client.get(url, follow=True).status_code, 200, url)

    def test_the_tours_are_on_the_shows_page(self):
        self.star('Asheville', 5)
        self.star('New York', *range(15, 28))
        self.assertRedirects(self.client.get('/whirly/tours/'), '/whirly/board/#tours')
        page = self.client.get('/whirly/board/')
        self.assertContains(page, f'<a class="tour" href="{self.url}">')
        self.assertContains(page, '2 shows ·')
        self.assertContains(page, f'<br>🗺️ {self.tour.name}', count=2)                  # and each show says its tour
        self.assertNotContains(page, '<details open>')
        response = self.client.post('/whirly/tours/', {'name': self.tour.name, 'lines': 'Boston, July 5'})
        self.assertContains(response, 'called Up the coast already', status_code=400)
        self.assertContains(response, '<details open>', status_code=400)
        self.assertContains(response, 'Boston, July 5</textarea>', status_code=400)       # what was typed is kept

    def test_a_tour_from_its_lines(self):
        response = self.client.post('/whirly/tours/', {'name': 'Summer', 'lines': 'Asheville, 7/5/2027\nNew York, July 15 to 27\n\nBoston'})
        tour = Tour.objects.get(name='Summer')
        self.assertRedirects(response, f'/whirly/tours/{tour.pk}/')
        self.assertEqual([(s.scene.name, len(s.days()), s.status) for s in tour.shows.order_by('pk')],
                         [('Asheville', 1, 'wanted'), ('New York', 13, 'wanted'), ('Boston', 0, 'wanted')])
        self.assertContains(self.client.get('/whirly/?after=400'), 'New York?')     # and on the calendar

    def test_one_bad_line_puts_nothing_on(self):
        response = self.client.post('/whirly/tours/', {'name': 'Summer', 'lines': 'Boston, July 5\nNowhere Atall, July 6'})
        self.assertContains(response, 'Nowhere Atall', status_code=400)
        self.assertFalse(Tour.objects.filter(name='Summer').exists())
        response = self.post('add', lines='Boston, July 5\nChicago, July 35')
        self.assertContains(response, 'Boston, July 5\nChicago, July 35', status_code=400)    # what was typed is kept
        self.assertEqual((Show.objects.count(), Scene.objects.count()), (0, 0))

    def test_as_justin_typed_it(self):
        """His own lines, 25 Dec 2026, but for whose house it was: every one of them goes on."""
        tours.add_lines(self.tour, "Tampa (a friend's house) May 1\nTriangle mid May\nAshevile mid  May\n"
                                   'Baltimore mid-May or early June\nPorcupine fest\nFreedompalooza')
        stops, _, off = self.path()
        self.assertEqual([s.name for s in stops], ['Tampa', 'Triangle', 'Asheville', 'Baltimore'])
        self.assertEqual((stops[0].shows[0].notes, stops[3].when), ("a friend's house", '11–20 May or 1–10 Jun'))
        self.assertEqual([(s.place, s.show_type, tours.where(s)) for s in off],
                         [('Porcupine fest', 'festival', None), ('Freedompalooza', 'festival', None)])
        self.assertContains(self.client.get(self.url), 'add it again with its town', count=2)
        self.assertNotContains(Client().get('/whirly/public/'), 'Porcupine')
        self.post('add', lines='Porcupine fest, Lancaster, NH, June 21-27, 2027')       # its town and its days, on the same star
        self.assertEqual(self.tour.shows.count(), 6)
        self.assertEqual(self.path()[0][-1].name, 'Porcupine fest')
        self.assertEqual(tours.where(self.tour.shows.get(venue__name='Porcupine fest')), atlas.find('Lancaster, NH')[6:8])

    def test_every_bad_line_is_said_at_once(self):
        page = self.post('add', lines='Baltimroe, July 5\nBoston, July 6\nNowhere Atall')
        self.assertContains(page, 'Did you mean Baltimore, Maryland?', status_code=400)
        self.assertContains(page, 'Nowhere Atall&#x27; is. Try', status_code=400)
        self.assertFalse(Show.objects.exists())

    def test_a_sketch_is_not_announced(self):
        self.star('New York', 5)
        self.star('Asheville', 8)
        self.assertEqual(set(Scene.objects.values_list('name', 'wanted')), {('New York', False), ('Asheville', False)})
        public = Client().get('/whirly/public/')
        self.assertNotContains(public, 'New York')
        self.assertNotContains(public, 'Asheville')

    def test_a_place_we_have_is_not_made_twice(self):
        ours = Scene.objects.create(name='New York')
        self.assertEqual(self.star('New York City, New York', 5).scene, ours)
        self.assertEqual(self.star('Asheville, North Carolina', 6).scene.wiki_title, 'Asheville')
        self.assertEqual(self.star('asheville', 7).scene.name, 'Asheville')
        self.assertTrue(Scene.objects.get(pk=ours.pk).wanted)                # as it was
        self.assertEqual(self.star('Sample Room', 9).venue.name, 'The Sample Room')
        self.assertEqual(Scene.objects.count(), 2)

    def test_where_a_show_is(self):
        self.assertEqual(tours.where(self.star('Asheville', 5)), (35.57, -82.55))           # its page
        richmond = atlas.find('Richmond, Virginia')
        self.assertEqual(tours.where(self.star('The Sample Room', 6)), (richmond.lat, richmond.lon))   # its page's town
        self.assertIsNone(tours.where(Show(scene=Scene(name='Cypherpunk gatherings'))))
        springfield = Scene(name='Springfield', town=atlas.find('Springfield, Missouri').pk)
        self.assertEqual(tours.at_scene(springfield), (atlas.find('Springfield, MO').lat, atlas.find('Springfield, MO').lon))

    def test_the_path_and_whats_open(self):
        self.star('New York', *range(15, 28))
        self.star('Asheville', 5)
        self.star('Boston', 20, 21, 22, 23, 24, 25, 26)
        self.star('Philadelphia')
        self.star('Chicago', 10, status=Show.DECLINED)
        stops, legs, off = self.path()
        self.assertEqual([s.name for s in stops], ['Asheville', 'New York', 'Boston'])
        self.assertEqual([s.loose for s in stops], [1, 13, 7])
        self.assertEqual([(leg.fewest, leg.most, leg.order) for leg in legs], [(9, 21, True), (0, 10, False)])
        self.assertEqual((legs[0].open_first, legs[0].open_last), (date(2027, 7, 6), date(2027, 7, 14)))
        self.assertEqual([s.place for s in off], ['Philadelphia', 'Chicago'])
        self.assertEqual((tours.say_open(legs[0]), tours.say_when(legs[0])), ('9 to 21 days open', '6–14 Jul for sure'))

    def test_two_nights_in_one_place_are_one_stop(self):
        self.star('Asheville', 5)
        self.star('Asheville', 6)
        self.star('Los Angeles', 7)
        stops, legs, _ = self.path()
        self.assertEqual([len(s.shows) for s in stops], [2, 1])
        self.assertEqual((legs[0].most, legs[0].open_first, legs[0].far), (0, None, True))   # 2,000 miles overnight
        self.assertEqual(self.client.get(self.url).status_code, 200)

    def test_what_could_fill_a_gap(self):
        pat = Contact.objects.create(name='Pat Sample')
        pat.venues.add(Venue.objects.create(name='The Sample Room', wiki_title='The Sample Room'))
        self.star('Asheville', 5)
        self.star('New York', 15)
        self.star('Washington, DC')
        _, legs, _ = self.path()
        there = [atlas.find('Washington, DC')[6:8]]
        fill = tours.on_the_way(legs[0], tours.known(), there)
        richmond = next(f for f in fill if f['name'] == 'Richmond, Virginia')
        self.assertEqual(richmond['why'], '1 contact, 1 room on PickiPedia')
        self.assertFalse([f for f in fill if atlas.miles(f['at'], there[0]) < 25])       # the tour has it already
        self.assertFalse([f for f in fill if 'Chicago' in f['name'] or 'Asheville' in f['name']])
        self.assertContains(self.client.get(self.url), '+ Richmond, Virginia')
        self.post('fill', place='Richmond, Virginia', when='2027-07-06 to 2027-07-14')
        self.assertEqual([s.name for s in self.path()[0]], ['Asheville', 'Richmond, Virginia', 'New York'])

    def test_changing_days(self):
        show = self.star('New York', *range(15, 28))
        self.post('days', show=show.pk, when='July 18, 2027')
        show.refresh_from_db()
        self.assertEqual((show.date, show.settled), (date(2027, 7, 18), True))
        self.post('days', show=show.pk, when='July 18-20, 2027')
        show.refresh_from_db()
        self.assertEqual((show.date, len(show.days())), (None, 3))
        self.assertEqual(self.post('days', show=show.pk, when='whenever').status_code, 400)
        show.date, show.status = date(2027, 7, 19), Show.CONFIRMED
        show.save()
        self.assertContains(self.post('days', show=show.pk, when='July 18-20'), 'needs its one day', status_code=400)
        show.refresh_from_db()
        self.assertEqual(show.date, date(2027, 7, 19))

    def test_taking_off(self):
        sketch, real = self.star('New York', 15), self.star('Boston', 18)
        Note.objects.create(show=real, kind=Note.CALL, body='They have the 18th.')
        self.post('off', show=sketch.pk)
        self.post('off', show=real.pk)
        self.assertEqual([(s.place, s.tour) for s in Show.objects.all()], [('Boston', None)])
        self.post('include', show=real.pk)
        self.star('Chicago', 20)
        self.assertRedirects(self.post('delete'), '/whirly/board/#tours')
        self.assertEqual([(s.place, s.tour) for s in Show.objects.all()], [('Boston', None)])
        self.assertFalse(Tour.objects.exists())

    def test_only_its_own_shows(self):
        other = Show.objects.create(scene=Scene.objects.create(name='Denver'), tour=Tour.objects.create(name='West'))
        self.assertEqual(self.post('off', show=other.pk).status_code, 404)
        self.assertEqual(self.post('include', show=other.pk).status_code, 400)
        self.assertTrue(Show.objects.filter(pk=other.pk, tour__name='West').exists())

    def test_what_the_map_is_given(self):
        self.star('Asheville', 5)
        self.star('New York', *range(15, 28))
        self.star('Philadelphia')
        Appointment.objects.create(title='A birthday', start=date(2027, 7, 12))
        page = self.client.get(self.url)
        picture = page.context['picture']
        self.assertEqual([(s['n'], s['settled'], s['loose']) for s in picture['stops']], [(1, True, 1), (2, False, 13)])
        self.assertEqual([u['name'] for u in picture['undated']], ['Philadelphia'])
        self.assertEqual([a['name'] for a in picture['also']], ['A birthday'])
        self.assertContains(page, '9 to 21 days open')
        land = json.loads(gzip.decompress(self.client.get('/whirly/tours/land.json').content))
        self.assertGreater(len(land['states']), 50)
        self.assertIn('Nashville', [t[0] for t in land['towns']])

    def test_a_click_on_the_map(self):
        get = lambda q: self.client.get(f'/whirly/tours/towns/?{q}')  # noqa: E731
        self.assertEqual(get('lat=35.75&lon=-78.7').json(), {'towns': ['Raleigh, North Carolina']})
        self.assertEqual(get('lat=30&lon=-60').json(), {'towns': []})
        self.assertEqual(get('lat=x&lon=1').status_code, 400)
        self.assertIn('Asheville, North Carolina', get('q=ashev').json()['towns'])


class CalendarMapTest(MapTest):
    """Every show to come on one map, whatever its tour (Justin, 25 Dec 2026)."""

    def setUp(self):
        super().setUp()
        self.url = '/whirly/calendar/map/'

    def on(self, name, first, n=1, tour=None, **more):
        """A show `first` days from now, or on one of the n days from then."""
        show = tours.add(tour, name, [cal.today() + timedelta(first + i) for i in range(n)])
        for k, v in more.items():
            setattr(show, k, v)
        show.save()
        return show

    def names(self):
        return [s['name'] for s in self.client.get(self.url).context['picture']['stops']]

    def test_private(self):
        self.assertEqual(Client().get(self.url).status_code, 403)
        self.assertContains(self.client.get(self.url), 'Click a place on the map')       # nothing on it yet
        self.assertContains(self.client.get('/whirly/'), self.url)

    def test_every_show_to_come(self):
        self.on('Asheville', 10, tour=self.tour)
        self.on('New York', 15, 5, status=Show.HELD)
        self.on('Boston', -3, status=Show.CONFIRMED)                  # over, though nobody has said it was played
        self.on('Philadelphia', -2, 5)                                # might still be ahead
        self.on('Chicago', 20, status=Show.DECLINED)
        self.on('Denver', 0, 0, date_note='a weekend in May')
        self.assertEqual(self.names(), ['Philadelphia', 'Asheville', 'New York'])
        page = self.client.get(self.url)
        self.assertEqual([(u['name'], u['when']) for u in page.context['picture']['undated']], [('Denver', 'a weekend in May')])
        self.assertContains(page, f'<a class="on" href="/whirly/tours/{self.tour.pk}/">Up the coast</a>', count=1, html=True)

    def test_the_path_stops_where_weeks_are_clear(self):
        for name, first in (('Asheville', 10), ('New York', 24), ('Boston', 39)):        # 13 days clear, then 14
            self.on(name, first)
        page = self.client.get(self.url)
        self.assertEqual([leg['apart'] for leg in page.context['picture']['legs']], [False, True])
        self.assertEqual(page.context['picture']['legs'][1]['fill'], [])
        self.assertContains(page, '14 days clear')
        for show in Show.objects.all():                               # one tour, said to be one: its path is whole
            show.tour = self.tour
            show.save()
        whole = self.client.get(f'/whirly/tours/{self.tour.pk}/').context['picture']['legs']
        self.assertEqual([leg['apart'] for leg in whole], [False, False])

    def test_adding_and_changing_with_no_tour(self):
        self.assertRedirects(self.post('add', lines='Asheville, July 5\nPorcupine fest'), self.url)
        self.post('add', lines='Porcupine fest, Lancaster, NH, June 21-27')              # the same one, not a second
        self.post('fill', place='New York', when='July 15 to 27')
        self.assertEqual([(s.place, len(s.days()), s.tour) for s in Show.objects.order_by('pk')],
                         [('Asheville', 1, None), ('Porcupine fest', 7, None), ('New York', 13, None)])
        self.assertContains(self.post('add', lines='Boston, July 5\nNowhere Atall'), 'Nowhere Atall', status_code=400)
        self.assertEqual(Show.objects.count(), 3)
        on_tour = self.on('Boston', 30, 4, tour=self.tour)
        self.post('days', show=on_tour.pk, when=(cal.today() + timedelta(31)).isoformat())
        on_tour.refresh_from_db()
        self.assertEqual((on_tour.settled, on_tour.tour), (True, self.tour))
        self.assertEqual(self.post('details', name='x').status_code, 400)                # a tour's form, and there's no tour

    def test_only_a_sketch_comes_off(self):
        sketch, real = self.on('New York', 15), self.on('Boston', 18, notes='They have the 18th.')
        self.assertContains(self.client.get(self.url), 'Take it off', count=1)
        self.assertRedirects(self.post('off', show=sketch.pk), self.url)
        self.assertContains(self.post('off', show=real.pk), 'more than a sketch', status_code=400)
        self.assertEqual(self.names(), ['Boston'])
