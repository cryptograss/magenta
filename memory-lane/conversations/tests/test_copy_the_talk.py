"""Two messages or more, copied from a Mood, are names and words only (Justin, #interfaces, 28 Dec 2026)."""

import json
import re
import shutil
import subprocess
from unittest import skipUnless

from django.core.cache import cache
from django.test import TestCase

from conversations.models import Mood, ThinkingEntity
from conversations.services import mood_auth

# Just enough of a DOM for copyText: tags, text, children.
DRIVER = r"""
const T = s => ({ nodeType: 3, nodeValue: s, childNodes: [] });
function E(tag, ...kids) {
  const n = { nodeType: 1, tagName: tag.toUpperCase(), childNodes: kids.map(k => typeof k === 'string' ? T(k) : k) };
  n.childNodes.forEach(k => { k.parentNode = n; });
  n.compareDocumentPosition = o => n.parentNode.childNodes.indexOf(o) < n.parentNode.childNodes.indexOf(n) ? 2 : 4;
  return n;
}
const shown = n => ({ justin: 'Justin Holmes' })[n] || n;
console.log(JSON.stringify({
  paras: copyText(E('div', E('p', 'One  ', E('em', 'two'), '\n three.'), '\n', E('p', 'Four', E('br'), 'five.'))),
  lists: copyText(E('div', E('p', 'So:'), E('ul', E('li', 'a', E('ul', E('li', 'b'))), E('li', E('p', 'c'))), E('ol', E('li', 'x'), E('li', 'y')))),
  code: copyText(E('div', E('p', 'Run'), E('pre', E('code', 'a  b\n  c')), E('blockquote', E('p', 'q'), E('p', 'r')))),
  table: copyText(E('div', E('table', E('tr', E('th', 'a'), E('th', 'b')), E('tr', E('td', '1'), E('td', '2'))))),
  talk: talkText([{ who: 'justin', text: 'hi' }, { who: 'justin', text: 'again' }, { who: 'blu', text: 'yo' }, { who: 'justin', text: 'bye' }]),
}));
"""


class CopyTheTalkTest(TestCase):

    def setUp(self):
        cache.clear()
        justin, _ = ThinkingEntity.objects.get_or_create(name='justin', defaults={'is_biological_human': True})
        Mood.objects.create(slug='interfaces', title='interfaces')
        _, token = mood_auth.enrol_device(justin, 'laptop')
        self.client.cookies[mood_auth.COOKIE] = token
        self.html = self.client.get('/moods/interfaces/').content.decode()

    @skipUnless(shutil.which('node'), 'needs node')
    def test_words_keep_their_shape_and_names_head_each_run(self):
        code = re.search(r"  const COPY_BLOCKS = .*?(?=  // The part of one message's words)", self.html, flags=re.S).group(0)
        code += re.search(r'  function talkText\(said\) \{.*?\n  \}', self.html, flags=re.S).group(0)
        out = json.loads(subprocess.run(['node', '-e', code + DRIVER], capture_output=True, text=True, check=True).stdout)
        self.assertEqual(out['paras'], 'One two three.\n\nFour\nfive.')
        self.assertEqual(out['lists'], 'So:\n\n- a\n  - b\n- c\n\n1. x\n2. y')
        self.assertEqual(out['code'], 'Run\n\na  b\n  c\n\n> q\n>\n> r')
        self.assertEqual(out['table'], 'a\tb\n1\t2')
        self.assertEqual(out['talk'], 'Justin Holmes: hi\n\nagain\n\nblu: yo\n\nJustin Holmes: bye')

    def test_one_message_and_the_box_copy_as_the_browser_does(self):
        handler = re.search(r"document\.addEventListener\('copy', e => \{.*?\n  \}\);", self.html, flags=re.S).group(0)
        self.assertIn("closest('input, textarea, [contenteditable]')", handler)
        self.assertLess(handler.index('said.length < 2) return'), handler.index('preventDefault'))
