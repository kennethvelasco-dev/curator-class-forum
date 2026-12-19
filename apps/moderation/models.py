"""Content reports, moderation outcomes, and authorship-view audit records."""

import uuid

from django.conf import settings
from django.db import models


class ReportReason(models.TextChoices):
    CHEATING = "cheating", "Cheating"
    HARASSMENT = "harassment", "Harassment"
    SPAM = "spam", "Spam"
    BULLYING = "bullying", "Bullying"


class ModerationOutcome(models.TextChoices):
    HIDDEN = "hidden", "Hide content"
    REMOVED = "removed", "Remove content"


class AuditAction(models.TextChoices):
    HIDDEN = "hidden", "Content hidden"
    REMOVED = "removed", "Content removed"
    AUTHORSHIP_VIEWED = "authorship_viewed", "Authorship viewed"
    ACCOUNT_DEACTIVATED = "account_deactivated", "Account deactivated"
    ACCOUNT_RESTORED = "account_restored", "Account restored"
    SERVER_DELETED = "server_deleted", "Server deleted"


class ContentReport(models.Model):
    server = models.ForeignKey(
        "servers.Server",
        on_delete=models.CASCADE,
        related_name="content_reports",
    )
    reporter = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="content_reports",
    )
    thread = models.ForeignKey(
        "discussions.Thread",
        on_delete=models.CASCADE,
        related_name="moderation_reports",
        null=True,
        blank=True,
    )
    reply = models.ForeignKey(
        "discussions.Reply",
        on_delete=models.CASCADE,
        related_name="moderation_reports",
        null=True,
        blank=True,
    )
    reason = models.CharField(max_length=16, choices=ReportReason.choices)
    description = models.TextField(
        blank=True,
        default="",
        max_length=4000,
        null=True,
    )
    is_archived = models.BooleanField(default=False, db_default=False)
    submission_key = models.UUIDField(default=uuid.uuid4)
    outcome = models.CharField(
        max_length=16,
        choices=ModerationOutcome.choices,
        blank=True,
        default="",
    )
    outcome_reason = models.TextField(blank=True, default="")
    decided_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        related_name="moderation_decisions",
        null=True,
        blank=True,
    )
    decided_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ("created_at", "pk")
        constraints = [
            models.CheckConstraint(
                condition=(
                    models.Q(thread__isnull=False, reply__isnull=True)
                    | models.Q(thread__isnull=True, reply__isnull=False)
                ),
                name="moderation_report_one_target",
            ),
            models.UniqueConstraint(
                fields=("reporter", "submission_key"),
                name="moderation_report_submission_unique",
            ),
            models.UniqueConstraint(
                fields=("reporter", "thread"),
                condition=models.Q(
                    thread__isnull=False,
                    is_archived=False,
                ),
                name="moderation_report_reporter_thread_unique",
            ),
            models.UniqueConstraint(
                fields=("reporter", "reply"),
                condition=models.Q(
                    reply__isnull=False,
                    is_archived=False,
                ),
                name="moderation_report_reporter_reply_unique",
            ),
            models.CheckConstraint(
                condition=(
                    models.Q(
                        outcome="",
                        outcome_reason="",
                        decided_by__isnull=True,
                        decided_at__isnull=True,
                    )
                    | (
                        models.Q(
                            outcome__in=ModerationOutcome.values,
                            decided_by__isnull=False,
                            decided_at__isnull=False,
                        )
                        & ~models.Q(outcome_reason="")
                    )
                ),
                name="moderation_report_decision_consistent",
            ),
        ]

    def __str__(self):
        return f"Content report #{self.pk}"


class AbuseOfAuthorityReportStatus(models.TextChoices):
    OPEN = "open", "Open"
    RESOLVED = "resolved", "Resolved"


