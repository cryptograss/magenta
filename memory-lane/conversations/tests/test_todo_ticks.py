"""A merged pull request's item, ticked on the wiki too: one line added, nothing else moved. And a verified page's,
and a deploy's: the items that asked for it, and nothing else that links the same place."""

import difflib
import os
from unittest import mock

from django.core.cache import cache
from django.test import TestCase, override_settings

from conversations.models import Mood
from conversations.services import todo, todo_ticks
from conversations.services import todo_types

HERE = os.path.dirname(__file__)
LINK = 'https://github.com/jMyles/memory-lane/pull/138'
BOT = {'PICKIPEDIA_TODO_BOT_USER': 'DrivingThatTrain@magenta-todo', 'PICKIPEDIA_TODO_BOT_PASSWORD': 'not-a-password'}


class TickedTest(TestCase):

    def test_the_real_list_gains_one_line_and_loses_none(self):
        text = open(os.path.join(HERE, 'todo_page_sample.txt')).read()
        new = todo_ticks.ticked(text, LINK)
        changes = [d for d in difflib.ndiff(text.splitlines(), new.splitlines()) if d[:1] in '+-']
        self.assertEqual(changes, ['+   done: true'])
        item = next(i for i in todo.parse(new) if i['link'] == LINK)
        self.assertTrue(item['done'])
        self.assertEqual(todo_ticks.ticked(new, LINK), new)  # done already: as it is

    def test_done_false_turned_true_and_a_link_not_there_left_be(self):
        text = '<todo>\n- task: A\n  link: "https://github.com/a/b/pull/1"\n  done: false\n- task: B\n</todo>\n'
        self.assertEqual(todo_ticks.ticked(text, 'https://github.com/a/b/pull/1'),
                         '<todo>\n- task: A\n  link: "https://github.com/a/b/pull/1"\n  done: true\n- task: B\n</todo>\n')
        self.assertEqual(todo_ticks.ticked(text, 'https://github.com/a/b/pull/2'), text)

    def test_every_item_linking_it_and_a_done_in_words_left_as_said(self):
        # The work and its merge, both linking the pull request (the tidings tab, 20 Oct): the bot
        # ticked only the first, writing "done: true" over what it said.
        text = ('<todo>\n- task: Build it\n  who: re\n  link: https://github.com/a/b/pull/78\n  done: "re built it"\n'
                '- task: Merge it\n  who: justin\n  link: https://github.com/a/b/pull/78\n- task: Other\n  done: no\n</todo>\n')
        new = todo_ticks.ticked(text, 'https://github.com/a/b/pull/78')
        self.assertEqual(new, text.replace('pull/78\n- task: Other', 'pull/78\n  done: true\n- task: Other'))
        self.assertEqual([i['done'] for i in todo.parse(new)], [True, True, False])

    def test_what_says_not_done(self):
        for value in ('false', 'no', 'off', '0', "''", ''):
            text = f'<todo>\n- task: A\n  link: https://github.com/a/b/pull/1\n  done: {value}\n</todo>\n'
            self.assertIn('  done: true\n', todo_ticks.ticked(text, 'https://github.com/a/b/pull/1'), value)


PAGE = 'https://pickipedia.xyz/wiki/Show:ETHPrague2025FirstShow-22575700'
# VersionControl:Todo/connectome on 15 Dec 2026, cut to the three items that linked one show's page: its verify
# item, a question of Justin's about it, and the work that made it (done, in words).
ONE_PAGE_THREE_ITEMS = f'''<todo>
- task: "Bring arthel's two ETHPrague 2025 shows over as Show pages"
  who: blu
  kind: do
  link: {PAGE}
  done: "blu, 12 Dec"
- task: "Verify the ETHPrague 2025 show page, brought over from arthel"
  who: justin
  kind: verify
  link: {PAGE}
- task: "Decide which is the night once an arthel show has a Show page: the page, with arthel's own entry left out"
  who: justin
  kind: decide
  link: {PAGE}
  note: "That is a new parameter on Template:Show, so it waits for your yes."
</todo>
'''


