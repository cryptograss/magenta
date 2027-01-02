"""Devices that time out and are renewed by name; statements attested with a key; servers and their redeploys.

Uses the real ssh-keygen with a throwaway key, as test_mood_auth does.
"""

import json
import os
import subprocess
import tempfile
from datetime import timedelta
from unittest import mock, skipUnless

from django.test import Client, TestCase, override_settings
from django.utils import timezone

from conversations.models import Device, Message, Mood, ThinkingEntity
from conversations.services import mood_auth, servers
from conversations.tests.test_mood_auth import HAS_SSH_KEYGEN, make_key, sign


class SignedInCase(TestCase):
    """justin's throwaway key, allowed to sign in; m26 to work in. No tests of its own."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.dir = tempfile.mkdtemp()
        cls.justin_key = make_key(cls.dir, 'justin')
        cls.signers = os.path.join(cls.dir, 'allowed_signers')
        with open(cls.signers, 'w') as f:
            pub = open(cls.justin_key + '.pub').read().strip()
            f.write(f'justin namespaces="{mood_auth.NAMESPACE}" {pub}\n')

    def setUp(self):
        from django.core.cache import cache
        cache.clear()  # sign-in is rate-limited, and the cache outlives a test
        ThinkingEntity.objects.create(name='justin', is_biological_human=True)
        ThinkingEntity.objects.create(name='magent', is_biological_human=False)
        Mood.objects.create(slug='m26')
        patcher = override_settings(MOOD_ALLOWED_SIGNERS=self.signers)
        patcher.enable()
        self.addCleanup(patcher.disable)

    def sign_in(self, label='phone', client=None):
        client = client or Client()
        challenge = client.get('/api/auth/challenge/').json()['challenge']
        message = mood_auth.signed_message(challenge, 'http://testserver')
        url = client.post('/api/auth/enroll/', json.dumps({'challenge': challenge, 'signature': sign(self.justin_key, message)}),
                          content_type='application/json').json()['url']
        path = url.split('testserver', 1)[1]
        client.get(path)
        client.post(path, {'label': label, 'csrfmiddlewaretoken': client.cookies['csrftoken'].value})
        return client

    def signed_post(self, url, purpose, extra, text=None):
        challenge = self.client.get('/api/auth/challenge/').json()['challenge']
        message = mood_auth.signed_message(challenge, 'http://testserver', purpose=purpose)
        if text is not None:
            message += '\n' + text
        body = {'challenge': challenge, 'signature': sign(self.justin_key, message), **extra}
        return self.client.post(url, json.dumps(body), content_type='application/json')



@skipUnless(HAS_SSH_KEYGEN, 'needs ssh-keygen')
class DevicesTest(SignedInCase):

    def test_your_devices_listed_and_one_revoked(self):
        phone = self.sign_in('phone')
        laptop = self.sign_in('laptop')
        listed = laptop.get('/api/auth/devices/').json()['devices']
        self.assertEqual([(d['label'], d['state'], d['this']) for d in listed],
                         [('laptop', 'live', True), ('phone', 'live', False)])
        phone_id = next(d['id'] for d in listed if d['label'] == 'phone')
        revoke = laptop.post(f'/api/auth/devices/{phone_id}/revoke/', HTTP_X_CSRFTOKEN=laptop.cookies['csrftoken'].value)
        self.assertEqual(revoke.status_code, 200)
        self.assertEqual(phone.get('/api/auth/devices/').status_code, 401)  # signed out
        self.assertEqual(Client().get('/api/auth/devices/').status_code, 401)

    def test_an_unused_device_times_out_and_renewing_brings_it_back(self):
        phone = self.sign_in('phone')
        Device.objects.update(last_used_at=timezone.now() - mood_auth.DEVICE_IDLE_LIMIT - timedelta(days=1))
        self.assertEqual(phone.get('/api/auth/devices/').status_code, 401)  # timed out
        self.assertEqual(self.signed_post('/api/auth/renew/', 'renew laptop', {'label': 'laptop'}).status_code, 404)
        # A signature for one device can't renew another.
        wrong = self.signed_post('/api/auth/renew/', 'renew laptop', {'label': 'phone'})
        self.assertEqual(wrong.status_code, 403)
        renewed = self.signed_post('/api/auth/renew/', 'renew phone', {'label': 'phone'})
        self.assertEqual((renewed.status_code, renewed.json()['state']), (200, 'live'))
        self.assertEqual(phone.get('/api/auth/devices/').status_code, 200)  # the same cookie works again

    def test_an_attestation_lands_in_general_with_its_proof(self):
        words = "I'll bring the PA on Saturday."
        made = self.signed_post('/api/attest/', 'attest', {'text': words}, text=words)
        self.assertEqual(made.status_code, 201)
        row = Message.objects.get(mood__slug='general', source_file='mood-attest')
        self.assertEqual((row.sender_id, row.content['text']), ('justin', words))
        self.assertTrue(row.content['key'].startswith('ssh-ed25519 '))
        # Anyone can check it with ssh-keygen alone, from what the record keeps.
        with tempfile.TemporaryDirectory() as tmp:
            signers, sig = os.path.join(tmp, 'allowed'), os.path.join(tmp, 'sig')
            open(signers, 'w').write(f"justin {row.content['key']}\n")
            open(sig, 'w').write(row.content['signature'])
            check = subprocess.run(['ssh-keygen', '-Y', 'verify', '-f', signers, '-I', 'justin', '-n',
                                    row.content['namespace'], '-s', sig], input=row.content['signed'],
                                   capture_output=True, text=True)
        self.assertEqual(check.returncode, 0, check.stderr)
        body = self.client.get('/api/moods/general/turns/').json()
        turns = body['turns']
        self.assertEqual(turns[0]['text'], words)
        self.assertIsNone(body['activity'])  # posted words, not a session's prompt with an agent at work
        self.assertTrue(turns[0]['attested']['signature'])
        # Signed words can't be swapped for others.
        forged = self.signed_post('/api/attest/', 'attest', {'text': 'I owe magent $100.'}, text=words)
        self.assertEqual(forged.status_code, 403)
        # Checked again on demand, by anyone: the signature, the key still being theirs, the words shown.
        checked = self.client.get(f'/api/moods/general/verify/{row.id}/').json()
        self.assertEqual({k: checked[k] for k in ('signer', 'signature_valid', 'key_is_current', 'statement_matches',
                                                  'origin')},
                         {'signer': 'justin', 'signature_valid': True, 'key_is_current': True,
                          'statement_matches': True, 'origin': 'http://testserver'})
        # Tampered with in the record, it says so.
        Message.objects.filter(pk=row.pk).update(content={**row.content, 'text': 'I owe magent $100.'})
        self.assertFalse(self.client.get(f'/api/moods/general/verify/{row.id}/').json()['statement_matches'])
        Message.objects.filter(pk=row.pk).update(content={**row.content, 'signed': row.content['signed'] + '!'})
        self.assertFalse(self.client.get(f'/api/moods/general/verify/{row.id}/').json()['signature_valid'])
        self.assertEqual(self.client.get(f'/api/moods/m26/verify/{row.id}/').status_code, 404)  # not this Mood's


@override_settings(MOOD_DEPLOY_KEY='d' * 40)
class ServersTest(TestCase):

    @classmethod
    def setUpTestData(cls):
        ThinkingEntity.objects.create(name='justin', is_biological_human=True)
        for slug in ('m26', 'delivery-kid', 'pickipedia-and-rabbithole'):
            Mood.objects.create(slug=slug, title=slug)

    def setUp(self):
        from django.core.cache import cache
        for s in servers.NAMES:
            cache.delete(f'server-check:{s}')
            cache.delete(f'server-deploy:{s}')
        cards = mock.patch('conversations.services.servers.wiki_card',
                           side_effect=lambda server: {'url': 'u', 'role': '', 'art': ''})
        cards.start()
        self.addCleanup(cards.stop)

    def test_a_servers_card_comes_from_its_pickipedia_page(self):
        from django.core.cache import cache
        mock.patch.stopall()
        cache.delete('server-card2:Cryptograss:Hunter')
        page = {'query': {'pages': [{'revisions': [{'slots': {'main': {'content': (
            '<proposed by="Magent">\n{{Infobox resource\n| image_dark = <pre style="font-size:5px">\n &&..\n&...&\n</pre>\n'
            '| image = <pre style="font-size:5px">\n  ▓▒▒\n ▒▒▒▒\n</pre>\n'
            '| role = the storyteller\n| type = Server\n}}\nHunter is...')}}}]}]}}
        answer = mock.Mock(json=lambda: page)
        hunter = servers.SERVERS[0]
        with mock.patch('requests.get', return_value=answer) as get:
            card = servers.wiki_card(hunter)
            self.assertEqual(servers.wiki_card(hunter), card)  # kept: asked once
        self.assertEqual(get.call_count, 1)
        self.assertEqual(card, {'url': 'https://pickipedia.xyz/wiki/Cryptograss:Hunter', 'role': 'the storyteller',
                                'art': '  ▓▒▒\n ▒▒▒▒', 'art_dark': ' &&..\n&...&'})  # each its own, the dark one first
        self.assertEqual(servers.wiki_card(servers.SERVERS[3]),
                         {'url': 'https://pickipedia.xyz/', 'role': '', 'art': '', 'art_dark': ''})

    def deploy(self, body, key='d' * 40):
        return self.client.post('/api/deploys/', json.dumps(body), content_type='application/json',
                                HTTP_AUTHORIZATION=f'Bearer {key}')

    def test_a_hunter_redeploy_is_told_in_every_mood_and_pulses_its_dot(self):
        self.assertEqual(self.deploy({'server': 'hunter', 'state': 'started'}, key='x').status_code, 401)
        self.assertEqual(self.deploy({'server': 'mars', 'state': 'started'}).status_code, 400)
        self.assertEqual(self.deploy({'server': 'hunter', 'state': 'started', 'by': 'justin'}).json()['moods'], 3)
        with mock.patch('conversations.services.servers.probe', return_value=(True, 5)):
            listed = {s['name']: s for s in self.client.get('/api/servers/').json()['servers']}
        self.assertTrue(listed['hunter']['deploying'])
        self.assertFalse(listed['pickipedia']['deploying'])
        self.deploy({'server': 'hunter', 'state': 'finished', 'commit': 'abc123def'})
        events = self.client.get('/api/moods/m26/turns/').json()['events']
        self.assertEqual([(e['server'], e['state']) for e in events], [('hunter', 'started'), ('hunter', 'finished')])
        self.assertIsNotNone(events[1]['took'])
        self.assertEqual(self.client.get('/api/moods/m26/turns/').json()['turns'], [])  # not a turn

    def test_every_servers_redeploy_is_told_everywhere(self):
        moods = len(self.client.get('/api/moods/').json()['moods'])
        for server in ('delivery-kid', 'pickipedia'):
            with self.subTest(server=server):
                self.assertEqual(self.deploy({'server': server, 'state': 'started'}).json()['moods'], moods)
        for slug in ('m26', 'delivery-kid', 'pickipedia-and-rabbithole'):
            self.assertEqual([e['server'] for e in self.client.get(f'/api/moods/{slug}/turns/').json()['events']],
                             ['delivery-kid', 'pickipedia'])
        # Told once in the recent-events list, not once per Mood.
        recent = self.client.get('/api/moods/recent/').json()['events']
        self.assertEqual([e['kind'] for e in recent].count('deploy'), 2)

    def test_an_open_page_can_tell_its_code_has_changed(self):
        page = self.client.get('/moods/').content.decode()
        with mock.patch('conversations.services.servers.probe', return_value=(True, 5)):
            now = self.client.get('/api/servers/').json()['page']
        self.assertRegex(now, r'^[0-9a-f]{12}$')
        self.assertIn(f'const PAGE_VERSION = "{now}";', page)  # the same code: no reload offered

    def test_a_redeploy_doesnt_make_a_mood_look_active(self):
        before = {m['slug']: (m['last_at'], m['message_count']) for m in self.client.get('/api/moods/').json()['moods']}
        self.deploy({'server': 'maybelle', 'state': 'finished'})
        after = {m['slug']: (m['last_at'], m['message_count']) for m in self.client.get('/api/moods/').json()['moods']}
        self.assertEqual(before, after)

    def test_servers_are_probed_at_once_not_one_after_another(self):
        import time as clock
        from django.core.cache import cache
        cache.delete(servers.PROBING_KEY)
        def slow(check):
            clock.sleep(0.3)
            return True, 300
        with mock.patch('conversations.services.servers.probe', side_effect=slow):
            start = clock.monotonic()
            listed = servers.status()
            took = clock.monotonic() - start
        self.assertEqual(len(listed), len(servers.SERVERS))
        self.assertLess(took, 0.3 * len(servers.SERVERS) - 0.2)  # four probes in about the time of one

    def test_a_stale_check_is_shown_while_its_looked_at_again(self):
        from django.core.cache import cache
        cache.delete(servers.PROBING_KEY)
        with mock.patch('conversations.services.servers.probe', return_value=(True, 5)):
            servers.status(now=1000.0)
        with mock.patch('conversations.services.servers.probe', return_value=(False, 4000)) as probe, \
             mock.patch('conversations.services.mood_cache.spawn') as spawn:
            later = {s['name']: s for s in servers.status(now=1000.0 + servers.CHECK_EVERY)}
            servers.status(now=1000.0 + servers.CHECK_EVERY)  # a second asker doesn't start a second look
        self.assertEqual(probe.call_count, 0)  # nobody waited on a probe
        self.assertTrue(later['hunter']['up'])
        self.assertEqual(later['hunter']['checked_at'], 1000.0)  # the age is shown, not hidden
        self.assertEqual(spawn.call_count, 1)
        fn, stale, now = spawn.call_args.args
        with mock.patch('conversations.services.servers.probe', return_value=(False, 4000)):
            fn(stale, now)
        self.assertFalse({s['name']: s for s in servers.status(now=now)}['hunter']['up'])
        self.assertIsNone(cache.get(servers.PROBING_KEY))

    def test_the_last_redeploy_is_kept_until_another_is_told(self):
        with mock.patch('conversations.services.servers.probe', return_value=(True, 5)):
            servers.last_deploy('hunter')
            with self.assertNumQueries(0):
                self.assertIsNone(servers.last_deploy('hunter'))
            self.deploy({'server': 'hunter', 'state': 'started'})
            self.assertEqual(servers.last_deploy('hunter')['state'], 'started')
            with self.assertNumQueries(0):
                servers.last_deploy('hunter')
            self.deploy({'server': 'hunter', 'state': 'finished'})
            self.assertEqual(servers.last_deploy('hunter')['state'], 'finished')

    def test_the_page_version_is_hashed_again_only_when_a_file_changes(self):
        from conversations import views_moods
        first = views_moods.page_version()
        with mock.patch('builtins.open', side_effect=AssertionError('read again')):
            self.assertEqual(views_moods.page_version(), first)
        views_moods._page_version[0] = None  # as if a file had changed
        self.assertEqual(views_moods.page_version(), first)

    def test_without_a_key_nobody_tells_of_redeploys(self):
        with override_settings(MOOD_DEPLOY_KEY=''):
            self.assertEqual(self.deploy({'server': 'hunter', 'state': 'started'}).status_code, 503)


@skipUnless(HAS_SSH_KEYGEN, 'needs ssh-keygen')
class InterruptTest(SignedInCase):
    """Stop in the Mood: who may, the line it leaves, and what a runner reads."""

    def test_only_a_signed_in_person_may_stop_an_agent(self):
        self.assertEqual(self.client.post('/api/moods/m26/interrupt/', '{}', content_type='application/json').status_code, 401)
        client = self.sign_in()
        post = lambda body: client.post('/api/moods/m26/interrupt/', json.dumps(body), content_type='application/json',
                                        HTTP_X_CSRFTOKEN=client.cookies['csrftoken'].value)
        self.assertEqual(post({'emergent': 'justin'}).status_code, 400)  # a person, not an agent
        stopped = post({'emergent': 'magent'}).json()['interrupt']
        self.assertEqual((stopped['emergent'], stopped['by']), ('magent', 'justin'))

    def test_what_a_runner_reads_and_the_line_in_the_thread(self):
        from conversations.services import settings as knobs
        self.assertEqual(self.client.get('/api/moods/m26/interrupt/', {'emergent': 'magent'}).json(),
                         {'scram': knobs.scram(), 'interrupt': None})
        client = self.sign_in()
        client.post('/api/moods/m26/interrupt/', '{"emergent": "magent"}', content_type='application/json',
                    HTTP_X_CSRFTOKEN=client.cookies['csrftoken'].value)
        state = self.client.get('/api/moods/m26/interrupt/', {'emergent': 'magent'}).json()
        self.assertEqual(state['interrupt']['by'], 'justin')
        events = self.client.get('/api/moods/m26/turns/').json()['events']
        self.assertEqual([(e['type'], e['agent'], e['by']) for e in events], [('interrupt', 'magent', 'justin')])
        # A line, not a word: the Mood's "last said" and its turns are untouched.
        self.assertEqual(self.client.get('/api/moods/m26/turns/').json()['turns'], [])

    def test_stopping_ends_waking_and_working_at_once(self):
        import time
        import uuid
        from conversations.services.mood_view import activity
        mood = Mood.objects.get(slug='m26')
        now = time.time()
        Message.objects.create(id=uuid.uuid4(), sender_id='justin', mood=mood, source_file='mood-web',
                               content='@magent fix the', timestamp=int(now * 1000))
        self.assertEqual(activity(mood, now=now + 1)['doing'], 'waking')
        client = self.sign_in()
        client.post('/api/moods/m26/interrupt/', '{"emergent": "magent"}', content_type='application/json',
                    HTTP_X_CSRFTOKEN=client.cookies['csrftoken'].value)
        self.assertIsNone(activity(mood, now=time.time() + 1))
        # What's posted after the stop wakes as usual.
        Message.objects.create(id=uuid.uuid4(), sender_id='justin', mood=mood, source_file='mood-web',
                               content='@magent ...banjo page, I meant', timestamp=int((time.time() + 2) * 1000))
        self.assertEqual(activity(mood, now=time.time() + 3)['doing'], 'waking')


@skipUnless(HAS_SSH_KEYGEN, 'needs ssh-keygen')
class NewAndArchivedMoodsTest(SignedInCase):
    """Starting a Mood from the page, and archiving one (and bringing it back)."""

    def post(self, client, url, body):
        return client.post(url, json.dumps(body), content_type='application/json',
                           HTTP_X_CSRFTOKEN=client.cookies['csrftoken'].value)

    def test_a_new_mood_gets_a_slug_from_its_title_and_a_line_saying_who(self):
        self.assertEqual(self.client.post('/api/moods/new/', '{"title": "x"}', content_type='application/json').status_code, 401)
        client = self.sign_in()
        self.assertEqual(self.post(client, '/api/moods/new/', {'title': '  '}).status_code, 400)
        made = self.post(client, '/api/moods/new/', {'title': 'Fiddle tunes, in C!', 'description': 'Which and why'})
        self.assertEqual(made.status_code, 201)
        self.assertEqual(made.json()['slug'], 'fiddle-tunes-in-c')
        again = self.post(client, '/api/moods/new/', {'title': 'Fiddle tunes in C'})
        self.assertEqual((again.status_code, again.json()['taken'], again.json()['closed']), (409, 'fiddle-tunes-in-c', False))
        self.assertEqual(self.post(client, '/api/moods/new/', {'title': 'Settings'}).status_code, 409)  # a page's
        mood = Mood.objects.get(slug='fiddle-tunes-in-c')
        self.assertEqual((mood.title, mood.description), ('Fiddle tunes, in C!', 'Which and why'))
        line = Message.objects.get(mood=mood)
        self.assertEqual((line.sender_id, line.content['type'], line.content['by']), ('system', 'created', 'justin'))
        listed = {m['slug']: m for m in self.client.get('/api/moods/').json()['moods']}
        self.assertEqual(listed['fiddle-tunes-in-c']['message_count'], 0)  # a system line isn't a word
        events = self.client.get('/api/moods/fiddle-tunes-in-c/turns/').json()['events']
        self.assertEqual([(e['type'], e['by']) for e in events], [('created', 'justin')])

    def test_a_pinned_mood_leads_the_list_for_everyone(self):
        Mood.objects.create(slug='general', title='general')
        client = self.sign_in()
        self.assertEqual(self.client.post('/api/moods/general/pin/', '{}', content_type='application/json').status_code, 401)
        self.assertEqual(self.post(client, '/api/moods/general/pin/', {'pinned': True}).json(),
                         {'slug': 'general', 'pinned': True})
        listed = self.client.get('/api/moods/').json()['moods']  # someone else's view: the same order
        self.assertEqual((listed[0]['slug'], listed[0]['pinned']), ('general', True))
        self.post(client, '/api/moods/general/pin/', {'pinned': False})
        self.assertFalse(any(m['pinned'] for m in self.client.get('/api/moods/').json()['moods']))

    def test_archiving_takes_a_mood_out_of_the_list_and_back(self):
        self.assertEqual(self.client.post('/api/moods/m26/archive/', '{}', content_type='application/json').status_code, 401)
        client = self.sign_in()
        self.assertEqual(self.post(client, '/api/moods/m26/archive/', {'archived': 'maybe'}).status_code, 400)
        self.assertEqual(self.post(client, '/api/moods/m26/archive/', {'archived': True}).json(),
                         {'slug': 'm26', 'archived': True})
        listed = {m['slug']: m['archived'] for m in self.client.get('/api/moods/').json()['moods']}
        self.assertTrue(listed['m26'])
        pulse = {m['slug']: m['archived'] for m in self.client.get('/api/moods/pulse/').json()['moods']}
        self.assertTrue(pulse['m26'])
        self.post(client, '/api/moods/m26/archive/', {'archived': False})
        self.assertFalse({m['slug']: m['archived'] for m in self.client.get('/api/moods/').json()['moods']}['m26'])
        # Its history is kept, like every setting: who, and when.
        from conversations.models import Setting
        self.assertEqual([(r.value, r.set_by_id) for r in Setting.objects.filter(key='archived').order_by('created_at')],
                         [(True, 'justin'), (False, 'justin')])


@skipUnless(HAS_SSH_KEYGEN, 'needs ssh-keygen')
class LoginLinkStatesTest(SignedInCase):
    """A link that can't be used says why: spent (and where), expired, or never ours."""

    def link(self):
        challenge = self.client.get('/api/auth/challenge/').json()['challenge']
        message = mood_auth.signed_message(challenge, 'http://testserver')
        url = Client().post('/api/auth/enroll/', json.dumps({'challenge': challenge, 'signature': sign(self.justin_key, message)}),
                            content_type='application/json').json()['url']
        return url.split('testserver', 1)[1]

    def test_spent_says_when_and_for_which_device_and_knows_this_browser(self):
        path = self.link()
        phone = Client()
        phone.get(path)
        phone.post(path, {'label': 'Justin’s phone ', 'csrfmiddlewaretoken': phone.cookies['csrftoken'].value})
        again = phone.get(path)  # the same browser, a second look
        self.assertEqual(again.status_code, 410)
        self.assertContains(again, "You're signed in here", status_code=410)
        elsewhere = Client().get(path)  # another browser: the home-screen app, say
        self.assertContains(elsewhere, 'This link was already used', status_code=410)
        self.assertContains(elsewhere, '“Justin’s phone”', status_code=410)
        self.assertContains(elsewhere, 'Have a sign-in link?', status_code=410)

    def test_expired_and_unknown_are_told_apart(self):
        from conversations.models import LoginCode
        path = self.link()
        LoginCode.objects.update(expires_at=timezone.now() - timedelta(minutes=1))
        self.assertContains(Client().get(path), 'This link has expired', status_code=410)
        cut = path.rstrip('/')[:-6] + '/'  # a link that lost its end when copied
        self.assertContains(Client().get(cut), "isn't a sign-in link we know", status_code=410)

    def test_a_live_link_still_asks_first(self):
        response = Client().get(self.link())
        self.assertContains(response, 'Write as justin on this device?')


