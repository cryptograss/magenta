"""The standing list of deploys (services/deploy_needs.py): every reason a server wants a deploy, as rows, and a
deploy that clears what it carried by itself.

Justin, #ramp, 10 Dec 2026: "a standing dict, where the keys are server and the values are tuples of branch names
or other reasons why a deploy is needed. And then, when a deploy occurs, it systemically clears that list."
"""

import json
import tempfile
import uuid
from datetime import timedelta
from pathlib import Path
from unittest import mock

from django.core.cache import cache
from django.test import TestCase, override_settings
from django.utils import timezone

from conversations.models import DeployNeed, Message, Mood, ThinkingEntity
from conversations.services import deploy_needs, deploys, servers
from conversations.tests.test_deploys import merge_branch, open_branch
from conversations.tests.test_githouse import Repo, git


def deploy_repo_or_main(mount, name='magenta'):
    """A repository githouse holds, on the branch its deploys come from (magenta's main today, production once
    every repository runs it), so these tests hold on either side of that cutover."""
    repo = Repo(mount, name=name)
    branch = deploys._deploy_branch(name)
    if branch != 'main':
        git(repo.work, 'checkout', '-q', '-b', branch)
        repo.push()
    repo.deploys_from = branch
    return repo


class NeedsTest(TestCase):

    def setUp(self):
        cache.clear()
        self.mount = Path(tempfile.mkdtemp())
        patch = override_settings(GITHOUSE_DIR=str(self.mount))
        patch.enable()
        self.addCleanup(patch.disable)
        self.addCleanup(cache.clear)
        # A deploy is told in every Mood (servers.moods_for '*'), so there must be one to tell it in.
        self.mood = Mood.objects.create(slug='ramp', title='ramp')
        # maybelle's magenta is what maybelle says of itself; here it says nothing, and the deploys' commits count.
        quiet = mock.patch('conversations.services.status.magenta_version', return_value={})
        quiet.start()
        self.addCleanup(quiet.stop)

    def deploy(self, server, **commits):
        """A deploy of this server, started and finished, saying what it put there."""
        servers.record_deploy(server, 'started', by='jmyles')
        servers.record_deploy(server, 'finished', by='jmyles', commits=commits or None)
        cache.clear()

    def standing(self, server):
        return [(n['kind'], n['branch'] or n['reason']) for n in deploy_needs.standing(server)[server]]


class ReasonTest(NeedsTest):

    def test_a_reason_is_cleared_by_the_first_deploy_to_start_after_it(self):
        deploy_needs.add_reason('hunter', 'the Jenkins image needs node', who='justin')
        self.assertEqual(self.standing('hunter'), [('reason', 'the Jenkins image needs node')])
        self.assertEqual(self.standing('maybelle'), [])          # another server's list is its own
        later = timezone.now() + timedelta(minutes=5)
        deploy_needs.add_reason('hunter', 'asked while a deploy was already running', at=later)
        self.deploy('hunter')
        self.assertEqual(self.standing('hunter'), [('reason', 'asked while a deploy was already running')])
        gone = DeployNeed.objects.get(reason='the Jenkins image needs node')
        self.assertIn('the hunter deploy of', gone.cleared_by)    # it says which deploy cleared it
        self.assertIn('by jmyles', gone.cleared_by)

    def test_the_same_words_twice_are_one_need(self):
        deploy_needs.add_reason('pickipedia', 'rebuild the search cards', source='person')
        deploy_needs.add_reason('pickipedia', 'rebuild the search cards', source='person')
        self.assertEqual(len(self.standing('pickipedia')), 1)

    def test_the_same_words_after_a_deploy_cleared_them_are_a_new_need(self):
        # re's, on c86e477 (#ramp, 10 Dec): a cleared row kept its key, so asking again made nothing and said 201.
        deploy_needs.add_reason('hunter', 'rebuild the image', source='person')
        self.deploy('hunter')
        self.assertEqual(self.standing('hunter'), [])
        deploy_needs.add_reason('hunter', 'rebuild the image', source='person')
        self.assertEqual(self.standing('hunter'), [('reason', 'rebuild the image')])

    def test_a_need_asked_after_a_deploy_already_happened_is_born_cleared(self):
        self.deploy('maybelle')
        before = timezone.now() - timedelta(hours=1)
        need, _ = deploy_needs.add_reason('maybelle', 'yesterday\'s ask, read today', at=before)
        need.refresh_from_db()
        self.assertIsNotNone(need.cleared_at)
        self.assertEqual(self.standing('maybelle'), [])

    def test_a_person_clears_one_by_hand(self):
        need, _ = deploy_needs.add_reason('delivery-kid', 'not needed after all')
        deploy_needs.clear_by_hand(need.id, 'justin')
        need.refresh_from_db()
        self.assertEqual(need.cleared_by, 'cleared by hand by justin')
        self.assertEqual(self.standing('delivery-kid'), [])


