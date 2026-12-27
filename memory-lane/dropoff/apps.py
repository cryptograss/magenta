from django.apps import AppConfig


class DropoffConfig(AppConfig):
    default_auto_field = 'django.db.models.BigAutoField'
    name = 'dropoff'
    verbose_name = 'The drop-off: links to videos, on their way to delivery-kid and PickiPedia'
