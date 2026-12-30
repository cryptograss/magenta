"""Whirly's mail, against a pretend Fastmail that answers JMAP the way RFC 8620 and 8621 say."""

from unittest import mock

from django.core.cache import cache
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client, TestCase

from conversations.models import ThinkingEntity
from conversations.services import mood_auth
from whirly import jmap, mail
from whirly.models import Contact, Mail, MailFolder, MailState, Show, Venue
from whirly.tests import DATABASES

SESSION = {
    'apiUrl': 'https://jmap.example/api/',
    'downloadUrl': 'https://jmap.example/download/{accountId}/{blobId}/{name}?type={type}',
    'uploadUrl': 'https://jmap.example/upload/{accountId}/',
    'eventSourceUrl': 'https://jmap.example/event/?types={types}&closeafter={closeafter}&ping={ping}',
    'primaryAccounts': {jmap.MAIL: 'u1', jmap.SUBMISSION: 'u1'},
}
BOXES = [{'id': 'b-in', 'name': 'Inbox', 'role': 'inbox'}, {'id': 'b-sent', 'name': 'Sent', 'role': 'sent'},
         {'id': 'b-drafts', 'name': 'Drafts', 'role': 'drafts'}, {'id': 'b-junk', 'name': 'Spam', 'role': 'junk'},
         {'id': 'b-trash', 'name': 'Trash', 'role': 'trash'}]