class BranchTest(NeedsTest):

    def test_a_branch_waits_for_its_merge_and_a_deploy_before_the_merge_leaves_it(self):
        repo = deploy_repo_or_main(self.mount)
        head = open_branch(repo, 'magent/caddy-pq-tls', repo.deploys_from, 'memory-lane/x.py', 'x')
        deploy_needs.add_branch('hunter', 'magenta', 'magent/caddy-pq-tls', who='magent')
        self.assertEqual(deploy_needs.standing('hunter')['hunter'][0]['state'], 'waiting on its merge')
        self.assertFalse(deploy_needs.ready(deploy_needs.standing('hunter')['hunter']))
        tip = git(repo.work, 'rev-parse', repo.deploys_from)
        self.deploy('hunter', magenta=tip)                         # out for something else: still wanted
        self.assertEqual(self.standing('hunter'), [('branch', 'magent/caddy-pq-tls')])
        # It merges, as githouse merges one: a merge commit saying so, and the name moved to refs/merged/.
        git(repo.work, 'merge', '-q', '--no-ff', '-m', f'Merge magenta:magent/caddy-pq-tls ({head[:8]})',
            'magent/caddy-pq-tls')
        repo.push()
        repo.ref('refs/merged/magent/caddy-pq-tls', head)
        git(repo.bare, 'update-ref', '-d', 'refs/heads/magent/caddy-pq-tls')
        cache.clear()
        self.assertEqual(deploy_needs.standing('hunter')['hunter'][0]['state'], 'merged')
        self.assertTrue(deploy_needs.ready(deploy_needs.standing('hunter')['hunter']))
        merged = git(repo.work, 'rev-parse', repo.deploys_from)
        self.deploy('hunter', magenta=merged)                      # carries it
        self.assertEqual(self.standing('hunter'), [])

    def test_a_branch_closed_unmerged_clears_and_says_so(self):
        repo = deploy_repo_or_main(self.mount)
        head = open_branch(repo, 'magent/dropped', repo.deploys_from, 'memory-lane/y.py', 'y')
        deploy_needs.add_branch('maybelle', 'magenta', 'magent/dropped')
        repo.ref('refs/closed/magent/dropped', head)
        git(repo.bare, 'update-ref', '-d', 'refs/heads/magent/dropped')
        cache.clear()
        self.deploy('maybelle')
        need = DeployNeed.objects.get(branch='magent/dropped')
        self.assertEqual(need.cleared_by, 'magenta:magent/dropped closed without merging')


