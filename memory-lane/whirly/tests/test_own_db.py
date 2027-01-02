"""Whirly's own database: the router, and moving the rows out of magenta's."""

import importlib
import unittest
from datetime import datetime, timezone
from io import StringIO

from django.conf import settings
from django.core.management import CommandError, call_command
from django.db import connections, router
from django.test import TransactionTestCase

from conversations.models import ThinkingEntity
from whirly.management.commands.whirly_move_to_own_db import SEEDED_TAGS, whirly_models
from whirly.models import Access, Contact, Scene, Show, Tag, Venue
from whirly.tests import DATABASES

OWN = 'whirly' in settings.DATABASES
THEN = datetime(2026, 12, 16, 19, 30, tzinfo=timezone.utc)


@unittest.skipUnless(OWN, 'settings name no whirly database')
class RouterTest(TransactionTestCase):
    databases = DATABASES

    def test_whirly_to_its_own_the_rest_to_magentas(self):
        self.assertEqual(router.db_for_write(Scene), 'whirly')
        self.assertEqual(router.db_for_read(Access), 'whirly')
        self.assertEqual(router.db_for_read(ThinkingEntity), 'default')
        self.assertTrue(router.allow_migrate('whirly', 'whirly'))
        self.assertFalse(router.allow_migrate('default', 'whirly'))
        self.assertFalse(router.allow_migrate('whirly', 'conversations'))
        Scene.objects.create(name='Sample Bay')
        self.assertEqual(Scene.objects.using('whirly').count(), 1)
        tables = connections['default'].introspection.table_names()
        self.assertNotIn('whirly_scene', tables)


@unittest.skipUnless(OWN, 'settings name no whirly database')
class MoveTest(TransactionTestCase):
    """magenta's database as it was before Whirly had its own: Whirly's tables, with rows, there."""

    databases = DATABASES

    def setUp(self):
        self.tearDown()
        self.old_tables()
        S = lambda m: m._base_manager.using('default')
        sc = S(Scene).create(name='Sample Bay')
        venue = S(Venue).create(name='The Sample Room', scene=sc)
        with connections['default'].cursor() as cursor:     # and a town, as Whirly kept until 0006
            cursor.execute("ALTER TABLE whirly_venue ADD COLUMN city varchar(200) NOT NULL DEFAULT ''")
            cursor.execute("UPDATE whirly_venue SET city = 'Tampa'")
        pat = S(Contact).create(name='Pat Sample', email='pat@example.com')
        pat.venues.add(venue)
        S(Show).create(scene=sc, venue=venue, status='confirmed', contact=pat, deal='$300')
        for name in ['justin', 'skyler', 'auntrhonda', 'rj']:
            S(Access).create(name=name, by='magent')
        S(Access).create(name='visitor', by='skyler')
        S(Access).update(created_at=THEN)
        with connections['default'].schema_editor() as editor:      # magenta's database a migration behind
            editor.remove_field(Show, Show._meta.get_field('maybe_dates'))
        Access._base_manager.using('whirly').all().delete()
        for name in ['justin', 'skyler', 'auntrhonda', 'rj']:          # as migrate --database whirly seeds them
            Access._base_manager.using('whirly').create(name=name, by='magent')

    def tearDown(self):
        with connections['default'].cursor() as cursor:
            for m in reversed(whirly_models()):
                cursor.execute(f'DROP TABLE IF EXISTS {m._meta.db_table}')

    def old_tables(self):
        with connections['default'].schema_editor() as editor:
            for m in whirly_models():
                if not m._meta.auto_created:
                    editor.create_model(m)                             # makes its m2m tables too

    def run_it(self):
        out = StringIO()
        call_command('whirly_move_to_own_db', stdout=out)
        return out.getvalue()

    def test_moved_ids_times_and_all_then_dropped(self):
        said = self.run_it()
        self.assertIn('Copied', said)
        self.assertIn('Dropped', said)
        W = lambda m: m._base_manager.using('whirly')
        show = W(Show).get()
        self.assertEqual((show.deal, show.contact.email, show.venue.name, show.maybe_dates), ('$300', 'pat@example.com', 'The Sample Room', []))
        self.assertEqual(list(W(Contact).get().venues.values_list('name', flat=True)), ['The Sample Room'])
        self.assertIn('{{Venue|city=Tampa}}', W(Venue).get().notes)        # the town, folded in, not lost
        self.assertEqual(sorted(W(Access).values_list('name', flat=True)), ['auntrhonda', 'justin', 'rj', 'skyler', 'visitor'])
        self.assertEqual(set(W(Access).values_list('created_at', flat=True)), {THEN})
        left = [t for t in connections['default'].introspection.table_names() if t.startswith('whirly_')]
        self.assertEqual(left, [])
        # a new row gets a fresh id, not one the copy used
        self.assertGreater(W(Scene).create(name='Another Sample').pk, W(Scene).get(name='Sample Bay').pk)
        self.assertIn('nothing to move', self.run_it())

    def test_a_source_older_than_the_tags_gets_the_seeded_tags_back(self):
        """magenta's tables from before migration 0009 have no tag tables, so the delete in _copy takes
        Whirly's seeded tags with it and the copy can't bring them back. 0009 seeds three tags and
        gives every contact the booking sheet's talent-buyer, so the move puts those back."""
        with connections['default'].cursor() as cursor:
            cursor.execute('DROP TABLE IF EXISTS whirly_contact_tags')
            cursor.execute('DROP TABLE IF EXISTS whirly_tag')
        said = self.run_it()
        self.assertIn('Copied', said)
        W = lambda m: m._base_manager.using('whirly')
        self.assertEqual(set(W(Tag).values_list('name', flat=True)), set(SEEDED_TAGS))
        self.assertEqual(list(W(Contact).get().tags.values_list('name', flat=True)), ['talent-buyer'])
        self.assertEqual(W(Show).get().deal, '$300')
        left = [t for t in connections['default'].introspection.table_names() if t.startswith('whirly_')]
        self.assertEqual(left, [])

    def test_the_seeded_tags_are_the_migrations(self):
        """The command's idea of a seeded tag is read from nowhere, so hold it to migration 0009's list."""
        first = importlib.import_module('whirly.migrations.0009_tags_media').FIRST_TAGS
        self.assertEqual(set(first), set(SEEDED_TAGS))

    def test_a_tag_a_person_added_is_not_a_seed(self):
        Tag._base_manager.using('whirly').create(name='someone-asked')
        with self.assertRaisesRegex(CommandError, 'a person looks'):
            self.run_it()
        self.assertIn('whirly_scene', connections['default'].introspection.table_names())

    def test_refuses_when_both_hold_different_rows(self):
        Scene._base_manager.using('whirly').create(name='Somewhere else')
        with self.assertRaisesRegex(CommandError, 'a person looks'):
            self.run_it()
        self.assertIn('whirly_scene', connections['default'].introspection.table_names())
        self.assertEqual(Show._base_manager.using('whirly').count(), 0)


@unittest.skipUnless(OWN, 'settings name no whirly database')
class UnreachableTest(TransactionTestCase):
    """A branch preview connects as a role with no CONNECT on Whirly's database: the pages say so."""

    databases = DATABASES

    def test_says_so(self):
        from unittest import mock
        from django.db import OperationalError
        from django.test import Client
        with mock.patch('whirly.views.EPK.objects.filter', side_effect=OperationalError('permission denied')):
            response = Client().get('/whirly/public/')
        self.assertEqual(response.status_code, 503)
        self.assertContains(response, "isn't here", status_code=503)
