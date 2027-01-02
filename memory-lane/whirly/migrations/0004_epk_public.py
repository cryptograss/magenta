from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('whirly', '0003_first_people'),
    ]

    operations = [
        migrations.AddField(
            model_name='epk',
            name='public',
            field=models.BooleanField(default=False, help_text='Listed on the public page. Off: only sent to whom we pitch.'),
        ),
        migrations.AlterField(
            model_name='epk',
            name='notes',
            field=models.TextField(blank=True, help_text='Private.'),
        ),
    ]
