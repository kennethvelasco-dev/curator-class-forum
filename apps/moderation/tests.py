"""Tests for report decisions and authorship-view notification workflows."""

from unittest import mock
from uuid import uuid4

from django.contrib.auth import get_user_model
from django.core.exceptions import PermissionDenied, ValidationError
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from apps.channels.models import Channel, ChannelType
from apps.discussions.models import ModerationStatus, Reply, Thread
from apps.moderation.models import (
    AbuseOfAuthorityReport,
    AuditAction,
    ContentReport,
    ModerationAuditLog,
    ModerationOutcome,
    ReportReason,
)
from apps.moderation.services import (
    decide_content_report,
    record_authorship_view,
    submit_abuse_of_authority_report,
    submit_content_report,
)
from apps.notifications.models import Notification, NotificationKind
from apps.servers.models import (
    Membership,
    MembershipRole,
    MembershipStatus,
    MembershipSubject,
    Server,
)


User = get_user_model()


class ModerationNotificationTests(TestCase):
    def setUp(self):
        self.author = self._user("author@example.com", "Anonymous Author")
        self.reporter = self._user("reporter@example.com", "Report Filer")
        self.officer = self._user("officer@example.com", "Class Officer")
        self.president = self._user("president@example.com", "Class President")
        self.admin = self._user("admin@example.com", "Platform Admin")
        self.admin.is_staff = True
        self.admin.save(update_fields=("is_staff",))
        self.server = Server.objects.create(
            name="Moderation Server",
            section="CS-1A",
            slug="moderation-server",
            created_by=self.author,
        )
        self._membership(self.author, MembershipRole.STUDENT)
        self._membership(self.reporter, MembershipRole.STUDENT)
        self._membership(self.officer, MembershipRole.OFFICER)
        self._membership(self.president, MembershipRole.PRESIDENT)
        self.channel = Channel.objects.create(
            server=self.server,
            name="Computer Science",
            slug="cs101",
            subject_code="CS101",
            channel_type=ChannelType.SUBJECT,
        )
        self.thread = Thread.objects.create(
            channel=self.channel,
            author=self.author,
            title="A reported question",
            body="Question body",
            is_anonymous=True,
        )
        self.reply = Reply.objects.create(
            thread=self.thread,
            author=self.author,
            body="An anonymous reply",
            is_anonymous=True,
        )

    def _user(self, email, full_name):
        user = User.objects.create_user(
            email=email,
            password="SecurePassword123!",
            full_name=full_name,
        )
        user.is_email_verified = True
        user.save(update_fields=("is_email_verified",))
        return user

    def _membership(self, user, role):
        membership = Membership.objects.create(
            user=user,
            server=self.server,
            role=role,
            status=MembershipStatus.ACTIVE,
        )
        if role == MembershipRole.STUDENT:
            MembershipSubject.objects.create(
                membership=membership,
                subject_code="CS101",
            )
        return membership

    def _file_reply_report(self):
        return submit_content_report(
            reporter=self.reporter,
            reply=self.reply,
            reason=ReportReason.SPAM,
            submission_key=uuid4(),
        )

    def test_decision_notifies_only_content_owner_and_duplicate_is_idempotent(self):
        report = self._file_reply_report()
        self.client.force_login(self.officer)

        response = self.client.post(
            reverse("moderation:decide_report", args=(report.pk,)),
            {
                "outcome": ModerationOutcome.HIDDEN,
                "reason": "The reply is unrelated spam.",
            },
        )

        self.assertRedirects(
            response,
            reverse("moderation:report_queue", args=(self.server.pk,)),
        )
        report.refresh_from_db()
        self.reply.refresh_from_db()
        self.assertEqual(report.decided_by, self.officer)
        self.assertEqual(report.outcome, ModerationOutcome.HIDDEN)
        self.assertEqual(self.reply.moderation_status, ModerationStatus.HIDDEN)
        self.assertEqual(
            self.reply.moderation_reason,
            "The reply is unrelated spam.",
        )
        notification = Notification.objects.get(
            kind=NotificationKind.MODERATION_OUTCOME,
        )
        self.assertEqual(notification.user, self.author)
        self.assertEqual(notification.reply, self.reply)
        self.assertEqual(
            notification.message,
            "Your reply was hidden by a moderator. Reason: "
            "The reply is unrelated spam.",
        )
        self.assertEqual(Notification.objects.count(), 1)
        self.assertEqual(
            ModerationAuditLog.objects.filter(report=report).count(),
            1,
        )

        duplicate = decide_content_report(
            report_id=report.pk,
            actor=self.officer,
            outcome=ModerationOutcome.HIDDEN,
            reason="The reply is unrelated spam.",
        )

        self.assertEqual(duplicate.pk, report.pk)
        self.assertEqual(Notification.objects.count(), 1)
        self.assertEqual(
            ModerationAuditLog.objects.filter(report=report).count(),
            1,
        )

    def test_moderation_notification_failure_rolls_back_decision_and_audit(self):
        report = self._file_reply_report()
        with mock.patch(
            "apps.notifications.services.notify_moderation_outcome",
            side_effect=RuntimeError("dispatch failed"),
        ):
            with self.assertRaises(RuntimeError):
                decide_content_report(
                    report_id=report.pk,
                    actor=self.officer,
                    outcome=ModerationOutcome.REMOVED,
                    reason="The reply violates class rules.",
                )

        report.refresh_from_db()
        self.reply.refresh_from_db()
        self.assertEqual(report.outcome, "")
        self.assertEqual(self.reply.moderation_status, ModerationStatus.VISIBLE)
        self.assertEqual(ModerationAuditLog.objects.count(), 0)
        self.assertEqual(Notification.objects.count(), 0)

    def test_only_server_moderators_can_finalize_report(self):
        report = self._file_reply_report()
        with self.assertRaises(PermissionDenied):
            decide_content_report(
                report_id=report.pk,
                actor=self.reporter,
                outcome=ModerationOutcome.HIDDEN,
                reason="Not authorized.",
            )

        report.refresh_from_db()
        self.assertEqual(report.outcome, "")
        self.assertEqual(Notification.objects.count(), 0)

    def test_authorship_view_notifies_author_and_duplicate_key_is_idempotent(self):
        report = self._file_reply_report()
        authority_report = submit_abuse_of_authority_report(
            reporter=self.reporter,
            server=self.server,
            description="A server official misused their authority.",
            submission_key=uuid4(),
        )
        submission_key = uuid4()

        audit, identity = record_authorship_view(
            report_id=report.pk,
            viewer=self.admin,
            reason="Investigating the reported abuse of authority.",
            submission_key=submission_key,
            authority_report_id=authority_report.pk,
        )

        self.assertEqual(
            identity,
            {"name": "Anonymous Author", "section": "CS-1A"},
        )
        self.assertEqual(audit.action, AuditAction.AUTHORSHIP_VIEWED)
        self.assertEqual(audit.actor, self.admin)
        self.assertEqual(audit.reply, self.reply)
        self.assertEqual(
            audit.reason,
            "Investigating the reported abuse of authority.",
        )
        self.assertIsNotNone(audit.created_at)
        notification = Notification.objects.get(
            kind=NotificationKind.AUTHORSHIP_VIEWED,
        )
        self.assertEqual(notification.user, self.author)
        self.assertEqual(notification.reply, self.reply)
        self.assertNotIn(self.admin.full_name, notification.message)
        self.assertEqual(Notification.objects.count(), 1)

        duplicate, duplicate_identity = record_authorship_view(
            report_id=report.pk,
            viewer=self.admin,
            reason="Investigating the reported abuse of authority.",
            submission_key=submission_key,
            authority_report_id=authority_report.pk,
        )

        self.assertEqual(duplicate.pk, audit.pk)
        self.assertEqual(duplicate_identity, identity)
        self.assertEqual(Notification.objects.count(), 1)
        self.assertEqual(
            ModerationAuditLog.objects.filter(
                action=AuditAction.AUTHORSHIP_VIEWED,
            ).count(),
            1,
        )

    def test_authorship_view_failure_rolls_back_audit_and_notification(self):
        report = self._file_reply_report()
        authority_report = submit_abuse_of_authority_report(
            reporter=self.reporter,
            server=self.server,
            description="A server official misused their authority.",
            submission_key=uuid4(),
        )
        with mock.patch(
            "apps.notifications.services.notify_authorship_view",
            side_effect=RuntimeError("dispatch failed"),
        ):
            with self.assertRaises(RuntimeError):
                record_authorship_view(
                    report_id=report.pk,
                    viewer=self.admin,
                    reason="Reviewing the reported abuse.",
                    submission_key=uuid4(),
                    authority_report_id=authority_report.pk,
                )

        self.assertEqual(ModerationAuditLog.objects.count(), 0)
        self.assertEqual(Notification.objects.count(), 0)

    def test_authorship_view_page_reveals_identity_only_after_recording_view(self):
        report = self._file_reply_report()
        authority_report = submit_abuse_of_authority_report(
            reporter=self.reporter,
            server=self.server,
            description="A server official misused their authority.",
            submission_key=uuid4(),
        )
        url = reverse("moderation:view_authorship", args=(report.pk,))
        self.client.force_login(self.admin)

        form_page = self.client.get(url)

        self.assertEqual(form_page.status_code, 200)
        self.assertNotContains(form_page, "Anonymous Author")
        response = self.client.post(
            url,
            {
                "submission_key": str(uuid4()),
                "reason": "Investigating the reported concern.",
                "authority_report": str(authority_report.pk),
            },
        )

        self.assertContains(response, "Anonymous Author")
        self.assertContains(response, "CS-1A")
        self.assertEqual(
            Notification.objects.get().kind,
            NotificationKind.AUTHORSHIP_VIEWED,
        )

    def test_admin_authorship_page_denies_unlisted_server(self):
        report = self._file_reply_report()
        self.client.force_login(self.admin)

        response = self.client.get(
            reverse("moderation:view_authorship", args=(report.pk,))
        )

        self.assertEqual(response.status_code, 403)
        self.assertEqual(ModerationAuditLog.objects.count(), 0)
        self.assertEqual(Notification.objects.count(), 0)

    def test_president_can_review_own_audit_log_without_author_identity(self):
        report = self._file_reply_report()
        reason = "Reviewing the reported anonymous reply."
        audit, _ = record_authorship_view(
            report_id=report.pk,
            viewer=self.president,
            reason=reason,
            submission_key=uuid4(),
        )
        self.client.force_login(self.president)

        response = self.client.get(
            reverse("moderation:audit_log", args=(self.server.pk,))
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, self.president.full_name)
        self.assertContains(response, self.thread.title)
        self.assertContains(response, reason)
        self.assertContains(
            response,
            timezone.localtime(audit.created_at).strftime("%b %d, %Y"),
        )
        self.assertNotContains(response, self.author.full_name)
        self.assertEqual(
            list(response.context["audit_page"].object_list),
            [audit],
        )

    def test_officer_and_other_server_president_cannot_review_audit_log(self):
        audit_report = self._file_reply_report()
        record_authorship_view(
            report_id=audit_report.pk,
            viewer=self.president,
            reason="Reviewing the report.",
            submission_key=uuid4(),
        )
        audit_url = reverse("moderation:audit_log", args=(self.server.pk,))

        self.client.force_login(self.officer)
        officer_response = self.client.get(audit_url)
        self.assertEqual(officer_response.status_code, 403)

        other_president = self._user(
            "other-president@example.com",
            "Other Server President",
        )
        other_server = Server.objects.create(
            name="Other Moderation Server",
            slug="other-moderation-server",
            created_by=other_president,
        )
        Membership.objects.create(
            user=other_president,
            server=other_server,
            role=MembershipRole.PRESIDENT,
            status=MembershipStatus.ACTIVE,
        )
        self.client.force_login(other_president)

        other_response = self.client.get(audit_url)

        self.assertEqual(other_response.status_code, 403)
        self.assertNotIn(
            "Reviewing the report.",
            other_response.content.decode(),
        )

    def test_admin_can_review_only_servers_named_in_abuse_reports(self):
        other_server = Server.objects.create(
            name="Unrelated Server",
            slug="unrelated-server",
            created_by=self.reporter,
        )
        AbuseOfAuthorityReport.objects.create(
            server=other_server,
            reporter=self.reporter,
            description="A report for a different server.",
        )
        audit_url = reverse("moderation:audit_log", args=(self.server.pk,))
        self.client.force_login(self.admin)

        unlisted_server_response = self.client.get(audit_url)
        self.assertEqual(unlisted_server_response.status_code, 403)

        report = self._file_reply_report()
        authority_report = submit_abuse_of_authority_report(
            reporter=self.reporter,
            server=self.server,
            description="Review misuse in this server.",
            submission_key=uuid4(),
        )
        audit, _ = record_authorship_view(
            report_id=report.pk,
            viewer=self.admin,
            reason="Reviewing the reported misuse.",
            submission_key=uuid4(),
            authority_report_id=authority_report.pk,
        )

        response = self.client.get(audit_url)

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, self.admin.full_name)
        self.assertContains(response, audit.reason)
        self.assertNotContains(response, self.author.full_name)
        self.assertEqual(
            list(response.context["audit_page"].object_list),
            [audit],
        )

    def test_audit_log_requires_login_and_verified_email(self):
        audit_url = reverse("moderation:audit_log", args=(self.server.pk,))
        anonymous_response = self.client.get(audit_url)
        self.assertEqual(anonymous_response.status_code, 302)

        unverified_user = User.objects.create_user(
            email="unverified-audit-reviewer@example.com",
            password="SecurePassword123!",
            full_name="Unverified Reviewer",
        )
        self.client.force_login(unverified_user)

        unverified_response = self.client.get(audit_url)

        self.assertEqual(unverified_response.status_code, 403)

    def test_authorship_view_requires_president_or_scoped_platform_admin(self):
        report = self._file_reply_report()
        with self.assertRaises(PermissionDenied):
            record_authorship_view(
                report_id=report.pk,
                viewer=self.officer,
                reason="An officer cannot reveal authorship.",
                submission_key=uuid4(),
            )
        with self.assertRaises(PermissionDenied):
            record_authorship_view(
                report_id=report.pk,
                viewer=self.admin,
                reason="No abuse report identifies this server.",
                submission_key=uuid4(),
            )

        audit, identity = record_authorship_view(
            report_id=report.pk,
            viewer=self.president,
            reason="Reviewing the reported anonymous reply.",
            submission_key=uuid4(),
        )

        self.assertEqual(identity["name"], self.author.full_name)
        self.assertEqual(audit.actor, self.president)
        self.assertEqual(Notification.objects.count(), 1)

    def test_authorship_view_rejects_cross_server_authority_report(self):
        report = self._file_reply_report()
        other_server = Server.objects.create(
            name="Other Server",
            slug="other-server",
            created_by=self.reporter,
        )
        other_authority_report = AbuseOfAuthorityReport.objects.create(
            server=other_server,
            reporter=self.reporter,
            description="A separate server report.",
        )

        with self.assertRaises(PermissionDenied):
            record_authorship_view(
                report_id=report.pk,
                viewer=self.admin,
                reason="Trying to access another server's identity.",
                submission_key=uuid4(),
                authority_report_id=other_authority_report.pk,
            )
        self.assertEqual(Notification.objects.count(), 0)
        self.assertEqual(ModerationAuditLog.objects.count(), 0)

    def test_owner_can_see_moderation_reason_but_other_members_cannot(self):
        report = self._file_reply_report()
        decide_content_report(
            report_id=report.pk,
            actor=self.officer,
            outcome=ModerationOutcome.REMOVED,
            reason="The reply contains prohibited material.",
        )
        self.client.force_login(self.reporter)
        self.assertEqual(
            self.client.get(
                reverse("discussions:thread_detail", args=(self.thread.pk,))
            ).status_code,
            200,
        )
        self.assertNotContains(
            self.client.get(
                reverse("discussions:thread_detail", args=(self.thread.pk,))
            ),
            "The reply contains prohibited material.",
        )

        self.client.force_login(self.author)
        owner_page = self.client.get(
            reverse("discussions:thread_detail", args=(self.thread.pk,))
        )
        self.assertContains(owner_page, "The reply contains prohibited material.")

    def test_content_report_rejects_wrong_server_access(self):
        report_key = uuid4()
        outsider = self._user("outsider@example.com", "No Server Access")
        self.client.force_login(outsider)
        response = self.client.post(
            reverse("moderation:report_reply", args=(self.reply.pk,)),
            {
                "submission_key": str(report_key),
                "reason": ReportReason.SPAM,
            },
        )
        self.assertEqual(response.status_code, 403)
        self.assertFalse(
            ContentReport.objects.filter(submission_key=report_key).exists()
        )

    def test_report_context_does_not_expose_reporter_or_anonymous_author(self):
        self._file_reply_report()
        self.client.force_login(self.officer)

        response = self.client.get(
            reverse("moderation:report_queue", args=(self.server.pk,))
        )

        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, self.reporter.email)
        self.assertNotContains(response, self.author.full_name)
        self.assertNotContains(response, self.author.email)
        self.assertNotIn("reporter", response.context["reports"][0])

    def test_content_report_submission_key_prevents_mismatched_reuse(self):
        submission_key = uuid4()
        first = submit_content_report(
            reporter=self.reporter,
            reply=self.reply,
            reason=ReportReason.SPAM,
            submission_key=submission_key,
        )
        duplicate = submit_content_report(
            reporter=self.reporter,
            reply=self.reply,
            reason=ReportReason.SPAM,
            submission_key=submission_key,
        )

        self.assertEqual(first.pk, duplicate.pk)
        self.assertEqual(ContentReport.objects.count(), 1)
        with self.assertRaises(ValidationError):
            submit_content_report(
                reporter=self.reporter,
                reply=self.reply,
                reason=ReportReason.BULLYING,
                submission_key=submission_key,
            )
        self.assertEqual(ContentReport.objects.count(), 1)
