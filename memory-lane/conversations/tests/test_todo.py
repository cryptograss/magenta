"""A Mood's to-do list: YAML on PickiPedia, shown beside the Mood, pointed to in every wake."""

from unittest import mock

from django.core.cache import cache
from django.test import Client, SimpleTestCase, TestCase

from conversations.models import Mood, MoodAlias
from conversations.services import todo

PAGE = """A running list for #magenta-interface.
<pre>
- task: Merge memory-lane#113
  who: justin
  kind: merge
  link: https://github.com/jMyles/memory-lane/pull/113
- task: Redeploy maybelle
  kind: deploy
  who: [justin, skyler]
  done: true
- Tick high-volume on the deploy-logs bot password
- note: no task, so not an item
</pre>
[[Category:Mood to-do lists]]
"""


class Answer:
    def __init__(self, status, text='', body=None):
        self.status_code, self.text, self.body = status, text, body

    def json(self):
        return self.body


class FakeWiki:
    """PickiPedia's raw pages, and GitHub's pull requests (closed: {number: merged?}; single: {number: merged?})."""

    def __init__(self, pages, closed=None, single=None, github_down=False):
        self.pages, self.asked = pages, []
        self.closed, self.single, self.github_down, self.github = closed or {}, single or {}, github_down, []

    def get(self, url, params=None, **kw):
        if url.startswith('https://api.github.com/'):
            self.github.append(url)
            if self.github_down:
                raise ConnectionError('down')
            if url.endswith('/pulls'):
                return Answer(200, '', [{'number': n, 'merged_at': '2026-10-08T15:22:36Z' if m else None}
                                       for n, m in self.closed.items()])
            number = int(url.rsplit('/', 1)[1])
            return Answer(200, '', {'number': number, 'merged_at': '2026-10-08T15:22:36Z' if self.single.get(number) else None})
        self.asked.append(params['title'])
        return Answer(200, self.pages[params['title']]) if params['title'] in self.pages else Answer(404)


class ParseTest(TestCase):

    def test_the_list_in_its_pre(self):
        items = todo.parse(PAGE)
        self.assertEqual([i['task'] for i in items],
                         ['Merge memory-lane#113', 'Redeploy maybelle', 'Tick high-volume on the deploy-logs bot password'])
        self.assertEqual((items[0]['who'], items[0]['kind'], items[0]['done']), (['justin'], 'merge', False))
        self.assertEqual((items[1]['who'], items[1]['done']), (['justin', 'skyler'], True))

    def test_a_list_in_its_todo_tags(self):
        items = todo.parse(PAGE.replace('<pre>', '<todo>').replace('</pre>', '</todo>'))
        self.assertEqual(len(items), 3)
        self.assertEqual(items[0]['link'], 'https://github.com/jMyles/memory-lane/pull/113')

    def test_a_list_without_its_pre_and_an_empty_one(self):
        self.assertEqual(todo.parse('- task: one\n  who: a, b')[0]['who'], ['a', 'b'])
        self.assertEqual(todo.parse('<pre>\n</pre>'), [])

    def test_what_cant_be_read_says_why(self):
        with self.assertRaisesRegex(todo.Unreadable, 'line 2'):
            todo.parse('<pre>\n- task: one\n  who: [unclosed\n</pre>')
        with self.assertRaisesRegex(todo.Unreadable, 'a list'):
            todo.parse('<pre>\ntask: one\n</pre>')


