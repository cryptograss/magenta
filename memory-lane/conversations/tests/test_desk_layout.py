"""On a computer, after Element (Justin, 1 Dec 2026): the emergents' settings in the Mood's bar, the box at the very
bottom under a magenta rule, and a face beside each heading in the thread (services/avatars.py for people's pictures)."""

from pathlib import Path
from unittest import mock

from django.core.cache import cache
from django.test import SimpleTestCase, TestCase

from conversations.models import ThinkingEntity
from conversations.services import avatars

PAGE = Path(__file__).resolve().parent.parent / 'templates' / 'conversations' / 'moods.html'

USER_PAGES = {
    # A picture as the page's first file, as User:JMyles has it.
    'User:JMyles': "{{#set:\n|Display Name=justinholmes.eth\n}}\n[[File:Justin-in-berlin-with-overkilt.jpg|right|thumb|400px]]\nHey.",
    # In an infobox, given with an underscore and a small first letter, as MediaWiki takes it and gives it back.
    'User:Fiddler': '{{MusicianInfo\n| name = Fiddler\n| image = fiddle_on_porch.png\n}}\nPlays fiddle.',
    # An ASCII portrait: no picture, initials on the page.
    'User:Ascii': '{{Infobox resource\n| image = <pre>\n (o_o)\n</pre>\n}}\nA server-ish person.',
    # A page, but nothing on it to show.
    'User:Words': 'Just words here.',
}
THUMBS = {
    'File:Justin-in-berlin-with-overkilt.jpg': 'https://pickipedia.xyz/images/thumb/3/3b/J.jpg/77px-J.jpg',
    'File:Fiddle on porch.png': 'https://pickipedia.xyz/images/thumb/a/ab/F.png/96px-F.png',
}


def wiki(pages=USER_PAGES, thumbs=THUMBS, asked=None):
    """A stand-in for embeds._ask: user pages' wikitext, then files' thumbnails, as the wiki answers them."""
    def ask(params):
        if asked is not None:
            asked.append(params)
        titles = params['titles'].split('|')
        if params['prop'] == 'revisions':
            out = []
            for t in titles:
                out.append({'title': t, 'revisions': [{'slots': {'main': {'content': pages[t]}}}]} if t in pages
                           else {'title': t, 'missing': True})
            return {'query': {'pages': out}}
        normalized, out = [], []
        for t in titles:
            name = t.replace('_', ' ')
            name = 'File:' + name[5:6].upper() + name[6:]
            if name != t:
                normalized.append({'from': t, 'to': name})
            out.append({'title': name, 'imageinfo': [{'thumburl': thumbs[name], 'url': thumbs[name]}]} if name in thumbs
                       else {'title': name, 'missing': True})
        return {'query': {'normalized': normalized, 'pages': out}}
    return ask


NAMES = {'justin': 'JMyles', 'fiddler': 'Fiddler', 'ascii': 'Ascii', 'words': 'Words'}


class AvatarsTest(TestCase):

    def setUp(self):
        cache.clear()

    def pictures(self, names, **kw):
        with mock.patch('conversations.services.wiki_auth.names', return_value=NAMES):
            return avatars.pictures(set(names), ask=wiki(**kw))

    def test_the_picture_each_user_page_shows(self):
        found = self.pictures(['justin', 'fiddler', 'ascii', 'words', 'nobody'])
        self.assertEqual(found, {'justin': THUMBS['File:Justin-in-berlin-with-overkilt.jpg'],
                                 'fiddler': THUMBS['File:Fiddle on porch.png']})

    def test_two_asks_for_everyone_and_kept_after(self):
        asked = []
        self.pictures(['justin', 'fiddler', 'words'], asked=asked)
        self.assertEqual([p['prop'] for p in asked], ['revisions', 'imageinfo'])
        self.assertEqual(asked[1]['iiurlwidth'], avatars.SIZE)
        again = []
        self.assertIn('justin', self.pictures(['justin'], asked=again))
        self.assertEqual(again, [])

    def test_the_wiki_away_is_initials_for_a_minute(self):
        def down(params):
            raise OSError('no route')
        with mock.patch('conversations.services.wiki_auth.names', return_value=NAMES), \
             mock.patch.object(cache, 'set', wraps=cache.set) as kept:
            self.assertEqual(avatars.pictures({'justin'}, ask=down), {})
        self.assertEqual(kept.call_args.args[1:], ({}, avatars.MISS_FOR))

    def test_the_endpoint_answers_for_people_only(self):
        ThinkingEntity.objects.get_or_create(name='justin', defaults={'is_biological_human': True})
        ThinkingEntity.objects.get_or_create(name='magent', defaults={'is_biological_human': False})
        with mock.patch('conversations.services.avatars.pictures', return_value={'justin': 'u'}) as got:
            answer = self.client.get('/api/avatars/').json()
        self.assertEqual(answer, {'pictures': {'justin': 'u'}})
        self.assertIn('justin', got.call_args.args[0])
        self.assertNotIn('magent', got.call_args.args[0])


