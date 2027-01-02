"""What a screen reader is given on the Moods page (Justin, #interfaces, 4 Dec 2026): new messages said as they
come, who wrote each, names for the icon buttons, and voice mode entered and left by keyboard.

Checked in a browser (axe, and Chromium's accessibility tree) when it was made; these keep the pieces in place."""
from pathlib import Path

from django.test import SimpleTestCase

PAGE = Path(__file__).resolve().parent.parent / 'templates' / 'conversations' / 'moods.html'


class ScreenReaderTest(SimpleTestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.html = PAGE.read_text()

    def test_new_messages_are_said(self):
        self.assertIn('<div id="announce" class="sr-only" aria-live="polite"></div>', self.html)
        self.assertIn('if (isNew) announceTurn(it.v);', self.html)
        self.assertIn('if (isNew && waiting < 0) announceTurn(it.v);', self.html)
        # not one's own, nor over magenta's own reading aloud
        self.assertIn("if (!t || t.sender === viewer || t.deleted) return;", self.html)
        self.assertIn("if (voiceOn && viewer && readMode !== 'off') return;", self.html)

    def test_each_message_says_who_wrote_it(self):
        self.assertIn("if (cont || !t.is_human) el.insertAdjacentHTML('afterbegin', `<span class=\"sr-only\">", self.html)

    def test_a_turns_head_is_no_button_holding_links(self):
        self.assertIn('<div class="ahead"></div>', self.html)
        self.assertNotIn('<button type="button" class="ahead">', self.html)
        self.assertIn('<button type="button" class="afold" aria-expanded="${open}"', self.html)

    def test_an_emergents_toolbar_can_take_the_focus(self):
        # visibility: hidden can't be focused; opacity can
        self.assertNotIn('margin: 0; gap: 0; visibility: hidden;', self.html)
        self.assertIn('margin: 0; gap: 0; opacity: 0; pointer-events: none;', self.html)

    def test_icon_buttons_have_names(self):
        for named in ('aria-label="More sections">▾', 'aria-label="Search what was said">⌕',
                      '<span class="sr-only">For you: mentions and answers</span>', 'aria-label="Your message"',
                      'aria-label="Stop reading aloud">■', 'aria-label="Voice mode">🎧'):
            self.assertIn(named, self.html)

    def test_voice_mode_by_keyboard(self):
        self.assertIn('mainEl.inert = on;', self.html)
        self.assertIn("voiceMode.querySelector('.pads button:not(:disabled)')?.focus();", self.html)
        self.assertIn("if (e.key !== 'Escape' || e.defaultPrevented || !document.body.classList.contains('voice-mode')) return;", self.html)
        self.assertIn("pressUnder(() => readPause.click())", self.html)
        # patched, not redrawn: the focus survives the clock
        self.assertNotIn('if (voiceMode.innerHTML !== html) voiceMode.innerHTML = html;', self.html)
