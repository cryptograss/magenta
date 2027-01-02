"""Reading aloud: one press skips everything left from the Mood being heard (Justin, #ramp, 11 Dec 2026, driving
with every Mood on: "a skip button that would skip everything remaining in this mood rather than having to click it
one message at a time")."""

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


class SkipThisMoodTest(TestCase):

    def setUp(self):
        cache.clear()
        ThinkingEntity.objects.get_or_create(name='justin', defaults={'is_biological_human': True})
        Mood.objects.create(slug='interfaces', title='interfaces')
        self.html = self.client.get('/moods/interfaces/').content.decode()

    def test_the_bar_and_voice_mode_each_have_the_button(self):
        self.assertIn('<button type="button" id="readSkipMood" title="Skip everything left from this Mood"', self.html)
        self.assertIn("skipmood: ['⏩', 'skip Mood',", self.html)
        self.assertIn("else if (v === 'skipmood') skipMood();", self.html)
        self.assertIn("document.getElementById('readSkipMood').addEventListener('click', skipMood);", self.html)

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
    def test_everything_left_from_the_mood_being_heard_goes_and_nothing_else(self):
        left = re.search(r'(function moodLeft\(\)\s*\{.*?\n  \})', self.html, flags=re.S)
        skip = re.search(r'(function skipMood\(\)\s*\{.*?\n  \})', self.html, flags=re.S)
        self.assertIsNotNone(left)
        self.assertIsNotNone(skip)
        driver = """
let readQueue = [], readNow = null, readBlocked = false, readWhy = '';
const moods = [{ slug: 'connectome', title: 'Connectome' }, { slug: 'rabbithole', title: 'Rabbithole' }];
let did = [];
const saveReadPlace = () => did.push('saved'), announce = t => did.push('said: ' + t), keepAwake = () => {};
const readNext = () => did.push('readNext'), skipClip = () => did.push('skipClip'), renderReadBar = () => did.push('drawn');
""" + left.group(1) + skip.group(1) + r"""
const out = {};
const ids = () => readQueue.map(x => x.id);

// 1. Hearing C1 in #connectome, with three Moods in the queue: all four of connectome's go, the others stay.
readNow = { item: { id: 'C1', mood: 'connectome', kind: 'said' } };
readQueue = [{ id: 'C2', mood: 'connectome' }, { id: 'R1', mood: 'rabbithole' }, { id: 'C3', mood: 'connectome' },
             { id: 'T1', mood: 'connectome', kind: 'thinking' }, { id: 'I1', mood: 'interfaces' }];
out.before = moodLeft();
out.playing = [skipMood(), ids(), did]; did = [];

// 2. Stuck on one the browser wouldn't play: it and its Mood's rest go, and reading starts again.
readNow = null; readBlocked = true; readWhy = 'NotAllowedError';
readQueue = [{ id: 'C2', mood: 'connectome' }, { id: 'C3', mood: 'connectome' }, { id: 'R1', mood: 'rabbithole' }];
out.stuck = [skipMood(), ids(), readBlocked, did]; did = [];

// 3. A redeploy's line has no Mood: it is skipped as the skip button skips it, and the queue is left alone.
readNow = { item: { id: 'D1', kind: 'deploy', text: 'hunter redeployed' } };
readQueue = [{ id: 'R1', mood: 'rabbithole' }];
out.deploy = [skipMood(), ids(), did]; did = [];

// 4. Nothing playing (a memo is being recorded): the Mood next up goes, and the bar is drawn again.
readNow = null;
readQueue = [{ id: 'R1', mood: 'rabbithole' }, { id: 'I1', mood: 'interfaces' }, { id: 'R2', mood: 'rabbithole' }];
out.waiting = [skipMood(), ids(), did]; did = [];

// 5. Nothing to hear at all.
readQueue = [];
out.none = [moodLeft(), skipMood(), did];
console.log(JSON.stringify(out));
"""
        proc = subprocess.run(['node', '-e', driver], capture_output=True, text=True)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        out = json.loads(proc.stdout.strip())
        self.assertEqual(out['before'], {'slug': 'connectome', 'left': 4})
        self.assertEqual(out['playing'], [4, ['R1', 'I1'], ['saved', 'said: Skipped 4 from Connectome.', 'skipClip']])
        self.assertEqual(out['stuck'], [2, ['R1'], False, ['saved', 'said: Skipped 2 from Connectome.', 'readNext']])
        self.assertEqual(out['deploy'], [0, ['R1'], ['skipClip']])
        self.assertEqual(out['waiting'], [2, ['I1'], ['saved', 'said: Skipped 2 from Rabbithole.', 'drawn']])
        self.assertEqual(out['none'], [{'slug': '', 'left': 0}, 0, ['skipClip']])
