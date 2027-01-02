"""A festival pasted with somebody's name and email is looked up on the web, by its name and year alone, and can go on
PickiPedia (Justin, #interfaces.other-web, 28 Dec 2026)."""

import json
from datetime import date
from types import SimpleNamespace as NS
from unittest import mock

import anthropic
from django.core.cache import cache

from whirly import lookup, prefs, reading, wiki
from whirly.models import Appointment, Contact, Intake, Scene, Show, Venue
from whirly.tests import places
from whirly.tests.test_front import Base

LINE = 'Sample Fest 2027 Jo Sample jo@samplefest.example'
READ = {'contacts': [{'name': 'Jo Sample', 'email': 'jo@samplefest.example', 'places': ['Sample Fest'], 'tags': []}],
        'shows': [{'venue': 'Sample Fest 2027', 'year': '', 'show_type': 'festival', 'date': '', 'date_note': '2027',
                   'contact': 'Jo Sample'}], 'places': []}
SITE = 'https://samplefest.example/'
SAID = {'name': 'Sample Fest Bluegrass Festival', 'start': '2027-06-10', 'end': '2027-06-12', 'dates_seen': 'June 10-12, 2027',
        'source': SITE, 'last_start': '2026-06-11', 'last_end': '2026-06-13', 'city': 'Sample Valley', 'state': 'Ohio',
        'grounds': 'Sample Farm', 'website': SITE, 'apply': 'By the form on its site, until 1 March.', 'note': ''}
KEY = {'WHIRLY_OPENROUTER_KEY': 'sample-key'}
TODAY = mock.patch('whirly.calendar.today', return_value=date(2026, 12, 28))


def answer(said=None, page='Sample Fest is back June 10–12, 2027 at Sample Farm.', url='https://www.samplefest.example'):
    """What the search gives back: a page cited, then the card."""
    return NS(stop_reason='end_turn', content=[
        NS(type='server_tool_use'), NS(type='text', text='', citations=[NS(url=url, cited_text=page)]),
        NS(type='text', text=json.dumps({**SAID, **(said or {})}), citations=[])])


class Client:
    """The first reading, then a search for each festival. Keeps what each was sent."""

    def __init__(self, read=READ, *answers):
        self.sent, self.read, self.answers = [], read, list(answers) or [answer()]
        self.messages = self

    def with_options(self, **_):
        return self

    def create(self, **kwargs):
        self.sent.append(kwargs)
        if 'tools' not in kwargs:
            return NS(stop_reason='end_turn', content=[NS(type='text', text=json.dumps(self.read))])
        got = self.answers.pop(0)
        if isinstance(got, Exception):
            raise got
        return got


class Bot:
    def __init__(self, had=(), refuse=''):
        self.pages, self.had, self.refuse, self.said = {}, set(had), refuse, []

    def login(self):
        return True

    def edit(self, title, text, summary, revision=None):
        self.said.append(summary)
        if self.refuse:
            return {'error': {'code': 'no', 'info': self.refuse}}
        if title in self.had or title in self.pages:
            return {'error': {'code': 'articleexists', 'info': 'there'}}
        self.pages[title] = text
        return {'edit': {'result': 'Success'}}


class Pasting(Base):

    def setUp(self):
        super().setUp()
        for patch in (TODAY, mock.patch.dict('os.environ', KEY), places(('festival', 'Other Fest', {'city': 'Elsewhere'})),
                      mock.patch('conversations.services.page_words.words', side_effect=lambda page, had: (had, None)),
                      mock.patch('conversations.services.todo_ticks.enabled', return_value=True),
                      mock.patch('whirly.wiki.add')):
            patch.start()
            self.addCleanup(patch.stop)

    def paste(self, client, look=True):
        with mock.patch('whirly.reading._client', return_value=client):
            self.client.post('/whirly/', {'pasted': LINE, 'how': 'private'})
            item = Intake.objects.first()
            self.url = f'/whirly/read/{item.pk}/'
            self.first = self.client.get(self.url).content.decode()
            if look:
                self.assertEqual(self.client.post(self.url, {'form': 'look'}).json(), {'done': True})
        item.refresh_from_db()
        return item

    def form(self, **more):
        """The form as the page draws it, posted back with `more` typed over it."""
        import html
        import re
        page = self.client.get(self.url).content.decode().split('id="cards"')[1].split('</form>')[0]
        out = {}
        for tag in re.findall(r'<input[^>]*>', page):
            name, value = re.search(r'name="([^"]*)"', tag), re.search(r'value="([^"]*)"', tag)
            if name and ('type="checkbox"' not in tag or ' checked' in tag):
                said = html.unescape(value[1]) if value else ''
                if name[1].endswith('-place'):                                       # a box each
                    out.setdefault(name[1], []).append(said)
                else:
                    out[name[1]] = said
        for name, text in re.findall(r'<textarea[^>]*name="([^"]*)"[^>]*>(.*?)</textarea>', page, re.S):
            out[name] = html.unescape(text)
        for name, options in re.findall(r'<select[^>]*name="([^"]*)"[^>]*>(.*?)</select>', page, re.S):
            picked = re.search(r'value="([^"]*)" selected', options)
            out[name] = picked[1] if picked else ''
        out.update(more)
        return {k: v for k, v in out.items() if v is not None}

    def save(self, bot, **more):
        with mock.patch('conversations.services.todo_ticks.Bot', return_value=bot):
            return self.client.post(self.url, {**self.form(**more), 'form': 'save'})