class DeskLayoutTest(SimpleTestCase):

    def test_the_settings_are_drawn_in_the_bar_on_a_computer(self):
        html = PAGE.read_text()
        # The gist on the bar's one line; the table in what it opens.
        self.assertIn('<span class="mgist-slot"></span>', html)
        self.assertIn("${desk ? '<div class=\"hush-slot\"></div>'", html)
        self.assertIn('gistSlot.replaceWith(hushGist);', html)
        self.assertIn('tableSlot.replaceWith(hushBox);', html)
        self.assertIn("const hushInBar = () => !!hushBox.closest('.mood-head');", html)
        # A phone: the footer, as before.
        self.assertIn("if (hushBox.nextElementSibling !== home) home.before(hushBox);", html)
        # Pies wherever the gist is.
        self.assertIn("#hushGist .agent", html)

    def test_the_bar_has_one_fold(self):
        """Justin, 25 Dec: "I don't think we really need the two levels of collapse"."""
        html = PAGE.read_text()
        self.assertNotIn('headShown =', html)
        self.assertNotIn('headOpen =', html)
        # Open where both of the old two were.
        self.assertIn("store.get('barOpen', store.get('headOpen', false) && store.get('headShown', !matchMedia(PHONE).matches))", html)
        # Instructions, folder and a new thread last, under the people.
        about = html[html.index('function moodAbout(m) {'):]
        about = about[:about.index('moodbar.addEventListener')]
        self.assertLess(about.index('id="people"'), about.index('class="macts"'))
        for each in ('/instructions/', 'moodFolder(m)', 'class="newthread"'):
            self.assertGreater(about.index(each), about.index('class="macts"'))

    def test_a_phones_handle_is_clear_of_the_header(self):
        html = PAGE.read_text()
        self.assertIn('main { padding-top: 12px; }\n    #topbar { top: -12px; margin-top: -12px; }', html)

    def test_the_settings_are_at_the_top_before_the_mood_has_come(self):
        """Justin, 25 Dec: "when a page is loading, I see the emergent settings at the bottom the mood still"."""
        html = PAGE.read_text()
        self.assertIn("if (!m && !desk) { moodbar.innerHTML = ''; placeHush(); return; }", html)

    def test_remembered_settings_are_not_said_as_current(self):
        """Justin, 25 Dec: "it shows them set to a model that's no longer the one they're set to"."""
        html = PAGE.read_text()
        self.assertIn('agentsSure = Date.now() - (agentsHeard[slug] || 0) < HEARD_MS;\n    renderAgents(agentsFor[slug] || {});', html)
        self.assertIn('agentsSure = true;\n    renderAgents(data.emergents || {});', html)
        self.assertIn("if (!agentsSure) return '…';", html)
        self.assertIn('hushInBar(), agentsSure));', html)  # drawn again when they're known, changed or not

    def test_the_box_at_the_bottom_under_a_magenta_rule(self):
        html = PAGE.read_text()
        self.assertIn('#footer { margin-top: auto; border-top: 0; }', html)
        self.assertIn('body.writer #composer { max-width: none; border-top: 1px solid var(--accent);', html)
        self.assertIn('#composer .field, #composer .field:focus-within { border: 0; border-radius: 0; background: none; padding: 0; }', html)
        self.assertIn('#composer .field textarea { min-height: 36px;', html)

    def test_a_face_beside_each_heading(self):
        html = PAGE.read_text()
        self.assertIn('el.innerHTML = `<div class="who">${avatar(t.sender, t.is_human)}', html)
        self.assertIn("+ `${avatar(b._agent, false)}<span class=\"caret\">", html)
        self.assertIn("fetch('/api/avatars/')", html)
        self.assertIn('.av { display: none; }', html)  # none on a phone


class SuggestFitsTest(SimpleTestCase):

    def test_the_list_scrolls_rather_than_running_off_the_top(self):
        html = PAGE.read_text()
        # Fitted to what's seen between the Mood's bar (or a phone's keyboard) and the box (Justin, 20 Dec).
        self.assertIn('function fitSuggest() {', html)
        self.assertIn("bar ? bar.getBoundingClientRect().bottom : 0) + 6;", html)
        self.assertIn("suggest.style.maxHeight = Math.max(room, 96) + 'px';", html)
        # The arrow keys' choice stays in sight.
        self.assertIn("suggest.querySelector('.sel')?.scrollIntoView({ block: 'nearest' });", html)