class MergedTest(NeedsTest):

    def test_every_merge_owed_is_a_need_and_the_deploy_that_carries_it_clears_it(self):
        repo = deploy_repo_or_main(self.mount)
        _, first = merge_branch(repo, 'magent/one', repo.deploys_from, 'memory-lane/a.py', 'a')
        self.deploy('hunter', magenta=first)
        _, second = merge_branch(repo, 'magent/two', repo.deploys_from, 'memory-lane/b.py', 'b')
        cache.clear()
        found = deploys.queue(fresh=True)
        hunter = next(b for b in found['boxes'] if b['name'] == 'hunter')
        self.assertEqual([n['branch'] for n in hunter['needs'] if n['kind'] == 'merged'], ['magent/two'])
        self.assertEqual(found['standing']['hunter'], ['magenta:magent/two'])   # Justin's dict, as he put it
        self.deploy('hunter', magenta=second)
        self.assertEqual(self.standing('hunter'), [])
        self.assertIn('the hunter deploy of', DeployNeed.objects.get(server='hunter', branch='magent/two').cleared_by)
        # magenta runs on maybelle too: the same merge stands there until maybelle's own deploy.
        self.assertIn(('merged', 'magent/two'), self.standing('maybelle'))


class WordsTest(NeedsTest):

    def test_a_branch_named_without_its_repository_is_found_when_only_one_has_it(self):
        repo = deploy_repo_or_main(self.mount, name='pickipedia')
        open_branch(repo, 'blu/search-bacon', repo.deploys_from, 'extensions/s.php', 's')
        self.assertEqual(deploy_needs.branches_named('Redeploy pickipedia after blu/search-bacon merges'),
                         [('pickipedia', 'blu/search-bacon')])
        self.assertEqual(deploy_needs.branches_named('see hunter/Dockerfile and https://x.org/blu/search-bacon'),
                         [])

    def test_an_ask_names_its_servers_and_its_branches(self):
        repo = deploy_repo_or_main(self.mount, name='maybelle-config')
        open_branch(repo, 're/run-ci-proxy', repo.deploys_from, 'maybelle/x.yml', 'x')
        made = deploy_needs.from_words('Redeploy maybelle once maybelle-config:re/run-ci-proxy has merged',
                                       who='re', mood='docs-tests-qa', key='t1')
        self.assertEqual([(n.server, n.kind, n.branch) for n in made], [('maybelle', 'branch', 're/run-ci-proxy')])
        made = deploy_needs.from_words('maybelle, hunter and pickipedia: 8 merges owed', who='magent', key='t2')
        self.assertEqual(sorted((n.server, n.kind) for n in made),
                         [('hunter', 'reason'), ('maybelle', 'reason'), ('pickipedia', 'reason')])

    def test_a_merge_ask_names_its_redeploy_and_it_waits_on_the_merge(self):
        # One ask for both (Justin, #ramp, 21 Dec 2026: "so that the merge and redeploy are unified").
        repo = deploy_repo_or_main(self.mount, name='magenta')
        open_branch(repo, 'magent/foo', repo.deploys_from, 'memory-lane/x.py', 'x')
        ThinkingEntity.objects.get_or_create(name='magent', defaults={'is_biological_human': False})
        Message.objects.create(id=uuid.uuid4(), sender_id='magent', mood=self.mood, session_id=uuid.uuid4(),
                               timestamp=1, stop_reason='end_turn',
                               content=[{'type': 'text', 'text': 'Built.\n<merge to="magenta:magent/foo" deploy="maybelle, hunter"/>'}])
        from conversations.services import tools_ask
        tools_ask.open_requests()
        cache.delete(tools_ask.KEY)
        cache.delete(tools_ask.SCAN_KEY)
        tools_ask.open_requests()                                   # read again: still one each
        self.assertEqual(self.standing('maybelle'), [('branch', 'magent/foo')])
        self.assertEqual(self.standing('hunter'), [('branch', 'magent/foo')])

    def test_a_deploy_ask_in_a_mood_goes_on_the_list_once(self):
        ThinkingEntity.objects.get_or_create(name='magent', defaults={'is_biological_human': False})
        Message.objects.create(id=uuid.uuid4(), sender_id='magent', mood=self.mood, session_id=uuid.uuid4(),
                               timestamp=1, stop_reason='end_turn',
                               content=[{'type': 'text', 'text': 'Done.\n<deploy to="hunter: the poller changed"/>'}])
        from conversations.services import tools_ask
        tools_ask.open_requests()
        cache.delete(tools_ask.KEY)
        cache.delete(tools_ask.SCAN_KEY)
        tools_ask.open_requests()                                   # read again, from scratch: still one
        self.assertEqual(self.standing('hunter'), [('reason', 'hunter: the poller changed')])
        need = DeployNeed.objects.get(server='hunter')
        self.assertEqual((need.who, need.mood), ('magent', 'ramp'))
        self.assertTrue(need.source.startswith('ask:'))
        DeployNeed.objects.update(arose_at=timezone.now() - timedelta(minutes=1))
        self.deploy('hunter')
        self.assertEqual(self.standing('hunter'), [])
        cache.delete(tools_ask.KEY)
        cache.delete(tools_ask.SCAN_KEY)
        tools_ask.open_requests()                                   # the same ask, read after the deploy: not back
        self.assertEqual(self.standing('hunter'), [])
        self.assertEqual(DeployNeed.objects.filter(server='hunter').count(), 1)

    def test_the_moods_old_deploy_items_fold_in_and_clear_at_a_deploy(self):
        items = [{'type': 'deploy', 'done': False, 'task': 'Redeploy pickipedia (rebuilds the search cards)',
                  'note': '', 'mood': 'emergence', 'who': ['justin']},
                 {'type': 'deploy', 'done': True, 'task': 'Redeploy hunter, done', 'note': '', 'mood': 'x',
                  'who': []}]
        deploy_needs.from_todo(items)
        deploy_needs.from_todo(items)                               # read again: still one
        self.assertEqual(self.standing('pickipedia'), [('reason', 'Redeploy pickipedia (rebuilds the search cards)')])
        self.assertEqual(self.standing('hunter'), [])
        DeployNeed.objects.update(arose_at=timezone.now() - timedelta(minutes=1))
        self.deploy('pickipedia')
        self.assertEqual(self.standing('pickipedia'), [])
        deploy_needs.from_todo(items)                               # the item still open on its page: not back
        self.assertEqual(self.standing('pickipedia'), [])


