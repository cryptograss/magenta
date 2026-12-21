"""Asks from a look-only turn (Justin, 28 Oct-29 Oct): <tools/>, <merge/>, <deploy/> are lines in the Mood and
🔨/🪢/🖥️ by its name in the list, until their event lands there -- a full-tools wake answers the tools ask, a
merged event the merge ask, a deploy event the deploy ask."""

import uuid

from django.core.cache import cache
from django.test import TestCase

from conversations.models import ConversationParticipant, Message, Mood, ThinkingEntity
from conversations.services.mood_view import quiet_reason
from poller.mood_poller import _SILENT_REPLY, wake_footer


class AskTest(TestCase):

    def setUp(self):
        cache.clear()
        ThinkingEntity.objects.get_or_create(name='re', defaults={'is_biological_human': False})
        ThinkingEntity.objects.get_or_create(name='mood-poller', defaults={'is_biological_human': False})
        self.system, _ = ConversationParticipant.objects.get_or_create(name='system',
                                                                       defaults={'participant_type': 'system'})
        self.mood = Mood.objects.create(slug='jams', title='jams')
        self.sid = uuid.uuid4()

    def say(self, who, text, n, session=None, source=None, content=None):
        return Message.objects.create(id=uuid.uuid4(), sender_id=who, mood=self.mood, session_id=session or self.sid,
                                      timestamp=n,
                                      stop_reason='end_turn' if who == 're' and source is None else None,
                                      source_file=source or '',
                                      content=content if content is not None else [{'type': 'text', 'text': text}])

    def asked(self):
        moods = self.client.get('/api/moods/').json()['moods']
        return next((m.get('asked', []) for m in moods if m['slug'] == 'jams'), [])

    def test_three_kinds_of_ask_are_read_and_silent(self):
        for tag, type_, reason in (('<tools to="push the fix"/>', 'tools', 'requested tools for push the fix'),
                                   ('<merge to="the polls PR"/>', 'merge', 'requested a merge for the polls PR'),
                                   ('<deploy to="hunter"/>', 'deploy', 'requested a redeploy of hunter')):
            self.assertEqual(quiet_reason(tag), {'reason': reason, 'by': '', 'type': type_})
            self.assertTrue(_SILENT_REPLY.match(tag))
        self.assertIn('<tools to=', '\n'.join(wake_footer(full=False)))
        self.assertNotIn('<tools to=', '\n'.join(wake_footer(full=True)))

    def test_each_ask_is_a_line_and_stays_until_its_event_lands(self):
        self.say('mood-poller', '<mood-wake mood="jams"> ... This turn can look but not touch ...', 1)
        self.say('re', '<tools to="push the fix"/>', 2, session=self.sid)
        self.say('re', '<merge to="the polls PR"/>', 3, session=self.sid)
        self.say('re', '<deploy to="hunter"/>', 4, session=self.sid)
        page = self.client.get('/api/moods/jams/turns/').json()
        self.assertEqual([(q['sender'], q['reason'], q['type']) for q in page['quiet']],
                         [('re', 'requested tools for push the fix', 'tools'),
                          ('re', 'requested a merge for the polls PR', 'merge'),
                          ('re', 'requested a redeploy of hunter', 'deploy')])
        got = self.asked()
        self.assertEqual([(t['kind'], t['emergent'], t['for']) for t in got],
                         [('tools', 're', 'push the fix'), ('merge', 're', 'the polls PR'),
                          ('deploy', 're', 'hunter')])
        self.assertTrue(all(t['id'] for t in got))  # the notice links to the message
        # A full-tools wake answers only the tools ask.
        self.say('mood-poller', '<mood-wake mood="jams"> ... This turn has your full tools ...', 5, session=self.sid)
        cache.clear()
        self.assertEqual([(t['kind'], t['for']) for t in self.asked()],
                         [('merge', 'the polls PR'), ('deploy', 'hunter')])
        # A merged event answers the merge ask.
        self.say('system', 'merged', 6, session=None, source='merged',
                 content={'type': 'merged', 'title': 'polls', 'by': 'skyler', 'about': ''})
        cache.clear()
        self.assertEqual([(t['kind'], t['for']) for t in self.asked()], [('deploy', 'hunter')])
        # A deploy event answers the deploy ask.
        self.say('system', 'deploy', 7, session=None, source='deploy',
                 content={'type': 'deploy', 'server': 'hunter', 'state': 'finished', 'by': 'justin', 'note': ''})
        cache.clear()
        self.assertEqual(self.asked(), [])

    def test_asks_after_words_are_asks_and_the_words_are_said(self):
        # Justin, 31 Oct (#interfaces): every merge and redeploy ask that night came with a sentence saying what
        # it was for, and each went out as plain text. Now asks may trail words, several in one reply.
        self.say('re', 'Reviewed and green.\n\n<merge to="#313, the loop guard"/>\n<merge to="#310"/>\n'
                       '<deploy to="hunter"/>', 1)
        page = self.client.get('/api/moods/jams/turns/').json()
        self.assertEqual(page['quiet'], [])
        self.assertEqual([t['text'] for t in page['turns']],
                         ['Reviewed and green.\n\n🪢 requested a merge for #313, the loop guard'
                          ' · ⚠ which servers to redeploy not said\n'
                          '🪢 requested a merge for #310 · ⚠ which servers to redeploy not said\n'
                          '🖥️ requested a redeploy of hunter'])  # a merge ask names its redeploy now (21 Dec 2026)
        self.assertEqual([(t['kind'], t['for']) for t in self.asked()],
                         [('merge', '#313, the loop guard; #310'), ('deploy', 'hunter')])

    def test_a_tag_mid_reply_or_quoted_is_not_an_ask(self):
        from conversations.services.mood_view import trailing_asks
        for text in ('Use <merge to="x"/> when you need one, then wait.', 'The tag is `<merge to="x"/>`'):
            self.assertEqual(trailing_asks(text), (text, []))
            self.say('re', text, 1)
        self.assertEqual(self.asked(), [])

    def test_an_ask_on_its_own_line_counts_with_words_after_it(self):
        # Justin, 10 Nov (#ramp): magent's <merge to="…"/> went out as text, a goodnight line under it.
        from conversations.services.mood_view import trailing_asks
        text = ('Pushed and green.\n\n<merge to="magenta:magent/tick-summary, whenever maybelle next redeploys"/>\n\n'
                "It's midnight there.")
        self.assertEqual(trailing_asks(text),
                         ("Pushed and green.\n\nIt's midnight there.",
                          [{'type': 'merge', 'reason': 'requested a merge for magenta:magent/tick-summary, whenever '
                                                       'maybelle next redeploys', 'unsaid': True}]))
        self.say('re', text, 1)
        self.assertEqual([t['kind'] for t in self.asked()], ['merge'])
        # One mid-reply and one at the end: both, in the order written.
        words, asks = trailing_asks('A.\n<deploy to="hunter"/>\nB.\n<merge to="#310"/>')
        self.assertEqual((words, [a['type'] for a in asks]), ('A.\nB.', ['deploy', 'merge']))

    def test_a_long_merge_ask_is_an_ask_and_names_every_branch(self):
        # Justin, 11 Nov (#ramp): "Why don't I see magenta:magent/ask-repo-space right here in this mood?" The ask
        # ran to 212 characters, over the old 200, and went out as text; and a merge ask kept only its first 10 words.
        from unittest import mock
        to = ('magenta:magent/ask-repo-space, magenta:magent/promote-button-2, maybelle-config:magent/githouse-promote-2, '
              'maybelle-config:magent/githouse-people and maybelle-config:magent/scan-faster, then one maybelle redeploy')
        self.assertEqual(len(to), 212)
        self.say('re', f'All five are ready.\n\n<merge to="{to}"/>', 1)
        with mock.patch('conversations.services.githouse.branch_merged', return_value=False), \
                mock.patch('conversations.services.githouse.branch_closed', return_value=False), \
                mock.patch('conversations.services.githouse.repository', return_value=None):
            asked = self.asked()
        self.assertEqual([a['kind'] for a in asked], ['merge'])
        self.assertEqual([w['branch'] for w in asked[0]['works']],
                         ['magent/ask-repo-space', 'magent/promote-button-2', 'magent/githouse-promote-2',
                          'magent/githouse-people', 'magent/scan-faster'])

    def test_a_merge_ask_says_what_to_redeploy_after_it(self):
        from conversations.services.mood_view import quiet_reason, trailing_asks
        said = quiet_reason('<merge to="magenta:magent/foo" deploy="maybelle, hunter"/>')
        self.assertEqual((said['type'], said['reason']),
                         ('merge', 'requested a merge for magenta:magent/foo · then redeploy maybelle hunter'))
        words, [ask] = trailing_asks('Built.\n\n<merge to="pickipedia:re/x" deploy="none"/>')
        self.assertEqual((words, ask['reason']), ('Built.', 'requested a merge for pickipedia:re/x · no redeploy needed'))
        self.assertEqual(quiet_reason('<merge to="magenta:magent/foo"/>')['reason'], 'requested a merge for magenta:magent/foo')
        self.assertTrue(trailing_asks('Built.\n\n<merge to="magenta:magent/foo"/>')[1][0]['unsaid'])  # shown under it

    def test_a_tag_shown_in_a_code_block_is_not_an_ask(self):
        from conversations.services.mood_view import trailing_asks
        text = 'Write it like this:\n\n```\n<merge to="magenta:re/foo"/>\n```\n\nand it posts a line.'
        self.assertEqual(trailing_asks(text), (text, []))

    def test_a_merge_ask_clears_once_github_says_its_pulls_merged(self):
        # Justin, 31 Oct: the 🔀 for #316 stood after the merge, since its webhook event never reached the Mood.
        # Now GitHub is asked, as the to-do lists ask it: every pull request the ask names merged, it's answered.
        from unittest import mock

        from conversations.services.tools_ask import named_pulls
        self.assertEqual(named_pulls('#316, the verify section'), [('cryptograss', 'magenta', 316)])
        self.assertEqual(named_pulls('PR #295 and maybelle#231'),
                         [('cryptograss', 'magenta', 295), ('cryptograss', 'maybelle-config', 231)])
        self.assertEqual(named_pulls('the polls PR'), [])
        self.assertEqual(named_pulls('someone-else#4'), None)  # a repository not known here: can't say
        # A repository's name, a space, then the number (Justin, 11 Nov: #rabbithole showed these as magenta's).
        self.assertEqual(named_pulls('rabbithole #5 (it includes #4)'),
                         [('cryptograss', 'rabbithole', 5), ('cryptograss', 'rabbithole', 4)])
        self.assertEqual(named_pulls('maybelle-config #281 then rabbithole #18'),
                         [('cryptograss', 'maybelle-config', 281), ('cryptograss', 'rabbithole', 18)])
        self.assertEqual(named_pulls('rabbithole #23, #24, then #26 once Skyler saves Silver'),
                         [('cryptograss', 'rabbithole', n) for n in (23, 24, 26)])
        self.assertEqual(named_pulls('merge #316, then #317'), [('cryptograss', 'magenta', 316), ('cryptograss', 'magenta', 317)])
        self.assertEqual(named_pulls('someone-else #4'), [('cryptograss', 'magenta', 4)])  # a word, not a repository
        self.say('re', '<merge to="#316 and maybelle#231"/>', 1)
        merged = {316: True, 231: False}
        with mock.patch('conversations.services.ramp.pull_done', lambda r, n: merged[n]):
            self.assertEqual([t['kind'] for t in self.asked()], ['merge'])  # one of two merged: still open
            cache.clear()
            merged[231] = True
            self.assertEqual(self.asked(), [])

    def test_a_merge_ask_naming_a_mergeable_clears_when_githouse_has_it_merged(self):
        # Cryptograss:Moods/ramp/Plan, section 1: a mergeable is <repo>:<branch>, named once; merged means its name
        # moved to refs/merged/ in githouse's copy (services/githouse.py). No GitHub in it at all.
        import tempfile
        from unittest import mock

        from django.test import override_settings

        from conversations.services.tools_ask import named_branches
        mount = tempfile.mkdtemp()
        with override_settings(GITHOUSE_DIR=mount):
            self.assertEqual(named_branches('magenta:re/foo, the loop guard'), [('magenta', 're/foo')])
            self.assertEqual(named_branches('maybelle:re/a and pickipedia:magent/b/c'),
                             [('maybelle-config', 're/a'), ('pickipedia', 'magent/b/c')])
            self.assertEqual(named_branches('note: this one; see https://github.com/x/y'), [])
            # A sentence's full stop is not part of the branch: git refuses a ref ending in one, and taking it
            # made githouse say "no such branch", which reads as nothing left to wait for (magent, 27 Nov).
            self.assertEqual(named_branches('After maybelle:magent/mood-preview-servers. Until then, by hand.'),
                             [('maybelle-config', 'magent/mood-preview-servers')])
            self.assertEqual(named_branches('magenta:re/a/b., then pickipedia:magent/c)'),
                             [('magenta', 're/a/b'), ('pickipedia', 'magent/c')])
            self.assertEqual(named_branches('nonesuch:re/foo'), None)  # a repository githouse doesn't hold: can't say
            self.assertEqual(named_branches('nonesuch:re/foo and other:none/bar'), None)  # one unknown: can't say any
            self.say('re', '<merge to="magenta:re/foo"/>', 1)
            with mock.patch('conversations.services.githouse.branch_merged', lambda repo, branch: False) as said:
                self.assertEqual([t['kind'] for t in self.asked()], ['merge'])
            cache.clear()
            with mock.patch('conversations.services.githouse.branch_merged', lambda repo, branch: (repo, branch) == ('magenta', 're/foo')):
                self.assertEqual(self.asked(), [])

    def test_an_ask_naming_something_unknown_stands_whichever_half_it_is(self):
        # re, 7 Nov: a mixed ask -- a pull request githouse could say about, and a mergeable in a repository it
        # doesn't hold -- must stand until the event lands, never clear on the known half alone. The same for a
        # pull request in a repository we don't know, alone or with one we do.
        import tempfile
        from unittest import mock

        from django.test import override_settings

        from conversations.services.tools_ask import _merged_elsewhere, named_pulls
        mount = tempfile.mkdtemp()
        with override_settings(GITHOUSE_DIR=mount):
            self.assertEqual(named_pulls('someone-else#4 and magenta#408'), None)
            self.assertFalse(_merged_elsewhere('magenta#408 and nonesuch:re/foo'))
            self.assertFalse(_merged_elsewhere('#408 and someone-else#4'))
            self.say('re', '<merge to="magenta#408 and nonesuch:re/foo"/>', 1)
            with mock.patch('conversations.services.githouse.branch_merged', lambda repo, branch: True):
                with mock.patch('conversations.services.ramp.pull_done', lambda r, n: True):
                    self.assertEqual([t['kind'] for t in self.asked()], ['merge'])  # both true: still open
            self.say('re', '<merge to="magenta#408 and someone-else#4"/>', 2)
            self.assertEqual([t['kind'] for t in self.asked()], ['merge'])

    def test_a_redeploy_ask_clears_only_when_its_servers_finish(self):
        # Justin, 31 Oct: any deploy event answered a redeploy ask -- pickipedia's for a hunter ask, or one only begun.
        from conversations.services.tools_ask import named_servers
        self.assertEqual(named_servers('hunter for the poller (#309); maybelle for #310'), ['hunter', 'maybelle'])
        self.say('re', '<deploy to="hunter and maybelle"/>', 1)
        n = 2

        def deploy(server, state):
            nonlocal n
            n += 1
            self.say('system', 'deploy', n, session=None, source='deploy',
                     content={'type': 'deploy', 'server': server, 'state': state, 'by': 'justin', 'note': ''})
            cache.clear()
            return [t['kind'] for t in self.asked()]

        self.assertEqual(deploy('pickipedia', 'finished'), ['deploy'])  # another server
        self.assertEqual(deploy('hunter', 'started'), ['deploy'])  # begun, not done
        self.assertEqual(deploy('hunter', 'finished'), ['deploy'])  # one of two
        self.assertEqual(deploy('maybelle', 'failed'), ['deploy'])
        self.assertEqual(deploy('maybelle', 'finished'), [])

    def test_a_redeploy_ask_naming_no_server_clears_on_any_finished_deploy(self):
        self.say('re', '<deploy to="the fix"/>', 1)
        self.say('system', 'deploy', 2, session=None, source='deploy',
                 content={'type': 'deploy', 'server': 'hunter', 'state': 'finished', 'by': 'justin', 'note': ''})
        self.assertEqual(self.asked(), [])

    def test_merge_asks_naming_different_branches_all_stand(self):
        # Justin, 10 Nov 20:28Z: magent asked for three merges, then for a fourth; only the fourth stayed, and the
        # three, unmerged, had no pills. A merge ask names its own branches, so each one stands until they merge.
        import tempfile
        from unittest import mock

        from django.test import override_settings
        with override_settings(GITHOUSE_DIR=tempfile.mkdtemp()):
            self.say('re', '<merge to="magenta:re/one"/>', 1)
            self.say('re', '<merge to="magenta:re/two"/>', 2)
            merged = set()
            with mock.patch('conversations.services.githouse.branch_merged', lambda repo, branch: branch in merged), \
                    mock.patch('conversations.services.githouse.branch_closed', lambda repo, branch: False), \
                    mock.patch('conversations.services.tools_ask.named_branches',
                               lambda purpose: [('magenta', purpose.split(':')[1])] if ':' in purpose else []):
                self.assertEqual([t['for'] for t in self.asked()], ['magenta:re/one', 'magenta:re/two'])
                merged.add('re/two')
                cache.clear()
                self.assertEqual([t['for'] for t in self.asked()], ['magenta:re/one'])

    def test_another_branchs_merge_doesnt_answer_a_named_ask(self):
        # Justin, 10 Nov 20:28Z: rabbithole's form-keeps-draft, merged from #ramp, cleared the ask there for
        # maybelle-config's secret check. The Mood's merged event answers only an ask that names nothing.
        import tempfile
        from unittest import mock

        from django.test import override_settings
        with override_settings(GITHOUSE_DIR=tempfile.mkdtemp()):
            self.say('re', '<merge to="magenta:re/one"/>', 1)
            self.say('system', 'merged', 2, session=None, source='merged',
                     content={'type': 'merged', 'pull': 'rabbithole:re/other', 'title': 'other', 'by': 'justin', 'about': ''})
            with mock.patch('conversations.services.githouse.branch_merged', lambda repo, branch: False), \
                    mock.patch('conversations.services.githouse.branch_closed', lambda repo, branch: False), \
                    mock.patch('conversations.services.tools_ask.named_branches', lambda purpose: [('magenta', 're/one')]):
                self.assertEqual([t['for'] for t in self.asked()], ['magenta:re/one'])

    def test_a_pull_request_closed_unmerged_answers_its_ask(self):
        # Justin, 10 Nov 23:01Z: rabbithole #29-#33 were closed when their work moved to magent/ branches and
        # merged through githouse; asks naming them stood as pills, a merge that will never come.
        from unittest import mock
        self.say('re', '<merge to="rabbithole#29 and rabbithole#33"/>', 1)
        closed = set()
        with mock.patch('conversations.services.ramp.pull_done', lambda r, n: n in closed):
            self.assertEqual([w.get('number') for t in self.asked() for w in t.get('works', [])], [29, 33])
            closed.add(29)
            cache.clear()
            self.assertEqual([w.get('number') for t in self.asked() for w in t.get('works', [])], [33])
            closed.add(33)
            cache.clear()
            self.assertEqual(self.asked(), [])

    def test_a_pull_request_is_done_when_githouse_has_it_merged_or_the_ramp_has_it_closed(self):
        # Justin, 11 Nov: "We're on the cusp of being rid of github altogether." GitHub's 60 an hour ran out, and
        # #rabbithole's closed #29-#33 couldn't clear. Now githouse and the ramp's board say; GitHub isn't asked.
        from unittest import mock
        from conversations.services.ramp import pull_done as _pull_done
        board = {'built': 1, 'open': [{'repo': 'rabbithole', 'number': 36}, {'repo': 'magenta', 'number': 29}]}
        with mock.patch('conversations.services.githouse.pull_merged', lambda r, n: n == 5), \
                mock.patch('conversations.services.githouse.repository', lambda r: r if r != 'elsewhere' else None), \
                mock.patch('conversations.services.ramp.board', lambda stale_ok=False: board), \
                mock.patch('requests.get', side_effect=AssertionError('GitHub asked')):
            self.assertTrue(_pull_done('rabbithole', 5))      # merged, by githouse's copy
            self.assertTrue(_pull_done('rabbithole', 29))     # not open on the ramp: closed (magenta#29 is another)
            self.assertFalse(_pull_done('rabbithole', 36))    # open on the ramp
            self.assertFalse(_pull_done('elsewhere', 1))      # a repository githouse doesn't hold: can't say
        with mock.patch('conversations.services.githouse.pull_merged', lambda r, n: None), \
                mock.patch('conversations.services.githouse.repository', lambda r: r), \
                mock.patch('conversations.services.ramp.board', lambda stale_ok=False: {'error': 'no cards', 'open': []}):
            self.assertFalse(_pull_done('rabbithole', 29))    # no board to read: can't say, so it stands

    def test_a_newer_ask_replaces_an_older_ask_of_the_same_kind(self):
        self.say('re', '<tools to="push the fix"/>', 1, session=self.sid)
        self.say('re', '<tools to="rebase first, then push"/>', 2, session=self.sid)
        self.assertEqual([(t['kind'], t['for']) for t in self.asked()],
                         [('tools', 'rebase first, then push')])
    def test_answered_as_its_full_tools_wake_lands_before_it_says_a_word(self):
        """Justin, 29 Oct: the 🔨 stayed until the turn ended. The wake's bundle is the agent's from the
        start, so an ask is answered the moment the wake lands, not when the agent first speaks."""
        from django.utils import timezone
        from conversations.models import BundleRecord
        self.say('re', '<tools to="push the fix"/>', 2, session=self.sid)
        self.assertEqual([(t['kind'], t['for']) for t in self.asked()], [('tools', 'push the fix')])
        bundle, fresh = uuid.uuid4(), uuid.uuid4()
        BundleRecord.objects.create(id=bundle, emergent='re', mood='jams', requested_at=timezone.now(), sha256='0' * 64)
        Message.objects.create(id=uuid.uuid4(), sender_id='mood-poller', mood=self.mood, session_id=fresh, timestamp=3,
                               content=[{'type': 'text', 'text': '<mood-wake mood="jams"> ... This turn has your full tools, '
                                         f'as in your terminal ... Your instructions this turn are bundle {bundle} (Special:AgentBundles).'}])
        cache.clear()
        self.assertEqual(self.asked(), [])

    def test_multiple_agents_asking_tools_both_recorded(self):
        ThinkingEntity.objects.get_or_create(name='magent', defaults={'is_biological_human': False})
        self.say('re', '<tools to="push the fix"/>', 1, session=self.sid)
        self.say('magent', '<tools to="review code"/>', 2, session=uuid.uuid4())
        cache.clear()
        got = self.asked()
        self.assertEqual([(t['kind'], t['emergent'], t['for']) for t in got],
                         [('tools', 're', 'push the fix'), ('tools', 'magent', 'review code')])

    def test_one_type_icon_regardless_of_request_count_in_template(self):
        """Justin, 30 Oct: multiple requests of the same type show only one type icon, dots indicate count."""
        from pathlib import Path
        template = Path(__file__).resolve().parent.parent / 'templates' / 'conversations' / 'moods.html'
        html = template.read_text()
        # Justin, 1 Nov: each kind's dots beside its icon (askGroups): one icon a kind, a dot an ask.
        self.assertIn("if (!kinds.has(icon)) kinds.set(icon, []);", html)
        self.assertIn("kinds.get(icon).push(t.emergent);", html)