class LookupTest(Pasting):

    def test_the_search_is_given_the_name_and_the_year_and_nothing_else(self):
        client = Client()
        item = self.paste(client)
        self.assertEqual((item.proposals[1]['venue'], item.proposals[1]['year']), ('Sample Fest', '2027'))
        self.assertIn('Looking up Sample Fest on the web', self.first)              # the cards are there before it's done
        read, search = client.sent
        self.assertNotIn('tools', read)                                              # what was pasted never meets the web
        self.assertEqual(search['messages'], [{'role': 'user', 'content': 'Sample Fest, 2027'}])
        self.assertNotIn('Jo', json.dumps(search['messages']) + search['system'])
        self.assertNotIn('samplefest.example', search['system'])
        self.assertEqual(search['extra_body']['provider'], {'data_collection': 'deny', 'only': ['anthropic']})

    def test_filled_in_and_saved_and_on_the_wiki(self):
        self.paste(Client())
        page = self.client.get(self.url).content.decode()
        self.assertNotIn('Looking up', page)
        self.assertIn('10–12 June 2027', page)
        self.assertIn('Put it on PickiPedia too: Sample Fest and Sample Fest 2027.', page)
        bot = Bot()
        self.assertEqual(self.save(bot).status_code, 302)
        show, jo = Show.objects.get(), Contact.objects.get()
        self.assertEqual((show.date, show.maybe_dates, show.date_note, show.show_type, show.contact),
                         (None, ['2027-06-10', '2027-06-11', '2027-06-12'], '10–12 June 2027', 'festival', jo))
        self.assertEqual(show.notes, 'To play it: By the form on its site, until 1 March.')
        self.assertEqual((show.venue.name, show.venue.wiki_title, list(jo.venues.all())), ('Sample Fest', 'Sample Fest', [show.venue]))
        self.assertEqual(list(bot.pages), ['Sample Fest', 'Sample Fest 2027'])
        festival, edition = bot.pages.values()
        for line in ('{{Festival\n', '|name=Sample Fest Bluegrass Festival\n', '|location=Sample Farm\n', '|month=June\n', '|state=Ohio\n'):
            self.assertIn(line, festival)
        for line in ('{{Festival edition\n', '|festival=Sample Fest\n', '|start=2027-06-10\n', '|end=2027-06-12\n', 'says "June 10-12, 2027"'):
            self.assertIn(line, edition)
        for text in bot.pages.values():
            self.assertEqual((text.count('<proposed by='), text.count('</proposed>')), (2, 2))      # a bot's, to verify
            self.assertNotIn('Jo', text)
            self.assertNotIn('1 March', text)                                        # how to apply is our note, not the wiki's
        page = self.client.get(self.url).content.decode()
        self.assertIn('/wiki/Sample_Fest_2027">Sample Fest 2027</a>', page)

    def test_days_the_page_named_does_not_say_are_not_filled_in(self):
        for got in (answer(page='Sample Fest, the best weekend in June.'), answer(url='https://elsewhere.example/'),
                    answer({'dates_seen': 'in June'}), answer({'dates_seen': ''})):
            Intake.objects.all().delete()
            cache.clear()
            self.paste(Client(READ, got))
            page = self.client.get(self.url).content.decode()
            self.assertIn('matched to the page', page)
            form = self.form()
            self.assertEqual((form['p1-date'], form['p1-maybe_dates']), ('', ''))
            self.assertIn('days not announced', form['p1-date_note'])
            self.assertIn('Put it on PickiPedia too: Sample Fest. ', page)            # its own page, and no edition

    def test_another_years_days_are_last_times(self):
        self.paste(Client(READ, answer({'start': '2026-06-11', 'end': '2026-06-13', 'last_start': '', 'last_end': ''})))
        self.assertEqual(self.form()['p1-date_note'], '2027, days not announced (last: 11–13 June 2026)')
        bot = Bot()
        self.save(bot)
        self.assertEqual(list(bot.pages), ['Sample Fest'])
        self.assertEqual(Show.objects.get().maybe_dates, [])

    def test_what_was_typed_stays(self):
        self.paste(Client(), look=False)
        typed = self.form(**{'p1-maybe_dates': 'June 11, 2027', 'p1-notes': 'They pay in corn.', 'p0-phone': '615-555-0100'})
        with mock.patch('whirly.reading._client', return_value=Client()):
            self.client.post(self.url, {'form': 'look'})
        self.client.post(self.url, {**typed, 'form': 'keep'})
        self.assertFalse(Show.objects.exists() or Contact.objects.exists())           # kept, not saved
        form = self.form()
        self.assertEqual((form['p1-maybe_dates'], form['p0-phone']), ('June 11, 2027', '615-555-0100'))
        self.assertEqual(form['p1-notes'], 'They pay in corn.\nTo play it: By the form on its site, until 1 March.')
        bot = Bot()
        self.save(bot)
        self.assertEqual(Show.objects.get().maybe_dates, ['2027-06-11'])
        self.assertEqual(list(bot.pages), ['Sample Fest'])                            # its days were changed: no edition from it
        self.assertIn('You changed the days', self.client.get(self.url).content.decode())

    def test_unticked_it_stays_here(self):
        self.paste(Client())
        bot = Bot()
        self.save(bot, **{'p1-wiki': None})
        self.assertEqual((bot.pages, bot.said), ({}, []))
        self.assertIn('Where: Sample Farm, Sample Valley, Ohio', Show.objects.get().notes)

    def test_a_page_there_already_is_left_and_only_the_edition_made(self):
        read = json.loads(json.dumps(READ).replace('Sample Fest', 'Other Fest'))
        self.paste(Client(read))
        self.assertIn('Put it on PickiPedia too: Other Fest 2027.', self.client.get(self.url).content.decode())
        bot = Bot(had=['Other Fest 2027'])
        self.save(bot)
        self.assertEqual(bot.pages, {})
        self.assertIn('there already, left as it was', self.client.get(self.url).content.decode())

    def test_the_wiki_refusing_loses_nothing_and_can_be_tried_again(self):
        self.paste(Client())
        self.assertEqual(self.save(Bot(refuse='the wiki is read-only')).status_code, 302)
        self.assertTrue(Show.objects.exists())
        self.assertIn('the wiki is read-only', self.client.get(self.url).content.decode())
        bot = Bot()
        with mock.patch('conversations.services.todo_ticks.Bot', return_value=bot):
            self.client.post(self.url, {'form': 'wiki'})
            self.client.post(self.url, {'form': 'wiki'})                             # done: not again
        self.assertEqual((len(bot.said), Venue.objects.get().wiki_title), (2, 'Sample Fest'))

    def test_a_search_that_fails_says_so_and_the_card_still_saves(self):
        self.paste(Client(READ, anthropic.APITimeoutError(request=mock.Mock())))
        page = self.client.get(self.url).content.decode()
        self.assertIn('took too long', page)
        self.assertNotIn('Put it on PickiPedia', page)
        self.assertEqual(self.save(Bot()).status_code, 302)
        self.assertEqual(Show.objects.get().date_note, '2027')

    def test_days_that_cannot_be_read_are_said_and_what_was_typed_kept(self):
        self.paste(Client())
        r = self.save(Bot(), **{'p1-maybe_dates': 'whenever'})
        self.assertEqual(r.status_code, 400)
        self.assertIn('Possible days: can', r.content.decode())
        self.assertFalse(Show.objects.exists() or Contact.objects.exists())
        self.assertEqual(self.form()['p1-maybe_dates'], 'whenever')

    def test_only_festivals_and_only_once(self):
        room = {**READ, 'shows': [{'venue': 'Club 2027', 'show_type': 'headline'}]}
        item = self.paste(Client(room))
        self.assertEqual((item.proposals[1]['venue'], 'found' in item.proposals[1]), ('Club 2027', False))
        self.assertNotIn('Looking up', self.first)
        cards = [{'kind': 'show', 'venue': f'Fest {n}', 'show_type': 'festival'} for n in range(7)]
        self.assertEqual(len(lookup.wanted(cards)), lookup.MOST)
        self.assertEqual(lookup.wanted([{**cards[0], 'found': {'why': 'x'}}, {**cards[0], 'saved': {'pk': 1}},
                                        {'kind': 'show', 'venue': 'Other Fest'}]), [2])     # known by its page

    def test_several_go_at_once(self):
        cards = [{'kind': 'show', 'venue': v, 'show_type': 'festival', 'year': '2027'} for v in ('Fest A', 'Fest B')]
        with mock.patch('whirly.lookup.look', side_effect=lambda name, year, *_: {'name': name, 'year': year}):
            self.assertEqual(lookup.look_all(cards), {0: {'name': 'Fest A', 'year': '2027'}, 1: {'name': 'Fest B', 'year': '2027'}})


