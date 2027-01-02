"""Whirly's texts, against a pretend Telnyx that signs its webhooks as the real one does."""

import base64
import json
import time
from datetime import datetime, timedelta, timezone
from unittest import mock

import requests
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
from django.core.cache import cache
from django.test import Client, SimpleTestCase, TestCase

from conversations.models import ThinkingEntity
from conversations.services import mood_auth
from whirly import telnyx, texts
from whirly.models import Contact, MailState, Show, Text, TextFile, Venue
from whirly.tests import DATABASES

SIGNER = Ed25519PrivateKey.generate()
OURS, SAM = '+16155550100', '+13045550123'
ENV = {'WHIRLY_TELNYX_KEY': 'sample-key', 'WHIRLY_TELNYX_NUMBER': OURS,
       'WHIRLY_TELNYX_PUBLIC_KEY': base64.b64encode(
           SIGNER.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)).decode()}


def inbound(id='m1', words='Do you have Aug 8?', sender=SAM, to=(OURS,), cc=(), media=()):
    return {'id': id, 'direction': 'inbound', 'type': 'SMS', 'text': words, 'from': {'phone_number': sender},
            'to': [{'phone_number': n} for n in to], 'cc': [{'phone_number': n} for n in cc], 'media': list(media),
            'received_at': '2026-12-23T18:30:00.000+00:00', 'errors': []}


def outbound(id='s1', words='Aug 8 works.', status='queued', to=SAM, errors=()):
    return {'id': id, 'direction': 'outbound', 'type': 'SMS', 'text': words, 'from': {'phone_number': OURS},
            'to': [{'phone_number': to, 'status': status}], 'media': [],
            'received_at': datetime.now(timezone.utc).isoformat(), 'errors': list(errors)}


def answer(status=200, said=None):
    return mock.Mock(status_code=status, json=lambda: said or {})


class NumbersTest(SimpleTestCase):

    def test_as_people_type_them(self):
        for typed in ('(304) 555-0123', '304-555-0123', '304.555.0123', '1 304 555 0123', '+1 (304) 555-0123',
                      '304-555-0123 x12', 'cell: 3045550123'):
            self.assertEqual(texts.numbers(typed), [SAM], typed)
        self.assertEqual(texts.numbers('304-555-0123, or 615 555 0100'), [SAM, OURS])
        self.assertEqual(texts.numbers('+420 601 123 456'), ['+420601123456'])
        for typed in ('', None, '555-0123', 'jo@example.org', '2026-12-23'):
            self.assertEqual(texts.numbers(typed), [], typed)
        self.assertEqual((texts.shown(SAM), texts.shown('33733')), ('(304) 555-0123', '33733'))


class Base(TestCase):
    databases = DATABASES

    def setUp(self):
        cache.clear()
        justin = ThinkingEntity.objects.get_or_create(name='justin', defaults={'is_biological_human': True})[0]
        _, token = mood_auth.enrol_device(justin, 'laptop', tier='key')
        self.client = Client()
        self.client.cookies[mood_auth.COOKIE] = token
        self.sam = Contact.objects.create(name='Sam Buyer', phone='304-555-0123 (cell)')
        env = mock.patch.dict('os.environ', ENV)
        env.start()
        self.addCleanup(env.stop)

    def hook(self, payload, kind='message.received', at=None, signer=SIGNER, change=b''):
        body = json.dumps({'data': {'event_type': kind, 'id': 'ev', 'payload': payload}}).encode()
        at = str(int(at or time.time()))
        signature = base64.b64encode(signer.sign(at.encode() + b'|' + body)).decode()
        return Client(enforce_csrf_checks=True).post(
            '/whirly/texts/hook/', body + change, content_type='application/json',
            headers={'telnyx-signature-ed25519': signature, 'telnyx-timestamp': at})

    def asked(self, *answers):
        return mock.patch('whirly.telnyx.requests.request', side_effect=answers)