class AbuseOfAuthorityReport(models.Model):
    server = models.ForeignKey(
        "servers.Server",
        on_delete=models.CASCADE,
        related_name="abuse_of_authority_reports",
    )
    reporter = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="abuse_of_authority_reports",
    )
    description = models.TextField()
    submission_key = models.UUIDField(default=uuid.uuid4)
    created_at = models.DateTimeField(auto_now_add=True)
    status = models.CharField(
        max_length=16,
        choices=AbuseOfAuthorityReportStatus.choices,
        default=AbuseOfAuthorityReportStatus.OPEN,
        db_default="open",
    )
    resolved_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        related_name="resolved_abuse_of_authority_reports",
        null=True,
        blank=True,
    )
    resolved_at = models.DateTimeField(null=True, blank=True)
    resolution_note = models.TextField(blank=True, default="", db_default="")

    class Meta:
        ordering = ("created_at", "pk")
        constraints = [
            models.UniqueConstraint(
                fields=("reporter", "submission_key"),
                name="authority_report_submission_unique",
            ),
            models.CheckConstraint(
                condition=(
                    models.Q(
                        status="open",
                        resolved_by__isnull=True,
                        resolved_at__isnull=True,
                        resolution_note="",
                    )
                    | models.Q(
                        status="resolved",
                        resolved_at__isnull=False,
                    )
                ),
                name="authority_report_lifecycle_consistent",
            ),
            models.CheckConstraint(
                condition=(
                    models.Q(status="open")
                    | ~models.Q(resolution_note="")
                ),
                name="authority_report_resolution_note_required",
            ),
        ]

    def __str__(self):
        return f"Abuse-of-authority report #{self.pk}"


class ModerationAuditLog(models.Model):
    server = models.ForeignKey(
        "servers.Server",
        on_delete=models.SET_NULL,
        related_name="moderation_audit_logs",
        null=True,
        blank=True,
    )
    actor = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="moderation_audit_actions",
    )
    thread = models.ForeignKey(
        "discussions.Thread",
        on_delete=models.CASCADE,
        related_name="moderation_audit_logs",
        null=True,
        blank=True,
    )
    reply = models.ForeignKey(
        "discussions.Reply",
        on_delete=models.CASCADE,
        related_name="moderation_audit_logs",
        null=True,
        blank=True,
    )
    report = models.ForeignKey(
        ContentReport,
        on_delete=models.SET_NULL,
        related_name="audit_records",
        null=True,
        blank=True,
    )
    authority_report = models.ForeignKey(
        AbuseOfAuthorityReport,
        on_delete=models.SET_NULL,
        related_name="authorship_view_audit_records",
        null=True,
        blank=True,
    )
    action = models.CharField(max_length=24, choices=AuditAction.choices)
    reason = models.TextField()
    event_key = models.CharField(max_length=160, unique=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ("created_at", "pk")
        indexes = [
            models.Index(fields=["-created_at", "-id"], name="mod_audit_chrono_desc"),
            models.Index(fields=["server", "-created_at", "-id"], name="mod_audit_server_chrono"),
            models.Index(fields=["action", "-created_at", "-id"], name="mod_audit_action_chrono"),
        ]
        constraints = [
            models.CheckConstraint(
                condition=(
                    models.Q(thread__isnull=False, reply__isnull=True)
                    | models.Q(thread__isnull=True, reply__isnull=False)
                    | (
                        models.Q(
                            action__in=(
                                AuditAction.ACCOUNT_DEACTIVATED,
                                AuditAction.ACCOUNT_RESTORED,
                                AuditAction.SERVER_DELETED,
                            ),
                            thread__isnull=True,
                            reply__isnull=True,
                        )
                    )
                ),
                name="moderation_audit_one_target",
            ),
            models.CheckConstraint(
                condition=(
                    models.Q(
                        action=AuditAction.AUTHORSHIP_VIEWED,
                        reply__isnull=False,
                        report__isnull=False,
                    )
                    | (
                        models.Q(
                            action__in=(
                                AuditAction.HIDDEN,
                                AuditAction.REMOVED,
                            ),
                            report__isnull=False,
                        )
                    )
                    | (
                        models.Q(
                            action__in=(
                                AuditAction.ACCOUNT_DEACTIVATED,
                                AuditAction.ACCOUNT_RESTORED,
                                AuditAction.SERVER_DELETED,
                            ),
                            thread__isnull=True,
                            reply__isnull=True,
                            report__isnull=True,
                            authority_report__isnull=True,
                        )
                    )
                ),
                name="moderation_audit_action_consistent",
            ),
        ]
