from django.dispatch import receiver

from apps.announcements.calendar import sync_calendar_event
from apps.announcements.signals import announcement_calendar_sync_requested


@receiver(
    announcement_calendar_sync_requested,
    dispatch_uid="announcements.sync_calendar_event",
)
def synchronize_announcement_calendar(sender, *, announcement, using, **kwargs):
    sync_calendar_event(announcement=announcement, using=using)