class HookTest(Base):

    def test_a_text_is_kept_once_and_matched(self):
        self.assertEqual(self.hook(inbound()).status_code, 204)
        self.assertEqual(self.hook(inbound()).status_code, 204)                    # Telnyx tried twice
        got = Text.objects.get()
        self.assertEqual((got.direction, got.theirs, got.ours, got.text, got.contact, got.seen),
                         ('in', SAM, OURS, 'Do you have Aug 8?', self.sam, False))
        self.assertIn('Sam Buyer', self.client.get('/whirly/').content.decode())

    def test_only_telnyx_is_believed(self):
        self.assertEqual(self.hook(inbound(), signer=Ed25519PrivateKey.generate()).status_code, 403)
        self.assertEqual(self.hook(inbound(), change=b' ').status_code, 403)
        self.assertEqual(self.hook(inbound(), at=time.time() - 3600).status_code, 403)     # an old one, sent again
        self.assertEqual(Client().post('/whirly/texts/hook/', '{}', content_type='application/json').status_code, 403)
        with mock.patch.dict('os.environ', {'WHIRLY_TELNYX_PUBLIC_KEY': ''}):
            self.assertEqual(self.hook(inbound()).status_code, 403)
        self.assertFalse(Text.objects.exists())

    def test_where_ours_got_to(self):
        with self.asked(answer(said={'data': outbound()})):
            texts.send(SAM, 'Aug 8 works.', 'justin')
        self.hook(outbound(status='delivery_failed', errors=[{'code': '40001', 'title': 'Not routable'}]), 'message.finalized')
        self.hook(outbound(status='sent'), 'message.sent')                         # late: the last word stands
        got = Text.objects.get()
        self.assertEqual((got.status, got.error, got.sent_by), ('delivery_failed', 'Not routable', 'justin'))
        self.assertIn('not delivered: Not routable', self.client.get(f'/whirly/texts/with/{SAM}/').content.decode())

    def test_the_hook_that_beats_our_own_answer(self):
        self.hook(outbound(status='sent'), 'message.sent')
        texts.keep(outbound(), sent_by='justin')
        got = Text.objects.get()
        self.assertEqual((got.status, got.sent_by), ('sent', 'justin'))

    def test_a_group_text_and_a_picture(self):
        self.hook(inbound(to=(OURS, '+16155550177'), media=[
            {'url': 'https://media.telnyx.com/a.png', 'content_type': 'image/png'},
            {'url': 'https://elsewhere.example/b.svg', 'content_type': 'image/svg+xml'}], words=None))
        page = self.client.get(f'/whirly/texts/with/{SAM}/').content.decode()
        self.assertIn('a group text, also to (615) 555-0177', page)
        a, b = TextFile.objects.order_by('n')
        got = mock.MagicMock(status_code=200)
        got.__enter__.return_value = got
        got.iter_content = lambda n: iter([b'png'])
        with mock.patch('whirly.telnyx.requests.get', return_value=got) as get:
            r = self.client.get(f'/whirly/texts/file/{a.pk}/')
            self.client.get(f'/whirly/texts/file/{a.pk}/')
            svg = self.client.get(f'/whirly/texts/file/{b.pk}/')
        self.assertEqual((r.content, r['Content-Type']), (b'png', 'image/png'))
        self.assertTrue(r['Content-Disposition'].startswith('inline'))
        self.assertTrue(svg['Content-Disposition'].startswith('attachment'))
        self.assertEqual([c.kwargs['headers'] for c in get.call_args_list],        # fetched once; our key to Telnyx alone
                         [{'Authorization': 'Bearer sample-key'}, {}])
        self.assertEqual(Client().get(f'/whirly/texts/file/{a.pk}/').status_code, 403)


