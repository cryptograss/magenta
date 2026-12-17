# Whirly's own mailbox at Fastmail, read over JMAP (Justin, #interfaces.other-web, 17 Dec 2026).

import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('whirly', '0010_contact_socials'),
    ]

    operations = [
        migrations.CreateModel(
            name='MailState',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('name', models.CharField(max_length=50, unique=True)),
                ('value', models.CharField(blank=True, max_length=200)),
                ('checked_at', models.DateTimeField(blank=True, null=True)),
                ('error', models.TextField(blank=True)),
            ],
        ),
        migrations.CreateModel(
            name='Mail',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('jmap_id', models.CharField(max_length=100, unique=True)),
                ('thread_id', models.CharField(blank=True, db_index=True, max_length=100)),
                ('blob_id', models.CharField(blank=True, max_length=200)),
                ('direction', models.CharField(choices=[('in', 'Received'), ('out', 'Sent')], default='in', max_length=3)),
                ('ours', models.CharField(blank=True, db_index=True, help_text='Which of our addresses: the one it was sent to, or sent from.', max_length=254)),
                ('sender', models.CharField(blank=True, max_length=500)),
                ('sender_email', models.CharField(blank=True, db_index=True, max_length=254)),
                ('reply_to', models.CharField(blank=True, max_length=254)),
                ('to', models.TextField(blank=True)),
                ('cc', models.TextField(blank=True)),
                ('subject', models.CharField(blank=True, max_length=500)),
                ('message_id', models.CharField(blank=True, max_length=500)),
                ('references', models.JSONField(blank=True, default=list, help_text='Message-IDs this answers, oldest first.')),
                ('text', models.TextField(blank=True)),
                ('attachments', models.JSONField(blank=True, default=list)),
                ('received_at', models.DateTimeField(blank=True, db_index=True, null=True)),
                ('seen', models.BooleanField(default=False)),
                ('sent_by', models.CharField(blank=True, help_text='Who sent it from Whirly, if Whirly did.', max_length=100)),
                ('created_at', models.DateTimeField(auto_now_add=True)),
                ('contact', models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='mail', to='whirly.contact')),
                ('show', models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='mail', to='whirly.show')),
            ],
            options={
                'verbose_name_plural': 'mail',
                'ordering': ['-received_at', '-id'],
            },
        ),
    ]