class OnlyWhatAskedForItTest(TestCase):
    """Skyler verified that page at 03:45:29Z; five seconds later the bot ticked the question with the verify item
    (revision 21616). Nobody had answered it."""

    def test_a_page_verified_ticks_its_verify_item_and_leaves_a_question_linking_the_same_page(self):
        new = todo_ticks.ticked(ONE_PAGE_THREE_ITEMS, PAGE, 'verify')
        changes = [d for d in difflib.ndiff(ONE_PAGE_THREE_ITEMS.splitlines(), new.splitlines()) if d[:1] in '+-']
        self.assertEqual(changes, ['+   done: true'])
        self.assertEqual([(i['kind'], i['done']) for i in todo.parse(new)], [('do', True), ('verify', True), ('decide', False)])
        self.assertEqual(todo_ticks.ticked(new, PAGE, 'verify'), new)  # done already: as it is

    def test_a_merge_still_ticks_every_item_linking_it(self):
        new = todo_ticks.ticked(ONE_PAGE_THREE_ITEMS, PAGE)
        self.assertEqual([i['done'] for i in todo.parse(new)], [True, True, True])

    def test_an_items_type_is_read_as_magenta_reads_it(self):
        def kinds_ticked(only):
            text = ('<todo>\n- task: A\n  kind: check\n  link: L\n- task: B\n  kind: Verify\n  link: "L"\n'
                    '- task: C\n  link: L\n- task: D\n  kind: redeploy\n  link: L\n- task: E\n  kind: decide\n  link: L\n</todo>\n')
            return [i['task'] for i in todo.parse(todo_ticks.ticked(text, 'L', only)) if i['done']]
        self.assertEqual(kinds_ticked('verify'), ['A', 'B'])  # "check" is a verify too (todo_types.KINDS), in any case
        self.assertEqual(kinds_ticked('deploy'), ['D'])
        self.assertEqual(kinds_ticked(''), ['A', 'B', 'C', 'D', 'E'])

    def test_lines_that_cant_be_read_alone_are_never_taken_for_the_type_asked_for(self):
        text = '<todo>\n- task: "A\n  kind: verify\n  link: L\n</todo>\n'  # a quote never closed
        self.assertEqual(todo_ticks.ticked(text, 'L', 'verify'), text)

    def test_the_list_asks_for_the_type_that_finished_and_a_merge_for_every_item(self):
        Mood.objects.create(slug='connectome', title='connectome')
        branch = 'https://magenta.pickipedia.xyz/ramp/pickipedia/blu/one-night/'
        page = ONE_PAGE_THREE_ITEMS.replace('</todo>', f'- task: Merge it\n  who: justin\n  link: {branch}\n</todo>')
        asked = []
        with override_settings(**BOT), mock.patch.object(todo, '_raw', return_value=page), \
                mock.patch.object(todo, '_branch_state', return_value='merged'), \
                mock.patch.object(todo_types, 'verified', lambda titles: {t: True for t in titles}), \
                mock.patch.object(todo, '_in_background', lambda fn, *args: None), \
                mock.patch.object(todo_ticks, 'tick_later', lambda *args: asked.append(args)):
            cache.clear()
            items = todo.for_mood(Mood.objects.get())['items']
        self.assertEqual([i['done'] for i in items], [True, True, False, True])  # the question is still open here...
        title = 'VersionControl:Todo/connectome'
        self.assertEqual(asked, [(title, PAGE, 'verify'), (title, branch)])  # ...and the bot isn't asked to close it

    def test_the_edit_says_what_finished_them(self):
        wiki = FakeWiki(ONE_PAGE_THREE_ITEMS.replace('</todo>', f'- task: Merge it\n  link: {LINK}\n</todo>'))
        with override_settings(**BOT):
            self.assertTrue(todo_ticks.tick('T', [(PAGE, 'verify'), (LINK, '')], http=wiki, settle=0))
        self.assertEqual(wiki.edits[0]['summary'],
                         f'Merged or closed, says githouse or GitHub: {LINK}; Verified on the wiki: {PAGE}')
        self.assertEqual([i['done'] for i in todo.parse(wiki.text)], [True, True, False, True])


