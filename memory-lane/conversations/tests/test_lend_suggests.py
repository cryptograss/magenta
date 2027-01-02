"""/lend offers the people it may lend waking to (Justin, #interfaces, 30 Dec 2026)."""

import json
import re
import shutil
import subprocess
from unittest import skipUnless

from django.core.cache import cache
from django.test import TestCase

from conversations.models import Mood, ThinkingEntity
from conversations.services import mood_auth

DRIVER = r"""
const spots = {};
for (const typed of ['/lend ', '/lend sk', '/lend @Sk', '/lend skyler ', '/lend skyler tools', 'so /lend sk', '/compact ma']) {
  sayBox = { value: typed, selectionStart: typed.length };
  const at = wordAtCaret();
  spots[typed] = at && [at.kind, at.start, at.prefix];
}
const viewer = 'justin', current = 'm', moods = [{ slug: 'm', participants: ['skyler', 'justin'] }];
const people = ['justin', 'skyler', 'rj'].map(name => ({ name, is_human: true })).concat({ name: 'blu', is_human: false });
const shown = n => ({ skyler: 'SkymanJenkins', rj: 'RJ' })[n] || n, icon = () => '', esc = s => s;
const atOrder = here => (a, b) => here.has(b) - here.has(a) || a.localeCompare(b);
const offered = prefix => { let choices; const at = { kind: 'command-person', prefix }; if (0) {BRANCH} return choices.map(c => c.insert); };
console.log(JSON.stringify({ spots, all: offered(''), wiki: offered('skym'), self: offered('just'), agent: offered('bl') }));
"""


class LendSuggestsTest(TestCase):

    @skipUnless(shutil.which('node'), 'needs node')
    def test_the_people_who_may_be_lent_waking_by_either_name(self):
        cache.clear()
        justin, _ = ThinkingEntity.objects.get_or_create(name='justin', defaults={'is_biological_human': True})
        Mood.objects.create(slug='interfaces', title='interfaces')
        _, token = mood_auth.enrol_device(justin, 'laptop')
        self.client.cookies[mood_auth.COOKIE] = token
        html = self.client.get('/moods/interfaces/').content.decode()
        find = re.search(r'  const AGENT_COMMAND = .*?  function wordAtCaret\(\) \{.*?\n  \}\n', html, flags=re.S).group(0)
        branch = re.search(r"\} else if \(at\.kind === 'command-person'\) \{.*?\n    \}(?= else if)", html, flags=re.S).group(0)
        stubs = "let sayBox; const mergeables = { repos: new Set(), owners: new Set() }, mergeablesStale = () => false;\n"
        run = subprocess.run(['node', '-e', stubs + find + DRIVER.replace('{BRANCH}', '{ ' + branch)],
                             capture_output=True, text=True)
        self.assertEqual(run.returncode, 0, run.stderr)
        out = json.loads(run.stdout)
        self.assertEqual(out['spots'], {
            '/lend ': ['command-person', 6, ''], '/lend sk': ['command-person', 6, 'sk'],
            '/lend @Sk': ['command-person', 7, 'sk'], '/lend skyler ': None, '/lend skyler tools': None,
            'so /lend sk': None, '/compact ma': ['command-agent', 9, 'ma']})
        self.assertEqual(out['all'], ['skyler ', 'rj '])      # not yourself, nor an emergent
        self.assertEqual(out['wiki'], ['skyler '])            # found by the PickiPedia name; the name here goes in
        self.assertEqual((out['self'], out['agent']), ([], []))
