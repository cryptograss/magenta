"""Migration 0006: a venue's town and the like leave Whirly for PickiPedia, folded into notes first."""

import unittest

from django.conf import settings
from django.db import connections
from django.db.migrations.executor import MigrationExecutor
from django.test import TransactionTestCase

from whirly.folding import HEAD, fold
from whirly.tests import DATABASES

ALIAS = 'whirly' if 'whirly' in settings.DATABASES else 'default'


class FoldTest(unittest.TestCase):
    def test_nothing_to_fold_leaves_notes_alone(self):
        self.assertEqual(fold('ours', 'Venue', {'city': '', 'lat': None}), 'ours')

    def test_folded_as_the_infobox_to_paste(self):
        self.assertEqual(fold('ours', 'Venue', {'city': 'Tampa', 'state': 'FL', 'lat': None}),
                         f'ours\n{HEAD}\n{{{{Venue|city=Tampa|state=FL}}}}')


class MigrationTest(TransactionTestCase):
    databases = DATABASES

    def migrate(self, target):
        executor = MigrationExecutor(connections[ALIAS])
        executor.loader.build_graph()
        executor.migrate([('whirly', target)])
        return executor.loader.project_state([('whirly', target)]).apps

    def tearDown(self):
        self.migrate('0006_public_facts_on_wiki')

    def test_what_was_typed_is_folded_and_two_rooms_kept_apart(self):
        old = self.migrate('0005_calendar')
        Scene, Venue = old.get_model('whirly', 'Scene'), old.get_model('whirly', 'Venue')
        bay = Scene.objects.using(ALIAS).create(name='Sample Bay', region='Florida')
        Venue.objects.using(ALIAS).create(name='The Room', city='Tampa', website='https://room.example', scene=bay,
                                          notes='load in round back')
        Venue.objects.using(ALIAS).create(name='The Room', city='Clearwater', scene=bay)
        Venue.objects.using(ALIAS).create(name='Plain Hall')
        new = self.migrate('0006_public_facts_on_wiki')
        Scene, Venue = new.get_model('whirly', 'Scene'), new.get_model('whirly', 'Venue')
        rooms = {v.name: v.notes for v in Venue.objects.using(ALIAS).all()}
        self.assertEqual(sorted(rooms), ['Plain Hall', 'The Room', 'The Room (Clearwater)'])
        self.assertEqual(rooms['The Room'],
                         f'load in round back\n{HEAD}\n{{{{Venue|city=Tampa|website=https://room.example}}}}')
        self.assertEqual(rooms['Plain Hall'], '')
        self.assertIn('{{Scene|region=Florida}}', Scene.objects.using(ALIAS).get().notes)
