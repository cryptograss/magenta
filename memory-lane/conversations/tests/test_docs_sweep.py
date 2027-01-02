"""The docs sweep's dumb half (poller/docs_sweep.py): which pages are due and in what order, and a run's page
that can't misquote either side.

No Django, no network, no model: the wiki is a fake, and the repository is a real one made in a temp directory.
"""

import subprocess
import tempfile
import time
from pathlib import Path
from unittest import TestCase

from poller import docs_sweep as ds

NOW = 1_800_000_000.0
DAY = 86400


def page(title, length=5000, rev=10, days_old=30, redirect=False):
    return {'title': title, 'rev': rev, 'length': length, 'redirect': redirect, 'edited': NOW - days_old * DAY, 'user': 'JMyles'}


def stamp(days_ago):
    return time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(NOW - days_ago * DAY))


class FakeWiki:
    def __init__(self, revisions):
        self.revisions = revisions  # {rev: (title, text)}

    def at(self, rev):
        if rev not in self.revisions:
            raise ds.Refused(f'no revision {rev} on the wiki')
        return self.revisions[rev]


class NoRepos:
    """Clones in which nothing has been committed since."""

    def since(self, repo, commit, path):
        return 0


class Changed(NoRepos):
    def __init__(self, counts):
        self.counts = counts

    def since(self, repo, commit, path):
        return self.counts.get((repo, path))


class ScopeTest(TestCase):
    def test_records_of_their_time_are_not_docs(self):
        for title in ('Cryptograss:Hunter/deploy logs/26610476', 'Cryptograss:Maybelle/deploy_logs/26610455',
                      'Cryptograss:Moods/docs-tests-qa/todo', 'Cryptograss:Moods/ops/links/3', 'Magenta:Days/2026-12-17',
                      'Cryptograss:Delivery-kid-audits/2026-12-01', 'Cryptograss:Namespace audit/26510549',
                      'Cryptograss:Emergents/Re/Tasks/Journal', 'Cryptograss:Emergents/Tasks/Journal',
                      'Cryptograss:Drill:Cold Start Rebuild', 'Cryptograss:Middleware Test', 'Cryptograss:Todo party'):
            self.assertFalse(ds.is_doc(page(title)), title)

    def test_docs_are_docs_whatever_sits_beside_them(self):
        for title in ('Cryptograss:Hunter', 'Cryptograss:Hunter/Bot', 'Cryptograss:Moods/Instructions',
                      'Cryptograss:Moods/ramp/Plan', 'Cryptograss:Emergents/Tasks', 'Magenta:Help', 'PickiPedia:Artificial Dumb'):
            self.assertTrue(ds.is_doc(page(title)), title)

    def test_a_redirect_or_a_stub_is_not_swept(self):
        self.assertFalse(ds.is_doc(page('Cryptograss:Hunter', redirect=True)))
        self.assertFalse(ds.is_doc(page('Cryptograss:Emergents/Re', length=212)))

    def test_tiers(self):
        self.assertEqual([ds.tier(t) for t in ('Cryptograss:Recovery', 'Cryptograss:Emergents/Wake', 'Cryptograss:Hunter/Bot',
                                               'Magenta:Help', 'Cryptograss:Mood Architecture', 'PickiPedia:Satire',
                                               'Cryptograss:Eras')],
                         [0, 0, 0, 1, 1, 2, 2])