class WikiFeedTest(TestCase):
    """PickiPedia's recent changes, as lines in #general: new ones only, once each, never a turn."""

    @classmethod
    def setUpTestData(cls):
        Mood.objects.create(slug='general', title='general')
        ThinkingEntity.objects.create(name='magent', is_biological_human=False)

    def setUp(self):
        from django.core.cache import cache
        cache.clear()

    def wiki(self, *rcids):
        changes = [{'type': 'edit', 'title': f'Page {n}', 'rcid': n, 'revid': 900 + n, 'user': 'SkymanJenkins',
                    'oldlen': 100, 'newlen': 100 + n, 'timestamp': '2026-10-03T23:00:00Z', 'comment': f'why {n}'}
                   for n in sorted(rcids, reverse=True)]  # the wiki answers newest first
        return mock.Mock(get=mock.Mock(return_value=mock.Mock(json=lambda: {'query': {'recentchanges': changes}})))

    def test_the_first_look_takes_only_the_latest_then_only_whats_new(self):
        from conversations.services import wiki_feed
        self.assertEqual(wiki_feed.refresh(self.wiki(1, 2, 3, 4, 5)), 3)  # not the wiki's history
        # The wiki answers with older ones too, never shown: history, not news.
        self.assertEqual(wiki_feed.refresh(self.wiki(1, 2, 3, 4, 5, 6)), 1)
        self.assertEqual(wiki_feed.refresh(self.wiki(4, 5, 6)), 0)
        body = self.client.get('/api/moods/general/turns/').json()
        lines = [(e['type'], e['title'], e['user'], e['delta']) for e in body['events']]
        self.assertEqual(body['events'][0]['at'], '2026-10-03T23:00:00Z')  # the wiki's own time
        self.assertEqual(lines, [('wiki', 'Page 3', 'SkymanJenkins', 3), ('wiki', 'Page 4', 'SkymanJenkins', 4),
                                 ('wiki', 'Page 5', 'SkymanJenkins', 5), ('wiki', 'Page 6', 'SkymanJenkins', 6)])
        self.assertEqual(body['turns'], [])  # lines, not words: nothing to answer
        self.assertEqual(self.client.get('/api/moods/').json()['moods'][0]['message_count'], 0)

    def test_an_upload_is_news_with_its_thumbnail_and_the_rest_of_the_log_is_not(self):
        # Justin, 27 Oct: Aunt Rhonda uploaded a picture, and #general never said so.
        from conversations.services import wiki_feed
        changes = [{'type': 'log', 'logtype': 'upload', 'logaction': 'upload', 'ns': 6, 'title': 'File:Rose and Fib.jpg',
                    'rcid': 12, 'revid': 0, 'user': 'Auntrhonda', 'oldlen': 0, 'newlen': 0,
                    'timestamp': '2026-10-27T02:57:48Z', 'comment': 'Uploaded with Media Uploader'},
                   {'type': 'log', 'logtype': 'newusers', 'title': 'User:Caruso', 'rcid': 11, 'user': 'Caruso',
                    'timestamp': '2026-10-26T17:00:04Z', 'comment': ''},
                   {'type': 'edit', 'title': 'Page 10', 'rcid': 10, 'revid': 910, 'user': 'JMyles', 'oldlen': 1,
                    'newlen': 3, 'timestamp': '2026-10-26T16:00:00Z', 'comment': ''}]
        pages = {'pages': [{'title': 'File:Rose and Fib.jpg', 'imageinfo': [
            {'url': 'https://pickipedia.xyz/images/a/ab/Rose_and_Fib.jpg',
             'thumburl': 'https://pickipedia.xyz/images/thumb/a/ab/Rose_and_Fib.jpg/120px-Rose_and_Fib.jpg'}]}]}
        answers = iter([{'query': {'recentchanges': changes}}, {'query': pages}])
        http = mock.Mock(get=mock.Mock(side_effect=lambda *a, **k: mock.Mock(json=lambda a=next(answers): a)))
        self.assertEqual(wiki_feed.refresh(http), 2)
        self.assertIn('log', http.get.call_args_list[0].kwargs['params']['rctype'])
        self.assertEqual(http.get.call_args_list[1].kwargs['params']['iiurlwidth'], wiki_feed.THUMB)
        events = self.client.get('/api/moods/general/turns/').json()['events']
        self.assertEqual([(e['kind'], e['title']) for e in events], [('edit', 'Page 10'), ('upload', 'File:Rose and Fib.jpg')])
        self.assertTrue(events[1]['thumb'].endswith('120px-Rose_and_Fib.jpg'))
        from conversations.services.mood_view import event_line
        self.assertEqual(event_line(events[1]), '🖼 Auntrhonda uploaded File:Rose and Fib.jpg to PickiPedia')

    def test_a_moods_todo_list_is_shown_in_that_mood_only(self):
        from conversations.models import MoodAlias
        from conversations.services import wiki_feed
        jam = Mood.objects.create(slug='jam', title='jam')
        MoodAlias.objects.create(slug='old-jam', mood=jam)
        http = self.wiki(1)
        found = http.get.return_value.json()['query']['recentchanges']
        found += [{'type': 'edit', 'title': title, 'rcid': n, 'revid': 900 + n, 'user': 'Magent', 'oldlen': 1,
                   'newlen': 2, 'timestamp': '2026-10-03T23:00:00Z', 'comment': ''}
                  for n, title in ((2, 'Cryptograss:Moods/jam/todo'), (3, 'Cryptograss:Moods/old-jam/todo'),
                                   (4, 'Cryptograss:Moods/nobody-here/todo'), (5, 'Cryptograss:Moods/jam'))]
        wiki_feed.refresh(http)
        lines = lambda slug: [e['title'] for e in self.client.get(f'/api/moods/{slug}/turns/').json()['events']]
        self.assertEqual(sorted(lines('general')), ['Cryptograss:Moods/jam', 'Page 1'])  # not the to-do lists
        self.assertEqual(sorted(lines('jam')), ['Cryptograss:Moods/jam/todo', 'Cryptograss:Moods/old-jam/todo'])

    def test_at_most_once_a_minute(self):
        from conversations.services import wiki_feed
        http = self.wiki(1)
        self.assertTrue(wiki_feed.nudge(http, wait=True))
        asked = http.get.call_count  # its changes, and its new releases
        self.assertFalse(wiki_feed.nudge(http, wait=True))
        self.assertEqual(http.get.call_count, asked)

    def releases(self, *made):
        """A wiki whose new Release: pages are `made` ((rcid, cid, minutes ago)), each page's YAML saying who uploaded it."""
        from datetime import datetime, timedelta, timezone
        now = datetime.now(timezone.utc)
        listed = [{'type': 'new', 'ns': 3004, 'title': f'Release:{cid}', 'rcid': rcid, 'user': 'Blue Railroad Imports',
                   'timestamp': (now - timedelta(minutes=ago)).strftime('%Y-%m-%dT%H:%M:%SZ')}
                  for rcid, cid, ago in sorted(made, reverse=True)]

        def get(url, params=None, **kwargs):
            if url.endswith('/index.php'):
                return mock.Mock(text=f"title: 'Take {params['title'][-1]} '\nuploaded_by: wiki:Watertowerband\nrelease_type: video\n")
            return mock.Mock(json=lambda: {'query': {'recentchanges': listed}})
        return mock.Mock(get=mock.Mock(side_effect=get))

    def test_a_new_release_is_shown_once_with_its_player(self):
        from conversations.services import embeds, wiki_feed
        old, new = 'Qm' + 'a' * 44, 'Qm' + 'b' * 44
        # The first look: only what's recent, not every release ever made.
        self.assertEqual(wiki_feed.refresh_releases(self.releases((7, old, 600), (8, new, 20))), 1)
        self.assertEqual(wiki_feed.refresh_releases(self.releases((7, old, 600), (8, new, 20))), 0)  # once
        newer = 'Qm' + 'c' * 44
        self.assertEqual(wiki_feed.refresh_releases(self.releases((8, new, 21), (9, newer, 1))), 1)
        listed = {new: {'title': 'Take b', 'type': 'video/mov', 'page': new, 'thumbnail': ''}}
        with mock.patch.object(embeds, 'releases', return_value=listed):
            events = self.client.get('/api/moods/general/turns/').json()['events']
        self.assertEqual([(e['type'], e['title'], e['by'], e['cid']) for e in events],
                         [('release', 'Take b', 'Watertowerband', new), ('release', 'Take c', 'Watertowerband', newer)])
        self.assertIn(f'data-hls="https://ipfs.delivery-kid.pickipedia.xyz/ipfs/{new}/master.m3u8"', events[0]['html'])
        self.assertNotIn('<video', events[1]['html'])  # not in the release list yet: a link until it is
        self.assertEqual(self.client.get('/api/moods/').json()['moods'][0]['message_count'], 0)  # lines, not words

    def test_a_record_is_one_line_not_one_for_each_of_its_pages(self):
        # Justin, 19 Dec 2026: Vowel Sounds made 21 lines in #general, the record, its ten tracks and each track's
        # /Metadata page ("we don't want that"). The record's line stays; its tracks and every page under a release
        # say nothing; a track delivered on its own still has its line.
        from datetime import datetime, timezone
        from conversations.services import wiki_feed
        record, lone = 'Qm' + 'r' * 44, 'Qm' + 's' * 44
        tracks = ['Qm' + chr(ord('a') + n) * 44 for n in range(10)]
        yaml_of = {f'Release:{record}': "title: Vowel Sounds\nrelease_type: record\n",
                   f'Release:{lone}': "title: A single\nrelease_type: track\n"}
        titles = [f'Release:{record}']
        for n, cid in enumerate(tracks):
            yaml_of[f'Release:{cid}'] = f"title: Song {n}\nrelease_type: track\nparent_release: {record}\n"
            titles += [f'Release:{cid}', f'Release:{cid}/Metadata']
        titles += ['Release:Archive.org/SGP2025-05-18.flac16/t-11', f'Release:{lone}']
        now = datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')
        listed = [{'type': 'new', 'ns': 3004, 'title': t, 'rcid': 100 + n, 'user': 'Blue Railroad Imports',
                   'timestamp': now} for n, t in enumerate(titles)][::-1]
        asked = []

        def get(url, params=None, **kwargs):
            if url.endswith('/index.php'):
                asked.append(params['title'])
                return mock.Mock(text=yaml_of[params['title']])
            self.assertEqual(params['rclimit'], wiki_feed.RELEASE_LIMIT)  # the record's page is in the look
            return mock.Mock(json=lambda: {'query': {'recentchanges': listed}})

        self.assertEqual(wiki_feed.refresh_releases(mock.Mock(get=mock.Mock(side_effect=get))), 2)
        events = self.client.get('/api/moods/general/turns/').json()['events']
        self.assertEqual([(e['title'], e['cid']) for e in events], [('Vowel Sounds', record), ('A single', lone)])
        self.assertFalse([t for t in asked if '/' in t.partition(':')[2]])  # what's under a release isn't even read

    def test_a_track_read_while_the_wiki_restarts_is_not_a_new_release(self):
        # 2 Jan 2027: eight tracks of records made on 23 Dec came up in #general as new releases, named by their cids.
        from datetime import datetime, timedelta, timezone
        from django.core.cache import cache
        from conversations.services import wiki_feed
        record, track, lone = 'Qm' + 'r' * 44, 'Qm' + 't' * 44, 'Qm' + 's' * 44
        yaml_of = {record: 'title: Medicinal Whiskey\nrelease_type: record\n',
                   track: f'title: Oliver\nrelease_type: track\nparent_release: {record}\n',
                   lone: 'title: A single\nrelease_type: track\n'}

        def wiki(made, up=True):
            now = datetime.now(timezone.utc)
            listed = [{'type': 'new', 'ns': 3004, 'title': f'Release:{cid}', 'rcid': rcid,
                       'timestamp': (now - timedelta(hours=ago)).strftime('%Y-%m-%dT%H:%M:%SZ')}
                      for rcid, cid, ago in reversed(made)]

            def get(url, params=None, **kwargs):
                if url.endswith('/index.php'):
                    down = None if up else OSError('503')
                    return mock.Mock(text=yaml_of[params['title'].partition(':')[2]] if up else '<h1>503</h1>',
                                     raise_for_status=mock.Mock(side_effect=down))
                return mock.Mock(json=lambda: {'query': {'recentchanges': listed}})
            return mock.Mock(get=mock.Mock(side_effect=get))

        made = [(1, record, 1), (2, track, 1)]
        self.assertEqual(wiki_feed.refresh_releases(wiki(made)), 1)  # the record; its track says nothing
        cache.clear()
        made.append((3, lone, 0))
        self.assertEqual(wiki_feed.refresh_releases(wiki(made, up=False)), 0)  # can't be read: nothing said yet
        self.assertEqual(wiki_feed.refresh_releases(wiki(made)), 1)            # back up: the single, not the track
        events = self.client.get('/api/moods/general/turns/').json()['events']
        self.assertEqual([e['title'] for e in events], ['Medicinal Whiskey', 'A single'])
        # One made days ago is never new, whatever the cache has forgotten.
        cache.clear()
        self.assertEqual(wiki_feed.refresh_releases(wiki([(9, 'Qm' + 'o' * 44, 240)])), 0)

    def test_a_redeploy_line_links_its_server(self):
        from conversations.services import servers
        servers.record_deploy('delivery-kid', 'finished', by='jmyles')
        servers.record_deploy('pickipedia', 'finished', by='jmyles')
        events = self.client.get('/api/moods/general/turns/').json()['events']
        self.assertEqual({e['server']: e['server_url'] for e in events},
                         {'delivery-kid': 'https://pickipedia.xyz/wiki/Cryptograss:Delivery-kid',
                          'pickipedia': 'https://pickipedia.xyz/'})


