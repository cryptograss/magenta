"""↑ on a message still on its way: that one is corrected, never the one before it (Justin, #interfaces, 25 Dec 2026).
What the page does was driven in Chromium when it was written; here, that the parts are where it relies on them."""

from pathlib import Path

from django.test import SimpleTestCase

PAGE = Path(__file__).parents[1] / 'templates/conversations/moods.html'


class FixWhileSendingTest(SimpleTestCase):

    def setUp(self):
        self.page = PAGE.read_text()

    def test_up_looks_at_what_is_on_its_way_before_the_last_one_drawn(self):
        self.assertIn('if (correctSending() || editLastMine()) e.preventDefault();', self.page)

    def test_a_message_is_held_before_it_leaves_and_stopped_then_is_never_posted(self):
        say = self.page.split('  async function say() {')[1].split('\n  }\n')[0]
        held, stopped, posted = (say.index(x) for x in ('await holdSend(job)', "throw new Error('stopped')", 'await job.post()'))
        self.assertTrue(held < stopped < posted)

    def test_a_page_left_sends_what_it_held(self):
        leaving = self.page.split('A page left mid-hold')[1].split('\n  });')[0]
        self.assertIn("addEventListener('pagehide'", leaving)
        self.assertIn('j.post(true)', leaving)

    def test_the_edit_box_goes_with_it_when_the_record_draws_it(self):
        self.assertIn('if (mine) carryEdit(mine, own, it.v.id);', self.page)
