"""Per-user in-app notifications."""

from django.conf import settings
from django.db import models
from django.urls import reverse


class NotificationKind(models.TextChoices):
    ANNOUNCEMENT_PUBLISHED = "announcement_published", "Announcement published"
    ANNOUNCEMENT_EDITED = "announcement_edited", "Announcement edited"
    THREAD_REPLY = "thread_reply", "Thread reply"
    MODERATION_OUTCOME = "moderation_outcome", "Moderation outcome"
    AUTHORSHIP_VIEWED = "authorship_viewed", "Authorship viewed"


class Notification(models.Model):
    Kind = NotificationKind

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="notifications",
    )
    kind = models.CharField(max_length=32, choices=Kind.choices)
    message = models.CharField(max_length=2200)
    event_key = models.CharField(max_length=160)
    announcement = models.ForeignKey(
        "announcements.Announcement",
        on_delete=models.CASCADE,
        related_name="notifications",
        null=True,
        blank=True,
    )
    reply = models.ForeignKey(
        "discussions.Reply",
        on_delete=models.CASCADE,
        related_name="notifications",
        null=True,
        blank=True,
    )
    thread = models.ForeignKey(
        "discussions.Thread",
        on_delete=models.CASCADE,
        related_name="notifications",
        null=True,
        blank=True,
    )
    is_read = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ("-created_at", "-pk")
        constraints = [
            models.UniqueConstraint(
                fields=("user", "event_key"),
                name="notification_user_event_unique",
            ),
            models.CheckConstraint(
                condition=(
                    models.Q(
                        kind__in=(
                            NotificationKind.ANNOUNCEMENT_PUBLISHED,
                            NotificationKind.ANNOUNCEMENT_EDITED,
                        ),
                        announcement__isnull=False,
                        reply__isnull=True,
                        thread__isnull=True,
                    )
                    | models.Q(
                        kind=NotificationKind.THREAD_REPLY,
                        announcement__isnull=True,
                        reply__isnull=False,
                        thread__isnull=True,
                    )
                    | models.Q(
                        kind=NotificationKind.MODERATION_OUTCOME,
                        announcement__isnull=True,
                        thread__isnull=False,
                        reply__isnull=True,
                    )
                    | models.Q(
                        kind=NotificationKind.MODERATION_OUTCOME,
                        announcement__isnull=True,
                        thread__isnull=True,
                        reply__isnull=False,
                    )
                    | models.Q(
                        kind=NotificationKind.AUTHORSHIP_VIEWED,
                        announcement__isnull=True,
                        thread__isnull=True,
                        reply__isnull=False,
                    )
                ),
                name="notification_kind_target_matches",
            ),
        ]
        indexes = [
            models.Index(
                fields=("user", "is_read", "-created_at"),
                name="notif_user_read_created_idx",
            ),
        ]

    @property
    def target_url(self):
        if self.announcement_id:
            channel = self.announcement.subject_channel
            return reverse(
                "channels:subject",
                kwargs={
                    "server_id": channel.server_id,
                    "channel_id": channel.pk,
                },
            )
        if self.reply_id:
            return reverse(
                "discussions:thread_detail",
                kwargs={"thread_id": self.reply.thread_id},
            )
        if self.thread_id:
            return reverse(
                "discussions:thread_detail",
                kwargs={"thread_id": self.thread_id},
            )
        raise ValueError("A notification must have a target.")

    def __str__(self):
        return self.message
