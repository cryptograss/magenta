"""What an agent's harness can run, reported by its runner, for the Mood's
model menu (views_runner.api_emergent_models, poller/pi_harness.py)."""

import json
from unittest import mock

from django.test import TestCase, override_settings

from conversations.models import HarnessModels, Mood, ThinkingEntity
from conversations.services import settings as knobs
from poller.mood_poller import MoodAPI
from poller.pi_harness import PiWaker

KEY, OTHER = 'r' * 64, 'm' * 64
REPORT = {'harness': 'pi 1.1.0', 'vendors': [
    {'name': 'anthropic', 'usable': False, 'models': [['claude-opus-5-5', 1000000]]},
    {'name': 'openrouter', 'usable': True, 'models': [['moonshotai/kimi-k3', 1000000], ['~anthropic/claude-fable-latest', None]]},
]}


@override_settings(MOOD_RUNNER_KEYS={'re': KEY, 'magent': OTHER})
class ReportTest(TestCase):

    @classmethod
    def setUpTestData(cls):
        ThinkingEntity.objects.get_or_create(name='re', defaults={'is_biological_human': False})
        ThinkingEntity.objects.get_or_create(name='magent', defaults={'is_biological_human': False})

    def post(self, body, key=KEY, agent='re'):
        return self.client.post(f'/api/emergents/{agent}/models/', data=json.dumps(body), content_type='application/json',
                                HTTP_AUTHORIZATION=f'Bearer {key}')

    def test_a_runner_reports_and_the_menu_reads_it(self):
        self.assertEqual(self.client.get('/api/emergents/re/models/').status_code, 404)
        r = self.post(REPORT)
        self.assertEqual((r.status_code, r.json()['models']), (200, 3))
        got = self.client.get('/api/emergents/re/models/').json()
        self.assertEqual(got['harness'], 'pi 1.1.0')
        self.assertEqual([(v['name'], v['usable']) for v in got['vendors']], [('anthropic', False), ('openrouter', True)])
        self.assertEqual(got['vendors'][1]['models'][1], ['~anthropic/claude-fable-latest', None])

    def test_a_new_report_replaces_the_old(self):
        self.post(REPORT)
        self.post({'harness': 'pi 1.2.0', 'vendors': [{'name': 'openai', 'usable': True, 'models': [['gpt-6-sol', 272000]]}]})
        self.assertEqual(HarnessModels.objects.count(), 1)
        self.assertEqual(HarnessModels.objects.get().harness, 'pi 1.2.0')

    def test_only_the_agents_own_runner_reports_for_it(self):
        self.assertEqual(self.post(REPORT, key=OTHER).status_code, 401)  # magent's key, for re
        self.assertEqual(self.post(REPORT, key='x').status_code, 401)
        self.assertFalse(HarnessModels.objects.exists())

    def test_a_malformed_report_is_refused(self):
        for bad in ({'vendors': 'all'}, {'vendors': [{'name': 'a b', 'models': []}]},
                    {'vendors': [{'name': 'x', 'models': [['has space', 1]]}]}, {'vendors': [{'name': 'x', 'models': [[7, 1]]}]}):
            self.assertEqual(self.post(bad).status_code, 400, bad)
        self.assertFalse(HarnessModels.objects.exists())

    def test_the_mood_says_which_agents_have_a_menu_of_their_own(self):
        Mood.objects.create(slug='docs-tests-qa')
        self.post(REPORT)
        agents = self.client.get('/api/moods/docs-tests-qa/turns/').json()['emergents']
        self.assertEqual((agents['re']['catalog'], agents['magent']['catalog']), ('pi 1.1.0', None))


class ModelSettingTest(TestCase):

    def test_a_vendor_picked_lists_its_models_without_waiting_for_a_poll(self):
        """Justin, 24 Dec 2026: anthropic to openrouter took "like a full minute" to list the models it already had."""
        from pathlib import Path
        page = (Path(__file__).parents[1] / 'templates/conversations/moods.html').read_text()
        picked = page.split("if (select.dataset.role === 'vendor' && select.value) {")[1].split('return;')[0]
        came = page.split('catalogs[agent] = c; if (c) {')[1].split('}')[0]
        for drawn in (picked, came):
            self.assertIn('renderAgents(agentsNow)', drawn)
            self.assertNotIn('poll(', drawn)

    def test_vendor_and_model_as_pi_names_them(self):
        for ok in ('opus', 'claude-opus-5-5', 'anthropic/claude-sonnet-5-5', 'openrouter/moonshotai/kimi-k3',
                   'openrouter/~anthropic/claude-fable-latest', 'openrouter/deepseek/deepseek-v4.1-flash:batch',
                   'minimax/MiniMax-M3', ''):
            self.assertEqual(knobs.clean('model', ok), ok)
        for bad in ('--tools all', 'a b', '-x', 'x' * 161, 'a;b'):
            with self.assertRaises(knobs.Invalid, msg=bad):
                knobs.clean('model', bad)


