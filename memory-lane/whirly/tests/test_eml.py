"""An email saved as .eml, read into a show's notes. Sample addresses and words only."""

from datetime import datetime, timezone
from email.message import EmailMessage

from django.core.cache import cache
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client, TestCase

from conversations.models import ThinkingEntity
from conversations.services import mood_auth
from whirly import eml
from whirly.models import Contact, Note, Scene, Show
from whirly.tests import DATABASES


def sample(html=False, attach=False):
    msg = EmailMessage()
    msg['Subject'] = 'Re: a Thursday in March'
    msg['From'] = 'Pat Sample <PAT@example.com>'
    msg['To'] = 'band@example.org'
    msg['Date'] = 'Tue, 15 Dec 2026 14:05:00 -0500'
    if html:
        msg.set_content('<p>We can do the <b>12th</b>.</p><p>$300 &amp; dinner</p>', subtype='html')
    else:
        msg.set_content('We can do the 12th.\n$300 and dinner.\n')
    if attach:
        msg.add_attachment(b'%PDF-1.4', maintype='application', subtype='pdf', filename='stage-plot.pdf')
    return bytes(msg)


class ReadTest(TestCase):
    databases = DATABASES

    def test_plain(self):
        mail = eml.read(sample(attach=True))
        self.assertEqual(mail.subject, 'Re: a Thursday in March')
        self.assertEqual(mail.sent_at, datetime(2026, 12, 15, 19, 5, tzinfo=timezone.utc))
        self.assertEqual(mail.addresses, {'pat@example.com', 'band@example.org'})
        self.assertEqual(mail.attachments, ['stage-plot.pdf'])
        body = mail.note_body()
        self.assertTrue(body.startswith('Subject: Re: a Thursday in March\nFrom: Pat Sample <PAT@example.com>'))
        self.assertIn('We can do the 12th.', body)
        self.assertIn('Attachments, not kept: stage-plot.pdf', body)

    def test_html_only_is_made_plain(self):
        self.assertEqual(eml.read(sample(html=True)).text, 'We can do the 12th.\n$300 & dinner')

    def test_not_an_email(self):
        with self.assertRaises(ValueError):
            eml.read(b'just some words, no headers at all')


class UploadTest(TestCase):
    databases = DATABASES

    def setUp(self):
        cache.clear()
        justin = ThinkingEntity.objects.get_or_create(name='justin', defaults={'is_biological_human': True})[0]
        _, token = mood_auth.enrol_device(justin, 'laptop', tier='wiki')
        self.client = Client()
        self.client.cookies[mood_auth.COOKIE] = token
        self.pat = Contact.objects.create(name='Pat Sample', email='pat@example.com')
        self.show = Show.objects.create(scene=Scene.objects.create(name='Sample Bay'))

    def post(self, *files):
        return self.client.post(f'/whirly/shows/{self.show.pk}/', {'form': 'eml', 'eml': [
            SimpleUploadedFile(f'mail{i}.eml', data, 'message/rfc822') for i, data in enumerate(files)]})

    def test_kept_as_an_email_note_from_its_sender_when_sent(self):
        self.assertEqual(self.post(sample()).status_code, 302)
        note = Note.objects.get()
        self.assertEqual((note.kind, note.contact, note.written_by), (Note.EMAIL, self.pat, 'justin'))
        self.assertEqual(note.happened_at, datetime(2026, 12, 15, 19, 5, tzinfo=timezone.utc))
        page = self.client.get(f'/whirly/shows/{self.show.pk}/').content.decode()
        self.assertIn('We can do the 12th.', page)
        self.assertIn('15 Dec 2026', page)

    def test_the_same_email_twice_is_kept_once(self):
        self.post(sample(), sample())
        self.post(sample())
        self.assertEqual(Note.objects.count(), 1)

    def test_one_bad_file_keeps_nothing(self):
        response = self.post(sample(), b'not an email')
        self.assertEqual(response.status_code, 400)
        self.assertFalse(Note.objects.exists())

    def test_closed_to_strangers(self):
        r = Client().post(f'/whirly/shows/{self.show.pk}/', {'form': 'eml',
                          'eml': SimpleUploadedFile('m.eml', sample(), 'message/rfc822')})
        self.assertEqual(r.status_code, 403)
        self.assertFalse(Note.objects.exists())
