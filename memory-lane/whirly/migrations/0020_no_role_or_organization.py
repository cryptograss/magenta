from django.db import migrations


class Migration(migrations.Migration):

    dependencies = [('whirly', '0019_role_and_organization_move')]

    operations = [
        migrations.RemoveField(model_name='contact', name='role'),
        migrations.RemoveField(model_name='contact', name='organization'),
    ]
