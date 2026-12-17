from django.core.cache import cache
from django.test import Client, TestCase

from conversations.models import ThinkingEntity
from conversations.services import mood_auth
from whirly import views
from whirly.models import Access, Delivery, Inbox
from whirly.tests import DATABASES

MAIL = (b'From: Sample Sender <sender@example.com>\r\nTo: nfsn-test@example.com\r\nSubject: hello\r\n\r\n'
        b'caf\xc3\xa9 at eight?\r\n')


class InboxTest(TestCase):
    databases = DATABASES

    def setUp(self):
        cache.clear()
        justin = ThinkingEntity.objects.get_or_create(name='justin', defaults={'is_biological_human': True})[0]
        _, token = mood_auth.enrol_device(justin, 'laptop', tier='key')
        self.client = Client()
        self.client.cookies[mood_auth.COOKIE] = token
        self.anyone = Client(enforce_csrf_checks=True)

    def test_make_and_post_kept_byte_for_byte(self):
        self.client.post('/whirly/inboxes/', {'form': 'make', 'name': 'nfsn-test@example.com'})
        inbox = Inbox.objects.get()
        self.assertEqual(inbox.made_by, 'justin')
        self.assertGreaterEqual(len(inbox.token), 40)
        page = self.client.get('/whirly/inboxes/').content.decode()
        self.assertIn(f'/whirly/in/{inbox.token}/', page)

        r = self.anyone.post(f'/whirly/in/{inbox.token}/?from=nfsn', MAIL, content_type='message/rfc822',
                             HTTP_COOKIE='x=1', HTTP_X_SAMPLE='yes')
        self.assertEqual(r.status_code, 200)
        d = Delivery.objects.get()
        self.assertEqual(bytes(d.body), MAIL)
        self.assertEqual((d.answered, d.method, d.query, d.size, d.cut), (200, 'POST', 'from=nfsn', len(MAIL), False))
        self.assertEqual(d.headers['Content-Type'], 'message/rfc822')
        self.assertEqual(d.headers['X-Sample'], 'yes')
        self.assertNotIn('Cookie', d.headers)

        page = self.client.get(f'/whirly/inboxes/{d.pk}/').content.decode()
        self.assertIn('café at eight?', page)
        raw = self.client.get(f'/whirly/inboxes/{d.pk}/?raw=1')
        self.assertEqual(raw.content, MAIL)

    def test_a_form_post_too(self):
        inbox = Inbox.make('form@example.com')
        r = self.anyone.post(f'/whirly/in/{inbox.token}/', {'sender': 'a@example.com', 'message': 'hi'})
        self.assertEqual(r.status_code, 200)
        self.assertIn(b'name="sender"', bytes(Delivery.objects.get().body))

    def test_switched_off_answers_503_and_keeps_it(self):
        inbox = Inbox.make('off@example.com')
        self.client.post('/whirly/inboxes/', {'form': 'switch', 'pk': inbox.pk, 'on': 'no'})
        r = self.anyone.post(f'/whirly/in/{inbox.token}/', MAIL, content_type='message/rfc822')
        self.assertEqual(r.status_code, 503)
        self.assertEqual(r['Retry-After'], '600')
        self.assertEqual(Delivery.objects.get().answered, 503)

    def test_unknown_token_keeps_nothing(self):
        r = self.anyone.post('/whirly/in/nope/', MAIL, content_type='message/rfc822')
        self.assertEqual(r.status_code, 404)
        self.assertFalse(Delivery.objects.exists())

    def test_too_long_is_cut_and_old_ones_go(self):
        inbox = Inbox.make('big@example.com')
        keep, n = views.KEEP_BYTES, views.KEEP_DELIVERIES
        views.KEEP_BYTES, views.KEEP_DELIVERIES = 10, 3
        try:
            for _ in range(5):
                self.anyone.post(f'/whirly/in/{inbox.token}/', MAIL, content_type='message/rfc822')
        finally:
            views.KEEP_BYTES, views.KEEP_DELIVERIES = keep, n
        self.assertEqual(Delivery.objects.count(), 3)
        d = Delivery.objects.first()
        self.assertEqual((len(bytes(d.body)), d.size, d.cut), (10, len(MAIL), True))

    def test_the_page_and_deliveries_are_private(self):
        inbox = Inbox.make('x@example.com')
        self.anyone.post(f'/whirly/in/{inbox.token}/', MAIL, content_type='message/rfc822')
        d = Delivery.objects.get()
        for url in ['/whirly/inboxes/', f'/whirly/inboxes/{d.pk}/', f'/whirly/inboxes/{d.pk}/?raw=1']:
            self.assertEqual(self.anyone.get(url).status_code, 403, url)
        self.assertEqual(self.anyone.post('/whirly/inboxes/', {'form': 'make', 'name': 'y'}).status_code, 403)
        self.assertFalse(Inbox.objects.filter(name='y').exists())
