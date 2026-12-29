"""Whirly's mail on the pages of the shows and venues it's about, and what comes first, newsletters and junk (Justin,
#interfaces.whirly, 29 Dec 2026). Against test_mail.py's pretend Fastmail."""

from datetime import timedelta

from django.urls import reverse
from django.utils import timezone

from whirly import mail
from whirly.models import Contact, Mail, Pitch, Show, Venue

from .test_mail import Fastmail, MailCase, email

LIST = {'header:List-Unsubscribe:asURLs': ['https://list.example/off']}


class SortingTest(MailCase):
    def setUp(self):
        super().setUp()
        self.room = Venue.objects.create(name='Sample Hall')
        self.sam.venues.add(self.room)
        self.show = Show.objects.create(venue=self.room, status=Show.PITCHED)

    def read(self, *emails, fm=None):
        fm = fm or Fastmail(list(emails))
        with self.fastmail(fm):
            mail.read()
        return fm

    def post(self, fm, name, args=(), **data):
        with self.fastmail(fm):
            return self.client.post(reverse(name, args=args), data)

    def of(self, id):
        return Mail.objects.get(jmap_id=id)

    # --- on a show's page, and a venue's ---

    def test_a_venues_people_write_on_its_shows(self):
        self.read(email('e1'), email('e2', sender='other@else.example', subject='Hello'))
        page = self.client.get(reverse('whirly:show', args=[self.show.pk])).content.decode()
        self.assertIn('Avails?', page)
        self.assertNotIn('Hello', page)
        self.assertIn('Avails?', self.client.get(reverse('whirly:venue', args=[self.room.pk])).content.decode())
        for name in ('whirly:front', 'whirly:board'):
            self.assertIn('✉ 1', self.client.get(reverse(name)).content.decode())
        self.client.get(reverse('whirly:mail_item', args=[self.of('e1').pk]))          # read
        self.assertNotIn('✉ 1', self.client.get(reverse('whirly:board')).content.decode())

    def test_filed_under_one_show_its_thread_leaves_the_others(self):
        other = Show.objects.create(venue=self.room, status=Show.WANTED)
        fm = self.read(email('e1'), email('e2'))
        self.assertEqual([s.new_mail for s in mail.mark_new([self.show, other])], [2, 2])
        self.post(fm, 'whirly:mail_item', [self.of('e1').pk], form='file', contact=self.sam.pk, show=other.pk)
        self.assertEqual({m.show for m in Mail.objects.all()}, {other})
        self.assertEqual(Mail.objects.about(self.show).count(), 0)
        self.assertEqual([s.new_mail for s in mail.mark_new([self.show, other])], [0, 2])
        self.assertEqual(Mail.objects.about(other).count(), 2)
        fm.emails['e3'], fm.created_since, fm.state = email('e3'), {'s1': ['e3']}, 's2'
        self.read(fm=fm)
        self.assertEqual(self.of('e3').show, other)                                       # the next in the thread too

    def test_whom_it_was_pitched_to_and_who_books_it(self):
        ann, bo = (Contact.objects.create(name=n, email=f'{n}@x.example') for n in ('ann', 'bo'))
        show = Show.objects.create(status=Show.HELD, contact=ann)
        Pitch.objects.create(show=show, contact=bo)
        self.read(email('e1', sender='ann@x.example', subject='A'), email('e2', sender='bo@x.example', subject='B'))
        self.assertEqual({m.subject for m in Mail.objects.about(show)}, {'A', 'B'})
        self.assertEqual([s.new_mail for s in mail.mark_new([show, self.show])], [2, 0])

    def test_a_show_long_over_takes_no_more(self):
        self.show.move_to(Show.DECLINED)
        self.show.whirly_notes.update(created_at=timezone.now() - timedelta(90))
        self.read(email('e1'), email('e2'))
        Mail.objects.filter(jmap_id='e1').update(received_at=timezone.now())
        Mail.objects.filter(jmap_id='e2').update(received_at=timezone.now() - timedelta(80))
        self.assertEqual([m.jmap_id for m in Mail.objects.about(self.show)], ['e2'])
        self.assertEqual(mail.mark_new([self.show])[0].new_mail, 0)

    def test_mail_that_came_before_the_contact(self):
        self.read(email('e1', sender='New@place.example'))
        new = Contact.objects.create(name='New Person', email='new@place.example')
        self.assertEqual(self.of('e1').contact, new)

    def test_written_from_a_show_it_is_filed_there(self):
        fm = Fastmail([])
        page = self.client.get(reverse('whirly:mail') + f'?write=buyer@galax.example&show={self.show.pk}').content.decode()
        self.assertIn(f'name="show" value="{self.show.pk}"', page)
        self.post(fm, 'whirly:mail', sender='booking@justinholmes.com', to='buyer@galax.example', subject='Hi', text='Hello',
                  show=self.show.pk)
        self.assertEqual(self.of('e-sent').show, self.show)

    # --- what comes first ---

    def test_what_comes_first(self):
        Mail.objects.create(jmap_id='ours', direction=Mail.OUT, thread_id='t-Re: pitch', to='x@new.example')
        self.read(email('known'), email('reply', sender='x@new.example', subject='Re: pitch'),
                  email('stranger', sender='y@new.example', subject='Gig?'),
                  {**email('news', sender='z@list.example', subject='Our news'), **LIST},
                  {**email('hall', subject='Hall news'), **LIST})
        self.assertEqual({m.jmap_id: m.why for m in Mail.objects.filter(direction=Mail.IN)},
                         {'known': 'from a contact', 'reply': 'an answer to us', 'stranger': '', 'news': '', 'hall': ''})
        self.assertEqual({m.jmap_id for m in Mail.objects.first_class()}, {'known', 'reply'})
        self.assertEqual({m.jmap_id for m in Mail.objects.came()}, {'known', 'reply', 'stranger'})
        self.assertEqual({m.jmap_id for m in Mail.objects.newsletters()}, {'news', 'hall'})
        inbox = self.client.get(reverse('whirly:mail')).content.decode()
        self.assertLess(inbox.index('⭐ Priority</td>'), inbox.index('The rest</td>'))
        self.assertLess(inbox.index('The rest</td>'), inbox.index('Gig?'))
        self.assertNotIn('Our news', inbox)
        self.assertIn('Our news', self.client.get(reverse('whirly:mail') + '?news=1').content.decode())

    def test_star_and_unstar_by_hand(self):
        fm = self.read(email('known'), {**email('news', sender='z@list.example', subject='Our news'), **LIST})
        self.post(fm, 'whirly:mail_item', [self.of('known').pk], form='unstar')
        self.post(fm, 'whirly:mail', form='ticked', do='star', mail=[self.of('news').pk])
        self.assertEqual({m.jmap_id for m in Mail.objects.first_class()}, {'news'})
        self.assertEqual((self.of('known').why, self.of('news').why), ('', 'starred by one of us'))
        self.assertEqual({m.jmap_id for m in Mail.objects.came()}, {'known', 'news'})

    # --- junk ---

    def test_fastmails_junk_is_kept_apart_and_said_if_we_know_them(self):
        fm = self.read(email('win', box='b-junk', sender='win@prize.example', subject='Win'),
                       email('sam', box='b-junk', subject='Contract'))
        self.assertEqual(Mail.objects.here().count(), 0)
        page = self.client.get(reverse('whirly:mail')).content.decode()
        self.assertNotIn('Contract', page)
        self.assertIn('1 from someone we know', page)
        self.assertIn('Contract', self.client.get(reverse('whirly:mail') + '?junk=1').content.decode())
        self.assertNotIn('Contract', self.client.get(reverse('whirly:show', args=[self.show.pk])).content.decode())
        self.assertNotIn('/file/0/', self.client.get(reverse('whirly:mail_item', args=[self.of('win').pk])).content.decode())
        self.post(fm, 'whirly:mail_item', [self.of('sam').pk], form='not-junk')
        self.assertEqual({m.jmap_id for m in Mail.objects.here()}, {'sam'})
        self.assertEqual((fm.emails['sam']['mailboxIds'], fm.emails['sam']['keywords/$notjunk'], fm.emails['sam']['keywords/$junk']),
                         ({'b-in': True}, True, None))

    def test_a_persons_word_holds_for_the_address(self):
        fm = self.read(email('one', sender='Pest@ads.example', subject='Ads'))
        self.post(fm, 'whirly:mail', form='ticked', do='junk', mail=[self.of('one').pk])
        self.assertEqual(self.of('one').junked_by, 'justin')
        self.assertEqual((fm.emails['one']['mailboxIds'], fm.emails['one']['keywords/$junk']), ({'b-junk': True}, True))
        fm.emails['two'], fm.created_since, fm.state = email('two', sender='pest@ads.example', subject='More'), {'s1': ['two']}, 's2'
        self.read(fm=fm)
        self.assertEqual(self.of('two').junked_by, 'justin')
        self.assertEqual(fm.emails['two']['mailboxIds'], {'b-junk': True})
        self.post(fm, 'whirly:mail', form='ticked', do='not-junk', mail=[self.of('two').pk])
        self.assertEqual(mail.blocker('pest@ads.example'), '')

    def test_a_contacts_address_is_never_shut_out(self):
        fm = self.read(email('forged'))
        self.post(fm, 'whirly:mail_item', [self.of('forged').pk], form='junk')
        self.assertIsNotNone(self.of('forged').junked_at)
        fm.emails['real'], fm.created_since, fm.state = email('real', subject='Really'), {'s1': ['real']}, 's2'
        self.read(fm=fm)
        self.assertIsNone(self.of('real').junked_at)

    def test_what_fastmail_wont_move_is_not_called_junk(self):
        fm = self.read(email('one', sender='pest@ads.example'))
        fm.stuck.add('one')
        self.assertEqual(self.post(fm, 'whirly:mail_item', [self.of('one').pk], form='junk').status_code, 400)
        self.assertIsNone(self.of('one').junked_at)

    def test_fastmails_junk_goes_after_a_month_and_ours_stays(self):
        old = timezone.now() - timedelta(31)
        for n, by in enumerate(('', 'justin')):
            Mail.objects.create(jmap_id=f'j{n}', junked_at=old, junked_by=by)
        Mail.objects.create(jmap_id='new', junked_at=timezone.now())
        mail.sweep_junk()
        self.assertEqual({m.jmap_id for m in Mail.objects.all()}, {'j1', 'new'})

    # --- what was here before ---

    def test_what_was_here_is_sorted_once(self):
        fm = self.read(email('a'), {**email('news', sender='z@list.example', subject='Our news'), **LIST})
        Mail.objects.update(bulk=False, contact=None)
        Mail.objects.create(jmap_id='ours', direction=Mail.OUT, thread_id='t-Avails?', received_at=self.of('a').received_at - timedelta(1))
        fm.emails['old-junk'] = email('old-junk', box='b-junk', sender='w@prize.example', subject='Win')
        with self.fastmail(fm):
            self.assertEqual(mail.sort_again(), 2)
            self.assertIsNone(mail.sort_again())
        a = self.of('a')
        self.assertEqual((a.contact, a.answers, a.bulk), (self.sam, True, False))
        self.assertTrue(self.of('news').bulk)
        self.assertIsNotNone(self.of('old-junk').junked_at)
