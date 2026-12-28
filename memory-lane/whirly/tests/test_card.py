"""A business card scanned on a phone, as another way to make a contact (Justin, #interfaces.other-web, 19 Dec 2026)."""

import base64
import io
from unittest import mock

from django.core.files.uploadedfile import SimpleUploadedFile
from PIL import Image

from whirly import reading
from whirly.models import Intake
from whirly.tests.test_front import FOUND, Base, model

KEY = {'WHIRLY_OPENROUTER_KEY': 'sample-key'}


def photo(size=(3000, 1800), fmt='JPEG', **save):
    out = io.BytesIO()
    Image.new('RGB', size, (250, 248, 240)).save(out, fmt, **save)
    return out.getvalue()


def with_place():
    """A JPEG that says where it was taken and that it is turned on its side, as a phone's does."""
    picture = Image.new('RGB', (1800, 3000), (250, 248, 240))
    exif = picture.getexif()
    exif[0x0112] = 6                                  # rotated 90°
    exif[0x010F] = 'SamplePhone'
    out = io.BytesIO()
    picture.save(out, 'JPEG', exif=exif.tobytes())
    return out.getvalue()


class CardJpegTest(Base):

    def test_upright_small_and_with_nothing_of_the_phone(self):
        seen = Image.open(io.BytesIO(reading.card_jpeg(with_place())))
        self.assertEqual(seen.format, 'JPEG')
        self.assertEqual(seen.size, (1600, 960))                              # turned upright, then made small
        self.assertEqual(len(seen.getexif()), 0)

    def test_a_png_and_not_a_picture(self):
        self.assertEqual(Image.open(io.BytesIO(reading.card_jpeg(photo((400, 300), 'PNG')))).size, (400, 300))
        self.assertIsNone(reading.card_jpeg(b'%PDF-1.7 not a picture'))


class ScanTest(Base):

    def scan(self, data=None, typed='', how='private'):
        card = SimpleUploadedFile('IMG_0001.jpg', data or photo(), content_type='image/jpeg')
        return self.client.post('/whirly/', {'pasted': typed, 'how': how, 'card': card})

    def test_the_photo_is_read_by_the_model_in_private_and_not_kept(self):
        with mock.patch.dict('os.environ', KEY), model(FOUND) as client:
            r = self.scan(typed='met at the Sample Hall jam', how='public')
        item = Intake.objects.get()
        self.assertRedirects(r, f'/whirly/read/{item.pk}/', fetch_redirect_response=False)
        self.assertEqual((item.public, item.how, item.text), (False, 'model', 'met at the Sample Hall jam'))
        self.assertEqual([p['kind'] for p in item.proposals], ['contact', 'show'])
        sent = client.return_value.messages.create.call_args.kwargs['messages'][0]['content']
        self.assertEqual(sent[0]['source']['media_type'], 'image/jpeg')
        self.assertEqual(Image.open(io.BytesIO(base64.b64decode(sent[0]['source']['data']))).size, (1600, 960))
        self.assertIn('photo of a business card', sent[1]['text'])
        self.assertIn('met at the Sample Hall jam', sent[1]['text'])
        self.assertNotIn('IMG_0001', str(Intake.objects.values()))

    def test_a_card_alone(self):
        with mock.patch.dict('os.environ', KEY), model(FOUND):
            self.scan()
        self.assertEqual(Intake.objects.get().text, '(a photo of a card)')

    def test_no_picture_no_key_and_the_model_away(self):
        with mock.patch.dict('os.environ', KEY):
            r = self.scan(b'not a picture at all')
        self.assertEqual(r.status_code, 400)
        self.assertIn('That photo couldn&#x27;t be read', r.content.decode())
        with mock.patch.dict('os.environ', {'WHIRLY_OPENROUTER_KEY': ''}):
            r = self.scan()
        self.assertEqual(r.status_code, 400)
        self.assertIn('needs the model', r.content.decode())
        self.assertFalse(Intake.objects.exists())
        with mock.patch.dict('os.environ', KEY), mock.patch('whirly.reading._client', side_effect=reading.anthropic.APIConnectionError(request=mock.Mock())):
            self.scan()
        item = Intake.objects.get()
        self.assertEqual(item.how, 'plain')
        self.assertIn('couldn&#x27;t read the photo', self.client.get(f'/whirly/read/{item.pk}/').content.decode())

    def test_the_buttons_are_on_the_front_page_and_with_the_contacts(self):
        """Justin, with two cards in hand, couldn't find it when it was on the front page alone (23 Dec 2026)."""
        for path in ('/whirly/', '/whirly/contacts/'):
            with mock.patch.dict('os.environ', KEY):
                page = self.client.get(path).content.decode()
            self.assertIn('accept="image/*" capture="environment"', page)                    # the camera
            self.assertIn('id="card-photo" name="card" accept="image/jpeg,', page)          # or one already taken
            self.assertIn('enctype="multipart/form-data"', page)
        self.assertIn('<form method="post" action="/whirly/" enctype="multipart/form-data"', page)

    def test_without_a_key_the_contacts_page_says_why(self):
        with mock.patch.dict('os.environ', {'WHIRLY_OPENROUTER_KEY': ''}):
            page = self.client.get('/whirly/contacts/').content.decode()
        self.assertIn('it has no model key', page)
        self.assertNotIn('id="card"', page)