class ApiTest(NeedsTest):

    def setUp(self):
        super().setUp()
        self.justin = ThinkingEntity.objects.create(name='justin', is_biological_human=True)

    def as_(self, entity):
        device = mock.Mock(entity=entity, entity_id=entity.name, tier='key')
        patch = mock.patch('conversations.services.mood_auth.device_for', return_value=device)
        patch.start()
        self.addCleanup(patch.stop)

    def post(self, body):
        return self.client.post('/api/deploy-needs/', json.dumps(body), content_type='application/json')

    def test_the_dict_is_read_by_anyone(self):
        deploy_needs.add_reason('hunter', 'the poller changed')
        got = self.client.get('/api/deploy-needs/').json()
        self.assertEqual(sorted(got['standing']), sorted(servers.NAMES))      # every server a key
        self.assertEqual([n['reason'] for n in got['standing']['hunter']], ['the poller changed'])

    def test_a_person_adds_and_clears_and_nobody_else_does(self):
        self.assertEqual(self.post({'server': 'hunter', 'reason': 'x'}).status_code, 401)
        self.as_(self.justin)
        self.assertEqual(self.post({'server': 'nowhere', 'reason': 'x'}).status_code, 400)
        said = self.post({'server': 'hunter', 'reason': 'a secret moved in the vault'})
        self.assertEqual(said.status_code, 201, said.content)
        self.assertEqual(self.standing('hunter'), [('reason', 'a secret moved in the vault')])
        self.assertEqual(self.standing('maybelle'), [])            # only the server it was asked for
        need = DeployNeed.objects.get()
        self.assertEqual(need.who, 'justin')
        self.assertEqual(self.post({'clear': need.id}).status_code, 200)
        self.assertEqual(self.standing('hunter'), [])

    def test_an_emergent_asks_in_a_mood_instead(self):
        magent = ThinkingEntity.objects.create(name='magent', is_biological_human=False)
        self.as_(magent)
        self.assertEqual(self.post({'server': 'hunter', 'reason': 'x'}).status_code, 403)
