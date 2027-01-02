from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from django.core.cache import cache
from django.test import Client, TestCase, override_settings

from conversations.models import BlockAnchor, ThinkingEntity
from conversations.services import mood_auth
from whirly import calendar as cal
from whirly import reading
from whirly.models import Appointment, Cell, Column, Intake, Note, Show
from whirly.tests import DATABASES


class DatesTest(TestCase):
    databases = DATABASES

    def test_ranges_and_lists(self):
        self.assertEqual(cal.parse_dates('2027-03-13 to 2027-03-15, 2027-03-20'),
                         [date(2027, 3, 13), date(2027, 3, 14), date(2027, 3, 15), date(2027, 3, 20)])
        self.assertEqual(cal.parse_dates('2027-03-15..2027-03-13'), cal.parse_dates('2027-03-13 to 2027-03-15'))
        self.assertEqual(cal.parse_dates(''), [])

    def test_back_into_ranges(self):
        text = '2027-03-13 to 2027-03-15, 2027-03-20'
        self.assertEqual(cal.format_dates(cal.parse_dates(text)), text)

    def test_as_people_type_them(self):
        # auntrhonda, 20 Dec 2026: "whirly refused to accept any dates I tried to put in the date line, even if I
        # put numbers or words".
        after = date(2026, 12, 20)
        for typed, meant in [
            ('3/13/2027', '2027-03-13'), ('3/13/27', '2027-03-13'), ('3/13', '2027-03-13'),
            ('March 13 2027', '2027-03-13'), ('Mar 13th', '2027-03-13'), ('13 March', '2027-03-13'),
            ('Fri March 13, 2027', '2027-03-13'), ('sept. 4', '2027-09-04'),
            ('March 13, 2027, March 20, 2027', '2027-03-13, 2027-03-20'),
            ('March 13-15', '2027-03-13 to 2027-03-15'), ('Mar 13 – Mar 15', '2027-03-13 to 2027-03-15'),
            ('March 13 to 15; 3/20', '2027-03-13 to 2027-03-15, 2027-03-20'),
            ('3/13-15/2027', '2027-03-13 to 2027-03-15'),
            ('Dec 30 to Jan 2', '2026-12-30 to 2027-01-02'),          # into the next year
            ('Dec 20', '2026-12-20'), ('Dec 19', '2027-12-19'),        # no year: the next one from today
        ]:
            self.assertEqual(cal.format_dates(cal.parse_dates(typed, after)), meant, typed)
        for wrong in ('feb 30', 'next tuesday', '13/13'):
            with self.assertRaisesRegex(ValueError, "can't read .*try 3/13/2027", msg=wrong):
                cal.parse_dates(wrong, after)

    def test_what_it_cant_read(self):
        with self.assertRaisesRegex(ValueError, "can't read 'March'"):
            cal.parse_dates('2027-03-13, March')
        with self.assertRaisesRegex(ValueError, 'at most'):
            cal.parse_dates('2027-01-01 to 2027-12-31')


@override_settings(WHIRLY_TIME_ZONE='America/Chicago')
class MoonTest(TestCase):
    """Against the US Naval Observatory's table (aa.usno.navy.mil, fetched 16 Dec 2026): new on
    9 Dec 2026 00:52 UTC, full on 24 Dec 01:28 UTC, new on 7 Jan 2027 20:24 UTC; Central, the 8th,
    the 23rd and the 7th."""

    databases = DATABASES

    def test_full_and_new_on_their_days(self):
        for day, event, utc in [(date(2026, 12, 8), 'new', datetime(2026, 12, 9, 0, 52)),
                                (date(2026, 12, 23), 'full', datetime(2026, 12, 24, 1, 28)),
                                (date(2027, 1, 7), 'new', datetime(2027, 1, 7, 20, 24))]:
            m = cal.moon(day)
            self.assertEqual(m['event'], event, day)
            off = abs((m['at'].astimezone(ZoneInfo('UTC')).replace(tzinfo=None) - utc).total_seconds())
            self.assertLess(off, 5 * 60, day)
            self.assertEqual(cal.moon(day - timedelta(1))['event'], '', day)
            self.assertEqual(cal.moon(day + timedelta(1))['event'], '', day)
        self.assertEqual(cal.moon(date(2026, 12, 23))['emoji'], '🌕')
        self.assertGreaterEqual(cal.moon(date(2026, 12, 23))['percent'], 99)
        self.assertLessEqual(cal.moon(date(2026, 12, 8))['percent'], 1)

    def test_first_quarter_is_half_lit_and_waxing(self):
        m = cal.moon(date(2026, 12, 16))           # first quarter: 17 Dec 05:42 UTC
        self.assertTrue(m['waxing'])
        self.assertTrue(40 <= m['percent'] <= 55, m)


