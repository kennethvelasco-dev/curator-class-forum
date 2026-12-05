"""Models for class announcements."""

import uuid

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models

from apps.channels.models import Channel, ChannelType


class AnnouncementTag(models.TextChoices):
    CLASS_STATUS = "class_status", "Class Status"
    ASSIGNMENT = "assignment", "Assignment"
    QUIZ = "quiz", "Quiz"
    EXAM = "exam", "Exam"
    ACTIVITY = "activity", "Activity"
    DEADLINE = "deadline", "Deadline"
    EVENT = "event", "Event"
    LEARNING_MATERIAL = "learning_material", "Learning Material"
    GENERAL = "general", "General"


class ClassStatus(models.TextChoices):
    HELD = "held", "Held"
    NOT_HELD = "not_held", "Not Held"
    RESCHEDULED = "rescheduled", "Rescheduled"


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


class CalendarEventStatus(models.TextChoices):
    SCHEDULED = "scheduled", "Scheduled"
    CANCELLED = "cancelled", "Cancelled"


class Announcement(models.Model):
    subject_channel = models.ForeignKey(
        Channel,
        on_delete=models.CASCADE,
        related_name="announcements",
    )
    author = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="announcements_authored",
    )
    submission_id = models.UUIDField(
        default=uuid.uuid4,
        null=True,
        unique=True,
        editable=False,
    )
    title = models.CharField(max_length=255)
    body = models.TextField()
    tag = models.CharField(
        max_length=32,
        choices=AnnouncementTag.choices,
    )
    class_status = models.CharField(
        max_length=16,
        choices=ClassStatus.choices,
        blank=True,
        default="",
    )
    event_date = models.DateField(blank=True, null=True)
    event_time = models.TimeField(blank=True, null=True)
    location_or_link = models.CharField(
        max_length=500,
        blank=True,
        default="",
    )
    is_edited = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ("-created_at", "-pk")
        indexes = [
            models.Index(
                fields=("subject_channel", "event_date", "event_time"),
                name="ann_subj_date_time_idx",
            ),
        ]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(tag__in=AnnouncementTag.values),
                name="announcements_tag_valid",
            ),
            models.CheckConstraint(
                condition=models.Q(class_status__in=("", *ClassStatus.values)),
                name="announcements_class_status_valid",
            ),
            models.CheckConstraint(
                condition=(
                    models.Q(
                        tag=AnnouncementTag.CLASS_STATUS,
                        class_status__in=ClassStatus.values,
                    )
                    | (
                        ~models.Q(tag=AnnouncementTag.CLASS_STATUS)
                        & models.Q(class_status="")
                    )
                ),
                name="announcements_class_status_matches_tag",
            ),
            models.CheckConstraint(
                condition=(
                    models.Q(event_date__isnull=True, event_time__isnull=True)
                    | models.Q(event_date__isnull=False, event_time__isnull=False)
                ),
                name="ann_event_date_time_paired",
            ),
            models.CheckConstraint(
                condition=(
                    models.Q(
                        tag__in=CALENDAR_TAGS,
                        event_date__isnull=False,
                        event_time__isnull=False,
                    )
                    | models.Q(
                        tag__in=(
                            AnnouncementTag.LEARNING_MATERIAL,
                            AnnouncementTag.GENERAL,
                        )
                    )
                ),
                name="ann_dated_tag_schedule_required",
            ),
        ]

    def clean(self):
        super().clean()

        errors = {}
        if self.subject_channel_id:
            if self.subject_channel.channel_type != ChannelType.SUBJECT:
                errors["subject_channel"] = (
                    "Announcements must be associated with a subject channel."
                )

        if self.tag == AnnouncementTag.CLASS_STATUS and not self.class_status:
            errors["class_status"] = "Select a class status."
        elif self.tag != AnnouncementTag.CLASS_STATUS and self.class_status:
            errors["class_status"] = (
                "Class status can only be selected for Class Status announcements."
            )

        if self.tag in CALENDAR_TAGS:
            if self.event_date is None:
                errors["event_date"] = "An announcement date is required."
            if self.event_time is None:
                errors["event_time"] = "An announcement time is required."
        elif (self.event_date is None) != (self.event_time is None):
            if self.event_date is None:
                errors["event_date"] = (
                    "Provide a date and time together, or leave both blank."
                )
            else:
                errors["event_time"] = (
                    "Provide a date and time together, or leave both blank."
                )

        if errors:
            raise ValidationError(errors)

    def __str__(self):
        return self.title


class CalendarEvent(models.Model):
    Status = CalendarEventStatus

    announcement = models.OneToOneField(
        Announcement,
        on_delete=models.CASCADE,
        related_name="calendar_event",
    )
    status = models.CharField(max_length=16, choices=Status.choices)
    cancelled_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ("announcement__event_date", "announcement__event_time", "pk")
        constraints = [
            models.CheckConstraint(
                condition=models.Q(status__in=CalendarEventStatus.values),
                name="ann_cal_event_status_valid",
            ),
            models.CheckConstraint(
                condition=(
                    models.Q(
                        status=CalendarEventStatus.SCHEDULED,
                        cancelled_at__isnull=True,
                    )
                    | models.Q(
                        status=CalendarEventStatus.CANCELLED,
                        cancelled_at__isnull=False,
                    )
                ),
                name="ann_cal_event_cancelled_at",
            ),
        ]

    def __str__(self):
        return self.announcement.title
