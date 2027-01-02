"""An email saved as a .eml file, read into a Note (Justin, 16 Dec 2026: "can I upload a .eml file for
email correspondence?").

Kept: who it was from and to, when it was sent, its subject, and its words: the plain-text part, or
the HTML part made plain when there's no other. Not kept: attachments (their names are listed), and
the file itself. The words are as sent, quoted replies and all.
"""

import html
import re
from dataclasses import dataclass, field
from email import policy
from email.parser import BytesParser
from email.utils import getaddresses, parsedate_to_datetime

MAX_BYTES = 10 * 1024 * 1024


@dataclass
class Email:
    subject: str = ''
    sender: str = ''
    to: str = ''
    cc: str = ''
    sent_at: object = None
    text: str = ''
    addresses: set = field(default_factory=set)      # every address it was from, to or copied to, lower case
    attachments: list = field(default_factory=list)

    def note_body(self):
        head = [f'{k}: {v}' for k, v in [('Subject', self.subject), ('From', self.sender), ('To', self.to),
                                         ('Cc', self.cc)] if v]
        tail = [f"Attachments, not kept: {', '.join(self.attachments)}"] if self.attachments else []
        return '\n'.join(head + [''] + [self.text.strip() or '(no words)'] + ([''] + tail if tail else []))


def _plain(markup):
    markup = re.sub(r'(?is)<(script|style|head)\b.*?</\1>', '', markup)
    markup = re.sub(r'(?i)<br\s*/?>|</(p|div|tr|li|h\d|blockquote)>', '\n', markup)
    text = html.unescape(re.sub(r'<[^>]+>', '', markup))
    text = re.sub(r'[ \t\xa0]+', ' ', text)
    return re.sub(r'\n\s*\n\s*\n+', '\n\n', text).strip()


def _header(msg, name):
    return ' '.join(str(msg.get(name, '') or '').split())


def read(data):
    """An Email from a .eml file's bytes. ValueError if it isn't one."""
    if len(data) > MAX_BYTES:
        raise ValueError('bigger than 10 MB')
    msg = BytesParser(policy=policy.default).parsebytes(data)
    if not (msg.get('From') or msg.get('Subject') or msg.get('Date')):
        raise ValueError("no From, Subject or Date: it doesn't read as an email")
    found = Email(subject=_header(msg, 'Subject'), sender=_header(msg, 'From'),
                  to=_header(msg, 'To'), cc=_header(msg, 'Cc'))
    try:
        found.sent_at = parsedate_to_datetime(msg['Date']) if msg.get('Date') else None
    except (TypeError, ValueError):
        found.sent_at = None
    if found.sent_at is not None and found.sent_at.tzinfo is None:
        from datetime import timezone
        found.sent_at = found.sent_at.replace(tzinfo=timezone.utc)
    present = [str(msg[h]) for h in ('From', 'To', 'Cc', 'Reply-To') if msg.get(h)]   # an empty one fails them all
    for _, addr in getaddresses(present):
        if addr and '@' in addr:
            found.addresses.add(addr.lower())
    body = msg.get_body(preferencelist=('plain', 'html'))
    if body is not None:
        try:
            content = body.get_content()
        except (LookupError, UnicodeError):
            content = body.get_payload(decode=True).decode('utf-8', 'replace')
        found.text = _plain(content) if body.get_content_type() == 'text/html' else content
    found.attachments = [part.get_filename() or part.get_content_type() for part in msg.iter_attachments()]
    return found