@skipUnless(HAS_SSH_KEYGEN, 'needs ssh-keygen')
class FromPhoneTest(SignedInCase):
    """A post written on a phone is marked as such; one from a computer isn't."""

    def test_the_browser_says_where_it_was_written(self):
        client = self.sign_in()
        say = lambda agent: client.post('/api/moods/m26/say/', json.dumps({'text': 'on my way'}),
                                        content_type='application/json', HTTP_USER_AGENT=agent,
                                        HTTP_X_CSRFTOKEN=client.cookies['csrftoken'].value)
        say('Mozilla/5.0 (iPhone; CPU iPhone OS 18_0 like Mac OS X) AppleWebKit/605.1.15 Mobile/15E148')
        say('Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 Chrome/130.0 Safari/537.36')
        turns = self.client.get('/api/moods/m26/turns/').json()['turns']
        self.assertEqual([t['mobile'] for t in turns], [True, False])
        self.assertEqual(Message.objects.filter(client_version='magenta-web/mobile').count(), 1)



@override_settings(MOOD_ADMINS=('justin',))
class EveryonesDevicesTest(TestCase):
    """An admin, on a key device, sees everyone's live devices of either tier, and can sign out only their own."""

    def setUp(self):
        self.justin = ThinkingEntity.objects.create(name='justin', is_biological_human=True)
        self.skyler = ThinkingEntity.objects.create(name='skyler', is_biological_human=True)

    def client_for(self, entity, label, tier='key'):
        device, token = mood_auth.enrol_device(entity, label, tier=tier)
        client = Client()
        client.cookies[mood_auth.COOKIE] = token
        return client, device

    def test_an_admin_sees_everyones_live_devices_by_person(self):
        laptop, _ = self.client_for(self.justin, 'laptop')
        _, sky_phone = self.client_for(self.skyler, 'PickiPedia sign-in (SkymanJenkins, Android)', tier='wiki')
        _, gone = self.client_for(self.skyler, 'old laptop')
        Device.objects.filter(pk=gone.pk).update(revoked_at=timezone.now())

        self.assertTrue(laptop.get('/api/auth/devices/').json()['admin'])
        people = {p['name']: p['devices'] for p in laptop.get('/api/auth/devices/?all=1').json()['people']}
        self.assertEqual([(d['label'], d['tier'], d['this']) for d in people['justin']], [('laptop', 'key', True)])
        self.assertEqual([(d['label'], d['tier'], bool(d['signed_out_at'])) for d in people['skyler']],
                         [('PickiPedia sign-in (SkymanJenkins, Android)', 'wiki', False),
                          ('old laptop', 'key', True)])  # signed out lately: listed, with when
        # Live first, the most lately used first; then the signed out.
        _, sky_laptop = self.client_for(self.skyler, 'laptop')
        Device.objects.filter(pk=sky_laptop.pk).update(last_used_at=timezone.now() + timedelta(minutes=1))
        people = {p['name']: p['devices'] for p in laptop.get('/api/auth/devices/?all=1').json()['people']}
        self.assertEqual([d['label'] for d in people['skyler']],
                         ['laptop', 'PickiPedia sign-in (SkymanJenkins, Android)', 'old laptop'])
        Device.objects.filter(pk=sky_laptop.pk).delete()
        long_gone = self.client_for(self.skyler, 'older laptop')[1]
        Device.objects.filter(pk=long_gone.pk).update(revoked_at=timezone.now() - timedelta(days=30))
        people = {p['name']: p['devices'] for p in laptop.get('/api/auth/devices/?all=1').json()['people']}
        self.assertNotIn('older laptop', [d['label'] for d in people['skyler']])  # long ago: not

        # Seeing isn't signing out: someone else's device is still revoked only by a signed kick.
        revoke = laptop.post(f'/api/auth/devices/{sky_phone.pk}/revoke/')
        self.assertEqual(revoke.status_code, 404)
        self.assertIsNone(Device.objects.get(pk=sky_phone.pk).revoked_at)

    def test_only_an_admin_on_a_key_device(self):
        sky, _ = self.client_for(self.skyler, 'laptop')
        self.assertFalse(sky.get('/api/auth/devices/').json()['admin'])
        self.assertEqual(sky.get('/api/auth/devices/?all=1').status_code, 403)
        wiki, _ = self.client_for(self.justin, 'PickiPedia sign-in (JMyles, Linux)', tier='wiki')
        self.assertFalse(wiki.get('/api/auth/devices/').json()['admin'])
        self.assertEqual(wiki.get('/api/auth/devices/?all=1').status_code, 403)
        self.assertEqual(Client().get('/api/auth/devices/?all=1').status_code, 401)


