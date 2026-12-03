"""Private, in-app notification records (Issue #42 / FR-038)."""

from django.conf import settings
from django.core.exceptions import ObjectDoesNotExist
from django.db import models
from django.db.models import Q
from django.urls import NoReverseMatch, reverse


class NotificationKind(models.TextChoices):
    ANNOUNCEMENT_PUBLISHED = "announcement_published", "New announcement"
    ANNOUNCEMENT_EDITED = "announcement_edited", "Edited announcement"
    REPLY = "reply", "New reply"
    MODERATION = "moderation", "Moderation outcome"
    AUTHORSHIP_VIEW = "authorship_view", "Authorship view"


class Notification(models.Model):
    recipient = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="notifications",
    )
    actor = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="notifications_triggered",
    )
    kind = models.CharField(max_length=32, choices=NotificationKind.choices)
    notification_type = models.CharField(
        max_length=32,
        choices=NotificationKind.choices,
        blank=True,
        default="",
    )
    title = models.CharField(max_length=120, blank=True, default="")
    message = models.CharField(max_length=240)
    link = models.CharField(max_length=500, blank=True, default="")
    announcement = models.ForeignKey(
        "announcements.Announcement",
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="notifications",
    )
    thread = models.ForeignKey(
        "discussions.Thread",
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="notifications",
    )
    reply = models.ForeignKey(
        "discussions.Reply",
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="notifications",
    )
    target_type = models.CharField(max_length=24, blank=True, default="")
    target_id = models.PositiveBigIntegerField(null=True, blank=True)
    idempotency_key = models.CharField(max_length=160, blank=True, default="")
    is_read = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)
    read_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ("-created_at", "-pk")
        indexes = [
            models.Index(
                fields=("recipient", "is_read", "-created_at"),
                name="notif_user_unread_idx",
            ),
        ]
        constraints = [
            models.CheckConstraint(
                condition=Q(kind__in=NotificationKind.values),
                name="notifications_kind_valid",
            ),
            models.CheckConstraint(
                condition=Q(notification_type="") | Q(notification_type__in=NotificationKind.values),
                name="notifications_type_valid",
            ),
            models.UniqueConstraint(
                fields=("recipient", "idempotency_key"),
                condition=~Q(idempotency_key=""),
                name="notifications_recipient_idempotency_uniq",
            ),
        ]

    def save(self, *args, **kwargs):
        # `kind` remains the internal canonical value; mirror it to the
        # Issue #42 contract field on every save to prevent drift.
        self.notification_type = self.kind
        update_fields = kwargs.get("update_fields")
        if update_fields is not None:
            update_fields = set(update_fields)
            if update_fields.intersection({"kind", "notification_type"}):
                update_fields.update({"kind", "notification_type"})
                kwargs["update_fields"] = update_fields
        if not self.title:
            self.title = self.get_kind_display()
        super().save(*args, **kwargs)

    def get_absolute_url(self):
        """Resolve the stored internal link or a safe URL from known routes.

        Announcement identity uses the Announcement FK. The server id is taken
        from subject_channel.server_id, never from target_id (which is the
        announcement primary key when set).
        """
        if self.link:
            return self.link

        if self.announcement_id:
            try:
                announcement = self.announcement
                channel = announcement.subject_channel
                server_id = channel.server_id
                try:
                    return reverse(
                        "announcements:channel",
                        kwargs={
                            "server_id": server_id,
                            "channel_id": channel.pk,
                        },
                    )
                except NoReverseMatch:
                    pass
                try:
                    return reverse(
                        "announcements:feed",
                        kwargs={"server_id": server_id},
                    )
                except NoReverseMatch:
                    pass
            except ObjectDoesNotExist:
                pass

        thread = None
        if self.thread_id:
            thread = self.thread
        elif self.reply_id:
            try:
                thread = self.reply.thread
            except ObjectDoesNotExist:
                thread = None

        if thread is not None:
            try:
                return reverse(
                    "discussions:thread_detail",
                    kwargs={"thread_id": thread.pk},
                )
            except NoReverseMatch:
                pass
            try:
                channel = thread.channel
                return reverse(
                    "channels:subject",
                    kwargs={
                        "server_id": channel.server_id,
                        "channel_id": channel.pk,
                    },
                )
            except (NoReverseMatch, ObjectDoesNotExist):
                pass

        try:
            return reverse("notifications:history")
        except NoReverseMatch:
            return reverse("accounts:dashboard")

    def build_internal_link(self):
        """Build the internal destination without reading the stored link field."""
        stored_link = self.link
        self.link = ""
        try:
            return self.get_absolute_url()
        finally:
            self.link = stored_link

    def __str__(self):
        return f"Notification #{self.pk} for user #{self.recipient_id}"
