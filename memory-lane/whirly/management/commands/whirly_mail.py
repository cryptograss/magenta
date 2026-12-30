"""Keep reading Whirly's Fastmail mailbox: read what changed, then wait for Fastmail to say something else did,
or five minutes, whichever comes first (whirly/mail.py). Runs as maybelle's whirly-mail container. Each time round
it also looks for texts whose webhook never got here (texts.catch_up, every ten minutes at most).

Without WHIRLY_JMAP_TOKEN it says so once an hour and reads nothing."""

import logging
import time

from django.core.management.base import BaseCommand

from whirly import jmap, mail, texts

logger = logging.getLogger(__name__)

WAIT = 300          # seconds between reads when Fastmail says nothing
LEAST = 15          # never read more often than this
BACKOFF = [30, 60, 120, 300, 600]


class Command(BaseCommand):
    help = "Keep reading Whirly's Fastmail mailbox into Whirly"

    def add_arguments(self, parser):
        parser.add_argument('--once', action='store_true', help='Read once and stop.')

    def handle(self, *args, once=False, **options):
        failures = 0
        client = None
        while True:
            try:
                missing = texts.catch_up()
                if missing:
                    self.stdout.write(f'whirly texts: kept {missing} whose webhook never got here')
            except Exception:                                 # whatever goes wrong with texts, mail is still read
                logger.exception('whirly texts: catching up')
            if not mail.on():
                self.stdout.write('whirly mail: no WHIRLY_JMAP_TOKEN, so nothing is read')
                if once:
                    return
                time.sleep(3600)
                continue
            began = time.monotonic()
            client = client or jmap.Client()
            kept = mail.read(client)
            error = mail.MailState.objects.get(name='email').error
            if error:
                failures += 1
                client = None                                 # ask for the session again next time
                self.stdout.write(f'whirly mail: {error}')
            else:
                failures = 0
                try:
                    again = mail.list_files_again(client)
                    if again is not None:
                        self.stdout.write(f'whirly mail: looked at the files of what was here again; {again} changed')
                    again = mail.sort_again(client)
                    if again is not None:
                        self.stdout.write(f'whirly mail: sorted what was here again, {again}, and fetched the junk')
                except jmap.JMAPError as e:
                    self.stdout.write(f"whirly mail: what was here isn't looked at again yet: {e}")
                mail.sweep_junk()
                if kept:
                    self.stdout.write(f'whirly mail: kept {kept}')
            if once:
                return
            if failures:
                time.sleep(BACKOFF[min(failures, len(BACKOFF)) - 1])
                continue
            client.wait(WAIT)
            spent = time.monotonic() - began
            if spent < LEAST:
                time.sleep(LEAST - spent)
