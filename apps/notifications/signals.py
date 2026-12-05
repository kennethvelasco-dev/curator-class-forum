"""Bridge discussion reply creation into the notification domain (FR-038).

Implemented on baseline 95015ed:
- reply.created via Reply post_save -> on_commit -> notify_reply_created
- announcement.published / announcement.edited are wired from the announcement
  create/edit views after successful commits (see apps.announcements.views)

Deferred:
- moderation outcomes (apps.moderation remains a stub)
- authorship views (US-17 reveal workflow not present)
"""

from django.db import transaction
from django.db.models.signals import post_save
from django.dispatch import receiver

from apps.discussions.models import Reply


@receiver(post_save, sender=Reply, dispatch_uid="notifications.reply_created.v1")
def notify_after_reply_created(sender, instance, created, **kwargs):
    if not created:
        return
    from apps.notifications.services import notify_reply_created

    transaction.on_commit(
        lambda: notify_reply_created(instance),
        robust=True,
    )