class OrderTest(TestCase):
    def order(self, pages, swept=None, findings=(), repos=None):
        return [q['title'] for q in ds.queue(pages, swept or {}, list(findings), repos or NoRepos(), NOW)]

    def sweep(self, title, rev=10, days_ago=1, **more):
        return {title: {'page': title, 'rev': str(rev), 'at': stamp(days_ago), 'kind': 'doc', **more}}

    def test_never_swept_goes_by_tier_then_by_how_long_since_its_last_edit(self):
        pages = [page('PickiPedia:Satire', days_old=300), page('Magenta:Help'), page('Cryptograss:Recovery', days_old=10),
                 page('Cryptograss:Backups', days_old=90)]
        self.assertEqual(self.order(pages), ['Cryptograss:Backups', 'Cryptograss:Recovery', 'Magenta:Help', 'PickiPedia:Satire'])

    def test_a_page_just_swept_goes_to_the_back(self):
        pages = [page('Cryptograss:Recovery'), page('PickiPedia:Satire')]
        self.assertEqual(self.order(pages, self.sweep('Cryptograss:Recovery')), ['PickiPedia:Satire', 'Cryptograss:Recovery'])

    def test_commits_to_its_sources_bring_a_swept_page_back_past_one_never_read(self):
        pages = [page('Cryptograss:Hunter/Bot'), page('PickiPedia:Satire')]
        swept = self.sweep('Cryptograss:Hunter/Bot', sources='maybelle-config:hunter', commits='maybelle-config@abc')
        self.assertEqual(self.order(pages, swept, repos=Changed({('maybelle-config', 'hunter'): 1}))[0], 'PickiPedia:Satire')
        self.assertEqual(self.order(pages, swept, repos=Changed({('maybelle-config', 'hunter'): 12}))[0], 'Cryptograss:Hunter/Bot')

    def test_a_commit_that_cannot_be_counted_from_counts_as_much_as_any(self):
        pages = [page('Cryptograss:Hunter/Bot')]
        swept = self.sweep('Cryptograss:Hunter/Bot', sources='maybelle-config:hunter', commits='maybelle-config@gone')
        q = ds.queue(pages, swept, [], Changed({}), NOW)[0]
        self.assertEqual(q['score'], round(3 * (20 + 1 / 7), 1))
        self.assertIn("maybelle-config: can't count since its last sweep", q['why'])

    def test_a_page_changed_since_its_sweep_counts_for_it_and_time_does(self):
        pages = [page('Magenta:Help', rev=11), page('Magenta:FAQ')]
        swept = {**self.sweep('Magenta:Help', rev=10), **self.sweep('Magenta:FAQ', rev=10)}
        self.assertEqual(self.order(pages, swept), ['Magenta:Help', 'Magenta:FAQ'])
        older = {**self.sweep('Magenta:Help', rev=11, days_ago=1), **self.sweep('Magenta:FAQ', days_ago=30)}
        self.assertEqual(self.order(pages, older), ['Magenta:FAQ', 'Magenta:Help'])

    def test_a_record_never_comes_back_and_a_page_with_an_open_finding_waits(self):
        pages = [page('Cryptograss:Eras'), page('Cryptograss:Recovery'), page('Magenta:Help')]
        swept = self.sweep('Cryptograss:Eras', kind='record', days_ago=400)
        open_one = {'id': 'D1', 'page': 'Cryptograss:Recovery'}
        self.assertEqual(self.order(pages, swept, [open_one]), ['Magenta:Help'])
        self.assertIn('Cryptograss:Recovery', self.order(pages, swept, [{**open_one, 'done': 'rev 9'}]))
        self.assertIn('Cryptograss:Recovery', self.order(pages, swept, [{**open_one, 'decision': 'Leave'}]))

    def test_take_stops_at_the_pages_or_the_bytes_and_always_takes_one(self):
        ordered = [{'title': t, 'length': n} for t, n in (('a', 30000), ('b', 5000), ('c', 5000), ('d', 5000))]
        self.assertEqual([q['title'] for q in ds.take(ordered, 3, 24000)], ['a'])
        self.assertEqual([q['title'] for q in ds.take(ordered[1:], 2, 24000)], ['b', 'c'])
        self.assertEqual([q['title'] for q in ds.take(ordered[1:], 5, 11000)], ['b', 'c'])


