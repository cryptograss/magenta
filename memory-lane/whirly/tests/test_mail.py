"""Whirly's mail, against a pretend Fastmail that answers JMAP the way RFC 8620 and 8621 say."""

from unittest import mock

from django.core.cache import cache
from django.test import Client, TestCase

from conversations.models import ThinkingEntity
from conversations.services import mood_auth
from whirly import jmap, mail
from whirly.models import Contact, Mail, MailState, Show, Venue
from whirly.tests import DATABASES

SESSION = {
    'apiUrl': 'https://jmap.example/api/',
    'downloadUrl': 'https://jmap.example/download/{accountId}/{blobId}/{name}?type={type}',
    'eventSourceUrl': 'https://jmap.example/event/?types={types}&closeafter={closeafter}&ping={ping}',
    'primaryAccounts': {jmap.MAIL: 'u1', jmap.SUBMISSION: 'u1'},
}
BOXES = [{'id': 'b-in', 'name': 'Inbox', 'role': 'inbox'}, {'id': 'b-sent', 'name': 'Sent', 'role': 'sent'},
         {'id': 'b-drafts', 'name': 'Drafts', 'role': 'drafts'}, {'id': 'b-junk', 'name': 'Spam', 'role': 'junk'}]


def email(id, box='b-in', sender='buyer@galax.example', to='galax@booking.justinholmes.com', subject='Avails?',
          words='Do you have Aug 8?', html=False):
    return {
        'id': id, 'blobId': f'blob-{id}', 'threadId': f't-{subject}', 'mailboxIds': {box: True}, 'keywords': {},
        'receivedAt': '2026-12-17T21:40:00Z', 'messageId': [f'{id}@galax.example'], 'references': None,
        'from': [{'name': 'Sam Buyer', 'email': sender}], 'to': [{'name': None, 'email': to}], 'cc': None,
        'replyTo': None, 'subject': subject, 'attachments': [{'name': 'rider.pdf', 'type': 'application/pdf'}],
        'textBody': [{'partId': '1', 'type': 'text/html' if html else 'text/plain'}],
        'bodyValues': {'1': {'value': words}},
    }


class Fastmail:
    """A pretend Fastmail: the emails it holds, its state, and every call made to it."""

    def __init__(self, emails, state='s1'):
        self.emails = {e['id']: e for e in emails}
        self.state = state
        self.created_since = {}
        self.calls = []
        self.identities = [{'id': 'id-booking', 'email': 'booking@justinholmes.com', 'name': 'Booking'},
                           {'id': 'id-wild', 'email': '*@booking.justinholmes.com', 'name': 'Booking'}]
        self.refuse_changes = False

    def get(self, url, headers=None, timeout=None, **kw):
        assert headers['Authorization'] == 'Bearer sample-token'
        return mock.Mock(status_code=200, json=lambda: SESSION)

    def post(self, url, headers=None, json=None, timeout=None):
        assert url == SESSION['apiUrl'] and headers['Authorization'] == 'Bearer sample-token'
        out = []
        for name, args, tag in json['methodCalls']:
            self.calls.append((name, args, json['using']))
            assert args['accountId'] == 'u1'
            if name == 'Mailbox/get':
                out.append([name, {'list': BOXES, 'state': 'm1'}, tag])
            elif name == 'Email/get' and args['ids'] == []:
                out.append([name, {'list': [], 'state': self.state}, tag])
            elif name == 'Email/get':
                out.append([name, {'list': [self.emails[i] for i in args['ids'] if i in self.emails]}, tag])
            elif name == 'Email/query':
                out.append([name, {'ids': list(self.emails)[::-1][:args['limit']], 'queryState': 'q'}, tag])
            elif name == 'Email/changes':
                if self.refuse_changes:
                    out.append(['error', {'type': 'cannotCalculateChanges'}, tag])
                else:
                    out.append([name, {'oldState': args['sinceState'], 'newState': self.state,
                                       'created': self.created_since.get(args['sinceState'], []),
                                       'updated': [], 'destroyed': [], 'hasMoreChanges': False}, tag])
            elif name == 'Identity/get':
                assert jmap.SUBMISSION in json['using']
                out.append([name, {'list': self.identities}, tag])
            elif name == 'Email/set':
                out.append([name, {'created': {'draft': {'id': 'e-sent'}}}, tag])
            elif name == 'EmailSubmission/set':
                assert args['create']['send']['emailId'] == '#draft'
                out.append([name, {'created': {'send': {'id': 'sub1'}}}, tag])
        return mock.Mock(status_code=200, json=lambda: {'methodResponses': out})


