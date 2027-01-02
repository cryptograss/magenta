"""Whirly's first people: the contemplation's three (Justin, Skyler, Aunt Rhonda), and R.J. at Skyler's word
(#interfaces.other-web, 16 Dec 2026). From here on, they add and take off others at /whirly/people/."""

from django.db import migrations

FIRST = [
    ('justin', 'named in Cryptograss/Whirly (contemplation)'),
    ('skyler', 'named in Cryptograss/Whirly (contemplation)'),
    ('auntrhonda', 'named in Cryptograss/Whirly (contemplation)'),
    ('rj', "Skyler's word, 16 Dec 2026; Justin: 'Yes, for sure'"),
]


def add(apps, schema_editor):
    Access = apps.get_model('whirly', 'Access')
    for name, note in FIRST:
        if not Access.objects.filter(name=name).exists():
            Access.objects.create(name=name, allowed=True, by='magent', note=note)


def remove(apps, schema_editor):
    Access = apps.get_model('whirly', 'Access')
    Access.objects.filter(by='magent', name__in=[n for n, _ in FIRST]).delete()


class Migration(migrations.Migration):
    dependencies = [('whirly', '0002_access')]
    operations = [migrations.RunPython(add, remove)]
