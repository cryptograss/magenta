"""Whirly's own mailbox at Fastmail, over JMAP (RFC 8620, RFC 8621): reading what arrives and sending from it
(Justin, #interfaces.other-web, 17 Dec 2026).

The mailbox is the `whirly` user's, on Justin's Fastmail account: booking@ and media@justinholmes.com, and
anything@booking. or @media.justinholmes.com (Fastmail's subdomain addressing). Its API token is that user's
alone, so it can't read Justin's own mail. It comes from WHIRLY_JMAP_TOKEN; without one, Whirly's mail is off.

Only the calls Whirly needs: the session, Mailbox/get, Email/query, Email/changes, Email/get, Identity/get,
and Email/set, to move an email and (with EmailSubmission/set) to send; and a blob up or down, for an email's files.
"""

import logging
import os
from urllib.parse import quote

import requests

logger = logging.getLogger(__name__)

SESSION_URL = os.getenv('WHIRLY_JMAP_SESSION_URL', 'https://api.fastmail.com/jmap/session')
CORE = 'urn:ietf:params:jmap:core'
MAIL = 'urn:ietf:params:jmap:mail'
SUBMISSION = 'urn:ietf:params:jmap:submission'
TIMEOUT = 30
FILE_TIMEOUT = 90                # a file up or down; gunicorn gives a request 120 s


class JMAPError(Exception):
    """A JMAP method answered with an error, or the server couldn't be asked. `kind` is JMAP's error type."""

    def __init__(self, kind, detail=''):
        super().__init__(f'{kind}: {detail}' if detail else kind)
        self.kind = kind


def token():
    return os.getenv('WHIRLY_JMAP_TOKEN', '').strip()