class IncrementalAskTest(AskTest):
    """Each read looks only at what came since the last (Justin, 1 Nov: a week afresh took 11 s every build)."""

    def test_kept_between_reads_and_only_the_new_read(self):
        from conversations.services import tools_ask
        self.say('re', '<deploy to="hunter"/>', 1)
        self.assertEqual(list(tools_ask.open_requests()), ['jams'])
        cache.delete(tools_ask.KEY)
        self.say('re', '<tools to="push it"/>', 2)
        # Agents, the rows since the last read, the asks read back (3); the deploy's answer (1), the tools ask's (3).
        with self.assertNumQueries(7):
            asked = tools_ask.open_requests()
        self.assertEqual(sorted(a['kind'] for a in asked['jams']), ['deploy', 'tools'])

    def test_an_answered_ask_is_not_asked_again(self):
        from unittest import mock
        from conversations.services import tools_ask
        # An ask naming nothing, so the Mood's merged event answers it (one naming #1 waits for #1 itself).
        self.say('re', 'Done.\n\n<merge to="the fix"/>\n<deploy to="hunter"/>', 1)
        self.say('system', '', 2, source='merged', content={'type': 'merged'})
        self.assertEqual([a['kind'] for a in self.asked()], ['deploy'])
        cache.delete(tools_ask.KEY)
        with mock.patch.object(tools_ask, '_answered', wraps=tools_ask._answered) as answered:
            tools_ask.open_requests()
        self.assertEqual([c.args[0] for c in answered.call_args_list], ['deploy'])
