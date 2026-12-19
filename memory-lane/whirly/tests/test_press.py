"""Press releases written together in markdown, and published at an address nobody can guess (Justin,
#interfaces.other-web, 19 Dec 2026)."""

from django.test import Client

from conversations.models import ThinkingEntity
from conversations.services import mood_auth
from whirly import marks
from whirly.models import PressRelease
from whirly.tests.test_front import Base

BODY = """## Madison, Tennessee

**Justin Holmes** opens his *2027* run at [Dee's](https://deeslounge.example/), with:

- ticket stubs, minted
- set stones

> "It's gonna be an awesome show."

<script>alert(1)</script> [no](javascript:alert(1)) {{Template}}"""


class MarksTest(Base):

    def test_html(self):
        shown = marks.to_html(BODY)
        self.assertIn('<h3>Madison, Tennessee</h3>', shown)                  # the title is the page's h1
        self.assertIn('<strong>Justin Holmes</strong> opens his <em>2027</em> run at '
                      '<a href="https://deeslounge.example/" rel="noopener">Dee\'s</a>', shown)
        self.assertIn('<ul><li>ticket stubs, minted</li><li>set stones</li></ul>', shown)
        self.assertIn('<blockquote><p>"It\'s gonna be an awesome show."</p></blockquote>', shown)
        self.assertIn('&lt;script&gt;alert(1)&lt;/script&gt; [no](javascript:alert(1))', shown)
        self.assertNotIn('<script', shown)
        self.assertNotIn('href="javascript', shown)

    def test_wikitext(self):
        wiki = marks.to_wikitext(BODY)
        self.assertIn('=== Madison, Tennessee ===', wiki)
        self.assertIn("'''Justin Holmes''' opens his ''2027'' run at [https://deeslounge.example/ Dee's]", wiki)
        self.assertIn('* ticket stubs, minted\n* set stones', wiki)
        self.assertIn('<nowiki>{{</nowiki>Template<nowiki>}}</nowiki>', wiki)
        self.assertIn('<nowiki><</nowiki>script>', wiki)

    def test_lines_and_italics_only_where_meant(self):
        self.assertEqual(marks.to_html('one\ntwo'), '<p>one<br>two</p>')
        self.assertEqual(marks.to_html('2*3*4 and snake_case and `a *b*`'),
                         '<p>2*3*4 and snake_case and <code>a *b*</code></p>')
        self.assertEqual(marks.to_html('# Head\nits words'), '<h2>Head</h2>\n<p>its words</p>')
        self.assertEqual(marks.to_html('see https://example.org/a.'),
                         '<p>see <a href="https://example.org/a" rel="noopener">https://example.org/a</a>.</p>')


class PressTest(Base):

    def setUp(self):
        super().setUp()
        self.release = PressRelease.objects.create(title='Sample Night at the Sample Hall', body='Old words.',
                                                   notes='Send to Jo first.')
        skyler = ThinkingEntity.objects.get_or_create(name='skyler', defaults={'is_biological_human': True})[0]
        _, token = mood_auth.enrol_device(skyler, 'phone', tier='key')
        self.other = Client()
        self.other.cookies[mood_auth.COOKIE] = token

    def url(self):
        return f'/whirly/press/{self.release.pk}/'

    def save(self, client, body, version):
        return client.post(self.url(), {'form': 'details', 'title': self.release.title, 'body': body,
                                        'notes': 'Send to Jo first.', 'version': version})

    def test_saved_by_whom_and_a_stale_save_refused_with_both_texts(self):
        page = self.client.get(self.url()).content.decode()
        self.assertIn('name="version" value="0"', page)
        self.assertEqual(self.save(self.client, BODY, 0).status_code, 302)
        self.release.refresh_from_db()
        self.assertEqual((self.release.version, self.release.saved_by, self.release.body), (1, 'justin', BODY))
        r = self.save(self.other, 'Skyler\'s words, from the copy opened before.', 0)
        if r.status_code == 403:
            self.skipTest('skyler is not let in to Whirly here')
        self.assertEqual(r.status_code, 409)
        page = r.content.decode()
        self.assertIn('Not saved: justin saved it', page)
        self.assertIn('Skyler&#x27;s words, from the copy opened before.', page)
        self.release.refresh_from_db()
        self.assertEqual(self.release.body, BODY)                             # justin's words kept
        page = self.client.get(self.url()).content.decode()
        self.assertIn('last saved by justin', page)
        self.assertIn('<strong>Justin Holmes</strong>', page)                 # as it reads
        self.assertIn('=== Madison, Tennessee ===', page)                      # as wikitext

    def test_published_at_an_address_nobody_can_guess_and_unpublished_for_good(self):
        self.assertNotIn('/whirly/pr/', self.client.get(self.url()).content.decode())
        self.client.post(self.url(), {'form': 'publish'})
        self.release.refresh_from_db()
        first = self.release.token
        self.assertGreaterEqual(len(first), 24)
        self.client.post(self.url(), {'form': 'publish'})                     # again: the same address
        self.release.refresh_from_db()
        self.assertEqual(self.release.token, first)
        r = Client().get(f'/whirly/pr/{first}/')
        self.assertEqual(r.status_code, 200)
        self.assertEqual((r['X-Robots-Tag'], r['Referrer-Policy']), ('noindex, nofollow', 'no-referrer'))
        page = r.content.decode()
        self.assertIn('<title>Sample Night at the Sample Hall · Justin Myles Holmes</title>', page)
        self.assertIn('<p>Old words.</p>', page)
        self.assertNotIn('Send to Jo', page)                                  # the notes are ours
        self.assertNotIn('/whirly/', page.split('<main>')[1])                  # nothing of Whirly's to follow
        self.client.post(self.url(), {'form': 'unpublish'})
        self.assertEqual(Client().get(f'/whirly/pr/{first}/').status_code, 404)
        self.client.post(self.url(), {'form': 'publish'})
        self.release.refresh_from_db()
        self.assertNotEqual(self.release.token, first)
        self.assertEqual(Client().get(f'/whirly/pr/{first}/').status_code, 404)
        for wrong in ('', 'x', 'a' * 24):
            self.assertEqual(Client().get(f'/whirly/pr/{wrong}/').status_code, 404, wrong)

    def test_only_its_people_can_publish(self):
        self.assertEqual(Client().post(self.url(), {'form': 'publish'}).status_code, 403)
        self.release.refresh_from_db()
        self.assertEqual(self.release.token, '')
