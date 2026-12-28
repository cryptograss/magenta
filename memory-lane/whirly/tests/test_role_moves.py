"""A contact's role and typed-in station become tags and places (migration 0019), and nothing is lost."""

from importlib import import_module

from django.db import connections, router
from django.db.migrations.executor import MigrationExecutor
from django.test import SimpleTestCase, TransactionTestCase

from whirly.models import Contact
from whirly.tests import DATABASES


class TagsTest(SimpleTestCase):

    def test_what_a_role_becomes(self):
        split = import_module('whirly.migrations.0019_role_and_organization_move').tags_and_rest
        for role, expected in {'Talent buyer': (['talent-buyer'], ''), 'DJ / host': (['dj', 'host'], ''), '': ([], ''),
                               'Owner and booker': (['owner', 'booker'], ''),
                               'does the sound there on Fridays': ([], 'does the sound there on Fridays')}.items():
            self.assertEqual(split(role), expected, role)


class MovedTest(TransactionTestCase):
    databases = DATABASES

    def test_moved(self):
        db = router.db_for_write(Contact)
        there = MigrationExecutor(connections[db])
        there.migrate([('whirly', '0018_texts')])
        old = there.loader.project_state([('whirly', '0018_texts')]).apps
        Was, Room = old.get_model('whirly', 'Contact'), old.get_model('whirly', 'Venue')
        Room.objects.using(db).create(name='Sample Hall')
        Was.objects.using(db).create(name='Jo', role='Talent buyer', organization='sample hall')
        Was.objects.using(db).create(name='Al', role='does the sound there on Fridays', organization='WSMP', notes='Kind.')
        Was.objects.using(db).create(name='Bo')
        back = MigrationExecutor(connections[db])
        back.migrate(back.loader.graph.leaf_nodes('whirly'))
        jo, al, bo = (Contact.objects.get(name=n) for n in ('Jo', 'Al', 'Bo'))
        self.assertEqual((jo.places, [t.name for t in jo.tags.all()], jo.notes), (['Sample Hall'], ['talent-buyer'], ''))
        self.assertEqual((al.places, al.tags.count(), al.notes), (['WSMP'], 0, 'Kind.\nRole: does the sound there on Fridays'))
        self.assertEqual((bo.places, bo.tags.count(), bo.notes), ([], 0, ''))
