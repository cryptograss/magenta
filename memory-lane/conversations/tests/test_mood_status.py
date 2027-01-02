"""Tests for /status/ and /api/status/, and removing Recent changes / Open work from /moods/."""

import os
import tempfile
import time
import uuid
from datetime import timedelta
from pathlib import Path
from unittest import mock

from django.core.cache import cache
from django.test import Client, TestCase, override_settings
from django.utils import timezone

from conversations.models import Device, HarnessModels, Message, Mood, ReadMark, Setting, ThinkingEntity
from conversations.services import mood_auth, servers, status


class StatusPageTests(TestCase):

    def setUp(self):
        cache.clear()
        self.magent, _ = ThinkingEntity.objects.get_or_create(name='magent', defaults={'is_biological_human': False})
        self.re, _ = ThinkingEntity.objects.get_or_create(name='re', defaults={'is_biological_human': False})
        self.justin, _ = ThinkingEntity.objects.get_or_create(name='justin', defaults={'is_biological_human': True})
        self.skyler, _ = ThinkingEntity.objects.get_or_create(name='skyler', defaults={'is_biological_human': True})
        self.mood_a = Mood.objects.create(slug='magenta-interface', title='#magenta-interface')
        self.mood_b = Mood.objects.create(slug='docs-tests-qa', title='#docs-tests-qa')

        cards = mock.patch('conversations.services.servers.wiki_card',
                           side_effect=lambda server: {'url': 'u', 'role': '', 'art': ''})
        cards.start()
        self.addCleanup(cards.stop)

    def test_recent_changes_and_open_work_removed_from_moods_nav(self):
        html = self.client.get('/moods/').content.decode()
        self.assertNotIn('id="recent"', html)
        self.assertNotIn('id="work"', html)
        self.assertNotIn('Recent changes', html)
        self.assertNotIn('Open work', html)
        self.assertIn('href="/status/"', html)

    def test_status_page_renders_and_shows_viewer(self):
        anon = self.client.get('/status/?embed=1')
        self.assertEqual(anon.status_code, 200)
        self.assertIn('status · magenta', anon.content.decode())
        self.assertIn('Spend by kind of turn', anon.content.decode())  # the shared kinds block is in (magent, #281)
        self.assertIn('id="kinds"', anon.content.decode())

        _, token = mood_auth.enrol_device(self.justin, 'laptop', tier='key')
        signed = Client()
        signed.cookies[mood_auth.COOKIE] = token
        resp = signed.get('/status/?embed=1')
        self.assertEqual(resp.status_code, 200)
        self.assertIn('justin', resp.content.decode())

    def test_status_page_has_green_pie_and_grouped_heaps(self):
        html = self.client.get('/status/?embed=1').content.decode()
        self.assertIn('.pie.ok', html)
        self.assertIn('.pie.pulse', html)
        self.assertIn('var(--ok)', html)
        self.assertIn('table.heaps td.mood-cell', html)
        self.assertIn('renderFullHeaps', html)
        moods_html = self.client.get('/moods/').content.decode()
        self.assertIn('.pie.pulse', moods_html)

    def test_api_status_returns_agent_settings_in_every_mood_and_vendors(self):
        Setting.objects.create(key='discretion', mood=self.mood_a, emergent=self.re, value='reserved', set_by=self.justin)
        HarnessModels.objects.create(
            emergent=self.re,
            harness='pi 1.1.0',
            vendors=[
                {'name': 'openrouter', 'usable': True, 'models': [['deepseek/deepseek-v4-pro', 200000]]},
                {'name': 'openai', 'usable': False, 'models': [['gpt-5', 128000], ['gpt-5-mini', 128000]]},
            ],
        )
        with mock.patch('conversations.services.servers.probe', return_value=(True, 4)), \
             mock.patch('conversations.services.status._read_pickipedia_mcp', return_value={
                 'fork_repo': 'cryptograss/pickipedia-mcp',
                 'upstream_repo': 'ProfessionalWiki/MediaWiki-MCP-Server',
                 'head_sha': 'ef685da',
                 'head_at': '2026-10-18T05:36:05Z',
                 'head_message': 'Merge pull request #30',
                 'upstream_tag': 'v0.19.0',
                 'ahead_of_tag': 29,
                 'behind_tag': 0,
                 'changed_files': 12,
             }):
            data = self.client.get('/api/status/').json()

        moods = {m['slug']: m for m in data['moods']}
        self.assertEqual(set(moods.keys()), {'magenta-interface', 'docs-tests-qa'})
        self.assertEqual(moods['magenta-interface']['emergents']['re']['discretion'], 'reserved')
        self.assertEqual(moods['magenta-interface']['emergents']['re']['catalog'], 'pi 1.1.0')
        self.assertIn('magent', data['everywhere'])
        self.assertEqual(len(data['harnesses']), 1)
        self.assertEqual(data['harnesses'][0]['vendors'], [
            {'name': 'openrouter', 'usable': True, 'model_count': 1},
            {'name': 'openai', 'usable': False, 'model_count': 2},
        ])

    def test_servers_uptime_and_last_redeploy(self):
        servers.record_deploy('maybelle', 'started', by='jmyles')
        servers.record_deploy('maybelle', 'finished', commit='145ef6e00000', by='jmyles',
                              note='https://pickipedia.xyz/wiki/Cryptograss:Maybelle/deploy_logs/26220847')
        with mock.patch('conversations.services.servers.probe', return_value=(True, 3)), \
             mock.patch('conversations.services.status.local_uptime_seconds', return_value=86400):
            srv = {s['name']: s for s in status.servers_with_uptime()}
        self.assertEqual(srv['maybelle']['uptime_seconds'], 86400)
        self.assertEqual(srv['maybelle']['deploy']['by'], 'jmyles')
        self.assertEqual(srv['maybelle']['deploy']['commit'], '145ef6e00000')
        self.assertIsNotNone(srv['maybelle']['deploy']['at'])

    def test_backup_status_reads_latest_and_daily_dumps(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            daily = root / 'daily'
            daily.mkdir()
            older = root / 'magenta_memory_26219000.dump'
            newer = root / 'magenta_memory_26221000.dump'
            daily_dump = daily / 'magenta_memory_26218000.dump'
            older.write_bytes(b'x' * 100)
            newer.write_bytes(b'y' * 250)
            daily_dump.write_bytes(b'z' * 500)
            now = time.time()
            os.utime(older, (now - 7200, now - 7200))
            os.utime(newer, (now - 600, now - 600))
            os.utime(daily_dump, (now - 3600, now - 3600))

            b = status.backup_status(backup_dir=tmp)
            self.assertTrue(b['mounted'])
            self.assertEqual(b['latest']['filename'], 'magenta_memory_26221000.dump')
            self.assertEqual(b['latest']['size_bytes'], 250)
            self.assertEqual(b['latest']['block'], 26221000)
            self.assertEqual(b['latest_count'], 2)
            self.assertEqual(b['daily']['filename'], 'magenta_memory_26218000.dump')
            self.assertEqual(b['daily']['size_bytes'], 500)
            self.assertEqual(b['daily']['block'], 26218000)
            self.assertEqual(b['daily_count'], 1)

        unmounted = status.backup_status(backup_dir='/nonexistent/magenta/backups/path')
        self.assertFalse(unmounted['mounted'])
        self.assertIsNone(unmounted['latest'])

    def test_last_seen_humans_orders_newest_first_and_caps_at_ten(self):
        now = timezone.now()
        # ReadMark for skyler (most recent)
        ReadMark.objects.create(entity=self.skyler, mood=self.mood_a, seen_at=now - timedelta(minutes=2))
        # Message for justin (5 minutes ago)
        Message.objects.create(id=uuid.uuid4(), sender=self.justin, mood=self.mood_b, content='hello', timestamp=1000)
        Message.objects.filter(sender=self.justin).update(created_at=now - timedelta(minutes=5))
        # Agent message (more recent, must not appear in humans list)
        Message.objects.create(id=uuid.uuid4(), sender=self.magent, mood=self.mood_a, content='agent turn', timestamp=2000)

        # Add 10 more humans with older device timestamps to verify the cap of 10
        for i in range(10):
            p = ThinkingEntity.objects.create(name=f'person{i:02d}', is_biological_human=True)
            Device.objects.create(entity=p, label='browser', token_hash=f'{i:064x}',
                                  last_used_at=now - timedelta(hours=i + 1))

        seen = status.last_seen_humans(limit=10)
        self.assertEqual(len(seen), 10)
        self.assertEqual(seen[0]['name'], 'skyler')
        self.assertEqual(seen[0]['how'], 'read #magenta-interface')
        self.assertEqual(seen[1]['name'], 'justin')
        self.assertEqual(seen[1]['how'], 'spoke in #docs-tests-qa')
        self.assertNotIn('magent', [h['name'] for h in seen])

    def test_magenta_version_includes_page_digest_and_deploy(self):
        servers.record_deploy('maybelle', 'finished', commit='bc455f28884a', by='jmyles')
        with mock.patch.dict(os.environ, {'MAGENTA_COMMIT': '145ef6e'}):
            v = status.magenta_version()
        self.assertEqual(v['commit'], '145ef6e')
        self.assertRegex(v['page_version'], r'^[0-9a-f]{12}$')
        self.assertEqual(v['maybelle_deploy']['by'], 'jmyles')


class StatusPrivacyAndLastSeenTests(TestCase):
    """Who was last seen where, and where the backups are, are for an SSH-key sign-in (as readers'
    addresses are); and each person's own newest activity counts, however it's stored."""

    def setUp(self):
        cache.clear()
        self.justin = ThinkingEntity.objects.create(name='justin', is_biological_human=True)
        self.skyler = ThinkingEntity.objects.create(name='skyler', is_biological_human=True)
        self.mood = Mood.objects.create(slug='general', title='general')
        for name in ('wiki_card', 'probe'):
            patch = mock.patch(f'conversations.services.servers.{name}',
                               **({'side_effect': lambda server: {'url': 'u', 'role': '', 'art': ''}}
                                  if name == 'wiki_card' else {'return_value': (True, 4)}))
            patch.start()
            self.addCleanup(patch.stop)
        forge = mock.patch('conversations.services.status._read_pickipedia_mcp', return_value={'head_sha': 'x'})
        forge.start()
        self.addCleanup(forge.stop)

    def get(self, tier=None):
        client = Client()
        if tier:
            _, token = mood_auth.enrol_device(self.justin, 'laptop', tier=tier)
            client.cookies[mood_auth.COOKIE] = token
        return client.get('/api/status/').json()

    def test_last_seen_and_backups_only_for_an_ssh_key_sign_in(self):
        Message.objects.create(id=uuid.uuid4(), sender=self.skyler, mood=self.mood, content='hi', timestamp=1)
        for tier in (None, 'wiki'):
            shown = self.get(tier)
            self.assertTrue(shown['private'])
            self.assertIsNone(shown['humans'])
            self.assertIsNone(shown['backup'])
            self.assertIn('servers', shown)  # the rest, to anyone
        shown = self.get('key')
        self.assertFalse(shown['private'])
        self.assertIn('skyler', [h['name'] for h in shown['humans']])
        self.assertIn('mounted', shown['backup'])

    def test_a_device_never_used_doesnt_hide_one_used_since(self):
        now = timezone.now()
        Device.objects.create(entity=self.justin, label='old phone', token_hash='a' * 64, last_used_at=None)
        Device.objects.filter(label='old phone').update(created_at=now - timedelta(days=30))
        Device.objects.create(entity=self.justin, label='laptop', token_hash='b' * 64,
                              last_used_at=now - timedelta(minutes=1))
        seen = {h['name']: h for h in status.last_seen_humans()}
        self.assertEqual(seen['justin']['how'], 'device (laptop)')

    def test_whoever_spoke_least_lately_still_counts_their_words(self):
        now = timezone.now()
        Message.objects.bulk_create([Message(id=uuid.uuid4(), sender=self.justin, mood=self.mood, content=str(i),
                                             timestamp=i) for i in range(205)])
        Message.objects.create(id=uuid.uuid4(), sender=self.skyler, mood=self.mood, content='long ago', timestamp=0)
        Message.objects.filter(sender=self.skyler).update(created_at=now - timedelta(days=3))
        seen = {h['name']: h for h in status.last_seen_humans()}
        self.assertEqual(seen['skyler']['how'], 'spoke in #general')


class PickipediaMcpForgeTest(TestCase):
    """Ours against the upstream release it's built on, from githouse's copy: no GitHub (Justin, #ramp, 11 Nov: "We're
    on the cusp of being rid of github altogether"). The release's commit is pinned (status.UPSTREAM_TAG_SHA)."""

    def test_against_the_release_commit_from_githouse(self):
        import subprocess
        import tempfile
        from pathlib import Path
        from django.test import override_settings
        env = {'GIT_AUTHOR_NAME': 't', 'GIT_AUTHOR_EMAIL': 't@t', 'GIT_COMMITTER_NAME': 't', 'GIT_COMMITTER_EMAIL': 't@t',
               'GIT_CONFIG_GLOBAL': '/dev/null', 'PATH': '/usr/bin:/bin'}
        git = lambda *a, cwd=None: subprocess.run(['git', *a], cwd=cwd, env=env, check=True, capture_output=True, text=True).stdout.strip()
        mount = Path(tempfile.mkdtemp())
        git('init', '--quiet', '--bare', '-b', 'master', str(mount / 'pickipedia-mcp.git'))
        work = Path(tempfile.mkdtemp())
        git('clone', '--quiet', str(mount / 'pickipedia-mcp.git'), str(work))
        for i, words in enumerate(('their release', 'ours one', 'ours two', 'Merge #30\n\nmore')):
            (work / f'{i}.txt').write_text(words)
            git('add', '.', cwd=work)
            git('commit', '--quiet', '-m', words, cwd=work)
            if i == 0:
                release = git('rev-parse', 'HEAD', cwd=work)
        git('push', '--quiet', 'origin', 'HEAD:master', cwd=work)
        with override_settings(GITHOUSE_DIR=str(mount)), mock.patch.object(status, 'UPSTREAM_TAG_SHA', release), \
                mock.patch('requests.get', side_effect=AssertionError('GitHub was asked')):
            got = status._read_pickipedia_mcp()
        self.assertEqual(got['head_message'], 'Merge #30')
        self.assertEqual((got['ahead_of_tag'], got['behind_tag'], got['changed_files']), (3, 0, 3))
        self.assertEqual((got['upstream_tag'], got['upstream_tag_sha'], got['upstream_since_tag']), ('v0.19.0', release[:7], None))
        self.assertIn('code.maybelle.pickipedia.xyz/pickipedia-mcp/commit/?id=', got['head_url'])
        # Once githouse makes its production, that is where work merges: read there, not from a master left behind.
        (work / 'next.txt').write_text('next')
        git('add', '.', cwd=work)
        git('commit', '--quiet', '-m', 'on production', cwd=work)
        git('push', '--quiet', 'origin', 'HEAD:production', cwd=work)
        with override_settings(GITHOUSE_DIR=str(mount)), mock.patch.object(status, 'UPSTREAM_TAG_SHA', release):
            self.assertEqual(status._read_pickipedia_mcp()['head_message'], 'on production')