class PiCatalogTest(TestCase):

    def test_the_menus_names_mean_anthropics_models_on_pi(self):
        waker = PiWaker(pi='pi')
        model_of = lambda m: (lambda c: c[c.index('--model') + 1])(waker.command(None, 'n', model=m))
        self.assertEqual(model_of('opus'), 'anthropic/claude-opus-5-5')  # never Bedrock's, by fuzzy match
        self.assertEqual(model_of('sonnet'), 'anthropic/claude-sonnet-5-5')
        self.assertEqual(model_of('openrouter/moonshotai/kimi-k3'), 'openrouter/moonshotai/kimi-k3')

    def test_every_known_model_and_which_vendors_the_keys_reach(self):
        waker = PiWaker(pi='pi', version='1.1.0')
        known = json.dumps({'anthropic': [['claude-opus-5-5', 1000000]], 'openrouter': [['moonshotai/kimi-k3', 1000000]]})
        listed = ('provider    model               context  max-out  thinking  images\n'
                  'openrouter  moonshotai/kimi-k3  1M       128K     yes       no\n'
                  'local       qwen2.5-1.5b        32K      8K       no        no\n')
        with mock.patch.object(PiWaker, 'package', return_value='/opt/pi'), \
                mock.patch.object(PiWaker, 'run_quietly', side_effect=lambda cmd, cwd=None: known if cmd[0] == 'node' else listed):
            got = waker.catalog()
        self.assertEqual(got['harness'], 'pi 1.1.0')
        self.assertEqual([(v['name'], v['usable'], v['models']) for v in got['vendors']], [
            ('anthropic', False, [['claude-opus-5-5', 1000000]]),
            ('local', True, [['qwen2.5-1.5b', None]]),  # a vendor of its own, from models.json
            ('openrouter', True, [['moonshotai/kimi-k3', 1000000]]),
        ])

    def test_refreshes_the_store_and_sorts_new_models_with_their_maker(self):
        waker = PiWaker(pi='pi', version='1.5.2')
        known = json.dumps({'openrouter': [
            ['~google/gemini-pro-latest', 1048576],
            ['google/gemini-4-argon', 1048576],
            ['z-ai/glm-5.3-flash', 1048576],
        ]})
        listed = ('provider    model                   context  max-out  thinking  images\n'
                  'openrouter  google/gemini-4-carbon  1.0M     943.7K   yes       yes\n')
        calls = []

        def fake_run(cmd, cwd=None):
            calls.append(cmd)
            if cmd[0] == 'node':
                return known
            if cmd == ['pi', '--list-models']:
                return listed
            return ''

        with mock.patch.object(PiWaker, 'package', return_value='/opt/pi'), \
                mock.patch.object(PiWaker, 'run_quietly', side_effect=fake_run):
            got = waker.catalog()
        self.assertLess(calls.index(['pi', 'update', '--models']), calls.index(['pi', '--list-models']))
        self.assertEqual([m[0] for m in got['vendors'][0]['models']], [
            '~google/gemini-pro-latest',
            'google/gemini-4-argon',
            'google/gemini-4-carbon',
            'z-ai/glm-5.3-flash',
        ])

    def test_settings_page_groups_vendor_models_by_maker_and_keeps_slots_apart(self):
        html = self.client.get('/settings/?embed=1').content.decode()
        self.assertIn('<optgroup label="', html)
        self.assertIn("'default:' + (agent || '')", html)
        self.assertIn("'wide:' + a", html)

    def test_claude_codes_newer_models_join_pis_anthropic_list(self):
        # Justin, #interfaces, 21 Dec 2026: Opus 5.6 not in the menu, Pi's list predating it.
        from poller.mood_poller import CLAUDE_CODE_MODELS, Harnesses
        pi = mock.Mock(catalog=lambda: {'harness': 'pi 1.5.2', 'vendors': [
            {'name': 'anthropic', 'usable': False, 'models': [['claude-opus-5-5', 1000000], ['claude-sonnet-5-6', 1000000]]}]})
        got = Harnesses({'claude-code': object(), 'pi': pi}, 'claude-code').catalog()
        anthropic = got['vendors'][0]
        self.assertTrue(anthropic['usable'])
        ids = [m[0] for m in anthropic['models']]
        self.assertIn('claude-opus-5-6', ids)
        self.assertEqual(ids.count('claude-sonnet-5-6'), 1)   # Pi's own entry kept, not doubled
        self.assertEqual(len(ids), 2 + len([m for m in CLAUDE_CODE_MODELS if m[0] != 'claude-sonnet-5-6']))
        # Without Claude Code, nothing is added: Pi can't run them on the subscription.
        alone = Harnesses({'pi': pi}, 'pi').catalog()
        self.assertNotIn('claude-opus-5-6', [m[0] for m in alone['vendors'][0]['models']])

    def test_nothing_to_say_when_pi_says_nothing(self):
        with mock.patch.object(PiWaker, 'package', return_value=None), \
                mock.patch.object(PiWaker, 'run_quietly', return_value='No models available.\n'):
            self.assertIsNone(PiWaker(pi='pi').catalog())

    def test_the_poller_sends_it_with_its_key(self):
        sent = {}

        class HTTP:
            @staticmethod
            def post(url, json=None, headers=None, timeout=None):
                sent.update(url=url, json=json, headers=headers)
                return mock.Mock(status_code=200)

        self.assertTrue(MoodAPI('http://ml', http=HTTP, key=KEY).report_models('re', REPORT))
        self.assertEqual(sent['url'], 'http://ml/api/emergents/re/models/')  # /api/emergents/... answers too, until the rename's last step
        self.assertEqual(sent['headers'], {'Authorization': f'Bearer {KEY}'})
        self.assertFalse(MoodAPI('http://ml', http=HTTP).report_models('re', REPORT))  # no key, no report

    def test_a_refused_report_says_why_in_the_log(self):
        class Refused:
            @staticmethod
            def post(url, json=None, headers=None, timeout=None):
                return mock.Mock(status_code=401, text='{"error": "unauthorized"}')

        with self.assertLogs('mood_poller', level='WARNING') as logged:
            self.assertFalse(MoodAPI('http://ml', http=Refused, key=KEY).report_models('re', REPORT))
        self.assertIn('401', logged.output[0])
        self.assertNotIn(KEY, logged.output[0])


