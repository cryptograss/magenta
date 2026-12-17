"""A show's type (festival, headline, opener, sit-in), and whether we run our own sound and lights
(Justin, #interfaces.other-web, 17 Dec 2026)."""

from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('whirly', '0006_public_facts_on_wiki'),
    ]

    operations = [
        migrations.AddField(
            model_name='show',
            name='show_type',
            field=models.CharField(blank=True, choices=[('festival', 'Festival'), ('headline', 'Headline'), ('opener', 'Opener'), ('sit-in', 'Sit-in')], help_text='Festival, headline, opener or sit-in.', max_length=20),
        ),
        migrations.AddField(
            model_name='show',
            name='sound',
            field=models.CharField(blank=True, choices=[('ours', 'We run our own'), ('theirs', 'The venue runs it')], help_text='Who runs sound.', max_length=10),
        ),
        migrations.AddField(
            model_name='show',
            name='lights',
            field=models.CharField(blank=True, choices=[('ours', 'We run our own'), ('theirs', 'The venue runs it')], help_text='Who runs lights.', max_length=10),
        ),
    ]