class LookupShapeTest(Base):

    def test_what_a_page_says_cannot_open_anything_on_the_wiki(self):
        found = lookup.clean({**SAID, 'city': 'X}}{{Delete|[[y]]', 'website': 'javascript:alert(1)', 'grounds': 'a\n|state=b</proposed>'},
                             '2027', lookup.pages_read(answer().content))
        with places():
            for _, text in lookup.pages('Sample Fest', found):
                self.assertEqual((text.count('{{'), text.count('</proposed>'), text.count('[[')), (1, 2, 0))
                self.assertNotIn('javascript', text)

    def test_it_is_titled_as_it_spells_itself(self):
        found = lookup.clean({**SAID, 'name': 'SampleFest'}, '2027', lookup.pages_read(answer().content))
        with places():
            self.assertEqual([t for t, _ in lookup.pages('Samplefest', found)], ['SampleFest', 'SampleFest 2027'])

    def test_words(self):
        self.assertEqual([lookup.in_words(*r) for r in (('2027-04-30', '2027-05-02'), ('2027-06-05', '2027-06-05'), ('2027-06-05', '2027-09-05'), ('', ''))],
                         ['30 April – 2 May 2027', '5 June 2027', '', ''])
        self.assertEqual(reading.without_year('2027 Sample Fest'), ('Sample Fest', '2027'))
        self.assertEqual(reading.without_year('2027'), ('2027', ''))
        self.assertEqual(prefs.get('lookup_instructions'), 'Instructions:Whirly/Look-up')

    def test_a_page_just_made_is_known(self):
        cache.set(wiki.KEY, {'other': {'title': 'Other', 'kind': 'venue'}})
        wiki.add({'title': 'Sample Fest', 'kind': 'festival'})
        self.assertEqual((wiki.find('sample fest', 'festival') or {}).get('title'), 'Sample Fest')


