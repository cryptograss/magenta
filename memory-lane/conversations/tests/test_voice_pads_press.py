"""Voice mode's pads act when a finger comes up on them, not only when the browser calls it a tap (Justin, #ramp,
11 Dec 2026, driving: "they turn blue for a moment... but then they don't actually kick on")."""

import json
import re
import shutil
import subprocess
import tempfile
from pathlib import Path
from unittest import skipUnless

from django.core.cache import cache
from django.test import TestCase

from conversations.models import Mood, ThinkingEntity

HAS_NODE = shutil.which('node') is not None


class VoicePadsPressTest(TestCase):

    def setUp(self):
        cache.clear()
        ThinkingEntity.objects.get_or_create(name='justin', defaults={'is_biological_human': True})
        Mood.objects.create(slug='interfaces', title='interfaces')
        self.html = self.client.get('/moods/interfaces/').content.decode()

    def test_the_pads_keep_the_finger_and_the_click_that_follows_is_let_go(self):
        self.assertIn('#voiceMode .pads button { touch-action: none; -webkit-user-select: none; user-select: none; '
                      '-webkit-touch-callout: none; }', self.html)
        for kind in ('pointerdown', 'pointerup', 'pointercancel'):
            self.assertIn(f"voiceMode.addEventListener('{kind}', e => padPointer(", self.html)
        self.assertIn("if (e.isTrusted && Date.now() - padActed < 700 && e.target.closest('.pads button')) return;",
                      self.html)

    @skipUnless(HAS_NODE, 'needs node')
    def test_the_page_still_parses(self):
        scripts = re.findall(r'<script(?:\s[^>]*)?>(.*?)</script>', self.html, flags=re.S)
        with tempfile.TemporaryDirectory() as tmp:
            for idx, body in enumerate(scripts):
                if not body.strip():
                    continue
                path = Path(tmp) / f's{idx}.js'
                path.write_text(body)
                proc = subprocess.run(['node', '--check', str(path)], capture_output=True, text=True)
                self.assertEqual(proc.returncode, 0, proc.stderr)

    @skipUnless(HAS_NODE, 'needs node')
    def test_a_finger_that_comes_up_on_the_pad_presses_it_whatever_it_did_between(self):
        on_pad = re.search(r'(function onPad\(.*?\n  \})', self.html, flags=re.S)
        pointer = re.search(r'(function padPointer\(.*?\n  \})', self.html, flags=re.S)
        tick = re.search(r'(function padTick\(\)\s*\{.*?\n  \})', self.html, flags=re.S)
        self.assertIsNotNone(on_pad)
        self.assertIsNotNone(pointer)
        self.assertIsNotNone(tick)
        driver = """
let padDown = null, padActed = 0;
const buzzed = [];
const navigator = { vibrate: ms => buzzed.push(ms) };
// The page's sound(): an audio context, or null where the browser will not make one.
const ticks = [];
let canSound = true;
const param = () => ({ setValueAtTime() {}, exponentialRampToValueAtTime() {} });
const sound = () => canSound ? { currentTime: 5, destination: {},
  createOscillator: () => ({ frequency: {}, connect: g => g, start: at => ticks.push(at), stop() {} }),
  createGain: () => ({ gain: param(), connect: d => d }) } : null;
""" + on_pad.group(1) + tick.group(1) + pointer.group(1) + r"""
const pad = (disabled = false) => {
  const btn = { disabled, clicks: 0, click() { this.clicks++; }, getBoundingClientRect: () => ({ left: 100, right: 200, top: 500, bottom: 580 }) };
  btn.closest = sel => (sel === '.pads button' ? btn : null);
  return btn;
};
const at = (btn, x, y, id = 1) => ({ target: btn || { closest: () => null }, pointerId: id, clientX: x, clientY: y });
const out = {};

// 1. Down in one corner, up in the other, a thumb's slide between: a press, once, and felt.
let b = pad();
padPointer('down', at(b, 105, 505));
out.slid = [padPointer('up', at(b, 195, 575), 1000), b.clicks, padActed, buzzed.length];
out.ticked = ticks.slice();
// A press on a phone that will not sound still presses.
canSound = false; b = pad(); padPointer('down', at(b, 150, 540));
out.silent = [padPointer('up', at(b, 150, 540)), b.clicks, ticks.length];
canSound = true;

// 2. Up just past the edge still counts; up well off it does not.
b = pad(); padPointer('down', at(b, 150, 540));
out.edge = [padPointer('up', at(b, 208, 540)), b.clicks];
b = pad(); padPointer('down', at(b, 150, 540));
out.off = [padPointer('up', at(b, 260, 540)), b.clicks];

// 3. Another finger's up is not this press.
b = pad(); padPointer('down', at(b, 150, 540, 1));
out.other = [padPointer('up', at(b, 150, 540, 2)), b.clicks];

// 4. A pad switched off while the finger was on it does nothing; nor does one that was off to begin with.
b = pad(); padPointer('down', at(b, 150, 540)); b.disabled = true;
out.wentOff = [padPointer('up', at(b, 150, 540)), b.clicks];
b = pad(true); padPointer('down', at(b, 150, 540));
out.wasOff = [padPointer('up', at(b, 150, 540)), b.clicks];

// 5. The browser called the touch off: nothing, and a stray up after it is nothing too.
b = pad(); padPointer('down', at(b, 150, 540));
out.cancelled = [padPointer('cancel', at(b, 150, 540)), padPointer('up', at(b, 150, 540)), b.clicks];

// 6. Down somewhere that is no pad, up over a pad: nothing.
b = pad(); padPointer('down', at(null, 10, 10));
out.elsewhere = [padPointer('up', at(b, 150, 540)), b.clicks];
console.log(JSON.stringify(out));
"""
        proc = subprocess.run(['node', '-e', driver], capture_output=True, text=True)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        out = json.loads(proc.stdout.strip())
        self.assertEqual(out['slid'], [True, 1, 1000, 1])
        self.assertEqual(out['ticked'], [5])            # one tick, at the moment of the press
        self.assertEqual(out['silent'], [True, 1, 1])   # no sound to be had: the press still counts
        self.assertEqual(out['edge'], [True, 1])
        self.assertEqual(out['off'], [False, 0])
        self.assertEqual(out['other'], [False, 0])
        self.assertEqual(out['wentOff'], [False, 0])
        self.assertEqual(out['wasOff'], [False, 0])
        self.assertEqual(out['cancelled'], [False, False, 0])
        self.assertEqual(out['elsewhere'], [False, 0])