class ModelsOffTest(TestCase):
    """Justin, 28 Oct: "disable anthropic models through openrouter" -- per vendor, makers or models switched off."""

    def setUp(self):
        from conversations.models import HarnessModels
        re_ = ThinkingEntity.objects.update_or_create(name='re', defaults={'is_biological_human': False})[0]
        self.justin = ThinkingEntity.objects.update_or_create(name='justin', defaults={'is_biological_human': True})[0]
        HarnessModels.objects.update_or_create(emergent=re_, defaults=dict(harness='pi 1.1.0', vendors=[
            {'name': 'openrouter', 'usable': True, 'models': [['anthropic/claude-opus-5-5', 1000000],
                                                              ['~anthropic/claude-fable-latest', 1000000],
                                                              ['moonshotai/kimi-k3', 256000]]},
            {'name': 'anthropic', 'usable': True, 'models': [['claude-opus-5-5', 1000000]]}]))

    def test_off_through_openrouter_only(self):
        from conversations.services import settings as knobs
        knobs.change('models_off', knobs.clean('models_off', {'openrouter': ['anthropic']}), by=self.justin)
        got = self.client.get('/api/emergents/re/models/').json()['vendors']
        self.assertEqual([[m[0] for m in v['models']] for v in got], [['moonshotai/kimi-k3'], ['claude-opus-5-5']])
        self.assertEqual(len(self.client.get('/api/emergents/re/models/?all=1').json()['vendors'][0]['models']), 3)
        with self.assertRaises(knobs.Invalid):
            knobs.clean('model', 'openrouter/anthropic/claude-opus-5-5')
        self.assertEqual(knobs.clean('model', 'anthropic/claude-opus-5-5'), 'anthropic/claude-opus-5-5')
        self.assertEqual(knobs.clean('model', 'openrouter/moonshotai/kimi-k3'), 'openrouter/moonshotai/kimi-k3')
        from conversations.views_settings import makers_offered
        self.assertEqual(makers_offered()['openrouter'], [{'name': 'anthropic', 'models': 2}, {'name': 'moonshotai', 'models': 1}])

    def test_a_vendors_own_and_what_isnt_a_list(self):
        from conversations.services import settings as knobs
        self.assertTrue(knobs.model_off('anthropic', 'claude-opus-5-5', {'anthropic': ['*']}))
        for bad in ([], {'openrouter': 'anthropic'}, {'x y': ['a']}):
            with self.assertRaises(knobs.Invalid):
                knobs.clean('models_off', bad)