class LongPageTest(SimpleTestCase):
    """A page past MAX_ITEMS: what's open is never what gets cut (#connectome's page, 295 items, 10 Dec 2026)."""

    def page(self, items):
        lines = []
        for task, done in items:
            lines.append(f'- task: {task}')
            if done:
                lines.append('  done: true')
        return '<todo>\n' + '\n'.join(lines) + '\n</todo>'

    def test_an_open_item_past_the_line_is_still_read(self):
        items = [(f'done {n}', True) for n in range(todo.MAX_ITEMS + 50)] + [('still to do', False)]
        read = todo.parse(self.page(items))
        self.assertEqual(len(read), todo.MAX_ITEMS)
        self.assertEqual(read[-1]['task'], 'still to do')                  # in the page's order: it was last
        self.assertEqual([i['task'] for i in read[:2]], ['done 0', 'done 1'])   # the first done ones fill the room

    def test_open_items_alone_past_the_line_are_all_read(self):
        items = [(f'open {n}', False) for n in range(todo.MAX_ITEMS + 5)] + [('done', True)]
        read = todo.parse(self.page(items))
        self.assertEqual(len(read), todo.MAX_ITEMS + 5)
        self.assertFalse(any(i['done'] for i in read))

    def test_a_page_within_the_line_is_read_whole(self):
        items = [('a', True), ('b', False), ('c', True)]
        self.assertEqual([i['task'] for i in todo.parse(self.page(items))], ['a', 'b', 'c'])


