# Press releases written together, in markdown, and published at an address nobody can guess (Justin, 19 Dec 2026).

from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('whirly', '0013_front_page'),
    ]

    operations = [
        migrations.AlterField(
            model_name='pressrelease',
            name='body',
            field=models.TextField(blank=True, help_text='Markdown.'),
        ),
        migrations.AddField(
            model_name='pressrelease',
            name='version',
            field=models.PositiveIntegerField(default=0, help_text='How many times it has been saved.'),
        ),
        migrations.AddField(
            model_name='pressrelease',
            name='saved_by',
            field=models.CharField(blank=True, max_length=100),
        ),
        migrations.AddField(
            model_name='pressrelease',
            name='saved_at',
            field=models.DateTimeField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name='pressrelease',
            name='token',
            field=models.CharField(blank=True, db_index=True, help_text='Its public address, /whirly/pr/<token>/; blank while unpublished.', max_length=40),
        ),
        migrations.AddField(
            model_name='pressrelease',
            name='published_at',
            field=models.DateTimeField(blank=True, null=True),
        ),
    ]
