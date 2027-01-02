"""A contact's role becomes tags, and the station or venue typed in as text becomes one of their places (Justin,
24 Dec 2026). The two columns go in the next migration, by itself: Postgres won't alter a table in the transaction
that has just written rows pointing at it. Nothing is lost: a role too long to be a tag goes in the notes."""

import re

from django.db import migrations


def tags_and_rest(role):
    """('talent-buyer', 'owner'), '' for 'Talent buyer / owner'; what reads as a sentence is the rest."""
    slugs, rest = [], []
    for piece in re.split(r'\s*(?:[,;/&\n]|\band\b)\s*', role or ''):
        slug = re.sub(r'[^a-z0-9]+', '-', piece.lower()).strip('-')
        if not slug:
            continue
        if len(piece.split()) <= 3 and len(slug) <= 40:
            slugs.append(slug)
        else:
            rest.append(piece)
    return slugs, ', '.join(rest)


def move(apps, schema_editor):
    db = schema_editor.connection.alias
    Contact, Tag, Venue = (apps.get_model('whirly', m) for m in ('Contact', 'Tag', 'Venue'))
    for person in Contact.objects.using(db).exclude(role='', organization=''):
        slugs, rest = tags_and_rest(person.role)
        for slug in slugs:
            person.tags.add(Tag.objects.using(db).get_or_create(name=slug)[0])
        if rest:
            person.notes = '\n'.join(filter(None, [person.notes, f'Role: {person.role}']))
            person.save(using=db, update_fields=['notes'])
        name = person.organization.strip()
        if name and not person.venues.filter(name__iexact=name).exists():
            place = Venue.objects.using(db).filter(name__iexact=name).order_by('pk').first()
            person.venues.add(place or Venue.objects.using(db).create(name=name))


class Migration(migrations.Migration):

    dependencies = [('whirly', '0018_texts')]

    operations = [migrations.RunPython(move, migrations.RunPython.noop)]
