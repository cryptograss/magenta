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


def picture(size=(5000, 3000), fmt='JPEG', mode='RGB', place=True):
    import io

    from PIL import Image
    out = io.BytesIO()
    image = Image.new(mode, size, (200, 30, 120) + ((0,) if mode == 'RGBA' else ()))
    kwargs = {}
    if place and fmt == 'JPEG':
        exif = image.getexif()
        exif[0x010F] = 'SamplePhone'
        exif.get_ifd(0x8825)[2] = (36.0, 10.0, 0.0)              # a latitude
        kwargs['exif'] = exif.tobytes()
    image.save(out, fmt, **kwargs)
    return out.getvalue()


class PressImageTest(Base):

    def setUp(self):
        super().setUp()
        self.release = PressRelease.objects.create(title='Sample Night', body='Intro.\n\n![](img:1)\n\nMore, ![x](img:9).')

    def url(self, rest=''):
        return f'/whirly/press/{self.release.pk}/{rest}'

    def add(self, *files, credit='Sam Sample'):
        from django.core.files.uploadedfile import SimpleUploadedFile
        return self.client.post(self.url(), {'form': 'images', 'credit': credit, 'images': [
            SimpleUploadedFile(f'IMG_{n}.jpg', data, content_type='image/jpeg') for n, data in enumerate(files)]})

    def test_added_numbered_small_and_with_nothing_of_the_camera(self):
        import io

        from PIL import Image
        self.add(picture(), picture((800, 600), 'PNG', 'RGBA'))
        first, second = self.release.images.all()
        self.assertEqual((first.n, first.mime, first.width, first.height, first.credit, first.uploaded_by),
                         (1, 'image/jpeg', 4000, 2400, 'Sam Sample', 'justin'))
        self.assertEqual((second.n, second.mime, second.width), (2, 'image/png', 800))    # see-through stays PNG
        full = Image.open(io.BytesIO(bytes(first.full)))
        self.assertEqual(len(full.getexif()), 0)
        self.assertEqual(Image.open(io.BytesIO(bytes(first.shown))).size, (1600, 960))
        self.add(picture((300, 200)))
        self.assertEqual(list(self.release.images.values_list('n', flat=True)), [1, 2, 3])

    def test_not_a_picture_keeps_none(self):
        r = self.add(picture((300, 200)), b'not a picture')
        self.assertEqual(r.status_code, 400)
        self.assertIn('IMG_1.jpg wasn&#x27;t kept', r.content.decode())
        self.assertFalse(self.release.images.exists())

    def test_placed_in_the_words_captioned_and_removed(self):
        self.add(picture())
        self.client.post(self.url(), {'form': 'image', 'n': 1, 'caption': 'On stage at the Sample Hall', 'credit': 'Jo'})
        page = self.client.get(self.url()).content.decode()
        self.assertIn('<code>![On stage at the Sample Hall](img:1)</code>', page)
        self.assertIn(f'<figure><a href="/whirly/press/{self.release.pk}/img/1/full/"><img src="/whirly/press/{self.release.pk}/img/1/"'
                      ' alt="On stage at the Sample Hall" width="1600" height="960" loading="lazy"></a>'
                      '<figcaption>On stage at the Sample Hall <span class="credit">Photo: Jo</span></figcaption></figure>', page)
        self.assertIn('<p>More, .</p>', page)                                   # img:9 isn't there
        r = self.client.get(self.url('img/1/'))
        self.assertEqual((r.status_code, r['Content-Type'], r['Cache-Control']), (200, 'image/jpeg', 'private, max-age=300'))
        self.assertIn('filename="press-release-', self.client.get(self.url('img/1/full/'))['Content-Disposition'])
        self.assertEqual(Client().get(self.url('img/1/')).status_code, 403)       # only Whirly's people
        self.client.post(self.url(), {'form': 'image', 'n': 1, 'drop': '1'})
        self.assertFalse(self.release.images.exists())
        self.assertEqual(self.client.get(self.url('img/1/')).status_code, 404)

    def test_public_only_while_published(self):
        self.add(picture())
        self.assertNotIn('img:', self.client.get(self.url()).content.decode().split('As wikitext')[1].split('</textarea>')[0])
        self.client.post(self.url(), {'form': 'publish'})
        self.release.refresh_from_db()
        token = self.release.token
        page = Client().get(f'/whirly/pr/{token}/').content.decode()
        self.assertIn(f'<img src="/whirly/pr/{token}/img/1/"', page)
        self.assertIn('Photos for the press', page)
        self.assertIn('Full size, 4000 × 2400', page)
        self.assertNotIn(f'/whirly/press/{self.release.pk}/', page)
        r = Client().get(f'/whirly/pr/{token}/img/1/full/')
        self.assertEqual((r.status_code, r['Cache-Control']), (200, 'public, max-age=300'))
        self.assertIn('filename="sample-night-1.jpg"', r['Content-Disposition'])
        wiki = self.client.get(self.url()).content.decode().split('As wikitext')[1]
        self.assertIn(f'[http://testserver/whirly/pr/{token}/img/1/full/ picture 1]', wiki)
        self.client.post(self.url(), {'form': 'unpublish'})
        self.assertEqual(Client().get(f'/whirly/pr/{token}/img/1/').status_code, 404)
        other = PressRelease.objects.create(title='Other', token='o' * 24)
        self.assertEqual(Client().get(f'/whirly/pr/{other.token}/img/1/').status_code, 404)   # not another's picture