def email(id, box='b-in', sender='buyer@galax.example', to='galax@booking.justinholmes.com', subject='Avails?',
          words='Do you have Aug 8?', html=False):
    return {
        'id': id, 'blobId': f'blob-{id}', 'threadId': f't-{subject}', 'mailboxIds': {box: True}, 'keywords': {},
        'receivedAt': '2026-12-17T21:40:00Z', 'messageId': [f'{id}@galax.example'], 'references': None,
        'from': [{'name': 'Sam Buyer', 'email': sender}], 'to': [{'name': None, 'email': to}], 'cc': None,
        'replyTo': None, 'subject': subject, 'attachments': [{'name': 'rider.pdf', 'type': 'application/pdf', 'size': 2048, 'blobId': 'blob-rider'}],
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
        self.blobs = {'blob-rider': b'%PDF sample'}
        self.uploads = []
        self.upload_status = 201
        self.stuck = set()                       # ids it won't move
        self.on_submit = lambda: None            # what happens elsewhere just as it sends
        self.moved_to_sent = ['Email/set', {'updated': {'e-sent': None}, 'notUpdated': None}]

    def get(self, url, headers=None, timeout=None, **kw):
        assert headers['Authorization'] == 'Bearer sample-token'
        if '/download/' in url:
            self.downloaded = url
            blob = self.blobs.get(url.split('/')[5])
            got = mock.MagicMock(status_code=200 if blob is not None else 404)
            got.iter_content = lambda size: iter([blob])
            return got
        return mock.Mock(status_code=200, json=lambda: SESSION)

    def post(self, url, headers=None, json=None, timeout=None, data=None):
        if '/upload/' in url:
            assert url == 'https://jmap.example/upload/u1/' and headers['Authorization'] == 'Bearer sample-token'
            self.uploads.append((headers['Content-Type'], data.read()))
            n = len(self.uploads)
            return mock.Mock(status_code=self.upload_status, json=lambda: {'blobId': f'up-{n}'})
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
                box = args.get('filter', {}).get('inMailbox')
                ids = [i for i, e in self.emails.items() if not box or box in e['mailboxIds']]
                out.append([name, {'ids': ids[::-1][:args['limit']], 'queryState': 'q'}, tag])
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
            elif name == 'Email/set' and 'update' in args:
                done, failed = {}, {}
                for i, patch in args['update'].items():
                    if i in self.stuck or i not in self.emails:
                        failed[i] = {'type': 'forbidden' if i in self.stuck else 'notFound'}
                    else:
                        self.emails[i].update(patch)
                        done[i] = None
                out.append([name, {'updated': done, 'notUpdated': failed or None}, tag])
            elif name == 'Email/set':
                self.emails['e-sent'] = {**email('e-sent', box='b-sent', sender='booking@justinholmes.com',
                                                 to='buyer@galax.example', subject='Sent'), 'threadId': 't-new'}
                out.append([name, {'created': {'draft': {'id': 'e-sent', 'threadId': 't-new', 'blobId': 'blob-new',
                                                         'size': 900}}}, tag])
            elif name == 'EmailSubmission/set':
                assert args['create']['send']['emailId'] == '#draft'
                self.on_submit()
                out.append([name, {'created': {'send': {'id': 'sub1'}}}, tag])
                # onSuccessUpdateEmail is an Email/set of its own, answered under the same id (RFC 8621, 7.5).
                out.append(self.moved_to_sent + [tag])
        return mock.Mock(status_code=200, json=lambda: {'methodResponses': out})


class MailCase(TestCase):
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


class MailTest(MailCase):
    def test_first_read_keeps_the_newest_and_files_by_sender(self):
        fm = Fastmail([email('e1'), email('e2', box='b-junk', subject='Win a prize'),
                       email('e3', box='b-sent', sender='booking@justinholmes.com', to='buyer@galax.example',
                             subject='Re: Avails?')])
        with self.fastmail(fm):
            self.assertEqual(mail.read(), 3)
        got = Mail.objects.get(jmap_id='e1')
        self.assertEqual((got.direction, got.ours, got.sender_email, got.contact), ('in', 'galax@booking.justinholmes.com',
                                                                                    'buyer@galax.example', self.sam))
        self.assertEqual((got.text, got.attachments, got.message_id), ('Do you have Aug 8?', [{'name': 'rider.pdf', 'type': 'application/pdf', 'size': 2048}], 'e1@galax.example'))
        sent = Mail.objects.get(jmap_id='e3')
        self.assertEqual((sent.direction, sent.ours, sent.contact, sent.seen), ('out', 'booking@justinholmes.com', self.sam, True))
        self.assertEqual({m.jmap_id for m in Mail.objects.here()}, {'e1', 'e3'})        # junk is kept apart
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

    # --- one sent, and the reader that hears of it too (auntrhonda, #interfaces.whirly, 30 Dec 2026) ---

    NEW = {'sender': 'booking@justinholmes.com', 'to': 'buyer@galax.example', 'subject': 'Avails', 'text': 'Aug 8?'}

    def test_a_new_email_goes_and_its_page_opens(self):
        fm = Fastmail([])
        with self.fastmail(fm):
            r = self.client.post('/whirly/mail/', self.NEW, follow=True)
            self.assertEqual(r.status_code, 200)
            sent = Mail.objects.get()
            self.assertEqual((sent.thread_id, sent.blob_id, sent.sent_by, sent.message_id), ('t-new', 'blob-new', 'justin', ''))
            mail.read()                                                          # and its Message-ID, once read
        sent = Mail.objects.get()
        self.assertEqual((sent.message_id, sent.sent_by, sent.text), ('e-sent@galax.example', 'justin', 'Aug 8?'))

    def test_the_reader_kept_it_first(self):
        fm = Fastmail([])
        fm.on_submit = lambda: mail.read()
        with self.fastmail(fm):
            r = self.client.post('/whirly/mail/', self.NEW)
        self.assertEqual(r.status_code, 302)
        sent = Mail.objects.get()
        self.assertEqual((sent.sent_by, sent.contact, sent.message_id), ('justin', self.sam, 'e-sent@galax.example'))

    def test_the_reader_loses_the_race_and_reads_on(self):
        fm = Fastmail([email('e1'), email('e2')])
        keep = mail.keep

        def beaten(one, boxes):
            if one['id'] == 'e1':
                Mail.objects.create(jmap_id='e1')
                return Mail.objects.create(jmap_id='e1')
            return keep(one, boxes)
        with self.fastmail(fm), mock.patch('whirly.mail.keep', beaten):
            self.assertEqual(mail.read(), 1)
        self.assertTrue(Mail.objects.filter(jmap_id='e2').exists())

    def test_sent_but_left_in_drafts_is_still_sent(self):
        fm = Fastmail([])
        fm.moved_to_sent = ['error', {'type': 'serverFail'}]
        with self.fastmail(fm), self.assertLogs('whirly.jmap', 'WARNING'):
            r = self.client.post('/whirly/mail/', self.NEW)
        self.assertEqual(r.status_code, 302)
        self.assertEqual(Mail.objects.get().sent_by, 'justin')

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

    # --- files (22 Dec 2026) ---

    def test_a_file_that_came_opens_from_the_mailbox(self):
        fm = Fastmail([email('e1')])
        with self.fastmail(fm):
            mail.read()
            got = Mail.objects.get(jmap_id='e1')
            page = self.client.get(f'/whirly/mail/{got.pk}/').content.decode()
            self.assertIn(f'href="/whirly/mail/{got.pk}/file/0/"', page)
            r = self.client.get(f'/whirly/mail/{got.pk}/file/0/')
            self.assertEqual(b''.join(r.streaming_content), b'%PDF sample')
            self.assertEqual(self.client.get(f'/whirly/mail/{got.pk}/file/1/').status_code, 404)
            fm.emails.clear()                                                    # deleted at Fastmail
            self.assertEqual(self.client.get(f'/whirly/mail/{got.pk}/file/0/').status_code, 404)
            self.assertEqual(Client().get(f'/whirly/mail/{got.pk}/file/0/').status_code, 403)
        self.assertEqual((r['Content-Type'], r['Content-Disposition'], r['X-Content-Type-Options']),
                         ('application/pdf', 'inline; filename="rider.pdf"', 'nosniff'))
        self.assertEqual(fm.downloaded, 'https://jmap.example/download/u1/blob-rider/rider.pdf?type=application%2Fpdf')

    def test_what_could_run_as_magenta_is_only_saved(self):
        for kind, name in [('text/html', 'x.html'), ('image/svg+xml', 'x.svg'), ('text/html\r\nX: y', '../a\r\nb.html')]:
            one = email('e1')
            one['attachments'] = [{'name': name, 'type': kind, 'size': 3, 'blobId': 'blob-x'}]
            fm = Fastmail([one])
            fm.blobs['blob-x'] = b'<b>'
            Mail.objects.all().delete()
            MailState.objects.all().delete()
            with self.fastmail(fm):
                mail.read()
                r = self.client.get(f'/whirly/mail/{Mail.objects.get().pk}/file/0/')
            self.assertEqual(r.status_code, 200)
            self.assertTrue(r['Content-Disposition'].startswith('attachment'), r['Content-Disposition'])
            self.assertNotIn('X', r.headers)

    def test_a_photo_set_among_the_words_is_a_file_too(self):
        one = email('e1')                                                        # as an iPhone sends one
        one['textBody'].append({'partId': '2', 'type': 'image/jpeg', 'name': 'IMG_1.jpeg', 'size': 9, 'blobId': 'blob-photo'})
        fm = Fastmail([one])
        fm.blobs['blob-photo'] = b'photo'
        with self.fastmail(fm):
            mail.read()
            got = Mail.objects.get()
            self.assertEqual([f['name'] for f in got.files], ['rider.pdf', 'IMG_1.jpeg'])
            r = self.client.get(f'/whirly/mail/{got.pk}/file/1/')
            self.assertEqual(b''.join(r.streaming_content), b'photo')

    def test_mail_kept_by_name_alone_is_looked_at_again_once(self):
        old = Mail.objects.create(jmap_id='e1', attachments=['rider.pdf'])
        fm = Fastmail([email('e1')])
        with self.fastmail(fm):
            self.assertIn('rider.pdf', self.client.get(f'/whirly/mail/{old.pk}/').content.decode())
            self.assertEqual(mail.list_files_again(), 1)
            self.assertIsNone(mail.list_files_again())
        old.refresh_from_db()
        self.assertEqual(old.attachments[0]['size'], 2048)

    def test_send_with_files(self):
        fm = Fastmail([])
        with self.fastmail(fm):
            r = self.client.post('/whirly/mail/', {
                'sender': 'booking@justinholmes.com', 'to': 'buyer@galax.example', 'subject': 'Rider', 'text': 'Attached.',
                'files': [SimpleUploadedFile('stage plot.pdf', b'%PDF', 'application/pdf'),
                          SimpleUploadedFile('band.jpg', b'jpg', 'image/jpeg')]})
        self.assertEqual(r.status_code, 302)
        self.assertEqual(fm.uploads, [('application/pdf', b'%PDF'), ('image/jpeg', b'jpg')])
        made = [args for name, args, _ in fm.calls if name == 'Email/set'][0]['create']['draft']
        self.assertEqual(made['attachments'], [
            {'blobId': 'up-1', 'name': 'stage plot.pdf', 'type': 'application/pdf', 'disposition': 'attachment'},
            {'blobId': 'up-2', 'name': 'band.jpg', 'type': 'image/jpeg', 'disposition': 'attachment'}])
        self.assertEqual(Mail.objects.get().attachments[0], {'name': 'stage plot.pdf', 'type': 'application/pdf', 'size': 4})

    def test_nothing_is_sent_when_a_file_wont_go(self):
        fm = Fastmail([])
        fm.upload_status = 413
        form = {'sender': 'booking@justinholmes.com', 'to': 'buyer@galax.example', 'text': 'Attached.'}
        with self.fastmail(fm):
            r = self.client.post('/whirly/mail/', {**form, 'files': SimpleUploadedFile('a.pdf', b'%PDF')})
            self.assertContains(r, 'Pick the files again', status_code=400)
            with mock.patch('whirly.mail.MAX_FILES_BYTES', 3):
                r = self.client.post('/whirly/mail/', {**form, 'files': SimpleUploadedFile('a.pdf', b'%PDF')})
            self.assertContains(r, 'together', status_code=400)
        self.assertEqual(len(fm.uploads), 1)                                     # too big: not even given to Fastmail
        self.assertFalse([c for c in fm.calls if c[0] == 'Email/set'])
        self.assertFalse(Mail.objects.exists())

    # --- deleting, and folders (auntrhonda, 23 Dec 2026) ---

    def rows(self, query=''):
        """The subjects listed on the mail page, in this view."""
        return [m.subject for m in self.client.get(f'/whirly/mail/{query}').context['items']]

    def two(self):
        fm = Fastmail([email('e1', subject='One'), email('e2', subject='Two')])
        with self.fastmail(fm):
            mail.read()
        return fm, Mail.objects.get(jmap_id='e1'), Mail.objects.get(jmap_id='e2')

    def test_delete_one_and_put_it_back(self):
        fm, one, _ = self.two()
        with self.fastmail(fm):
            r = self.client.post(f'/whirly/mail/{one.pk}/', {'form': 'delete'})
            self.assertRedirects(r, '/whirly/mail/')
            self.assertEqual(fm.emails['e1']['mailboxIds'], {'b-trash': True})
            self.assertEqual((self.rows(), self.rows('?all=1'), self.rows('?trash=1')), (['Two'], ['Two'], ['One']))
            self.assertEqual([m.subject for m in self.client.get(f'/whirly/contacts/{self.sam.pk}/').context['mail']], ['Two'])
            front = self.client.get('/whirly/').context
            self.assertEqual(([m.subject for m in front['mail_in']], front['unseen']), (['Two'], 1))
            self.assertContains(self.client.get(f'/whirly/mail/{one.pk}/'), 'justin deleted it')
            fm.refuse_changes = True                                             # everything read again: still deleted
            mail.read()
            self.assertEqual(self.rows(), ['Two'])
            self.client.post(f'/whirly/mail/{one.pk}/', {'form': 'back'})
        self.assertEqual(fm.emails['e1']['mailboxIds'], {'b-in': True})
        self.assertEqual((sorted(self.rows()), self.rows('?trash=1')), (['One', 'Two'], []))

    def test_delete_several(self):
        fm, one, two = self.two()
        fm.emails.pop('e2')                                                      # gone from Fastmail already
        with self.fastmail(fm):
            r = self.client.post('/whirly/mail/?all=1', {'form': 'ticked', 'do': 'delete', 'mail': [one.pk, two.pk]})
            self.assertRedirects(r, '/whirly/mail/?all=1')
            self.assertEqual(self.rows(), [])
            self.client.post('/whirly/mail/?trash=1', {'form': 'ticked', 'do': 'back', 'mail': [one.pk, two.pk]})
            self.assertEqual(len(self.rows()), 2)

    def test_one_we_sent_goes_back_to_sent(self):
        fm = Fastmail([email('e3', box='b-sent', sender='booking@justinholmes.com', to='buyer@galax.example')])
        with self.fastmail(fm):
            mail.read()
            self.assertEqual((self.rows(), self.rows('?dir=out')), ([], ['Avails?']))
            sent = Mail.objects.get()
            self.client.post(f'/whirly/mail/{sent.pk}/', {'form': 'delete'})
            self.assertEqual(self.rows('?dir=out'), [])
            self.client.post(f'/whirly/mail/{sent.pk}/', {'form': 'back'})
        self.assertEqual(fm.emails['e3']['mailboxIds'], {'b-sent': True})

    def test_what_fastmail_wont_delete_stays(self):
        fm, one, two = self.two()
        fm.stuck = {'e1'}
        with self.fastmail(fm):
            r = self.client.post('/whirly/mail/', {'form': 'ticked', 'do': 'delete', 'mail': [one.pk, two.pk]})
            self.assertContains(r, 'delete all of that: forbidden', status_code=400)
            self.assertEqual(self.rows(), ['One'])
        with mock.patch('whirly.jmap.requests.get', return_value=mock.Mock(status_code=401)):
            r = self.client.post(f'/whirly/mail/{one.pk}/', {'form': 'delete'})
            self.assertContains(r, 'unauthorized', status_code=400)
        one.refresh_from_db()
        self.assertIsNone(one.trashed_at)

    def test_folders(self):
        fm, one, two = self.two()
        with self.fastmail(fm):
            tick = {'form': 'ticked', 'do': 'move', 'mail': [one.pk]}
            self.assertContains(self.client.post('/whirly/mail/', tick), 'Pick a folder', status_code=400)
            self.assertContains(self.client.post('/whirly/mail/', {**tick, 'mail': []}), 'Tick an email', status_code=400)
            self.client.post('/whirly/mail/', {**tick, 'new_folder': ' Festivals '})
            folder = MailFolder.objects.get()
            self.assertEqual((folder.name, folder.created_by), ('Festivals', 'justin'))
            self.assertEqual((self.rows(), self.rows(f'?folder={folder.pk}'), len(self.rows('?all=1'))), (['Two'], ['One'], 2))
            self.assertContains(self.client.get('/whirly/mail/'), 'Festivals <span class="muted">1, 1 new</span>')
            self.client.post(f'/whirly/mail/{two.pk}/', {'form': 'file', 'folder': '', 'new_folder': 'festivals'})
            self.assertEqual((MailFolder.objects.count(), self.rows()), (1, []))   # the same folder, whatever the capitals
            self.client.post(f'/whirly/mail/{two.pk}/', {'form': 'file', 'folder': 'inbox'})
            self.assertEqual(self.rows(), ['Two'])
            r = self.client.post(f'/whirly/mail/{one.pk}/', {'form': 'delete'})
            self.assertRedirects(r, f'/whirly/mail/?folder={folder.pk}')
            self.client.post(f'/whirly/mail/{one.pk}/', {'form': 'back'})
            self.assertEqual(self.rows(f'?folder={folder.pk}'), ['One'])          # back in the folder it was in
        self.assertFalse([c for c in fm.calls if c[0] == 'Email/set' and folder.name in str(c)])

    def test_add_rename_and_remove_a_folder(self):
        fm, one, _ = self.two()
        with self.fastmail(fm):
            self.client.post('/whirly/mail/', {'form': 'folder_add', 'new_folder': 'Venues'})
            self.client.post('/whirly/mail/', {'form': 'folder_add', 'new_folder': 'Press'})
            venues = MailFolder.objects.get(name='Venues')
            at, edit = f'/whirly/mail/?folder={venues.pk}', {'form': 'folder_edit', 'pk': venues.pk}
            r = self.client.post(at, {**edit, 'do': 'rename', 'name': 'press'})
            self.assertContains(r, 'already a folder', status_code=400)
            self.assertRedirects(self.client.post(at, {**edit, 'do': 'rename', 'name': 'Rooms'}), at)
            Mail.objects.filter(pk=one.pk).update(folder=venues)
            self.assertRedirects(self.client.post(at, {**edit, 'do': 'remove'}), '/whirly/mail/')
            self.assertEqual(sorted(self.rows()), ['One', 'Two'])
            self.assertEqual(self.client.get(at).status_code, 404)
        self.assertEqual(list(MailFolder.objects.values_list('name', flat=True)), ['Press'])
