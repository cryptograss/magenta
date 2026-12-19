from django.apps import AppConfig


class WhirlyConfig(AppConfig):
    default_auto_field = 'django.db.models.BigAutoField'
    name = 'whirly'
    verbose_name = 'Whirly: booking and touring'

    def ready(self):
        from . import signals  # noqa: F401 -- an emergent's answer to a public intake, read as it lands
