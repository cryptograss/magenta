"""Tell me when it's deployed (services/deploy_watches.py).

Justin, #interfaces, 20 Dec 2026: "Can we have a system where someone can ask for a notification when something is
merged-and-redeployed? Maybe they click on a pill, or they can do it from the CB page (even if it's already merged,
then they're just waiting for the redeploy part)?"
"""

import json
from datetime import timedelta

from django.core.cache import cache
from django.test import Client
from django.utils import timezone

from conversations.models import DeployNeed, DeployWatch, Message, ThinkingEntity
from conversations.services import deploy_watches, mood_auth
from conversations.tests.test_deploy_needs import NeedsTest, deploy_repo_or_main
from conversations.tests.test_deploys import merge_branch, open_branch
from conversations.tests.test_githouse import git
from conversations.views_moods import notices_for


def merge_it(repo, branch, head):
    """Merge an open branch as githouse does: a merge commit saying so, and its name moved to refs/merged/."""
    git(repo.work, 'merge', '-q', '--no-ff', '-m', f'Merge {repo.bare.name[:-4]}:{branch} ({head[:8]})', branch)
    repo.push()
    repo.ref(f'refs/merged/{branch}', head)
    git(repo.bare, 'update-ref', '-d', f'refs/heads/{branch}')
    cache.clear()
    return git(repo.work, 'rev-parse', repo.deploys_from)


class WatchTest(NeedsTest):

    def setUp(self):
        super().setUp()
        self.began = timezone.now() - timedelta(minutes=1)
        for name in ('justin', 'skyler'):
            ThinkingEntity.objects.get_or_create(name=name, defaults={'is_biological_human': True})

    def told(self, name='justin'):
        """What the bell tells this person of their watches: the 'deployed' notices, oldest first."""
        return [n['turn']['text'] for n in reversed(notices_for(name, since=self.began)) if n['kind'] == 'deployed']

    def test_told_once_merged_and_deployed_to_every_box_it_goes_to(self):
        repo = deploy_repo_or_main(self.mount)
        head = open_branch(repo, 'magent/feature', repo.deploys_from, 'memory-lane/x.py', 'x')
        w = deploy_watches.watch('justin', 'magenta', 'magent/feature', mood='ramp')
        self.assertEqual(w.servers, ['maybelle', 'hunter'])           # magenta runs on both
        self.assertIsNone(w.done_at)
        # The queue shows someone waits on it, on both boxes.
        self.assertEqual(sorted(DeployNeed.objects.filter(branch='magent/feature', cleared_at=None)
                                .values_list('server', flat=True)), ['hunter', 'maybelle'])
        merged = merge_it(repo, 'magent/feature', head)
        deploy_watches.settle()
        self.assertEqual(self.told(), [])                              # merged, deployed nowhere yet
        self.deploy('maybelle', magenta=merged)
        self.assertEqual(self.told(), [])                              # hunter still to go
        self.deploy('hunter', magenta=merged)                          # record_deploy settles the watches
        self.assertEqual(self.told(), ['magenta:magent/feature is merged and deployed to maybelle and hunter'])
        w.refresh_from_db()
        self.assertEqual(w.outcome, 'deployed')
        line = Message.objects.get(id=w.said)
        self.assertEqual((line.mood.slug, line.content['type'], line.content['for']), ('ramp', 'deployed', ['justin']))
        self.assertEqual(self.told('skyler'), [])                      # only whoever asked

    def test_already_merged_waits_only_for_the_redeploy_and_already_out_is_told_at_once(self):
        repo = deploy_repo_or_main(self.mount)
        head = open_branch(repo, 'magent/early', repo.deploys_from, 'memory-lane/e.py', 'e')
        merged = merge_it(repo, 'magent/early', head)
        w = deploy_watches.watch('justin', 'magenta', 'magent/early', mood='ramp')
        self.assertIsNone(w.done_at)                                   # merged: the redeploy is what's left
        self.deploy('maybelle', magenta=merged)
        self.deploy('hunter', magenta=merged)
        self.assertEqual(len(self.told()), 1)
        # Asked again after it's out: told at once, and nothing waits.
        again = deploy_watches.watch('justin', 'magenta', 'magent/early', mood='ramp')
        self.assertEqual(again.outcome, 'deployed')
        self.assertEqual(len(self.told()), 2)

    def test_maybelle_config_goes_only_to_the_boxes_its_diff_touches(self):
        repo = deploy_repo_or_main(self.mount, name='maybelle-config')
        open_branch(repo, 'magent/hunter-only', repo.deploys_from, 'hunter/Dockerfile', 'FROM x')
        self.assertEqual(deploy_watches.servers_for('maybelle-config', 'magent/hunter-only'), ['hunter'])
        merge_branch(repo, 'magent/everyone', repo.deploys_from, 'shared/thing.yml', 'a: b')
        cache.clear()
        self.assertEqual(deploy_watches.servers_for('maybelle-config', 'magent/everyone'),
                         ['hunter', 'maybelle', 'pickipedia', 'delivery-kid'])

    def test_a_repository_no_box_runs_is_done_when_it_merges(self):
        repo = deploy_repo_or_main(self.mount, name='arthel')
        head = open_branch(repo, 'magent/page', repo.deploys_from, 'src/p.html', 'p')
        w = deploy_watches.watch('justin', 'arthel', 'magent/page', mood='ramp')
        self.assertEqual(w.servers, [])
        merge_it(repo, 'magent/page', head)
        deploy_watches.settle()
        self.assertEqual(self.told(), ["arthel:magent/page is merged; no server runs arthel, so that's all of it"])

    def test_closed_without_merging_is_said(self):
        repo = deploy_repo_or_main(self.mount)
        head = open_branch(repo, 'magent/dropped', repo.deploys_from, 'memory-lane/d.py', 'd')
        deploy_watches.watch('justin', 'magenta', 'magent/dropped', mood='ramp')
        repo.ref('refs/closed/magent/dropped', head)
        git(repo.bare, 'update-ref', '-d', 'refs/heads/magent/dropped')
        cache.clear()
        deploy_watches.settle()
        self.assertEqual(self.told(), ['magenta:magent/dropped was closed without merging'])

    def test_stopped_is_never_told(self):
        repo = deploy_repo_or_main(self.mount)
        head = open_branch(repo, 'magent/never', repo.deploys_from, 'memory-lane/n.py', 'n')
        deploy_watches.watch('justin', 'magenta', 'magent/never', mood='ramp')
        self.assertTrue(deploy_watches.unwatch('justin', 'magenta', 'magent/never'))
        merged = merge_it(repo, 'magent/never', head)
        self.deploy('maybelle', magenta=merged)
        self.deploy('hunter', magenta=merged)
        self.assertEqual(self.told(), [])

    def test_a_branch_githouse_never_had_is_refused(self):
        deploy_repo_or_main(self.mount)
        with self.assertRaises(deploy_watches.Invalid):
            deploy_watches.watch('justin', 'magenta', 'magent/no-such-thing')
        with self.assertRaises(deploy_watches.Invalid):
            deploy_watches.watch('justin', 'nowhere', 'magent/x')