class ForMoodTest(TestCase):

    def setUp(self):
        cache.clear()
        self.mood = Mood.objects.create(slug='magenta-interface', title='magenta-interface')

    def test_the_list_its_page_and_kept_a_minute(self):
        wiki = FakeWiki({'Cryptograss:Moods/magenta-interface/todo': PAGE})
        found = todo.for_mood(self.mood, http=wiki)
        self.assertTrue(found['exists'])
        self.assertEqual(len(found['items']), 3)
        self.assertEqual(found['page'], 'https://pickipedia.xyz/wiki/Cryptograss%3AMoods/magenta-interface/todo')
        todo.for_mood(self.mood, http=wiki)
        # Its page now first, then the one it had before the lists moved; the second read is kept.
        self.assertEqual(wiki.asked, ['VersionControl:Todo/magenta-interface', 'Cryptograss:Moods/magenta-interface/todo'])

    def test_a_moved_list_is_read_where_it_is_now(self):
        # Justin, #ramp, 18 Dec 2026: the lists move into VersionControl. A moved one's old title is a redirect.
        wiki = FakeWiki({'VersionControl:Todo/magenta-interface': PAGE,
                         'Cryptograss:Moods/magenta-interface/todo': '#REDIRECT [[VersionControl:Todo/magenta-interface]]'})
        found = todo.for_mood(self.mood, http=wiki)
        self.assertEqual((found['exists'], len(found['items'])), (True, 3))
        self.assertEqual(found['page'], 'https://pickipedia.xyz/wiki/VersionControl%3ATodo/magenta-interface')
        self.assertEqual(wiki.asked, ['VersionControl:Todo/magenta-interface'])

    def test_a_redirect_alone_is_never_read_as_the_list(self):
        wiki = FakeWiki({'Cryptograss:Moods/magenta-interface/todo': '#redirect [[Somewhere else]]'})
        found = todo.for_mood(self.mood, http=wiki)
        self.assertEqual((found['exists'], found['items'], found.get('error')), (False, [], None))
        self.assertEqual(found['page'], 'https://pickipedia.xyz/wiki/VersionControl%3ATodo/magenta-interface')

    def test_a_mood_with_no_list_is_pointed_at_its_new_page(self):
        found = todo.for_mood(self.mood, http=FakeWiki({}))
        self.assertFalse(found['exists'])
        self.assertEqual(found['edit'], 'https://pickipedia.xyz/wiki/VersionControl%3ATodo/magenta-interface?action=edit')

    def test_a_renamed_moods_list_is_found_under_its_old_name(self):
        MoodAlias.objects.create(mood=self.mood, slug='motions')
        wiki = FakeWiki({'Cryptograss:Moods/motions/todo': PAGE})
        found = todo.for_mood(self.mood, http=wiki)
        self.assertEqual((found['exists'], len(found['items'])), (True, 3))
        self.assertIn('motions', found['page'])

    def test_no_page_yet_and_a_page_that_cant_be_read(self):
        self.assertEqual(todo.for_mood(self.mood, http=FakeWiki({}))['exists'], False)
        cache.clear()
        broken = todo.for_mood(self.mood, http=FakeWiki({'Cryptograss:Moods/magenta-interface/todo': '<pre>\n- [x\n</pre>'}))
        self.assertIn('problem', broken['error'])

    def test_a_merged_pull_request_ticks_itself(self):
        # From githouse's copy and the ramp, never GitHub (Justin, #ramp, 11 Nov: "We're on the cusp of being rid of
        # github altogether"): merged if githouse has it merged, closed once it's off the ramp's open list.
        from unittest import mock
        page = PAGE.replace('<pre>', '<pre>\n- task: Merge maybelle-config#167\n  link: https://github.com/cryptograss/maybelle-config/pull/167'
                                     '\n- task: Merge maybelle-config#168\n  link: https://github.com/cryptograss/maybelle-config/pull/168'
                                     '\n- task: Merge maybelle-config#169\n  link: https://github.com/cryptograss/maybelle-config/pull/169')
        wiki = FakeWiki({'Cryptograss:Moods/magenta-interface/todo': page})
        board = {'built': 1, 'open': [{'repo': 'maybelle-config', 'number': 169}, {'repo': 'magenta', 'number': 113}]}
        held = {'maybelle-config', 'magenta'}   # githouse holds these; memory-lane, which #113 is in, it doesn't
        with mock.patch('conversations.services.githouse.pull_merged', lambda name, n: n == 167), \
                mock.patch('conversations.services.githouse.repository', lambda name: name if name in held else None), \
                mock.patch('conversations.services.ramp.board', lambda stale_ok=False: board):
            items = {i['task']: i for i in todo.for_mood(self.mood, http=wiki)['items']}
        self.assertEqual((items['Merge maybelle-config#167']['done'], items['Merge maybelle-config#167'].get('merged')), (True, True))
        self.assertEqual((items['Merge maybelle-config#168']['done'], items['Merge maybelle-config#168'].get('closed')), (True, True))
        self.assertFalse(items['Merge maybelle-config#169']['done'])   # open on the ramp
        self.assertFalse(items['Merge memory-lane#113']['done'])       # not a repository githouse holds: can't say
        self.assertNotIn('merged', items['Redeploy maybelle'])          # done by hand, as written
        self.assertEqual(wiki.github, [])                               # GitHub wasn't asked

    def test_an_open_one_stays_open_and_github_down_changes_nothing(self):
        wiki = FakeWiki({'Cryptograss:Moods/magenta-interface/todo': PAGE}, closed={})
        self.assertFalse(todo.for_mood(self.mood, http=wiki)['items'][0]['done'])
        cache.clear()
        down = FakeWiki({'Cryptograss:Moods/magenta-interface/todo': PAGE}, github_down=True)
        self.assertFalse(todo.for_mood(self.mood, http=down)['items'][0]['done'])

    def test_the_endpoint(self):
        cache.set('todo:magenta-interface', {'page': 'p', 'edit': 'e', 'exists': True, 'items': []}, 60)
        self.assertEqual(Client().get('/api/moods/magenta-interface/todo/').json()['edit'], 'e')
        self.assertEqual(Client().get('/api/moods/nowhere/todo/').status_code, 404)


