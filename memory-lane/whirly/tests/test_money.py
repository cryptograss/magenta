"""What a show and a tour bring in and cost (Justin, #interfaces.whirly, 29 Dec 2026)."""

from decimal import Decimal

from django.core.cache import cache
from django.test import Client, SimpleTestCase, TestCase
from django.urls import reverse

from conversations.models import ThinkingEntity
from conversations.services import mood_auth
from whirly import money
from whirly.models import Money, Show, Tour, Venue
from whirly.tests import DATABASES


class ReadingTest(SimpleTestCase):
    def test_amounts_as_typed(self):
        for typed, meant in {'500': (500, 500), '$1,200': (1200, 1200), '200-600': (200, 600), '$200 to $600': (200, 600),
                             '600 – 200': (200, 600), '1.5k': (1500, 1500), '1-2k': (1000, 2000), '500 to 1k': (500, 1000),
                             '37.50': (Decimal('37.50'),) * 2}.items():
            self.assertEqual(money.read(typed), meant, typed)
        for typed in ('', 'lots', '-5', '1e9', '500 or so', '99999999999'):
            with self.assertRaises(ValueError, msg=typed):
                money.read(typed)

    def test_as_shown(self):
        self.assertEqual([money.shown(n) for n in (1200, Decimal('-3.5'), 0)], ['$1,200', '−$3.50', '$0'])


class MoneyTest(TestCase):
    databases = DATABASES

    def setUp(self):
        cache.clear()
        justin = ThinkingEntity.objects.get_or_create(name='justin', defaults={'is_biological_human': True})[0]
        _, token = mood_auth.enrol_device(justin, 'laptop', tier='key')
        self.client = Client()
        self.client.cookies[mood_auth.COOKIE] = token
        self.tour = Tour.objects.create(name='Up the coast')
        self.shows = [Show.objects.create(venue=Venue.objects.create(name=n), tour=self.tour, status=s)
                      for n, s in (('A', Show.CONFIRMED), ('B', Show.PITCHED), ('C', Show.WANTED), ('D', Show.CANCELLED))]

    def post(self, on, **data):
        name = 'whirly:tour' if isinstance(on, Tour) else 'whirly:show'
        return self.client.post(reverse(name, args=[on.pk]), data)

    def add(self, on, kind, amount, **more):
        return self.post(on, form='money_add', kind=kind, amount=amount, **more)

    def purse(self):
        return money.of_tour(self.tour, list(self.tour.shows.all()))

    def test_a_tour_adds_up(self):
        a, b, c, d = self.shows
        self.add(a, 'guarantee', '500')
        self.add(a, 'lodging', '100 to 150')
        self.add(self.tour, 'players', '300', times='3')
        p = self.purse()
        self.assertEqual((p['all'].low, p['all'].high), (-550, -500))
        self.assertEqual((p['unpaid'], p['need']), (2, '$275'))
        self.add(b, 'door', '200-800')
        p = self.purse()
        self.assertEqual((p['all'].low, p['all'].high), (-350, 300))
        self.assertEqual((p['sure'].low, p['sure'].high), (-550, -500))          # B isn't confirmed
        self.assertEqual((p['unpaid'], p['need']), (1, '$350'))
        page = self.client.get(reverse('whirly:tour', args=[self.tour.pk])).content.decode()
        self.assertIn('−$350 to $300', page)
        self.assertIn('1 show has no pay on it yet: $350 covers the worst case', page)

    def test_what_it_came_to_is_counted_instead(self):
        a = self.shows[0]
        self.add(a, 'door', '200-800', times='2')
        line = a.money.get()
        self.post(a, form='money_came', line=line.pk, came_to='950')
        self.assertEqual((self.purse()['all'].low, self.purse()['all'].high), (950, 950))
        self.post(a, form='money_came', line=line.pk, came_to='')
        self.assertEqual(self.purse()['all'].high, 1600)
        self.post(a, form='money_drop', line=line.pk)
        self.assertFalse(Money.objects.exists())

    def test_one_that_fell_through_counts_only_what_was_paid(self):
        d = self.shows[3]
        self.add(d, 'guarantee', '900')
        self.add(d, 'lodging', '120')
        self.assertEqual(self.purse()['all'].low, 0)
        self.post(d, form='money_came', line=d.money.get(kind='lodging').pk, came_to='120')
        self.assertEqual(self.purse()['all'].low, -120)

    def test_what_cant_be_read_is_said_and_not_kept(self):
        for on in (self.shows[0], self.tour):
            for data in ({'kind': 'guarantee', 'amount': 'lots'}, {'kind': 'nonsense', 'amount': '5'},
                         {'kind': 'food', 'amount': '5', 'times': '0'}):
                self.assertEqual(self.add(on, **data).status_code, 400)
        self.assertFalse(Money.objects.exists())

    def test_only_its_own_lines(self):
        self.add(self.shows[0], 'food', '20')
        self.assertEqual(self.post(self.shows[1], form='money_drop', line=Money.objects.get().pk).status_code, 400)
        self.assertEqual(self.post(self.tour, form='money_drop', line=Money.objects.get().pk).status_code, 400)
        self.assertEqual(Money.objects.count(), 1)

    def test_a_show_with_money_is_no_sketch(self):
        from whirly.models import Scene
        s = Show.objects.create(scene=Scene.objects.create(name='Sampleton'))
        self.assertTrue(s.is_sketch)
        self.add(s, 'food', '20')
        self.assertFalse(s.is_sketch)

    def test_private(self):
        self.add(self.shows[0], 'guarantee', '4321')
        self.assertIn('4,321', self.client.get(reverse('whirly:show', args=[self.shows[0].pk])).content.decode())
        self.assertNotIn('4,321', self.client.get(reverse('whirly:public')).content.decode())
        self.assertEqual(Client().post(reverse('whirly:show', args=[self.shows[0].pk]),
                                       {'form': 'money_add', 'kind': 'food', 'amount': '5'}).status_code, 403)