class PagesTest(Base):

    def test_a_first_text(self):
        page = self.client.get('/whirly/texts/', {'write': SAM}).content.decode()
        self.assertIn('Reply STOP to opt out.', page)
        with self.asked(answer(said={'data': outbound()})) as ask:
            r = self.client.post('/whirly/texts/', {'to': '(304) 555-0123', 'text': 'Aug 8 works.'})
        self.assertRedirects(r, f'/whirly/texts/with/{SAM}/', fetch_redirect_response=False)
        self.assertEqual(ask.call_args.kwargs['json'], {'from': OURS, 'to': SAM, 'text': 'Aug 8 works.', 'auto_detect': True})
        self.assertEqual((Text.objects.get().sent_by, Text.objects.get().contact), ('justin', self.sam))
        self.assertEqual(self.client.get(r.url).status_code, 200)
        self.assertIn('Text Sam Buyer at (304) 555-0123', self.client.get(f'/whirly/contacts/{self.sam.pk}/').content.decode())

    def test_what_isnt_sent(self):
        with self.asked() as ask:
            for form in ({'to': '555', 'text': 'hi'}, {'to': SAM, 'text': ' '}, {'to': SAM, 'text': 'x' * 800},
                         {'to': f'{SAM}, {OURS}', 'text': 'hi'}):
                self.assertEqual(self.client.post('/whirly/texts/', form).status_code, 400, form)
        self.assertFalse(ask.called)
        with self.asked(answer(400, {'errors': [{'code': '40300', 'title': 'Blocked due to STOP message'}]})):
            self.assertContains(self.client.post('/whirly/texts/', {'to': SAM, 'text': 'hi'}), 'texted STOP', status_code=400)
        with self.asked(requests.ReadTimeout()):
            self.assertContains(self.client.post('/whirly/texts/', {'to': SAM, 'text': 'hi'}), 'may or may not have gone', status_code=400)
        self.assertFalse(Text.objects.exists())

    def test_a_thread_is_read_answered_and_filed(self):
        old = Show.objects.create(venue=Venue.objects.create(name='Sample Hall'))
        new = Show.objects.create(venue=Venue.objects.create(name='Sample Barn'))
        self.hook(inbound())
        url = f'/whirly/texts/with/{SAM}/'
        self.client.post(url, {'form': 'file', 'contact': self.sam.pk, 'show': old.pk})
        self.assertContains(self.client.get(url), 'Do you have Aug 8?')
        self.assertTrue(Text.objects.get().seen)
        self.hook(inbound('m2', 'Load-in at 4'))
        self.assertEqual(Text.objects.get(telnyx_id='m2').show, old)               # the talk goes on about it
        Text.objects.filter(telnyx_id='m2').update(show=None)
        self.client.post(url, {'form': 'file', 'contact': self.sam.pk, 'show': new.pk})
        self.assertContains(self.client.get(f'/whirly/shows/{new.pk}/'), 'Load-in at 4')
        self.assertEqual(self.client.get('/whirly/texts/with/+19995550000/').status_code, 404)

    def test_a_number_filed_under_a_contact_without_one(self):
        jo = Contact.objects.create(name='Jo Sample')
        self.hook(inbound(sender='+16155550188'))
        self.client.post('/whirly/texts/with/+16155550188/', {'form': 'file', 'contact': jo.pk, 'show': ''})
        jo.refresh_from_db()
        self.assertEqual(jo.phone, '(615) 555-0188')

    def test_private_and_off(self):
        self.hook(inbound())
        for path in ('/whirly/texts/', f'/whirly/texts/with/{SAM}/'):
            self.assertEqual(Client().get(path).status_code, 403)
        with mock.patch.dict('os.environ', {'WHIRLY_TELNYX_KEY': ''}):
            self.assertContains(self.client.get('/whirly/texts/'), 'Texts are off')
            self.assertEqual(self.client.post('/whirly/texts/', {'to': SAM, 'text': 'hi'}).status_code, 400)
            self.assertIsNone(texts.catch_up())

    def test_the_public_terms(self):
        self.hook(inbound())
        terms, privacy = (Client().get(p).content.decode() for p in ('/whirly/texting/', '/whirly/texting/privacy/'))
        for words in ('STOP', 'HELP', 'Message frequency varies', 'data rates may apply', '/whirly/texting/privacy/'):
            self.assertIn(words, terms)
        self.assertIn('do not sell or share your mobile number', privacy)
        self.assertNotIn('304', terms + privacy)


class CatchUpTest(Base):

    def test_a_text_whose_webhook_never_got_here(self):
        texts.keep(inbound('m1'))
        texts.keep(outbound('s1', status='sent'))
        Text.objects.filter(telnyx_id='s1').update(at=datetime.now(timezone.utc) - timedelta(hours=1))
        listed = {'data': [{'uuid': i, 'direction': 'inbound'} for i in ('bad', 'm2', 'm1')]}
        with self.asked(answer(said=listed), answer(said={'data': inbound('m2', 'Missed me')}), answer(404),
                        answer(said={'data': outbound('s1', status='delivered')})) as ask:
            self.assertEqual(texts.catch_up(), 1)
            self.assertIsNone(texts.catch_up())                                     # not again so soon
        self.assertEqual(ask.call_args_list[0].kwargs['params']['filter[direction]'], 'inbound')
        self.assertEqual(Text.objects.get(telnyx_id='m2').text, 'Missed me')
        self.assertEqual(Text.objects.get(telnyx_id='s1').status, 'delivered')

    def test_telnyx_away_is_said_and_tried_again(self):
        with self.asked(requests.ConnectionError(), answer(said={'data': []})) as ask:
            self.assertEqual(texts.catch_up(), 0)
            self.assertIn('no answer', MailState.objects.get(name='texts').error)
            texts.catch_up()
        self.assertEqual(ask.call_count, 2)
        self.assertEqual(MailState.objects.get(name='texts').error, '')