class BriefTest(TestCase):
    """The list's summary, first in it, and whether the list has moved on since (Justin, 28 Dec 2026)."""

    BRIEF = ('- brief: |\n    **Justin, first:** merge it.\n    - The rest can wait: [[Magenta:Tour]].\n  by: re\n  at: 26725435\n')

    def setUp(self):
        from conversations.models import ThinkingEntity
        cache.clear()
        self.mood = Mood.objects.create(slug='brief', title='brief')
        ThinkingEntity.objects.get_or_create(name='re', defaults={'is_biological_human': False})

    def read(self, *tasks, brief=BRIEF, own=()):
        body = brief + ''.join(f'- task: {t}\n  who: justin\n  kind: hands\n' for t in tasks) \
            + ''.join(f'- task: {t}\n  who: re\n  kind: check\n' for t in own)
        cache.delete(f'todo:{self.mood.slug}')
        return todo.for_mood(self.mood, http=FakeWiki({'VersionControl:Todo/brief': f'<todo>\n{body}</todo>'}))

    def test_it_heads_the_list_and_is_no_item_of_it(self):
        found = self.read('Put the key in the vault')
        self.assertEqual([i['task'] for i in found['items']], ['Put the key in the vault'])
        self.assertEqual(found['brief'], {'text': '**Justin, first:** merge it.\n- The rest can wait: [[Magenta:Tour]].',
                                          'by': 're', 'at': '26725435', 'new': [], 'done': 0})
        self.assertIsNone(todo.brief_behind('brief'))

    def test_it_says_what_came_and_went_since_it_was_written(self):
        self.read('Put the key in the vault', 'Try the door')
        found = self.read('Try the door', 'Send the letter')
        self.assertEqual((found['brief']['new'], found['brief']['done']), (['Send the letter'], 1))
        self.assertEqual(todo.brief_behind('brief'), {'new': 1, 'done': 1})
        again = self.read('Try the door', 'Send the letter', brief=self.BRIEF.replace('26725435', '26725500'))
        self.assertEqual((again['brief']['new'], again['brief']['done']), ([], 0))
        self.assertIsNone(todo.brief_behind('brief'))

    def test_the_emergents_own_jobs_are_marked_and_never_put_it_behind(self):
        self.read('Put the key in the vault')
        found = self.read('Put the key in the vault', own=['See the tests pass'])
        self.assertEqual([i['own'] for i in found['items']], [False, True])
        self.assertIsNone(todo.brief_behind('brief'))

    def test_a_list_with_five_for_people_and_none_wants_one(self):
        self.assertIsNone(self.read(*'abcd', brief='')['brief'])
        self.assertIsNone(todo.brief_behind('brief'))
        self.read(*'abcde', brief='')
        self.assertEqual(todo.brief_behind('brief'), {'missing': 5})

    def test_a_list_that_cant_be_read_leaves_it_as_it_was(self):
        self.read('a')
        self.read('a', 'b')
        cache.delete('todo:brief')
        todo.for_mood(self.mood, http=FakeWiki({'VersionControl:Todo/brief': '<todo>\n- task: "x\n</todo>'}))
        self.assertEqual(todo.brief_behind('brief'), {'new': 1, 'done': 0})

    def test_a_wake_says_so(self):
        from poller.mood_poller import MoodPoller
        lines = lambda behind: ' '.join(MoodPoller.brief_lines(mock.Mock(texts=None), 'brief', {'todo_brief': behind}))
        self.assertEqual(lines(None), '')
        self.assertIn('VersionControl:Todo/brief) has moved on from its summary: 2 new, 1 done', lines({'new': 2, 'done': 1}))
        self.assertIn('has 7 items waiting on people and no summary', lines({'missing': 7}))

    def test_the_moods_page_carries_it_for_the_runner(self):
        self.read(*'abcde', brief='')
        self.assertEqual(self.client.get('/api/moods/brief/turns/').json()['todo_brief'], {'missing': 5})


class WakeTest(TestCase):

    def test_the_moods_list_is_in_the_instructions_not_each_wake(self):
        from poller.mood_poller import wake_frames
        for frame in wake_frames('general'):  # Cryptograss:Moods/Instructions: Cryptograss:Moods/<slug>/todo
            self.assertNotIn('Cryptograss:Moods/general/todo', frame['text'], frame['kind'])


