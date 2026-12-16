import os
import tempfile
from datetime import date
from io import StringIO

from django.core.management import call_command
from django.test import TestCase

from whirly.importing import column_map, import_contacts
from whirly.models import EPK, Contact, Note, Pitch, Scene, Show, Venue
from whirly.tests import DATABASES, places

# Sample rows, made up: no real person's details.
SHEET = """﻿Name,Venue,City,State,Email,Phone,Scene,Capacity,Notes
Pat Sample,The Sample Room,Tampa,FL,PAT@example.com,(555) 010-0001,Tampa Bay,120,books Thursdays
Lee Example,Example Hall,Nashville,TN,,555-010-0002,Nashville,300,
,,,,,,,,
Pat Sample,Second Sample Bar,St. Petersburg,FL,pat@example.com,,Tampa Bay,,also books this one
"""


class ShowStatusTests(TestCase):
    databases = DATABASES

    def setUp(self):
        self.scene = Scene.objects.create(name='Tampa Bay', wiki_title='St. Pete')
        self.venue = Venue.objects.create(name='The Sample Room', scene=self.scene)

    def test_a_date_is_public_only_once_confirmed(self):
        show = Show.objects.create(venue=self.venue, scene=self.scene, date=date(2027, 2, 1))
        for status in [Show.WANTED, Show.PITCHED, Show.HELD, Show.DECLINED, Show.CANCELLED]:
            show.status = status
            self.assertIsNone(show.public_date, status)
        for status in [Show.CONFIRMED, Show.PLAYED]:
            show.status = status
            self.assertEqual(show.public_date, date(2027, 2, 1))

    def test_the_usual_run(self):
        show = Show.objects.create(venue=self.venue)
        self.assertEqual(show.status, Show.WANTED)
        self.assertTrue(show.can_go_to(Show.PITCHED))
        self.assertFalse(show.can_go_to(Show.CONFIRMED))
        show.status = Show.PITCHED
        self.assertTrue(show.can_go_to(Show.HELD))
        self.assertTrue(show.can_go_to(Show.DECLINED))

    def test_a_status_change_is_kept_as_a_note(self):
        show = Show.objects.create(venue=self.venue)
        note = show.move_to(Show.PITCHED, said_by='skyler', note='sent the bluegrass EPK')
        show.refresh_from_db()
        self.assertEqual(show.status, Show.PITCHED)
        self.assertEqual(note.kind, Note.STATUS)
        self.assertEqual(note.body, 'wanted → pitched: sent the bluegrass EPK')
        self.assertEqual(list(show.whirly_notes.all()), [note])
        with self.assertRaises(ValueError):
            show.move_to('booked')

    def test_a_pitch_names_its_epk_and_buyer(self):
        show = Show.objects.create(venue=self.venue)
        buyer = Contact.objects.create(name='Pat Sample')
        epk = EPK.objects.create(name='Bluegrass', meant_for='bluegrass venues and festivals')
        Pitch.objects.create(show=show, contact=buyer, epk=epk, sent_on=date(2026, 12, 16))
        self.assertEqual(str(show.pitches.get()), 'Bluegrass to Pat Sample')
        self.assertEqual(list(buyer.pitches.all()), list(epk.pitches.all()))