class ApiTest(NeedsTest):

    def client_for(self, name, tier='wiki', human=True):
        entity, _ = ThinkingEntity.objects.get_or_create(name=name, defaults={'is_biological_human': human})
        _, token = mood_auth.enrol_device(entity, 'test', tier=tier)
        client = Client()
        client.cookies[mood_auth.COOKIE] = token
        client.get('/moods/')  # a CSRF cookie
        return client

    def post(self, client, body):
        return client.post('/api/ramp/watch/', json.dumps(body), content_type='application/json',
                           HTTP_X_CSRFTOKEN=client.cookies['csrftoken'].value)

    def test_any_person_signed_in_may_watch_and_stop(self):
        repo = deploy_repo_or_main(self.mount)
        open_branch(repo, 'magent/api', repo.deploys_from, 'memory-lane/a.py', 'a')
        sky = self.client_for('skyler', tier='wiki')
        got = self.post(sky, {'repo': 'magenta', 'branch': 'magent/api', 'on': True, 'mood': 'ramp'})
        self.assertEqual(got.status_code, 200)
        self.assertEqual((got.json()['watching'], got.json()['servers']), (True, ['maybelle', 'hunter']))
        self.assertEqual(sky.get('/api/ramp/watch/').json()['watching'],
                         [{'repo': 'magenta', 'branch': 'magent/api', 'servers': ['maybelle', 'hunter']}])
        self.assertEqual(sky.get('/api/ramp/watch/?repo=magenta&branch=magent/api').json()['watching'], True)
        self.assertFalse(self.post(sky, {'repo': 'magenta', 'branch': 'magent/api', 'on': False}).json()['watching'])
        self.assertEqual(sky.get('/api/ramp/watch/').json()['watching'], [])

    def test_who_waits_is_on_the_work_for_everyone_to_see(self):
        """Justin, 23 Dec 2026: "see at a glance when someone has subscribed to merge-deploy notifications"."""
        from conversations.services import tools_ask
        repo = deploy_repo_or_main(self.mount)
        open_branch(repo, 'magent/api', repo.deploys_from, 'memory-lane/a.py', 'a')
        open_branch(repo, 'magent/other', repo.deploys_from, 'memory-lane/b.py', 'b')
        for name in ('skyler', 'justin'):
            cache.set_many({tools_ask.KEY: {}, 'moods-live': {}}, 60)
            self.post(self.client_for(name), {'repo': 'magenta', 'branch': 'magent/api', 'on': True, 'mood': 'ramp'})
            self.assertEqual(cache.get_many([tools_ask.KEY, 'moods-live']), {})   # said at the next poll
        api, other = tools_ask.unmerged('magenta:magent/api and magenta:magent/other')
        self.assertEqual([p['by'] for p in api['waiting']], ['skyler', 'justin'])
        self.assertNotIn('waiting', other)
        page = Client().get('/ramp/', {'embed': 1}, HTTP_SEC_FETCH_DEST='iframe').content.decode()
        self.assertEqual(page.count('🔔 skyler, justin waiting'), 1)
        self.post(self.client_for('skyler'), {'repo': 'magenta', 'branch': 'magent/api', 'on': False})
        [api] = tools_ask.unmerged('magenta:magent/api')
        self.assertEqual([p['by'] for p in api['waiting']], ['justin'])

    def test_signed_out_emergents_and_nonsense_refused(self):
        deploy_repo_or_main(self.mount)
        self.assertEqual(Client().get('/api/ramp/watch/').status_code, 401)
        bot = self.client_for('magent', tier='key', human=False)
        self.assertEqual(self.post(bot, {'repo': 'magenta', 'branch': 'x/y'}).status_code, 403)
        justin = self.client_for('justin', tier='key')
        self.assertEqual(self.post(justin, {'repo': 'magenta', 'branch': 'magent/never-pushed'}).status_code, 400)
        self.assertEqual(self.post(justin, {'branch': 'x'}).status_code, 400)