class TodoTextTest(SimpleTestCase):
    """How the Mood page shows a task's words (moods.html todoText): run under node, lifted from the
    template, so what is tested is what is served. Skipped where there is no node."""

    @staticmethod
    def lifted():
        import shutil
        import subprocess
        from pathlib import Path
        if not shutil.which('node'):
            return None
        html = (Path(__file__).resolve().parents[1] / 'templates/conversations/moods.html').read_text()

        def lift(name):
            # One line, or through the first line holding only the function's own indent and a brace.
            start = html.index(f'function {name}(')
            indent = html[html.rindex('\n', 0, start) + 1:start]
            line_end = html.index('\n', start)
            if html[start:line_end].rstrip().endswith('}'):
                return html[start:line_end]
            end = html.index(f'\n{indent}}}', start)
            return html[start:end + len(indent) + 2]
        src = "const WIKI = 'https://pickipedia.xyz';\n" + '\n'.join(lift(n) for n in ('esc', 'linkOf', 'todoText'))
        return lambda text, links=True: subprocess.run(
            ['node', '-e', src + '\nprocess.stdout.write(todoText(process.argv[1], process.argv[2] !== "nolinks"));',
             '--', text, 'nolinks' if not links else 'links'],
            capture_output=True, text=True, check=True).stdout

    def test_a_page_in_brackets_is_a_link_and_code_is_left_alone(self):
        todo_text = self.lifted()
        if todo_text is None:
            self.skipTest('no node')
        self.assertEqual(todo_text('Verify [[Cryptograss:Moods/Dials]] now'),
                         'Verify <a href="https://pickipedia.xyz/wiki/Cryptograss%3AMoods%2FDials">Cryptograss:Moods/Dials</a> now')
        self.assertEqual(todo_text('see [[Special:VerifyBotEdits|the queue]]'),
                         'see <a href="https://pickipedia.xyz/wiki/Special%3AVerifyBotEdits">the queue</a>')
        self.assertEqual(todo_text('run `x [[not a link]]` and <b>'), 'run <code>x [[not a link]]</code> and &lt;b&gt;')
        self.assertEqual(todo_text("[[Justin's page]]"),
                         '<a href="https://pickipedia.xyz/wiki/Justin&#39;s_page">Justin&#39;s page</a>')
        self.assertEqual(todo_text('[[]] stays'), '[[]] stays')
        # A task with a link: the page's todoItem asks for no links inside it (a link in a link).
        self.assertEqual(todo_text('move [[Cryptograss:Emergents/GeneralOrders]]', links=False),
                         'move [[Cryptograss:Emergents/GeneralOrders]]')


class AllTodosTest(TestCase):

    def setUp(self):
        cache.clear()
        self.m1 = Mood.objects.create(slug='m1', title='Mood One')
        self.m2 = Mood.objects.create(slug='m2', title='Mood Two')

    def test_combines_all_moods_reverse_chronological(self):
        page1 = """<todo>
- task: Old task from Oct 10
  who: justin
  done: true
- task: Newer task from Oct 28
  who: magent
</todo>"""
        page2 = """<todo>
- task: Mid task from Oct 20
  who: re
- task: Newest task from Oct 30
  who: blu
</todo>"""
        wiki = FakeWiki({'Cryptograss:Moods/m1/todo': page1, 'Cryptograss:Moods/m2/todo': page2})
        data = todo.all_todos(http=wiki)
        self.assertEqual(data['total'], 4)
        self.assertEqual(data['open'], 3)
        self.assertEqual(data['done'], 1)
        # Verify reverse chronological ordering (Oct 30 -> Oct 28 -> Oct 20 -> Oct 10)
        tasks = [it['task'] for it in data['items']]
        self.assertEqual(tasks, [
            'Newest task from Oct 30',
            'Newer task from Oct 28',
            'Mid task from Oct 20',
            'Old task from Oct 10',
        ])
        # Test endpoints
        res = self.client.get('/api/todo/')
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.json()['total'], 4)
        page_res = self.client.get('/todo/?embed=1')
        self.assertEqual(page_res.status_code, 200)
        self.assertIn('Newest task from Oct 30', page_res.content.decode())