class FakeWiki:
    def __init__(self, text, conflicts=0, overwritten=0):
        self.text, self.conflicts, self.overwritten, self.edits, self.headers = text, conflicts, overwritten, [], {}

    def get(self, url, params=None, timeout=None):
        if params.get('type') == 'login':
            return mock.Mock(json=lambda: {'query': {'tokens': {'logintoken': 'L'}}})
        if params.get('meta') == 'tokens':
            return mock.Mock(json=lambda: {'query': {'tokens': {'csrftoken': 'C'}}})
        rev = {'revid': 9400 + len(self.edits), 'timestamp': 'T', 'slots': {'main': {'content': self.text}}}
        return mock.Mock(json=lambda: {'query': {'pages': [{'revisions': [rev]}]}})

    def post(self, url, data=None, timeout=None):
        if data['action'] == 'login':
            return mock.Mock(json=lambda: {'login': {'result': 'Success'}})
        self.edits.append(data)
        if self.conflicts:
            self.conflicts -= 1
            return mock.Mock(json=lambda: {'error': {'code': 'editconflict'}})
        if self.overwritten:  # "Success", then another edit in the same second puts the old text back
            self.overwritten -= 1
            return mock.Mock(json=lambda: {'edit': {'result': 'Success'}})
        self.text = data['text']
        return mock.Mock(json=lambda: {'edit': {'result': 'Success'}})


@override_settings(**BOT)
class TickTest(TestCase):

    def setUp(self):
        cache.clear()

    def test_a_bot_edit_marked_so_against_the_revision_read_once_more_on_a_conflict(self):
        wiki = FakeWiki(f'<todo>\n- task: Merge it\n  link: {LINK}\n</todo>\n', conflicts=1)
        self.assertTrue(todo_ticks.tick('Cryptograss:Moods/x/todo', LINK, http=wiki, settle=0))
        last = wiki.edits[-1]
        self.assertEqual((last['bot'], last['nocreate'], last['baserevid']), (1, 1, 9401))
        self.assertIn('  done: true', wiki.text)
        self.assertFalse(todo_ticks.tick('Cryptograss:Moods/x/todo', LINK, http=wiki, settle=0))  # done: nothing to edit

    def test_several_in_one_edit_and_again_if_one_didnt_stay(self):
        other = 'https://github.com/jMyles/memory-lane/pull/139'
        page = f'<todo>\n- task: A\n  link: {other}\n- task: B\n  link: {LINK}\n</todo>\n'
        wiki = FakeWiki(page, overwritten=1)
        self.assertTrue(todo_ticks.tick('T', [other, LINK], http=wiki, settle=0))
        self.assertEqual(len(wiki.edits), 2)  # the first "succeeded" and didn't stay: made again
        self.assertEqual(wiki.text.count('done: true'), 2)
        self.assertIn(other, wiki.edits[0]['summary'])
        self.assertIn(LINK, wiki.edits[0]['summary'])

    def test_merged_seen_ticks_it_once_a_day(self):
        Mood.objects.create(slug='magenta-interface', title='magenta interface')
        page = f'<todo>\n- task: Merge it\n  link: {LINK}\n</todo>\n'
        ticks = []
        with mock.patch.object(todo, '_raw', return_value=page), mock.patch.object(todo, '_pull_state', return_value='merged'), \
                mock.patch.object(todo, '_in_background', lambda fn, *args: ticks.append(args)):
            todo.for_mood(Mood.objects.get())
            todo.forget(Mood.objects.get())
            todo.for_mood(Mood.objects.get())
        title = 'VersionControl:Todo/magenta-interface'  # where the list was found: asked for first
        self.assertEqual(ticks, [(title,)])  # one edit's worth, for that page
        self.assertEqual(todo_ticks._waiting.pop(title), {(LINK, '')})  # a merge: every item linking it

    def test_not_set_up_not_ticked(self):
        with override_settings(PICKIPEDIA_TODO_BOT_USER=''):
            ticks = []
            with mock.patch.object(todo, '_in_background', lambda fn, *args: ticks.append(args)):
                todo_ticks.tick_later('T', LINK)
            self.assertEqual(ticks, [])