class CardTest(TestCase):
    """A run's page: what it refuses, and that it reads back as written."""

    PAGE = ("'''Hunter''' runs four containers.\n\n{{Bot_proposes|The cap counts ''all'' its turns there{{!}}not only this "
            "task's.|by=Magent}}\n\n<proposed by=\"Re\">\n* It writes to <code>/opt/magenta/vcs-backup/</code>.\n</proposed>\n")
    CODE = 'def spent(task):\n    """Only the turns that task\'s own lines woke."""\n    a = b | c  # </pre> & &lt; }}\n|x=1\n}}\n    return 0\n'

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        root = Path(cls.tmp.name)
        cls.origin = root / 'origin'
        cls.origin.mkdir()
        cls.git(cls.origin, 'init', '-q', '-b', 'main')
        (cls.origin / 'tasks.py').write_text(cls.CODE)
        cls.git(cls.origin, 'add', '.')
        cls.git(cls.origin, 'commit', '-qm', 'one')
        cls.first = cls.git(cls.origin, 'rev-parse', 'HEAD').strip()
        (cls.origin / 'tasks.py').write_text(cls.CODE + '# more\n')
        (cls.origin / 'other.py').write_text('x = 1\n')
        cls.git(cls.origin, 'commit', '-qam', 'two')
        cls.git(cls.origin, 'add', '.')
        cls.git(cls.origin, 'commit', '-qm', 'three')
        cls.git(root, 'clone', '-q', '-o', 'hunter', str(cls.origin), str(root / 'magenta'))
        cls.repos = ds.Repos(root)
        cls.head = cls.repos.head('magenta')

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    @staticmethod
    def git(where, *args):
        return subprocess.run(['git', '-C', str(where), '-c', 'user.name=t', '-c', 'user.email=t@t', *args],
                              check=True, capture_output=True, text=True).stdout

    def run_of(self, **finding):
        f = {'page': 'Cryptograss:Tasks', 'title': 'What the cap counts', 'says': "its turns there|not only this task's.",
             'repo': 'magenta', 'path': 'tasks.py', 'lines': '1-5', 'why': 'The code counts the task\'s own turns.',
             'pick': 'doc', 'fix': 'Say it counts only the turns the task woke.'}
        f.update(finding)
        return {'block': 26659500, 'pages': [{'page': 'Cryptograss:Tasks', 'rev': 7, 'sources': ['magenta:tasks.py']}],
                'findings': [f]}

    def made(self, run, so_far=()):
        return ds.run_page(run, FakeWiki({7: ('Cryptograss:Tasks', self.PAGE)}), self.repos, list(so_far), now=NOW)

    def test_the_branch_machines_run_and_counting_since(self):
        self.assertEqual(self.repos.ref('magenta'), 'hunter/main')
        self.assertEqual(self.repos.since('magenta', self.first, 'tasks.py'), 1)
        self.assertEqual(self.repos.since('magenta', self.first, ''), 2)
        self.assertIsNone(self.repos.since('magenta', 'f' * 40, 'tasks.py'))

    def test_a_run_reads_back_as_written_whatever_the_code_holds(self):
        text = self.made(self.run_of())
        swept, findings = ds.records({'Emergent:Re/Docs sweep/26659500': text})
        f = findings[0]
        self.assertEqual((f['id'], f['page'], f['rev'], f['pick'], f['lines'], f['commit']),
                         ('D1', 'Cryptograss:Tasks', '7', 'doc', '1-5', self.head))
        self.assertEqual(ds.unescape(f['shows'])[len(ds.PRE + '\n'):-len('\n</pre>')], '\n'.join(self.CODE.split('\n')[:5]))
        self.assertEqual(ds.unescape(f['says']), "<nowiki>its turns there|not only this task's.</nowiki>")
        self.assertNotIn('</pre>', f['shows'][:-len('</pre>')])  # the code's own </pre> can't end the box
        self.assertEqual(f['link'], f'https://github.com/cryptograss/magenta/blob/{self.head}/tasks.py#L1-L5')
        s = swept['Cryptograss:Tasks']
        self.assertEqual((s['rev'], s['findings'], s['sources'], s['commits'], s['at']),
                         ('7', 'D1', 'magenta:tasks.py', f'magenta@{self.head}', stamp(0)))
        self.assertEqual(ds.sources_of(s), [('magenta', 'tasks.py')])
        self.assertEqual(ds.commits_of(s), {'magenta': self.head})

    def test_a_quotation_is_found_through_review_wrappers_and_line_breaks(self):
        self.made(self.run_of(says='It writes to <code>/opt/magenta/vcs-backup/</code>.'))
        self.made(self.run_of(says="runs four containers. The cap counts ''all''\n   its turns"))

    def test_a_quotation_the_page_does_not_hold_is_refused(self):
        with self.assertRaisesRegex(ds.Refused, 'D1 .*does not say that at revision 7'):
            self.made(self.run_of(says='The cap counts only its own turns'))
        with self.assertRaisesRegex(ds.Refused, 'does not say that'):
            self.made(self.run_of(says=''))

    def test_lines_that_are_not_there_or_too_many_are_refused(self):
        for lines, why in (('5-9', 'has 7 lines'), ('0-2', 'has 7 lines'), ('x', 'a number or a range')):
            with self.assertRaisesRegex(ds.Refused, why):
                self.made(self.run_of(lines=lines))
        with self.assertRaisesRegex(ds.Refused, 'not a path inside'):
            self.made(self.run_of(path='../origin/tasks.py'))
        with self.assertRaisesRegex(ds.Refused, 'no clone of nowhere'):
            self.made(self.run_of(repo='nowhere'))

    def test_what_would_break_the_card_is_refused(self):
        for field, value, why in (('why', 'a | b', 'a bare \\|'), ('fix', 'Write\n}}\nthere', 'line of }}'),
                                  ('fix', 'Use {{Emergent task}}', 'run as a template'), ('pick', 'maybe', 'pick is one of')):
            with self.assertRaisesRegex(ds.Refused, why):
                self.made(self.run_of(**{field: value}))
        self.made(self.run_of(why='See [[Cryptograss:Tasks|the page]], a{{!}}b, <nowiki>{{Emergent task|cap=1}}</nowiki>.'))

    def test_a_finding_needs_its_page_swept_in_the_same_run_and_the_revision_to_be_that_pages(self):
        with self.assertRaisesRegex(ds.Refused, "not among this run's pages"):
            self.made(self.run_of(page='Cryptograss:Other'))
        run = self.run_of()
        run['pages'][0]['page'] = run['findings'][0]['page'] = 'Cryptograss:Other'
        with self.assertRaisesRegex(ds.Refused, 'revision 7 is of Cryptograss:Tasks'):
            self.made(run)

    def test_ids_go_on_from_the_last_one_and_a_clean_page_says_so(self):
        text = self.made(self.run_of(), so_far=[{'id': 'D41'}, {'id': 'D7'}])
        self.assertIn('|id=D42\n', text)
        # Made again after it was saved, a run keeps its numbers: its own findings aren't "so far".
        _, saved = ds.records({'Emergent:Re/Docs sweep/26659500': text})
        self.assertEqual(self.made(self.run_of(), so_far=[{'id': 'D41'}, {'id': 'D7'}] + saved), text)
        run = self.run_of()
        run['findings'] = []
        swept, findings = ds.records({'Emergent:Re/Docs sweep/26659500': self.made(run)})
        self.assertEqual((findings, swept['Cryptograss:Tasks']['findings']), ([], '0'))

    def test_a_decision_a_person_writes_in_is_read_and_the_newest_sweep_of_a_page_wins(self):
        first = self.made(self.run_of()).replace('|pick=doc\n', '|pick=doc\n| decision = both\n')
        later = self.made({'block': 26670000, 'pages': [{'page': 'Cryptograss:Tasks', 'rev': 7, 'kind': 'record'}]})
        swept, findings = ds.records({'Emergent:Re/Docs sweep/26670000': later, 'Emergent:Re/Docs sweep/26659500': first})
        self.assertEqual(findings[0]['decision'], 'both')
        self.assertEqual((swept['Cryptograss:Tasks']['kind'], swept['Cryptograss:Tasks']['block']), ('record', 26670000))

    def test_a_page_fixed_in_the_run_is_done_and_only_a_doc_pick_can_be(self):
        text = self.made(self.run_of(done='re, revision 23545'))
        _, findings = ds.records({'Emergent:Re/Docs sweep/26659500': text})
        self.assertEqual(findings[0]['done'], 're, revision 23545')
        self.assertFalse(ds.is_open(findings[0]))
        self.assertEqual(ds.at_ceiling(findings), (0, False))
        for pick in ('system', 'both', 'unsure'):
            with self.assertRaisesRegex(ds.Refused, f'only a "doc" pick is fixed in the run.*"{pick}" waits for a person'):
                self.made(self.run_of(pick=pick, done='re, revision 1'))

    def test_the_ceiling_counts_only_what_waits_for_a_person(self):
        waiting = [{'id': f'D{i}'} for i in range(19)]
        decided = [{'id': 'D90', 'decision': 'doc'}, {'id': 'D91', 'done': 'rev 5'}, {'id': 'D92', 'decision': 'leave'}]
        self.assertEqual(ds.at_ceiling(waiting + decided), (19, False))
        self.assertEqual(ds.at_ceiling(waiting + decided + [{'id': 'D99'}]), (20, True))
        self.assertEqual(ds.at_ceiling(waiting, ceiling=10), (19, True))

    def test_recheck_says_which_are_moot_which_moved_and_which_stand(self):
        _, findings = ds.records({'Emergent:Re/Docs sweep/26659500': self.made(self.run_of())})
        f = findings[0]

        class Now:
            def __init__(self, text):
                self.text = text

            def now(self, title):
                return 99, self.text

        self.assertEqual([(g['id'], state) for g, state, _ in ds.recheck(findings, Now(self.PAGE), self.repos)],
                         [('D1', 'stands')])
        moot = ds.recheck(findings, Now("'''Hunter''' runs four containers."), self.repos)
        self.assertEqual((moot[0][1], moot[0][2]), ('moot', 'the page no longer says it (revision 99)'))
        moved = dict(f, shows=f"{ds.PRE}\n{ds.escape('def gone():')}\n</pre>")
        self.assertEqual(ds.recheck([moved], Now(self.PAGE), self.repos)[0][1], 'moved')
        # Decided already, it is being carried out: its page changing is expected, so it isn't rechecked.
        self.assertEqual(ds.recheck([dict(f, decision='doc')], Now(''), self.repos), [])

    def test_the_board_shows_the_cards_waiting_and_what_is_next(self):
        _, findings = ds.records({'Emergent:Re/Docs sweep/26659500': self.made(self.run_of())})
        ordered = ds.queue([page('Magenta:Help')], {}, findings, NoRepos(), NOW)
        text = ds.board(ordered, {}, findings, [page('Magenta:Help'), page('Cryptograss:Tasks')])
        self.assertIn("'''1 waiting for a decision''', of at most 20; at 20, runs stop reading new pages. 0 of 2 pages", text)
        self.assertIn('From [[Emergent:Re/Docs sweep/26659500#D1|the run at block 26,659,500]]:\n{{Docs finding\n|id=D1\n', text)
        # The card on the board reads back as the run's own, code and all.
        _, again = ds.records({'Emergent:Re/Docs sweep/26659500': text})
        strip = lambda fs: [{k: v for k, v in g.items() if k not in ('run', 'block')} for g in fs]
        self.assertEqual(strip(again), strip(findings))
        self.assertIn('| [[:Magenta:Help]] || 1 || 22.0 || never swept; last edited 30 days ago', text)
        decided = [dict(findings[0], decision='both')]
        text = ds.board(ordered, {}, decided, [page('Magenta:Help')])
        self.assertIn('== Waiting for a decision ==\nNone.', text)
        self.assertIn('| [[Emergent:Re/Docs sweep/26659500#D1|D1]] || [[:Cryptograss:Tasks]] || What the cap counts || both', text)
        full = ds.board(ordered, {}, findings, [page('Magenta:Help')], ceiling=1)
        self.assertIn("'''the ceiling is reached, so runs read no new page until some are answered.'''", full)
