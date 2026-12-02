"""Calendar projection synchronization for announcement operations."""

from django.db import router, transaction
from django.utils import timezone

from apps.announcements.models import (
    Announcement,
    AnnouncementTag,
    CalendarEvent,
    ClassStatus,
)


CALENDAR_TAGS = frozenset(
    {
        AnnouncementTag.CLASS_STATUS,
        AnnouncementTag.ASSIGNMENT,
        AnnouncementTag.QUIZ,
        AnnouncementTag.EXAM,
        AnnouncementTag.ACTIVITY,
        AnnouncementTag.DEADLINE,
        AnnouncementTag.EVENT,
    }
)


def sync_calendar_event(*, announcement, using=None):
    """Keep the one-to-one calendar projection aligned with a saved announcement."""
    if announcement.pk is None:
        raise ValueError("A persisted announcement is required for synchronization.")

    using = using or router.db_for_write(
        CalendarEvent,
        instance=announcement,
    )

    with transaction.atomic(using=using):
        events = CalendarEvent.objects.using(using)
        if announcement.tag not in CALENDAR_TAGS:
            events.filter(announcement_id=announcement.pk).delete()
            return None

        cancelled = (
            announcement.tag == AnnouncementTag.CLASS_STATUS
            and announcement.class_status == ClassStatus.NOT_HELD
        )
        event, created = events.get_or_create(
            announcement_id=announcement.pk,
            defaults={
                "status": (
                    CalendarEvent.Status.CANCELLED
                    if cancelled
                    else CalendarEvent.Status.SCHEDULED
                ),
                "cancelled_at": timezone.now() if cancelled else None,
            },
        )

        if cancelled:
            if (
                event.status != CalendarEvent.Status.CANCELLED
                or event.cancelled_at is None
            ):
                event.status = CalendarEvent.Status.CANCELLED
                event.cancelled_at = event.cancelled_at or timezone.now()
                event.save(
                    using=using,
                    update_fields=("status", "cancelled_at"),
                )
        elif not created and (
            event.status != CalendarEvent.Status.SCHEDULED
            or event.cancelled_at is not None
        ):
            event.status = CalendarEvent.Status.SCHEDULED
            event.cancelled_at = None
            event.save(
                using=using,
                update_fields=("status", "cancelled_at"),
            )

        return event