class MailTest(TestCase):
    databases = DATABASES

    def setUp(self):
        cache.clear()
        justin = ThinkingEntity.objects.get_or_create(name='justin', defaults={'is_biological_human': True})[0]
        _, token = mood_auth.enrol_device(justin, 'laptop', tier='key')
        self.client = Client()
        self.client.cookies[mood_auth.COOKIE] = token
        self.sam = Contact.objects.create(name='Sam Buyer', email='Buyer@galax.example')
        self.env = mock.patch.dict('os.environ', {'WHIRLY_JMAP_TOKEN': 'sample-token'})
        self.env.start()
        self.addCleanup(self.env.stop)

    def fastmail(self, fm):
        return mock.patch.multiple('whirly.jmap.requests', get=fm.get, post=fm.post)

    def test_first_read_keeps_the_newest_and_files_by_sender(self):
        fm = Fastmail([email('e1'), email('e2', box='b-junk', subject='Win a prize'),
                       email('e3', box='b-sent', sender='booking@justinholmes.com', to='buyer@galax.example',
                             subject='Re: Avails?')])
        with self.fastmail(fm):
            self.assertEqual(mail.read(), 2)
        got = Mail.objects.get(jmap_id='e1')
        self.assertEqual((got.direction, got.ours, got.sender_email, got.contact), ('in', 'galax@booking.justinholmes.com',
                                                                                    'buyer@galax.example', self.sam))
        self.assertEqual((got.text, got.attachments, got.message_id), ('Do you have Aug 8?', ['rider.pdf'], 'e1@galax.example'))
        sent = Mail.objects.get(jmap_id='e3')
        self.assertEqual((sent.direction, sent.ours, sent.contact, sent.seen), ('out', 'booking@justinholmes.com', self.sam, True))
        self.assertFalse(Mail.objects.filter(jmap_id='e2').exists())            # junk stays out
        self.assertEqual(MailState.objects.get(name='email').value, 's1')

    def test_then_only_what_changed(self):
        fm = Fastmail([email('e1')])
        with self.fastmail(fm):
            mail.read()
            fm.emails['e4'] = email('e4', subject='Second', words='<p>Hold <b>Aug 9</b></p>', html=True)
            fm.created_since['s1'] = ['e4']
            fm.state = 's2'
            self.assertEqual(mail.read(), 1)
            self.assertEqual(mail.read(), 0)                                    # s2: nothing new, nothing twice
        self.assertEqual(Mail.objects.get(jmap_id='e4').text, 'Hold Aug 9')
        self.assertEqual(MailState.objects.get(name='email').value, 's2')
        self.assertIn('Email/changes', [c[0] for c in fm.calls])

    def test_too_old_a_state_reads_the_newest_again(self):
        fm = Fastmail([email('e1')])
        MailState.objects.create(name='email', value='ancient')
        fm.refuse_changes = True
        with self.fastmail(fm):
            self.assertEqual(mail.read(), 1)
        self.assertEqual(MailState.objects.get(name='email').value, 's1')

    def test_a_refused_token_is_said(self):
        with mock.patch('whirly.jmap.requests.get', return_value=mock.Mock(status_code=401)):
            self.assertEqual(mail.read(), 0)
        self.assertIn('unauthorized', MailState.objects.get(name='email').error)
        page = self.client.get('/whirly/mail/').content.decode()
        self.assertIn('Last read failed', page)

    def test_answer_from_the_address_it_came_to(self):
        fm = Fastmail([email('e1')])
        with self.fastmail(fm):
            mail.read()
            got = Mail.objects.get(jmap_id='e1')
            page = self.client.get(f'/whirly/mail/{got.pk}/').content.decode()
            self.assertIn('value="galax@booking.justinholmes.com"', page)          # from where it came
            self.assertIn('value="buyer@galax.example"', page)
            self.assertIn('value="Re: Avails?"', page)
            r = self.client.post(f'/whirly/mail/{got.pk}/', {
                'form': 'reply', 'sender': 'galax@booking.justinholmes.com', 'to': 'buyer@galax.example',
                'subject': 'Re: Avails?', 'text': 'Aug 8 works.'})
        self.assertEqual(r.status_code, 302)
        made = [args for name, args, _ in fm.calls if name == 'Email/set'][0]['create']['draft']
        self.assertEqual(made['from'][0]['email'], 'galax@booking.justinholmes.com')
        self.assertEqual(made['inReplyTo'], ['e1@galax.example'])
        self.assertEqual(made['bodyValues']['body']['value'], 'Aug 8 works.')
        submitted = [args for name, args, _ in fm.calls if name == 'EmailSubmission/set'][0]
        self.assertEqual(submitted['create']['send']['identityId'], 'id-wild')   # the *@booking. identity
        sent = Mail.objects.get(jmap_id='e-sent')
        self.assertEqual((sent.direction, sent.sent_by, sent.contact), ('out', 'justin', self.sam))
        self.assertTrue(Mail.objects.get(jmap_id='e1').seen)

    def test_not_from_someone_elses_address(self):
        fm = Fastmail([])
        with self.fastmail(fm):
            r = self.client.post('/whirly/mail/', {'sender': 'someone@gmail.example', 'to': 'buyer@galax.example',
                                                   'text': 'hi'})
            self.assertEqual(r.status_code, 400)
            fm.identities = [fm.identities[0]]
            cache.clear()
            r = self.client.post('/whirly/mail/', {'sender': 'merlefest@media.justinholmes.com',
                                                   'to': 'buyer@galax.example', 'text': 'hi'})
        self.assertEqual(r.status_code, 400)
        self.assertIn('no sending address for merlefest@media.justinholmes.com', r.content.decode())
        self.assertFalse([c for c in fm.calls if c[0] == 'EmailSubmission/set'])

    def test_file_under_a_show(self):
        fm = Fastmail([email('e1')])
        with self.fastmail(fm):
            mail.read()
        show = Show.objects.create(venue=Venue.objects.create(name='Sample Hall'))
        got = Mail.objects.get(jmap_id='e1')
        self.client.post(f'/whirly/mail/{got.pk}/', {'form': 'file', 'contact': self.sam.pk, 'show': show.pk})
        got.refresh_from_db()
        self.assertEqual(got.show, show)
        self.assertIn('Avails?', self.client.get(f'/whirly/contacts/{self.sam.pk}/').content.decode())

    def test_off_without_a_token(self):
        with mock.patch.dict('os.environ', {'WHIRLY_JMAP_TOKEN': ''}):
            page = self.client.get('/whirly/mail/').content.decode()
        self.assertIn('Mail is off', page)

    def test_private(self):
        self.assertEqual(Client().get('/whirly/mail/').status_code, 403)

    def test_waiting_ends_at_a_state_event(self):
        fm = Fastmail([])
        stream = mock.MagicMock(status_code=200)
        stream.__enter__.return_value = stream
        stream.iter_lines.return_value = iter([': ping', 'event: state', 'data: {"changed": {}}'])
        with mock.patch('whirly.jmap.requests.get', side_effect=[mock.Mock(status_code=200, json=lambda: SESSION),
                                                                  stream]) as get:
            self.assertTrue(jmap.Client().wait(300))
        url = get.call_args_list[1].args[0]
        self.assertEqual(url, 'https://jmap.example/event/?types=Email&closeafter=state&ping=60')

    def test_from_is_a_choice_of_our_addresses(self):
        fm = Fastmail([email('e1'), email('e2', to='news@elsewhere.example')])
        fm.identities.append({'id': 'id-media', 'email': 'media@justinholmes.com', 'name': 'Media'})
        with self.fastmail(fm):
            mail.read()
            self.assertEqual(mail.senders(), ['booking@justinholmes.com', 'media@justinholmes.com',
                                              'galax@booking.justinholmes.com'])
            got = Mail.objects.get(jmap_id='e1')
            page = self.client.get(f'/whirly/mail/{got.pk}/').content.decode()
        self.assertIn('<select id="m-from" name="sender" required>', page)
        self.assertIn('<option value="galax@booking.justinholmes.com" selected>', page)
        self.assertIn('<option value="media@justinholmes.com">', page)
        self.assertNotIn('<option value="news@elsewhere.example"', page)
