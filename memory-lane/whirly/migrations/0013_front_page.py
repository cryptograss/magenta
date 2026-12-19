# The front page: what's pasted and read (Intake), Whirly's settings (Pref), a show's times and merch (Justin, 19 Dec 2026).

from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('whirly', '0012_no_inboxes'),
    ]

    operations = [
        migrations.CreateModel(
            name='Intake',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('text', models.TextField()),
                ('public', models.BooleanField(default=False)),
                ('state', models.CharField(choices=[('read', 'Read'), ('asked', 'Asked'), ('answered', 'Answered'), ('refused', 'Not asked')], default='read', max_length=10)),
                ('how', models.CharField(blank=True, help_text="'model', 'plain', or the emergent that read it.", max_length=100)),
                ('proposals', models.JSONField(blank=True, default=list)),
                ('note', models.TextField(blank=True, help_text='What the reader said beside its proposals, or why it was not asked.')),
                ('mood', models.CharField(blank=True, max_length=200)),
                ('line', models.CharField(blank=True, help_text="The task line's message id, in the Mood.", max_length=40)),
                ('by', models.CharField(blank=True, max_length=100)),
                ('created_at', models.DateTimeField(auto_now_add=True)),
                ('answered_at', models.DateTimeField(blank=True, null=True)),
            ],
            options={
                'ordering': ['-created_at', '-id'],
            },
        ),
        migrations.CreateModel(
            name='Pref',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('key', models.CharField(max_length=50, unique=True)),
                ('value', models.TextField(blank=True)),
                ('by', models.CharField(blank=True, max_length=100)),
                ('updated_at', models.DateTimeField(auto_now=True)),
            ],
        ),
        migrations.AddField(
            model_name='show',
            name='doors_time',
            field=models.TimeField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name='show',
            name='set_stones',
            field=models.BooleanField(default=False),
        ),
        migrations.AddField(
            model_name='show',
            name='show_time',
            field=models.TimeField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name='show',
            name='ticket_stubs',
            field=models.BooleanField(default=False),
        ),
        migrations.AddField(
            model_name='show',
            name='time_zone',
            field=models.CharField(blank=True, help_text="The venue's time zone, e.g. 'America/New_York'; blank: the band's.", max_length=64),
        ),
    ]