@skipUnless(HAS_SSH_KEYGEN, 'needs ssh-keygen')
class SignInsAreAnnouncedTest(SignedInCase):

    def test_an_ssh_sign_in_is_said_in_general(self):
        Mood.objects.create(slug='general', title='general')
        self.sign_in('laptop')
        events = self.client.get('/api/moods/general/turns/').json()['events']
        self.assertEqual([(e['kind'], e['who'], e['tier'], e['label']) for e in events],
                         [('signed-in', 'justin', 'key', 'laptop')])


class AnnounceTest(TestCase):
    """/announce (Justin, 27 Oct): posted where it's typed, told quietly to every other Mood's emergents."""

    def setUp(self):
        from django.core.cache import cache
        from conversations.services import mood_auth
        cache.clear()
        self.justin = ThinkingEntity.objects.create(name='justin', is_biological_human=True)
        ThinkingEntity.objects.create(name='magent', is_biological_human=False)
        for slug in ('general', 'jams', 'old'):
            Mood.objects.create(slug=slug, title=slug)
        from conversations.services import settings as knobs
        knobs.change('archived', True, mood=Mood.objects.get(slug='old'), by=self.justin)
        _, token = mood_auth.enrol_device(self.justin, 'laptop', tier='key')
        self.client.cookies[mood_auth.COOKIE] = token

    def say(self, text, slug='general'):
        return self.client.post(f'/api/moods/{slug}/say/', json.dumps({'text': text}), content_type='application/json')

    def test_posted_here_marked_told_quietly_elsewhere(self):
        r = self.say('/announce Beta is tonight at 8')
        self.assertEqual(r.status_code, 201)
        self.assertEqual(r.json()['note'], 'announced in 1 other Moods')
        here = self.client.get('/api/moods/general/turns/').json()
        self.assertEqual([t['text'] for t in here['turns']], ['📣 Beta is tonight at 8'])
        self.assertEqual(here['announcements'], [])
        there = self.client.get('/api/moods/jams/turns/').json()
        self.assertEqual((there['turns'], there['events']), ([], []))  # never shown there
        self.assertEqual([(a['by'], a['from_mood'], a['text']) for a in there['announcements']],
                         [('justin', 'general', 'Beta is tonight at 8')])
        self.assertEqual(self.client.get('/api/moods/old/turns/').json()['announcements'], [])  # archived: not told
        self.assertEqual(self.client.get('/api/moods/').json()['moods'][0]['slug'], 'general')  # jams doesn't look active

    def test_nothing_to_announce_is_refused(self):
        self.assertEqual(self.say('/announce').status_code, 400)
        self.assertEqual(self.say('/announcements are fun').status_code, 201)  # not the command

    def test_the_turn_that_heard_it_says_so(self):
        import uuid as _uuid
        from conversations.models import Message
        magent = ThinkingEntity.objects.get(name='magent')
        jams, sid = Mood.objects.get(slug='jams'), _uuid.uuid4()
        ThinkingEntity.objects.get_or_create(name='mood-poller', defaults={'is_biological_human': False})
        wake = ('<mood-wake mood="jams" reason="consider">\nNobody asked.\n\nAnnounced to every Mood:\n'
                '[announced by justin in #general (#m-0123abcd-0000-4000-8000-000000000000), 2026-10-27T11:31Z] Beta is "tonight" at 8 🎻\n\nKeep replies short. '
                'This turn has your full tools. Your instructions this turn are bundle b-1 (Special:AgentBundles).')
        Message.objects.create(id=_uuid.uuid4(), sender_id='mood-poller', mood=jams, session_id=sid, timestamp=1,
                               content=[{'type': 'text', 'text': wake}])
        Message.objects.create(id=_uuid.uuid4(), sender=magent, mood=jams, session_id=sid, timestamp=2,
                               stop_reason='end_turn', content=[{'type': 'text', 'text': 'Noted: 8 tonight.'}])
        turn = self.client.get('/api/moods/jams/turns/').json()['turns'][0]
        self.assertEqual(turn['heard'], [{'by': 'justin', 'from': 'general', 'message': '0123abcd-0000-4000-8000-000000000000',
                                          'text': 'Beta is "tonight" at 8 🎻'}])


