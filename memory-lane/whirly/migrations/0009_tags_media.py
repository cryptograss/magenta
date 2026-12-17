"""Contacts get tags (talent-buyer, radio-dj, podcast-host) and a website; radio play, podcasts, press and press
releases get tables of their own (Justin, #interfaces.other-web, 17 Dec 2026). Everyone in the contacts so far
came from the booking sheet, so each is tagged talent-buyer."""

from django.db import migrations, models
import django.db.models.deletion

FIRST_TAGS = ['talent-buyer', 'radio-dj', 'podcast-host']


def first_tags(apps, schema_editor):
    db = schema_editor.connection.alias
    Tag = apps.get_model('whirly', 'Tag')
    Contact = apps.get_model('whirly', 'Contact')
    tags = {name: Tag.objects.using(db).get_or_create(name=name)[0] for name in FIRST_TAGS}
    for contact in Contact.objects.using(db).all():
        contact.tags.add(tags['talent-buyer'])


class Migration(migrations.Migration):

    dependencies = [
        ('whirly', '0008_inbox_delivery'),
    ]

    operations = [
        migrations.CreateModel(
            name='Tag',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('name', models.SlugField(help_text="Lower case, hyphens: 'radio-dj'.", max_length=40, unique=True)),
            ],
            options={'ordering': ['name']},
        ),
        migrations.AddField(
            model_name='contact',
            name='website',
            field=models.URLField(blank=True),
        ),
        migrations.AddField(
            model_name='contact',
            name='tags',
            field=models.ManyToManyField(blank=True, related_name='contacts', to='whirly.tag'),
        ),
        migrations.CreateModel(
            name='PressRelease',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('title', models.CharField(max_length=200)),
                ('issued_on', models.DateField(blank=True, null=True)),
                ('url', models.URLField(blank=True, help_text='Where it lives, if anywhere.')),
                ('body', models.TextField(blank=True)),
                ('notes', models.TextField(blank=True)),
                ('created_at', models.DateTimeField(auto_now_add=True)),
            ],
            options={'ordering': ['-issued_on', '-created_at']},
        ),
        migrations.CreateModel(
            name='MediaItem',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('kind', models.CharField(choices=[('radio', 'Radio play'), ('podcast', 'Podcast'), ('press', 'Press'), ('video', 'TV or video'), ('other', 'Other')], default='press', max_length=20)),
                ('status', models.CharField(choices=[('pitched', 'Pitched'), ('booked', 'Booked'), ('out', 'Aired or out'), ('declined', 'Declined'), ('quiet', 'No answer')], db_index=True, default='pitched', max_length=20)),
                ('outlet', models.CharField(blank=True, help_text='The station, the show, the podcast, the paper.', max_length=200)),
                ('title', models.CharField(blank=True, help_text='The episode, the article, the song played.', max_length=200)),
                ('date', models.DateField(blank=True, help_text='When it airs or came out; when pitched, until then.', null=True)),
                ('url', models.URLField(blank=True)),
                ('notes', models.TextField(blank=True)),
                ('created_at', models.DateTimeField(auto_now_add=True)),
                ('updated_at', models.DateTimeField(auto_now=True)),
                ('contact', models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='media', to='whirly.contact')),
                ('press_release', models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='sent', to='whirly.pressrelease')),
            ],
            options={'verbose_name': 'media item', 'ordering': ['-date', '-created_at']},
        ),
        migrations.RunPython(first_tags, migrations.RunPython.noop),
    ]
