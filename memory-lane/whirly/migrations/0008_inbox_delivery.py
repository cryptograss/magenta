"""Inboxes: an address that mail can be posted to, and every POST kept as it came (Justin, #interfaces.other-web,
17 Dec 2026), to learn what NearlyFreeSpeech's "forward email to a URL" sends."""

from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):

    dependencies = [
        ('whirly', '0007_show_type_sound_lights'),
    ]

    operations = [
        migrations.CreateModel(
            name='Inbox',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('name', models.CharField(help_text="Which address points here, e.g. 'nfsn-test@justinholmes.com'.", max_length=100, unique=True)),
                ('token', models.CharField(max_length=64, unique=True)),
                ('on', models.BooleanField(default=True)),
                ('made_by', models.CharField(blank=True, max_length=100)),
                ('created_at', models.DateTimeField(auto_now_add=True)),
            ],
            options={'ordering': ['name'], 'verbose_name_plural': 'inboxes'},
        ),
        migrations.CreateModel(
            name='Delivery',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('answered', models.PositiveSmallIntegerField(help_text='The status we answered with: 200 kept, 503 inbox off.')),
                ('method', models.CharField(max_length=10)),
                ('query', models.TextField(blank=True)),
                ('headers', models.JSONField(default=dict)),
                ('body', models.BinaryField()),
                ('size', models.PositiveIntegerField(help_text='Bytes of body received (more than kept, if it was cut).')),
                ('cut', models.BooleanField(default=False, help_text='Longer than we keep; the body is its start.')),
                ('received_at', models.DateTimeField(auto_now_add=True, db_index=True)),
                ('inbox', models.ForeignKey(null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='deliveries', to='whirly.inbox')),
            ],
            options={'ordering': ['-received_at', '-id'], 'verbose_name_plural': 'deliveries'},
        ),
    ]
