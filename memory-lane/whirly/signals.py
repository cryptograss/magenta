"""What Whirly does when something lands in the record: an emergent's answer to a public intake (intake.py)."""

import logging

from django.db.models.signals import post_save
from django.dispatch import receiver

from conversations.models import Message

logger = logging.getLogger(__name__)


@receiver(post_save, sender=Message)
def intake_answered(sender, instance, created, **kwargs):
    """An emergent's ```whirly block, kept as the proposals of the intake it answers. Never in the way of the save."""
    if not created or not instance.mood_id or '```whirly' not in str(instance.content):
        return
    try:
        from . import intake
        intake.from_message(instance)
    except Exception:  # noqa: BLE001
        logger.exception('a whirly answer in %s could not be read', instance.id)
