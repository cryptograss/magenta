# A contact's Instagram and other socials, and social posts as media (Justin, #interfaces.other-web, 17 Dec 2026).

from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('whirly', '0009_tags_media'),
    ]

    operations = [
        migrations.AddField(
            model_name='contact',
            name='instagram',
            field=models.CharField(blank=True, help_text='Their Instagram handle, without the @.', max_length=30),
        ),
        migrations.AddField(
            model_name='contact',
            name='socials',
            field=models.TextField(blank=True, help_text='Their other profiles (TikTok, Facebook, Bluesky, YouTube...), one link a line.'),
        ),
        migrations.AlterField(
            model_name='mediaitem',
            name='kind',
            field=models.CharField(choices=[('radio', 'Radio play'), ('podcast', 'Podcast'), ('press', 'Press'), ('video', 'TV or video'), ('social', 'Social post'), ('other', 'Other')], default='press', max_length=20),
        ),
    ]
