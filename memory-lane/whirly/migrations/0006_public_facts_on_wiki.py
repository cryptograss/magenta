"""A venue's town, state, website and coordinates, and a scene's region and coordinates, live on
PickiPedia only (Justin, 16 Dec 2026). Whatever was typed into them here is folded into the row's notes
first (whirly/folding.py), and two venues that only the town told apart get it in their name."""

from django.db import migrations, models

from whirly.folding import GONE, fold


def fold_out(apps, schema_editor):
    db = schema_editor.connection.alias
    for model_name, table in (('Venue', 'whirly_venue'), ('Scene', 'whirly_scene')):
        template, columns = GONE[table]
        for row in apps.get_model('whirly', model_name).objects.using(db).all():
            notes = fold(row.notes, template, {param: getattr(row, col) for col, param in columns.items()})
            if notes != row.notes:
                row.notes = notes
                row.save(update_fields=['notes'])
    Venue = apps.get_model('whirly', 'Venue')
    seen = set()
    for venue in Venue.objects.using(db).order_by('pk'):
        key = (venue.name.lower(), venue.scene_id)
        if key in seen and venue.city:
            venue.name = f'{venue.name} ({venue.city})'[:200]
            venue.save(update_fields=['name'])
        seen.add((venue.name.lower(), venue.scene_id))


class Migration(migrations.Migration):

    dependencies = [
        ('whirly', '0005_calendar'),
    ]

    operations = [
        migrations.RunPython(fold_out, migrations.RunPython.noop),
        migrations.RemoveConstraint(model_name='venue', name='whirly_venue_name_city'),
        migrations.RemoveField(model_name='scene', name='region'),
        migrations.RemoveField(model_name='scene', name='latitude'),
        migrations.RemoveField(model_name='scene', name='longitude'),
        migrations.RemoveField(model_name='venue', name='city'),
        migrations.RemoveField(model_name='venue', name='region'),
        migrations.RemoveField(model_name='venue', name='website'),
        migrations.RemoveField(model_name='venue', name='latitude'),
        migrations.RemoveField(model_name='venue', name='longitude'),
        migrations.AlterField(
            model_name='scene', name='wiki_title',
            field=models.CharField(blank=True, max_length=255,
                                   help_text="Its PickiPedia page, e.g. 'St. Pete': its region and state are read from there."),
        ),
        migrations.AlterField(model_name='scene', name='notes', field=models.TextField(blank=True, help_text='Private.')),
        migrations.AlterField(model_name='venue', name='notes', field=models.TextField(blank=True, help_text='Private.')),
        migrations.AddConstraint(
            model_name='venue',
            constraint=models.UniqueConstraint(fields=('name', 'scene'), name='whirly_venue_name_scene'),
        ),
    ]