class Client:
    def __init__(self, bearer=None, session_url=SESSION_URL):
        self.bearer = bearer if bearer is not None else token()
        self.session_url = session_url
        self._session = None
        self._mailboxes = None

    def _headers(self):
        return {'Authorization': f'Bearer {self.bearer}'}

    @property
    def session(self):
        if self._session is None:
            try:
                r = requests.get(self.session_url, headers=self._headers(), timeout=TIMEOUT)
            except requests.RequestException as e:
                raise JMAPError('unreachable', e.__class__.__name__)
            if r.status_code in (401, 403):
                raise JMAPError('unauthorized', 'the token was refused')
            if r.status_code != 200:
                raise JMAPError('session', f'HTTP {r.status_code}')
            self._session = r.json()
        return self._session

    @property
    def account(self):
        try:
            return self.session['primaryAccounts'][MAIL]
        except KeyError:
            raise JMAPError('session', 'no mail account for this token')

    def call(self, *calls, using=(CORE, MAIL)):
        """Make the method calls, given as (name, arguments) with accountId filled in; returns each call's answer, its
        arguments, in order. An error answer raises JMAPError.

        A call may be answered twice: EmailSubmission/set's onSuccessUpdateEmail makes an Email/set of its own, answered
        after it under the same id (RFC 8621, 7.5). By then the call itself is done, so that second answer is only
        logged if it went wrong."""
        method_calls = [[name, {'accountId': self.account, **args}, f'c{n}'] for n, (name, args) in enumerate(calls)]
        try:
            r = requests.post(self.session['apiUrl'], headers=self._headers(), timeout=TIMEOUT,
                              json={'using': list(using), 'methodCalls': method_calls})
        except requests.RequestException as e:
            raise JMAPError('unreachable', e.__class__.__name__)
        if r.status_code != 200:
            raise JMAPError('request', f'HTTP {r.status_code}')
        answers = {}
        for name, args, tag in r.json().get('methodResponses', []):
            if tag in answers:
                if name == 'error' or args.get('notUpdated'):
                    logger.warning('whirly mail: done, but not what follows from it: %s', args.get('type') or args['notUpdated'])
                continue
            if name == 'error':
                raise JMAPError(args.get('type', 'error'), args.get('description', ''))
            answers[tag] = args
        return list(answers.values())

    # --- reading ---

    def mailboxes(self):
        """{role: id} for the mailboxes that have a role (inbox, sent, drafts, junk, trash, archive)."""
        if self._mailboxes is None:
            (got,) = self.call(('Mailbox/get', {'ids': None, 'properties': ['id', 'name', 'role']}))
            self._mailboxes = {m['role']: m['id'] for m in got.get('list', []) if m.get('role')}
        return self._mailboxes

    def state(self):
        """Email's state now, to read changes from."""
        (got,) = self.call(('Email/get', {'ids': [], 'properties': ['id']}))
        return got['state']

    def latest(self, limit, box=None):
        """The ids of the newest `limit` emails (in the mailbox of that id, if one is given), newest first."""
        (got,) = self.call(('Email/query', {**({'filter': {'inMailbox': box}} if box else {}),
                                            'sort': [{'property': 'receivedAt', 'isAscending': False}], 'limit': limit}))
        return got.get('ids', [])

    def changes(self, since):
        """(created ids, new state) since a state. JMAPError('cannotCalculateChanges') if it's too old."""
        created, state = [], since
        for _ in range(50):
            (got,) = self.call(('Email/changes', {'sinceState': state, 'maxChanges': 500}))
            created += got.get('created', [])
            state = got['newState']
            if not got.get('hasMoreChanges'):
                break
        return created, state

    # What a mailing list says of itself (RFC 2369, RFC 2919), in the forms RFC 8621 4.1.2 allows each.
    BULK_HEADERS = ['header:List-Unsubscribe:asURLs', 'header:List-Id:asText', 'header:Precedence:asText']
    PROPERTIES = ['id', 'blobId', 'threadId', 'mailboxIds', 'keywords', 'receivedAt', 'sentAt', 'messageId',
                  'inReplyTo', 'references', 'from', 'to', 'cc', 'replyTo', 'subject', 'textBody', 'bodyValues',
                  'attachments', *BULK_HEADERS]

    def emails(self, ids):
        """The emails, as JMAP gives them, with their text parts' words in bodyValues."""
        out = []
        for start in range(0, len(ids), 50):
            (got,) = self.call(('Email/get', {'ids': ids[start:start + 50], 'properties': self.PROPERTIES,
                                              'fetchTextBodyValues': True, 'maxBodyValueBytes': 256_000}))
            out += got.get('list', [])
        return out

    # --- moving ---

    def move(self, ids, role, keywords=None):
        """Put emails in the mailbox with this role, and in no other; and set or clear `keywords` ({'$junk': True}). Returns {id: error type} for those it couldn't
        move; 'notFound' is one the mailbox hasn't got any more."""
        box = self.mailboxes().get(role)
        if not box:
            raise JMAPError('mailboxes', f'no {role} mailbox')
        failed = {}
        patch = {'mailboxIds': {box: True}, **{f'keywords/{k}': True if on else None for k, on in (keywords or {}).items()}}
        for start in range(0, len(ids), 200):
            (got,) = self.call(('Email/set', {'update': {i: patch for i in ids[start:start + 200]}}))
            failed.update({i: why.get('type', 'error') for i, why in (got.get('notUpdated') or {}).items()})
        return failed

    # --- files ---

    def download(self, blob_id, name='file', type='application/octet-stream'):
        """A blob's bytes as a streaming response, to be read with iter_content and closed."""
        url = self.session.get('downloadUrl')
        if not url:
            raise JMAPError('download', 'Fastmail gave no download address')
        for key, value in (('accountId', self.account), ('blobId', blob_id), ('name', name), ('type', type)):
            url = url.replace('{%s}' % key, quote(value, safe=''))
        try:
            r = requests.get(url, headers=self._headers(), stream=True, timeout=FILE_TIMEOUT)
        except requests.RequestException as e:
            raise JMAPError('unreachable', e.__class__.__name__)
        if r.status_code != 200:
            r.close()
            raise JMAPError('download', f'HTTP {r.status_code}')
        return r

    def upload(self, data, type):
        """Give Fastmail a file (an open one, or bytes) to attach; returns its blobId."""
        url = self.session.get('uploadUrl')
        if not url:
            raise JMAPError('upload', 'Fastmail gave no upload address')
        try:
            r = requests.post(url.replace('{accountId}', quote(self.account, safe='')), data=data,
                              headers={**self._headers(), 'Content-Type': type}, timeout=FILE_TIMEOUT)
        except requests.RequestException as e:
            raise JMAPError('unreachable', e.__class__.__name__)
        if r.status_code not in (200, 201):
            raise JMAPError('upload', f'HTTP {r.status_code}')
        try:
            return r.json()['blobId']
        except (ValueError, KeyError):
            raise JMAPError('upload', 'no blobId in the answer')

    # --- sending ---

    def identities(self):
        """[(id, email, name)]: the addresses this user may send from. An email of '*@domain' is any address there."""
        (got,) = self.call(('Identity/get', {'ids': None}), using=(CORE, MAIL, SUBMISSION))
        return [(i['id'], i.get('email', ''), i.get('name', '')) for i in got.get('list', [])]

    def send(self, identity_id, sender, to, subject, text, in_reply_to=None, references=None, name='',
             files=()):
        """Send a plain-text email, with files already uploaded ({blobId, name, type}); it lands in Sent.
        Returns what Fastmail says of the new email: its id, threadId and blobId."""
        boxes = self.mailboxes()
        drafts, sent = boxes.get('drafts'), boxes.get('sent')
        if not drafts or not sent:
            raise JMAPError('mailboxes', 'no Drafts or Sent mailbox')
        email = {
            'mailboxIds': {drafts: True},
            'keywords': {'$draft': True, '$seen': True},
            'from': [{'name': name, 'email': sender}],
            'to': [{'name': None, 'email': a} for a in to],
            'subject': subject,
            'bodyValues': {'body': {'value': text}},
            'textBody': [{'partId': 'body', 'type': 'text/plain'}],
        }
        if files:
            email['attachments'] = [{'blobId': f['blobId'], 'name': f['name'], 'type': f['type'],
                                     'disposition': 'attachment'} for f in files]
        if in_reply_to:
            email['inReplyTo'] = [in_reply_to]
            email['references'] = list(references or []) + ([in_reply_to] if in_reply_to not in (references or []) else [])
        made, submitted = self.call(
            ('Email/set', {'create': {'draft': email}}),
            ('EmailSubmission/set', {
                'create': {'send': {'emailId': '#draft', 'identityId': identity_id}},
                'onSuccessUpdateEmail': {'#send': {f'mailboxIds/{drafts}': None, f'mailboxIds/{sent}': True,
                                                   'keywords/$draft': None}},
            }),
            using=(CORE, MAIL, SUBMISSION))
        if 'draft' not in (made.get('created') or {}):
            raise JMAPError('notCreated', str((made.get('notCreated') or {}).get('draft', {}).get('type', '')))
        if 'send' not in (submitted.get('created') or {}):
            why = (submitted.get('notCreated') or {}).get('send', {})
            raise JMAPError(why.get('type', 'notSent'), why.get('description', ''))
        return made['created']['draft']

    # --- waiting ---

    def wait(self, seconds):
        """Wait up to `seconds` for Fastmail to say an email changed (its event source); True if it did."""
        url = self.session.get('eventSourceUrl')
        if not url:
            return False
        url = url.replace('{types}', 'Email').replace('{closeafter}', 'state').replace('{ping}', '60')
        try:
            with requests.get(url, headers={**self._headers(), 'Accept': 'text/event-stream'}, stream=True,
                              timeout=(TIMEOUT, min(seconds, 150))) as r:
                if r.status_code != 200:
                    return False
                for line in r.iter_lines(decode_unicode=True):
                    if line and line.startswith('event:') and line.split(':', 1)[1].strip() == 'state':
                        return True
        except requests.RequestException:
            return False
        return False
