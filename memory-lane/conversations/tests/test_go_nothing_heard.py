"""Go by voice sends nothing when there was nothing to hear (Justin's phone, #ramp, 12 Dec 2026, 03:23Z:
"ElevenLabs answered 400: File is corrupted", a second after the compass)."""
import re

from django.core.cache import cache
from django.test import TestCase

from conversations.models import Mood, ThinkingEntity


class GoNothingHeardTest(TestCase):

    def setUp(self):
        cache.clear()
        ThinkingEntity.objects.get_or_create(name='justin', defaults={'is_biological_human': True})
        Mood.objects.create(slug='ramp', title='ramp')
        html = self.client.get('/moods/ramp/').content.decode()
        self.go = re.search(r"goBtn\.addEventListener\('click', async \(\) => \{.*?recorder\.start\(\);", html,
                            flags=re.S).group(0)

    def test_a_recording_with_nothing_to_hear_is_said_and_not_sent(self):
        stop = self.go[self.go.index("recorder.addEventListener('stop'"):]
        guard = stop.index('if (listened < 1000 || (!spoke && listened < 4900)) {')
        self.assertLess(stop.index('const listened = Date.now() - began;'), guard)
        self.assertLess(guard, stop.index('goAsk('))
        said = stop[guard:stop.index('goAsk(')]
        self.assertIn('sayAloud("Didn\'t hear anything. Still here.");', said)
        self.assertIn('return;', said)

    def test_five_quiet_seconds_are_still_sent(self):
        # The cap stops it at 5000 ms; a quiet voice that never read as loud is still a voice, and goes.
        self.assertIn('now - began > 5000) stop();', self.go)
        self.assertNotIn('!spoke)', self.go.replace('(!spoke && listened < 4900)', ''))
