# The inboxes go: NearlyFreeSpeech never posted to them, and Whirly reads its Fastmail mailbox instead (Justin, 17 Dec 2026).

from django.db import migrations


class Migration(migrations.Migration):

    dependencies = [
        ('whirly', '0011_mail'),
    ]

    operations = [
        migrations.DeleteModel(
            name='Delivery',
        ),
        migrations.DeleteModel(
            name='Inbox',
        ),
    ]