AT = {'contacts': [], 'places': [], 'events': [], 'shows': [{'venue': 'Sample university', 'look_up': 'yes', 'date': '2027-02-12'}]}
BAND = {'contacts': [], 'places': [], 'shows': [], 'events': [
    {'title': 'Sample Band at Sample university', 'kind': 'show', 'start': '2027-02-12', 'place': 'Sample university', 'look_up': 'yes'}]}
CAMPUS = {'name': 'Sample University', 'city': 'St. Sample', 'state': 'Ohio', 'address': '1 Sample Way', 'website': 'https://sample.example',
          'phone': '555-0100', 'capacity': 'many', 'source': 'https://sample.example/visit', 'note': 'It has several halls.'}


def venue(said=None, url='https://sample.example/visit'):
    return NS(stop_reason='end_turn', content=[NS(type='text', text='', citations=[NS(url=url, cited_text='1 Sample Way')]),
                                               NS(type='text', text=json.dumps({**CAMPUS, **(said or {})}), citations=[])])


class VenueTest(Pasting):
    """A venue PickiPedia has no page for (Justin, 30 Dec 2026: "at Lipscomb university")."""

    def setUp(self):
        super().setUp()
        patch = places(('venue', 'Sample Room', {'city': 'St. Sample', 'state': 'Ohio', 'scene': 'Sample Bay'}),
                       ('scene', 'Elsewhere', {'state': 'Ohio'}))
        patch.start()
        self.addCleanup(patch.stop)

    def test_a_show_there_is_filled_in_and_the_page_made(self):
        client = Client(AT, venue())
        item = self.paste(client)
        self.assertIn('Looking up Sample university on the web', self.first)
        self.assertEqual(client.sent[1]['messages'], [{'role': 'user', 'content': 'Sample university'}])
        page = self.client.get(self.url).content.decode()
        self.assertIn('1 Sample Way, St. Sample, Ohio.', page)
        self.assertIn('It has several halls.', page)
        self.assertNotIn("days aren't announced", page)
        self.assertEqual(item.proposals[0]['found']['capacity'], '')
        bot = Bot()
        self.save(bot)
        show = Show.objects.get()
        self.assertEqual((show.venue.name, show.venue.wiki_title, show.scene.name, show.show_type, show.notes),
                         ('Sample University', 'Sample University', 'Sample Bay', '', ''))      # the scene its town's rooms are in
        text = bot.pages['Sample University']
        for line in ('<proposed by="Magent">\n{{Venue\n', '|address=1 Sample Way\n', '|city=St. Sample\n', '|scene=Sample Bay\n', '* [https://sample.example/visit '):
            self.assertIn(line, text)
        self.assertIn('A venue looked up', bot.said[0])

    def test_unticked_where_it_is_goes_in_the_notes(self):
        self.paste(Client(AT, venue()))
        bot = Bot()
        self.save(bot, **{'p0-wiki': None})
        self.assertEqual((bot.pages, Show.objects.get().notes), ({}, 'Where: 1 Sample Way, St. Sample, Ohio'))

    def test_someone_elses_show_and_then_ours(self):
        self.paste(Client(BAND, venue()))
        self.save(Bot())
        entry = Appointment.objects.get()
        self.assertEqual((entry.place, entry.scene), ('Sample University', 'Sample Bay'))
        page = self.client.get(f'/whirly/appointments/{entry.pk}/').content.decode()
        self.assertIn('name="venue" value="Sample University"', page)
        self.assertIn('id="o-scene" name="scene" value="Sample Bay"', page)

    def test_turned_it_is_not_looked_up_again(self):
        self.paste(Client(BAND, venue()))
        self.client.post(self.url, {**self.form(), 'form': 'turn-0'})
        card = Intake.objects.get().proposals[0]
        self.assertEqual((card['kind'], card['venue'], card['scene'], card['found']['city']), ('show', 'Sample University', 'Sample Bay', 'St. Sample'))
        self.assertNotIn('Looking up', self.client.get(self.url).content.decode())

    def test_one_not_announced_goes_on_the_wiki_only_if_ticked(self):
        self.paste(Client({**BAND, 'events': [{**BAND['events'][0], 'unannounced': 'yes'}]}, venue()))
        self.assertNotIn('p0-wiki', self.form())
        self.assertIn('Put it on PickiPedia too: Sample University.', self.client.get(self.url).content.decode())

    def test_not_sure_which_it_says_so_and_fills_nothing(self):
        self.paste(Client(AT, venue({'city': '', 'note': 'There are three of that name.'})))
        page = self.client.get(self.url).content.decode()
        self.assertIn("Sample university wasn't filled in: There are three of that name.", page)
        self.assertEqual(self.form()['p0-scene'], '')

    def test_a_source_the_search_did_not_bring_back_makes_no_page(self):
        self.paste(Client(AT, venue(url='https://other.example')))
        page = self.client.get(self.url).content.decode()
        self.assertIn('St. Sample, Ohio', page)
        self.assertNotIn('Put it on PickiPedia', page)

    def test_what_is_not_looked_up(self):
        show = {'kind': 'show', 'venue': 'Jo Sample\'s house', 'look_up': ''}
        event = {'kind': 'event', 'place': 'Sample Clinic', 'look_up': 'yes'}
        self.assertEqual(lookup.wanted([show, {**show, 'look_up': 'yes', 'venue': 'The Sample Room'}, {**event, 'what': 'appointment'},
                                        {**event, 'what': 'show'}]), [3])
        with places():                                                      # the wiki away: who knows what has a page
            self.assertEqual(lookup.wanted([{**event, 'what': 'show'}]), [])

    def test_a_place_with_a_page_or_known_here_brings_its_scene(self):
        self.assertEqual(reading.scene_of('sample room'), 'Sample Bay')
        Venue.objects.create(name='Sample Barn', scene=Scene.objects.create(name='Barnville'))
        self.assertEqual((reading.scene_of('Sample barn'), reading.scene_of('Nowhere'), reading.scene_of('')), ('Barnville', '', ''))

    def test_the_scene_of_a_town(self):
        self.assertEqual([wiki.scene_for(*t) for t in (('St. Sample', 'Ohio'), ('elsewhere', 'Ohio'), ('Elsewhere', 'Indiana'), ('Newtown', ''), ('', 'Ohio'))],
                         ['Sample Bay', 'Elsewhere', 'Elsewhere, Indiana', 'Newtown', ''])