class ImportTests(TestCase):
    databases = DATABASES

    def test_columns_are_matched_loosely(self):
        self.assertEqual(column_map(['Talent Buyer', 'E-mail', 'Cell', 'Club', 'State', 'Vibes']), {
            'Talent Buyer': 'name', 'E-mail': 'email', 'Cell': 'phone', 'Club': 'venue',
            'State': 'region', 'Vibes': None,
        })

    def test_a_sheet_is_read_in(self):
        report = import_contacts(SHEET)
        self.assertEqual((report.rows, report.skipped), (4, 1))
        self.assertEqual((report.contacts_made, report.contacts_added_to), (2, 1))
        self.assertEqual((report.venues_made, report.scenes_made), (3, 2))
        self.assertEqual(report.unknown_columns, ['Capacity'])

        pat = Contact.objects.get(email='pat@example.com')        # one Pat, by email, lower-cased
        self.assertEqual(pat.phone, '(555) 010-0001')
        self.assertEqual(sorted(v.name for v in pat.venues.all()), ['Second Sample Bar', 'The Sample Room'])
        self.assertEqual([s.name for s in pat.scenes.all()], ['Tampa Bay'])
        self.assertIn('books Thursdays', pat.notes)
        self.assertIn('also books this one', pat.notes)
        self.assertIn('Capacity: 120', pat.notes)                  # nothing in the sheet is lost
        room = Venue.objects.get(name='The Sample Room')
        self.assertEqual((room.scene.name, room.wiki_title), ('Tampa Bay', ''))
        # its town and state are public: not kept, but handed back as its PickiPedia infobox
        rooms = {p['name']: p for p in report.for_pickipedia}
        self.assertEqual(sorted(rooms), ['Example Hall', 'Nashville', 'Second Sample Bar', 'Tampa Bay', 'The Sample Room'])
        self.assertEqual(rooms['The Sample Room']['infobox'],
                         '{{Venue\n|city=Tampa\n|state=FL\n|scene=Tampa Bay\n}}')
        self.assertTrue(rooms['The Sample Room']['url'].endswith('/wiki/The_Sample_Room?action=edit'))
        for c in Contact.objects.all():
            self.assertNotIn('Tampa', c.notes)

    def test_a_page_on_pickipedia_is_linked_and_not_asked_for(self):
        with places(('venue', 'The Sample Room', {'city': 'Tampa', 'state': 'Florida'}),
                    ('scene', 'Tampa Bay', {'state': 'Florida'})):
            report = import_contacts(SHEET)
            room = Venue.objects.get(name='The Sample Room')
            self.assertEqual((room.wiki_title, room.where), ('The Sample Room', 'Tampa, Florida'))
            self.assertEqual(Scene.objects.get(name='Tampa Bay').wiki_title, 'Tampa Bay')
        self.assertNotIn('The Sample Room', [p['name'] for p in report.for_pickipedia])
        self.assertNotIn('Tampa Bay', [p['name'] for p in report.for_pickipedia])

    def test_the_same_sheet_twice_changes_nothing(self):
        import_contacts(SHEET)
        before = (Contact.objects.count(), Venue.objects.count(), Scene.objects.count(),
                  list(Contact.objects.order_by('pk').values_list('notes', flat=True)))
        import_contacts(SHEET)
        after = (Contact.objects.count(), Venue.objects.count(), Scene.objects.count(),
                 list(Contact.objects.order_by('pk').values_list('notes', flat=True)))
        self.assertEqual(before, after)

    def test_first_and_last_names_make_a_name(self):
        import_contacts('First Name,Last Name,Phone\nLee,Example,555-010-0002\n')
        self.assertEqual(Contact.objects.get().name, 'Lee Example')

    def test_a_dry_run_writes_nothing(self):
        report = import_contacts(SHEET, dry_run=True)
        self.assertEqual(report.contacts_made, 2)
        self.assertEqual(Contact.objects.count(), 0)
        self.assertEqual(Venue.objects.count(), 0)

    def test_the_command(self):
        with tempfile.NamedTemporaryFile('w', suffix='.csv', delete=False, encoding='utf-8') as f:
            f.write(SHEET)
        try:
            out = StringIO()
            call_command('whirly_import_contacts', f.name, '--dry-run', stdout=out)
            self.assertIn("'Capacity' → notes", out.getvalue())
            self.assertIn('Would make: 4 rows: 2 contacts made', out.getvalue())
            self.assertEqual(Contact.objects.count(), 0)
            call_command('whirly_import_contacts', f.name, stdout=StringIO())
            self.assertEqual(Contact.objects.count(), 2)
        finally:
            os.unlink(f.name)