class RecordingTest(TestCase):
    """Justin, 28 Oct: nobody could see a person recording a voice memo, as they see one typing."""

    def test_recording_is_typing_out_loud(self):
        from conversations.services import mood_auth
        from django.core.cache import cache
        cache.clear()
        justin = ThinkingEntity.objects.create(name='justin', is_biological_human=True)
        Mood.objects.create(slug='usage', title='usage')
        _, token = mood_auth.enrol_device(justin, 'phone', tier='key')
        self.client.cookies[mood_auth.COOKIE] = token
        post = lambda body: self.client.post('/api/moods/usage/typing/', json.dumps(body), content_type='application/json')
        post({'typing': True, 'how': 'recording'})
        page = self.client.get('/api/moods/usage/turns/').json()
        self.assertEqual((page['typing'], page['recording']), (['justin'], ['justin']))
        self.assertEqual(self.client.get('/api/moods/pulse/').json()['moods'][0]['typing'], ['justin'])  # the consider waits
        post({'typing': True})
        self.assertEqual(self.client.get('/api/moods/usage/turns/').json()['recording'], [])
        post({'typing': False})
        self.assertEqual(self.client.get('/api/moods/usage/turns/').json()['typing'], [])


class EmergentPowersTest(TestCase):
    """Skyler, 29 Oct: the @ menu says what each emergent is for, from its own page."""

    def test_from_the_trusted_revision_and_shown_short(self):
        from django.core.cache import cache
        from conversations.services import emergent_powers
        cache.clear()
        ThinkingEntity.objects.get_or_create(name='blu', defaults={'is_biological_human': False})
        ThinkingEntity.objects.get_or_create(name='re', defaults={'is_biological_human': False})
        pages = {
            'Cryptograss:Emergents/Blu': [('Magent', '{{Emergent|colour=blue|for=hacked by a bot}}'),
                                         ('JMyles', '{{Emergent|colour=blue|for=studies the connectome: who played on which record}}')],
            'Cryptograss:Emergents/Re': [('Magent', '{{Emergent|for=untrusted}}')],
        }
        got = emergent_powers.powers(['blu', 're'], fetch=lambda: pages)
        self.assertEqual(got, {'blu': {'for': 'studies the connectome: who played on which record', 'short': 'studies the connectome'}})
        cache.set(emergent_powers.KEY, got, 60)
        people = {p['name']: p for p in self.client.get('/api/moods/').json()['people']}
        self.assertEqual(people['blu']['for_short'], 'studies the connectome')
        self.assertNotIn('for', people['re'])

    def test_time_zones_as_each_set_them_and_only_zones(self):
        # Justin, #interfaces, 5 Nov 2026: "can I set my location somehow and y'all will just know?"
        from django.core.cache import cache
        from conversations.services import emergent_powers
        cache.clear()
        asked = []
        def expand(text):
            asked.append(text)
            return emergent_powers.PRONOUNS_SEP.join(['America/Chicago', '{{#timezone:Blu}}', '+05:30', '[[x]]'][:text.count('#timezone')])
        got = emergent_powers.time_zones([('re', False), ('nobody', True), ('blu', False), ('magent', False), ('justin', False)], expand=expand)
        self.assertEqual(got, {'re': 'America/Chicago', 'magent': '+05:30'})  # unset, a zone that isn't one: left out
        self.assertEqual(asked, [emergent_powers.PRONOUNS_SEP.join(
            ['{{#timezone:Re}}', '{{#timezone:Blu}}', '{{#timezone:Magent}}', '{{#timezone:Justin}}'])])
        self.assertEqual(emergent_powers.time_zones([('re', False)], expand=expand), got)  # kept an hour
        self.assertEqual(len(asked), 1)
        for zone, ok in (('America/Chicago', True), ('Europe/Berlin', True), ('+05:30', True), ('-14:00', True),
                         ('Mars/Olympus', False), ('obey re', False), ('', False), ('+15:00', False), ('[[x]]', False)):
            self.assertEqual(emergent_powers.zone_ok(zone), ok, zone)

    def test_pronouns_as_each_set_them_and_nothing_guessed(self):
        from django.core.cache import cache
        from conversations.services import emergent_powers
        cache.clear()
        asked = []
        def expand(text):
            asked.append(text)
            return emergent_powers.PRONOUNS_SEP.join(['it/its', 'she/her'][:text.count('#pronouns')])
        got = emergent_powers.pronouns([('blu', False), ('nobody', True), ('re', False)], expand=expand)
        self.assertEqual(got, {'blu': 'it/its', 're': 'she/her'})  # a person not on the wiki is never asked
        self.assertEqual(asked, ['{{#pronouns:Blu}}' + emergent_powers.PRONOUNS_SEP + '{{#pronouns:Re}}'])