@override_settings(WHIRLY_TIME_ZONE='America/Chicago')
class NoonBlockTest(TestCase):
    databases = DATABASES

    def test_past_from_anchors_future_counted(self):
        day = date(2026, 12, 10)
        ts = int(cal.noon(day).timestamp())
        BlockAnchor.objects.create(number=1000, timestamp=ts - 120)
        BlockAnchor.objects.create(number=1020, timestamp=ts + 120)
        later = day + timedelta(2)
        blocks = cal.noon_blocks([day, later])
        self.assertEqual(blocks[day], (1010, True))
        self.assertEqual(blocks[later], (1020 + (2 * 86400 - 120) // 12, False))   # no month of anchors: 12 s

    def test_the_future_at_the_months_pace(self):
        day = date(2026, 12, 10)
        ts = int(cal.noon(day).timestamp())
        BlockAnchor.objects.create(number=1_000_000, timestamp=ts - 30 * 86400)
        BlockAnchor.objects.create(number=1_000_000 + 215_000, timestamp=ts)       # 216,000 slots, 1,000 missed
        later = day + timedelta(150)
        n, exact = cal.noon_blocks([later])[later]
        self.assertFalse(exact)
        self.assertEqual(n, 1_215_000 + int((int(cal.noon(later).timestamp()) - ts) * 215_000 / (30 * 86400)))  # noon by the band's clock, DST and all

    def test_nothing_to_go_on(self):
        self.assertEqual(cal.noon_blocks([date(2026, 12, 10)]), {})


class CalendarPageTest(TestCase):
    databases = DATABASES

    def setUp(self):
        cache.clear()
        justin = ThinkingEntity.objects.get_or_create(name='justin', defaults={'is_biological_human': True})[0]
        _, token = mood_auth.enrol_device(justin, 'laptop', tier='key')
        self.client = Client()
        self.client.cookies[mood_auth.COOKIE] = token
        self.today = cal.today()

    def test_booked_show_added_straight_to_confirmed(self):
        d = self.today + timedelta(10)
        self.client.post('/whirly/shows/new/', {'venue': 'The Sample Room', 'status': 'confirmed',
                                                'date': d.isoformat()})
        show = Show.objects.get()
        self.assertEqual((show.status, show.date), ('confirmed', d))
        self.assertEqual(Note.objects.get().body, 'confirmed: added')
        page = self.client.get('/whirly/').content.decode()
        self.assertIn('class="show confirmed"', page)
        self.assertIn('The Sample Room', page)

    def test_a_show_on_every_day_it_might_be(self):
        a, b = self.today + timedelta(5), self.today + timedelta(20)
        self.client.post('/whirly/shows/new/', {'venue': 'Sample Hall', 'status': 'held',
                                                'maybe_dates': f'{a} to {a + timedelta(2)}, {b}'})
        show = Show.objects.get()
        self.assertEqual(len(show.days()), 4)
        page = self.client.get('/whirly/').content.decode()
        self.assertEqual(page.count('class="show held maybe"'), 4)
        self.assertEqual(show.maybe_text, f'{a} to {a + timedelta(2)}, {b}')
        # settled: one day only
        self.client.post(f'/whirly/shows/{show.pk}/', {'form': 'details', 'date': b.isoformat(),
                                                       'maybe_dates': show.maybe_text})
        page = self.client.get('/whirly/').content.decode()
        self.assertEqual(page.count('class="show held" href'), 1)
        self.assertNotIn('class="show held maybe"', page)

    def test_type_sound_and_lights(self):
        d = self.today + timedelta(12)
        self.client.post('/whirly/shows/new/', {'venue': 'The Sample Room', 'status': 'confirmed', 'date': d.isoformat(),
                                                'show_type': 'opener', 'sound': 'theirs', 'lights': 'ours'})
        show = Show.objects.get()
        self.assertEqual((show.show_type, show.sound, show.lights), ('opener', 'theirs', 'ours'))
        self.assertEqual(show.production, 'our lights')
        page = self.client.get('/whirly/').content.decode()
        self.assertIn('<span class="ty">opener</span>', page)
        self.assertIn('Confirmed; our lights', page)
        # the details form sets them, and anything not a choice is left blank
        self.client.post(f'/whirly/shows/{show.pk}/', {'form': 'details', 'date': d.isoformat(),
                                                       'show_type': 'sit-in', 'sound': 'ours', 'lights': 'bogus'})
        show.refresh_from_db()
        self.assertEqual((show.show_type, show.sound, show.lights), ('sit-in', 'ours', ''))
        self.assertEqual(show.production, 'our sound')
        page = self.client.get(f'/whirly/shows/{show.pk}/').content.decode()
        self.assertIn('<option value="sit-in" selected>', page)
        # a note or a status change leaves them as they were
        self.client.post(f'/whirly/shows/{show.pk}/', {'form': 'move', 'status': 'played'})
        show.refresh_from_db()
        self.assertEqual((show.show_type, show.sound), ('sit-in', 'ours'))

    def test_a_day_says_which_it_is_for_the_add_box(self):
        page = self.client.get('/whirly/?before=1&after=1').content.decode()
        self.assertIn(f'data-day="{self.today.isoformat()}"', page)
        self.assertIn('<dialog class="add" id="add">', page)
        self.assertIn('id="to-today"', page)

    def test_bad_dates_refused(self):
        response = self.client.post('/whirly/shows/new/', {'venue': 'Sample Hall', 'maybe_dates': 'next week'})
        self.assertEqual(response.status_code, 400)
        self.assertFalse(Show.objects.exists())

    def test_rows(self):
        page = self.client.get('/whirly/?before=3&after=4').content.decode()
        self.assertIn('id="today"', page)
        for n in ['-3', '>0<', '+4']:
            self.assertIn(n, page)
        self.assertNotIn('+5<', page)

    def test_the_future_on_top_and_today_is_where_the_box_opens(self):
        page = self.client.get('/whirly/?before=3&after=40').content.decode()
        self.assertLess(page.index('>+40<'), page.index('>+20<'))
        self.assertLess(page.index('>+20<'), page.index('id="today"'))
        self.assertLess(page.index('id="today"'), page.index('>-3<'))
        self.assertEqual(page.count('id="today"'), 1)
        self.assertNotIn('data-lands', page)
        self.assertIn("document.getElementById('today')", page)    # the box opens at today, not twenty days on

    def test_appointments(self):
        start = self.today + timedelta(3)
        self.client.post('/whirly/appointments/new/', {'title': 'Sample Fest', 'kind': 'festival',
                                                       'start': start.isoformat(),
                                                       'end': (start + timedelta(2)).isoformat()})
        item = Appointment.objects.get()
        self.assertEqual((item.added_by, item.end), ('justin', start + timedelta(2)))
        page = self.client.get('/whirly/').content.decode().split('id="lately"')[0]
        self.assertEqual(page.count('Sample Fest'), 3)
        self.client.post(f'/whirly/appointments/{item.pk}/', {'form': 'delete'})
        self.assertFalse(Appointment.objects.exists())

    def test_own_columns_and_cells(self):
        self.client.post('/whirly/columns/', {'form': 'add', 'name': 'Practice'})
        self.client.post('/whirly/columns/', {'form': 'add', 'name': 'Van'})
        practice, van = Column.objects.all()
        self.client.post('/whirly/columns/', {'form': 'left', 'pk': van.pk, 'name': 'Van'})
        self.assertEqual([c.name for c in Column.objects.all()], ['Van', 'Practice'])
        day = self.today + timedelta(1)
        r = self.client.post('/whirly/cell/', {'column': practice.pk, 'day': day.isoformat(), 'text': 'Shady Grove'},
                             HTTP_ACCEPT='application/json')
        self.assertEqual(r.json(), {'text': 'Shady Grove'})
        self.assertEqual(Cell.objects.get().written_by, 'justin')
        page = self.client.get('/whirly/').content.decode()
        self.assertIn('<th>Van</th><th>Practice</th>', page)
        self.assertIn('>Shady Grove</td>', page)
        self.client.post('/whirly/cell/', {'column': practice.pk, 'day': day.isoformat(), 'text': ''})
        self.assertFalse(Cell.objects.exists())

    def test_closed_to_strangers(self):
        for url, data in [('/whirly/appointments/new/', {'title': 'x', 'start': '2027-01-01'}),
                          ('/whirly/columns/', {'form': 'add', 'name': 'x'}),
                          ('/whirly/cell/', {'column': 1, 'day': '2027-01-01', 'text': 'x'})]:
            self.assertEqual(Client().post(url, data).status_code, 403, url)
        self.assertFalse(Appointment.objects.exists() or Column.objects.exists())


class NotOursTest(TestCase):
    """What's on the calendar and isn't a show of ours (Justin, 28 Dec 2026): a birthday, an appointment, someone
    else's show, one of them not announced yet; put there by hand, or pasted."""

    databases = DATABASES

    def setUp(self):
        cache.clear()
        justin = ThinkingEntity.objects.get_or_create(name='justin', defaults={'is_biological_human': True})[0]
        _, token = mood_auth.enrol_device(justin, 'laptop', tier='key')
        self.client = Client()
        self.client.cookies[mood_auth.COOKIE] = token
        self.today = cal.today()

    def test_not_announced(self):
        day = (self.today + timedelta(3)).isoformat()
        self.client.post('/whirly/appointments/new/', {'title': 'Sample Band at Sample Hall', 'kind': 'show', 'start': day, 'hush': 'yes'})
        item = Appointment.objects.get()
        self.assertEqual((item.kind, item.hush), ('show', True))
        page = self.client.get('/whirly/').content.decode()
        self.assertIn('>🤫 Sample Band at Sample Hall <span class="k">someone else&#x27;s show</span>', page)
        self.assertNotIn('Sample Band', Client().get('/whirly/public/').content.decode())
        self.assertFalse(Show.objects.exists())
        self.client.post(f'/whirly/appointments/{item.pk}/', {'title': item.title, 'kind': 'show', 'start': day})     # announced now
        self.assertNotIn('🤫 Sample', self.client.get('/whirly/').content.decode())

    def test_a_birthday_comes_round(self):
        pat = Appointment.objects.create(title="Pat's birthday", kind='birthday', start=date(2027, 3, 3))
        Appointment.objects.create(title='Dentist', kind='appointment', start=date(2027, 3, 3))
        leap = Appointment.objects.create(title="Jo's birthday", kind='birthday', start=date(2028, 2, 29))
        eve = Appointment.objects.create(title="Sam's birthday", kind='birthday', start=date(2026, 12, 31), end=date(2027, 1, 1))

        def said(first, last):
            return sorted((a.title, start.isoformat()) for a, start, _ in Appointment.during(first, last))
        self.assertEqual(said(date(2027, 3, 1), date(2027, 3, 31)), [('Dentist', '2027-03-03'), ("Pat's birthday", '2027-03-03')])
        self.assertEqual(said(date(2031, 3, 1), date(2031, 3, 31)), [("Pat's birthday", '2031-03-03')])
        self.assertEqual(said(date(2026, 3, 1), date(2026, 3, 31)), [])                      # not before its first
        self.assertEqual(pat.times(date(2028, 1, 1), date(2029, 12, 31)),
                         [(date(2028, 3, 3), date(2028, 3, 3)), (date(2029, 3, 3), date(2029, 3, 3))])
        self.assertEqual([t[0] for t in leap.times(date(2028, 1, 1), date(2029, 12, 31))], [date(2028, 2, 29), date(2029, 2, 28)])
        self.assertEqual(eve.times(date(2030, 1, 1), date(2030, 1, 5)), [(date(2029, 12, 31), date(2030, 1, 1))])

    def test_a_birthday_on_the_page(self):
        start = cal.read_day('1 June', self.today).replace(year=self.today.year - 5)
        item = Appointment.objects.create(title="Pat's birthday", kind='birthday', start=start)
        self.assertContains(self.client.get('/whirly/?before=0&after=365'), "Pat&#x27;s birthday <span")
        self.assertContains(self.client.get(f'/whirly/appointments/{item.pk}/'), 'Birthday, every year from')

    def test_pasted(self):
        day = (self.today + timedelta(40)).isoformat()
        events = [{'title': "Pat's birthday", 'kind': 'birthday', 'start': day, 'end': day, 'url': '', 'unannounced': '', 'notes': ''},
                  {'title': 'Sample Band at Sample Hall', 'kind': 'show', 'start': 'in May', 'end': '', 'url': 'not a link',
                   'unannounced': 'yes', 'notes': 'Pat told us.'},
                  {'title': '', 'kind': 'other', 'start': day}]
        item = Intake.objects.create(text='x', proposals=reading.proposals({'events': events}, set()))
        birthday, band = item.proposals
        self.assertEqual((birthday['what'], birthday['end'], birthday['hush']), ('birthday', '', False))
        self.assertEqual((band['start'], band['url'], band['hush'], band['notes']), ('', '', True, 'Pat told us.\nin May'))
        url = f'/whirly/read/{item.pk}/'
        self.assertContains(self.client.get(url), 'On the calendar, not a show of ours', count=2)
        form = {'form': 'save', 'p0-kind': 'event', 'p0-take': 'yes', 'p0-title': "Pat's birthday", 'p0-start': day, 'p0-what': 'birthday',
                'p1-kind': 'event', 'p1-take': 'yes', 'p1-title': band['title'], 'p1-what': 'show', 'p1-hush': 'yes', 'p1-notes': band['notes']}
        response = self.client.post(url, form)
        self.assertContains(response, 'It needs a title and a first day.', status_code=400)
        self.assertContains(response, 'name="p1-hush" value="yes" checked', status_code=400)
        self.assertFalse(Appointment.objects.exists())                                       # all of it, or none
        self.client.post(url, {**form, 'p1-start': day})
        self.assertEqual([(a.title, a.kind, a.hush, a.added_by) for a in Appointment.objects.all()],
                         [("Pat's birthday", 'birthday', False, 'justin'), ('Sample Band at Sample Hall', 'show', True, 'justin')])
        self.assertContains(self.client.get(url), ', on the calendar', count=2)
        self.assertFalse(Show.objects.exists())
