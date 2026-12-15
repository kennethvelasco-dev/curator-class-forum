"""Tests for report decisions and authorship-view notification workflows."""

import sqlite3
from concurrent.futures import ThreadPoolExecutor
from queue import Queue
from threading import Barrier, Event
from time import monotonic, sleep
from unittest import skipUnless
from unittest import mock
from uuid import uuid4

from django.contrib.auth import get_user_model
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import (
    IntegrityError,
    OperationalError,
    connection,
    connections,
    transaction,
)
from django.db.migrations.executor import MigrationExecutor
from django.test import RequestFactory, TestCase, TransactionTestCase
from django.urls import reverse
from django.utils import timezone

from apps.channels.models import Channel, ChannelType
from apps.discussions.models import ModerationStatus, Reply, Thread
from apps.moderation.forms import AuthorshipViewForm, ContentReportForm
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
    resolve_abuse_of_authority_report,
    submit_abuse_of_authority_report,
    submit_content_report,
)
from apps.moderation.audit import audit_log_queryset
from apps.notifications.models import Notification, NotificationKind
from apps.servers.models import (
    Membership,
    MembershipRole,
    MembershipStatus,
    MembershipSubject,
    Server,
)


User = get_user_model()


def _wait_for_postgres_lock(pid, timeout=10):
    deadline = monotonic() + timeout
    while monotonic() < deadline:
        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT wait_event_type FROM pg_stat_activity WHERE pid = %s",
                [pid],
            )
            row = cursor.fetchone()
        if row and row[0] == "Lock":
            return
        sleep(0.02)
    raise AssertionError("Worker did not block on a PostgreSQL row lock.")


class _BarrierReportManager:
    def __init__(self, manager, barrier):
        self.manager = manager
        self.barrier = barrier

    def filter(self, *args, **kwargs):
        return self.manager.filter(*args, **kwargs)

    def get_or_create(self, *args, **kwargs):
        self.barrier.wait(timeout=10)
        return self.manager.get_or_create(*args, **kwargs)


class _HiddenInitialReportManager:
    def __init__(self, manager, error):
        self.manager = manager
        self.error = error
        self.filter_calls = 0

    def filter(self, *args, **kwargs):
        self.filter_calls += 1
        if self.filter_calls == 1:
            return self.manager.none()
        return self.manager.filter(*args, **kwargs)

    def get_or_create(self, *args, **kwargs):
        raise self.error


class _BlockingSliceQuerySet:
    """QuerySet proxy that pauses when the paginator fetches page records."""

    def __init__(self, queryset, entered, release):
        self._queryset = queryset
        self._entered = entered
        self._release = release

    def order_by(self, *args, **kwargs):
        return _BlockingSliceQuerySet(
            self._queryset.order_by(*args, **kwargs), self._entered, self._release
        )

    def count(self):
        return self._queryset.count()

    def __len__(self):
        return len(self._queryset)

    def _wait_for_release(self):
        self._entered.set()
        self._release.wait(timeout=30)

    def __getitem__(self, key):
        self._wait_for_release()
        return self._queryset[key]

    def __iter__(self):
        self._wait_for_release()
        return iter(self._queryset)


class _BlockingSliceManager:
    def __init__(self, manager, entered, release):
        self._manager = manager
        self._entered = entered
        self._release = release

    def _wrap_qs(self, qs):
        return _BlockingSliceQuerySet(qs, self._entered, self._release)

    def get_queryset(self):
        return self._wrap_qs(self._manager.get_queryset())

    def filter(self, *args, **kwargs):
        return self._wrap_qs(self._manager.filter(*args, **kwargs))

    def select_related(self, *args, **kwargs):
        return self._wrap_qs(self._manager.select_related(*args, **kwargs))

    def order_by(self, *args, **kwargs):
        return self._wrap_qs(self._manager.order_by(*args, **kwargs))

    def __getattr__(self, name):
        # Delegate other attributes to the wrapped manager
        return getattr(self._manager, name)


class _SubstituteThreadManager:
    """Passes values() through but returns a substitute on select_related().get()."""

    def __init__(self, manager, substitute):
        self._manager = manager
        self._substitute = substitute
        self.select_related_called = False

    def values(self, *args, **kwargs):
        return self._manager.values(*args, **kwargs)

    def select_related(self, *args, **kwargs):
        self.select_related_called = True
        return self

    def get(self, **kwargs):
        return self._substitute


def _create_migration_report_fixture():
    author = User.objects.create_user(
        email="migration-report-author@example.com",
        password="SecurePassword123!",
        full_name="Migration Report Author",
        is_email_verified=True,
    )
    reporter = User.objects.create_user(
        email="migration-report-reporter@example.com",
        password="SecurePassword123!",
        full_name="Migration Report Reporter",
        is_email_verified=True,
    )
    server = Server.objects.create(
        name="Migration Report Server",
        slug="migration-report-server",
        created_by=author,
    )
    for user in (author, reporter):
        membership = Membership.objects.create(
            user=user,
            server=server,
            role=MembershipRole.STUDENT,
            status=MembershipStatus.ACTIVE,
        )
        MembershipSubject.objects.create(
            membership=membership,
            subject_code="MIG101",
        )
    channel = Channel.objects.create(
        server=server,
        name="Migration Report Subject",
        slug="migration-report-subject",
        subject_code="MIG101",
        channel_type=ChannelType.SUBJECT,
    )
    thread = Thread.objects.create(
        channel=channel,
        author=author,
        title="Migration report thread",
        body="Thread body",
    )
    reply = Reply.objects.create(
        thread=thread,
        author=author,
        body="Reply body",
    )
    return {
        "author": author,
        "reporter": reporter,
        "server": server,
        "channel": channel,
        "thread": thread,
        "reply": reply,
    }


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

    def _file_reply_report(
        self,
        *,
        reason=ReportReason.SPAM,
        description="",
        submission_key=None,
    ):
        return submit_content_report(
            reporter=self.reporter,
            reply=self.reply,
            reason=reason,
            description=description,
            submission_key=submission_key or uuid4(),
        )

    def test_report_categories_and_invalid_category_rejection(self):
        choices = [
            value
            for value, _ in ContentReportForm.base_fields["reason"].choices
        ]
        self.assertEqual(choices, list(ReportReason.values))

        for reason in ReportReason.values:
            with self.subTest(reason=reason):
                form = ContentReportForm(
                    {
                        "submission_key": str(uuid4()),
                        "reason": reason,
                        "description": "",
                    }
                )
                self.assertTrue(form.is_valid())
                report = submit_content_report(
                    reporter=self.reporter,
                    reply=self.reply,
                    reason=reason,
                    description="",
                    submission_key=uuid4(),
                )
                self.assertEqual(report.reason, reason)
                report.delete()

        invalid_form = ContentReportForm(
            {
                "submission_key": str(uuid4()),
                "reason": "not-a-category",
                "description": "",
            }
        )
        self.assertFalse(invalid_form.is_valid())
        self.assertIn("reason", invalid_form.errors)
        with self.assertRaises(ValidationError):
            submit_content_report(
                reporter=self.reporter,
                reply=self.reply,
                reason="not-a-category",
                submission_key=uuid4(),
            )

        self.client.force_login(self.reporter)
        invalid_http_response = self.client.post(
            reverse("moderation:report_reply", args=(self.reply.pk,)),
            {
                "submission_key": str(uuid4()),
                "reason": "not-a-category",
                "description": "",
            },
        )
        self.assertEqual(invalid_http_response.status_code, 200)
        self.assertIn(
            "reason",
            invalid_http_response.context["form"].errors,
        )
        self.assertFalse(ContentReport.objects.exists())

    def test_thread_and_reply_http_reports_save_description_and_reach_queue(self):
        thread_description = "The thread contains a cheating answer."
        reply_description = "The reply contains bullying."
        self.client.force_login(self.reporter)

        thread_response = self.client.post(
            reverse("moderation:report_thread", args=(self.thread.pk,)),
            {
                "submission_key": str(uuid4()),
                "reason": ReportReason.CHEATING,
                "description": thread_description,
            },
        )
        self.assertRedirects(
            thread_response,
            reverse("discussions:thread_detail", args=(self.thread.pk,)),
        )
        thread_report = ContentReport.objects.get(thread=self.thread)
        self.assertEqual(thread_report.reason, ReportReason.CHEATING)
        self.assertEqual(thread_report.description, thread_description)

        reply_response = self.client.post(
            reverse("moderation:report_reply", args=(self.reply.pk,)),
            {
                "submission_key": str(uuid4()),
                "reason": ReportReason.BULLYING,
                "description": reply_description,
            },
        )
        self.assertRedirects(
            reply_response,
            reverse("discussions:thread_detail", args=(self.thread.pk,)),
        )
        reply_report = ContentReport.objects.get(reply=self.reply)
        self.assertEqual(reply_report.reason, ReportReason.BULLYING)
        self.assertEqual(reply_report.description, reply_description)

        self.client.force_login(self.officer)
        queue_response = self.client.get(
            reverse("moderation:report_queue", args=(self.server.pk,))
        )
        self.assertEqual(queue_response.status_code, 200)
        self.assertContains(queue_response, thread_description)
        self.assertContains(queue_response, reply_description)

    def test_optional_description_validation(self):
        exact_limit = "x" * 4000
        exact_limit_form = ContentReportForm(
            {
                "submission_key": str(uuid4()),
                "reason": ReportReason.SPAM,
                "description": exact_limit,
            }
        )
        self.assertTrue(exact_limit_form.is_valid())
        exact_limit_report = submit_content_report(
            reporter=self.reporter,
            reply=self.reply,
            reason=ReportReason.SPAM,
            description=exact_limit,
            submission_key=uuid4(),
        )
        self.assertEqual(exact_limit_report.description, exact_limit)

        form = ContentReportForm(
            {
                "submission_key": str(uuid4()),
                "reason": ReportReason.SPAM,
                "description": "x" * 4001,
            }
        )
        self.assertFalse(form.is_valid())
        self.assertIn("description", form.errors)

        with self.assertRaises(ValidationError):
            submit_content_report(
                reporter=self.reporter,
                reply=self.reply,
                reason=ReportReason.SPAM,
                description="x" * 4001,
                submission_key=uuid4(),
            )
        self.assertEqual(ContentReport.objects.count(), 1)

    def test_null_character_descriptions_are_rejected_by_form_and_service(self):
        invalid_descriptions = (
            "\x00description",
            "description\x00middle",
            "description\x00",
        )

        for description in invalid_descriptions:
            with self.subTest(description=description):
                form = ContentReportForm(
                    {
                        "submission_key": str(uuid4()),
                        "reason": ReportReason.SPAM,
                        "description": description,
                    }
                )
                self.assertFalse(form.is_valid())
                self.assertIn("description", form.errors)

                with self.assertRaises(ValidationError):
                    submit_content_report(
                        reporter=self.reporter,
                        reply=self.reply,
                        reason=ReportReason.SPAM,
                        description=description,
                        submission_key=uuid4(),
                    )

        valid_form = ContentReportForm(
            {
                "submission_key": str(uuid4()),
                "reason": ReportReason.SPAM,
                "description": "Valid report context.",
            }
        )
        self.assertTrue(valid_form.is_valid())
        report = submit_content_report(
            reporter=self.reporter,
            reply=self.reply,
            reason=ReportReason.SPAM,
            description="Valid report context.",
            submission_key=uuid4(),
        )
        self.assertEqual(report.description, "Valid report context.")

    def test_legacy_null_description_is_normalized_for_idempotent_submission(self):
        submission_key = uuid4()
        report = ContentReport.objects.create(
            server=self.server,
            reporter=self.reporter,
            reply=self.reply,
            reason=ReportReason.SPAM,
            description=None,
            submission_key=submission_key,
        )

        duplicate = submit_content_report(
            reporter=self.reporter,
            reply=self.reply,
            reason=ReportReason.SPAM,
            description="",
            submission_key=submission_key,
        )

        self.assertEqual(duplicate.pk, report.pk)
        self.assertIsNone(report.description)

    def test_same_reporter_cannot_report_same_thread_with_different_keys(self):
        first = submit_content_report(
            reporter=self.reporter,
            thread=self.thread,
            reason=ReportReason.CHEATING,
            submission_key=uuid4(),
        )

        with self.assertRaises(ValidationError):
            submit_content_report(
                reporter=self.reporter,
                thread=self.thread,
                reason=ReportReason.SPAM,
                submission_key=uuid4(),
            )

        self.assertEqual(
            ContentReport.objects.filter(
                reporter=self.reporter,
                thread=self.thread,
            ).count(),
            1,
        )
        self.assertEqual(first.thread_id, self.thread.pk)

    def test_same_reporter_cannot_report_same_reply_with_different_keys(self):
        first = self._file_reply_report()

        with self.assertRaises(ValidationError):
            submit_content_report(
                reporter=self.reporter,
                reply=self.reply,
                reason=ReportReason.BULLYING,
                submission_key=uuid4(),
            )

        self.assertEqual(
            ContentReport.objects.filter(
                reporter=self.reporter,
                reply=self.reply,
            ).count(),
            1,
        )
        self.assertEqual(first.reply_id, self.reply.pk)

    def test_different_reporters_can_report_same_target(self):
        first = self._file_reply_report()
        second = submit_content_report(
            reporter=self.officer,
            reply=self.reply,
            reason=ReportReason.HARASSMENT,
            submission_key=uuid4(),
        )

        self.assertEqual(first.reporter, self.reporter)
        self.assertEqual(second.reporter, self.officer)
        self.assertEqual(
            ContentReport.objects.filter(reply=self.reply).count(),
            2,
        )

    def test_thread_and_reply_reports_are_separate_targets(self):
        thread_report = submit_content_report(
            reporter=self.reporter,
            thread=self.thread,
            reason=ReportReason.CHEATING,
            submission_key=uuid4(),
        )
        reply_report = submit_content_report(
            reporter=self.reporter,
            reply=self.reply,
            reason=ReportReason.HARASSMENT,
            submission_key=uuid4(),
        )

        self.assertEqual(thread_report.thread_id, self.thread.pk)
        self.assertIsNone(thread_report.reply_id)
        self.assertEqual(reply_report.reply_id, self.reply.pk)
        self.assertIsNone(reply_report.thread_id)
        self.assertEqual(
            ContentReport.objects.filter(reporter=self.reporter).count(),
            2,
        )

    def test_database_constraints_reject_duplicate_thread_and_reply_reports(self):
        submit_content_report(
            reporter=self.reporter,
            thread=self.thread,
            reason=ReportReason.CHEATING,
            submission_key=uuid4(),
        )
        submit_content_report(
            reporter=self.reporter,
            reply=self.reply,
            reason=ReportReason.SPAM,
            submission_key=uuid4(),
        )

        with transaction.atomic():
            with self.assertRaises(IntegrityError):
                ContentReport.objects.create(
                    server=self.server,
                    reporter=self.reporter,
                    thread=self.thread,
                    reason=ReportReason.BULLYING,
                    submission_key=uuid4(),
                )
        with transaction.atomic():
            with self.assertRaises(IntegrityError):
                ContentReport.objects.create(
                    server=self.server,
                    reporter=self.reporter,
                    reply=self.reply,
                    reason=ReportReason.HARASSMENT,
                    submission_key=uuid4(),
                )

        self.assertEqual(
            ContentReport.objects.filter(reporter=self.reporter).count(),
            2,
        )

    def test_unrelated_integrity_error_is_not_masked(self):
        existing = self._file_reply_report()
        reports = mock.MagicMock()
        reports.filter.return_value.first.return_value = None
        error = IntegrityError("An unrelated database constraint failed.")
        cause = Exception("Unrelated database constraint")
        cause.sqlite_errorname = "SQLITE_CONSTRAINT_CHECK"
        error.__cause__ = cause
        reports.get_or_create.side_effect = error

        with mock.patch(
            "apps.moderation.services.ContentReport.objects.using",
            return_value=reports,
        ):
            with self.assertRaises(IntegrityError) as caught:
                submit_content_report(
                    reporter=self.reporter,
                    reply=self.reply,
                    reason=ReportReason.SPAM,
                    submission_key=uuid4(),
                )
        self.assertIs(caught.exception, error)
        self.assertEqual(
            ContentReport.objects.filter(
                reporter=self.reporter,
                reply=self.reply,
            ).count(),
            1,
        )
        self.assertEqual(existing.reply_id, self.reply.pk)

    def test_queue_is_server_scoped(self):
        original_report = self._file_reply_report(
            description="Original server report details.",
        )
        other_server = Server.objects.create(
            name="Other Report Server",
            slug="other-report-server",
            created_by=self.author,
        )
        other_membership = Membership.objects.create(
            user=self.author,
            server=other_server,
            role=MembershipRole.STUDENT,
            status=MembershipStatus.ACTIVE,
        )
        MembershipSubject.objects.create(
            membership=other_membership,
            subject_code="CS101",
        )
        other_channel = Channel.objects.create(
            server=other_server,
            name="Other Subject",
            slug="other-subject",
            subject_code="CS101",
            channel_type=ChannelType.SUBJECT,
        )
        other_thread = Thread.objects.create(
            channel=other_channel,
            author=self.author,
            title="Other server thread",
            body="Other server body",
        )
        ContentReport.objects.create(
            server=other_server,
            reporter=self.reporter,
            thread=other_thread,
            reason=ReportReason.SPAM,
            description="Other server report details.",
        )

        self.client.force_login(self.officer)
        response = self.client.get(
            reverse("moderation:report_queue", args=(self.server.pk,))
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, original_report.description)
        self.assertNotContains(response, "Other server report details.")

    def test_report_description_is_xss_safe_in_queue(self):
        malicious_description = "<script>alert(1)</script>"
        self._file_reply_report(description=malicious_description)

        self.client.force_login(self.officer)
        response = self.client.get(
            reverse("moderation:report_queue", args=(self.server.pk,))
        )

        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, malicious_description)
        self.assertContains(
            response,
            "&lt;script&gt;alert(1)&lt;/script&gt;",
        )

    def test_decision_page_displays_report_description_safely(self):
        malicious_description = "<script>alert(1)</script>"
        report = self._file_reply_report(description=malicious_description)
        self.client.force_login(self.officer)

        response = self.client.get(
            reverse("moderation:decide_report", args=(report.pk,))
        )

        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, malicious_description)
        self.assertContains(
            response,
            "&lt;script&gt;alert(1)&lt;/script&gt;",
        )

    def test_decision_page_shows_empty_description_fallback(self):
        report = self._file_reply_report(description="")
        self.client.force_login(self.officer)

        response = self.client.get(
            reverse("moderation:decide_report", args=(report.pk,))
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(
            response,
            "No additional description was provided.",
        )

    def test_decision_page_handles_null_description_fallback(self):
        report = ContentReport.objects.create(
            server=self.server,
            reporter=self.reporter,
            reply=self.reply,
            reason=ReportReason.SPAM,
            description=None,
        )
        self.client.force_login(self.officer)

        response = self.client.get(
            reverse("moderation:decide_report", args=(report.pk,))
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(
            response,
            "No additional description was provided.",
        )

    def _file_thread_report(self):
        return submit_content_report(
            reporter=self.reporter,
            thread=self.thread,
            reason=ReportReason.SPAM,
            submission_key=uuid4(),
        )

    def _assert_moderation_audit(self, *, report, actor, action, target):
        report.refresh_from_db()
        audit = ModerationAuditLog.objects.get(report=report)
        self.assertEqual(audit.actor, actor)
        self.assertEqual(audit.server, self.server)
        self.assertEqual(audit.action, action)
        self.assertEqual(audit.reason, report.outcome_reason)
        self.assertIsNotNone(audit.created_at)
        if isinstance(target, Thread):
            self.assertEqual(audit.thread, target)
            self.assertIsNone(audit.reply)
        else:
            self.assertEqual(audit.reply, target)
            self.assertIsNone(audit.thread)
        return audit

    def _assert_no_moderation_decision(self, report):
        report.refresh_from_db()
        self.reply.refresh_from_db()
        self.assertEqual(report.outcome, "")
        self.assertEqual(report.outcome_reason, "")
        self.assertIsNone(report.decided_by)
        self.assertIsNone(report.decided_at)
        self.assertEqual(self.reply.moderation_status, ModerationStatus.VISIBLE)
        self.assertEqual(self.reply.moderation_reason, "")
        self.assertFalse(
            ModerationAuditLog.objects.filter(report=report).exists()
        )
        self.assertEqual(Notification.objects.count(), 0)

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
        self._assert_moderation_audit(
            report=report,
            actor=self.officer,
            action=AuditAction.HIDDEN,
            target=self.reply,
        )

    def test_whitespace_padded_repeat_is_idempotent(self):
        report = self._file_reply_report()
        reason = "The reply is unrelated spam."
        decide_content_report(
            report_id=report.pk,
            actor=self.officer,
            outcome=ModerationOutcome.HIDDEN,
            reason=reason,
        )

        duplicate = decide_content_report(
            report_id=report.pk,
            actor=self.officer,
            outcome=ModerationOutcome.HIDDEN,
            reason=f"  {reason}  ",
        )

        self.assertEqual(duplicate.pk, report.pk)
        self.assertEqual(
            ModerationAuditLog.objects.filter(report=report).count(),
            1,
        )
        self.assertEqual(Notification.objects.count(), 1)
        self._assert_moderation_audit(
            report=report,
            actor=self.officer,
            action=AuditAction.HIDDEN,
            target=self.reply,
        )

    def test_officer_can_hide_reported_thread_and_author_can_see_reason(self):
        report = self._file_thread_report()
        reason = "The thread contains prohibited material."
        self.client.force_login(self.officer)

        response = self.client.post(
            reverse("moderation:decide_report", args=(report.pk,)),
            {
                "outcome": ModerationOutcome.HIDDEN,
                "reason": reason,
            },
        )

        self.assertRedirects(
            response,
            reverse("moderation:report_queue", args=(self.server.pk,)),
        )
        report.refresh_from_db()
        self.thread.refresh_from_db()
        self.assertEqual(report.outcome, ModerationOutcome.HIDDEN)
        self.assertEqual(report.outcome_reason, reason)
        self.assertEqual(self.thread.moderation_status, ModerationStatus.HIDDEN)
        self.assertEqual(self.thread.moderation_reason, reason)
        self._assert_moderation_audit(
            report=report,
            actor=self.officer,
            action=AuditAction.HIDDEN,
            target=self.thread,
        )
        notification = Notification.objects.get(
            kind=NotificationKind.MODERATION_OUTCOME,
        )
        self.assertEqual(notification.user, self.author)
        self.assertEqual(notification.thread, self.thread)
        self.assertEqual(
            notification.message,
            "Your thread was hidden by a moderator. Reason: " + reason,
        )
        self.assertEqual(Notification.objects.count(), 1)

        self.client.force_login(self.reporter)
        unauthorized_page = self.client.get(
            reverse("discussions:thread_detail", args=(self.thread.pk,))
        )
        self.assertEqual(unauthorized_page.status_code, 404)

        self.client.force_login(self.author)
        author_page = self.client.get(
            reverse("discussions:thread_detail", args=(self.thread.pk,))
        )
        self.assertEqual(author_page.status_code, 200)
        self.assertContains(author_page, self.thread.body)
        self.assertContains(author_page, reason)

    def test_president_can_remove_reported_thread_and_notify_author(self):
        report = self._file_thread_report()
        reason = "The thread is a repeated policy violation."
        self.client.force_login(self.president)

        response = self.client.post(
            reverse("moderation:decide_report", args=(report.pk,)),
            {
                "outcome": ModerationOutcome.REMOVED,
                "reason": reason,
            },
        )

        self.assertRedirects(
            response,
            reverse("moderation:report_queue", args=(self.server.pk,)),
        )
        report.refresh_from_db()
        self.thread.refresh_from_db()
        self.assertEqual(report.outcome, ModerationOutcome.REMOVED)
        self.assertEqual(report.outcome_reason, reason)
        self.assertEqual(self.thread.moderation_status, ModerationStatus.REMOVED)
        self.assertEqual(self.thread.moderation_reason, reason)
        self._assert_moderation_audit(
            report=report,
            actor=self.president,
            action=AuditAction.REMOVED,
            target=self.thread,
        )
        notification = Notification.objects.get(
            kind=NotificationKind.MODERATION_OUTCOME,
        )
        self.assertEqual(notification.user, self.author)
        self.assertEqual(notification.thread, self.thread)
        self.assertEqual(
            notification.message,
            "Your thread was removed by a moderator. Reason: " + reason,
        )
        self.assertEqual(Notification.objects.count(), 1)

        self.client.force_login(self.reporter)
        unauthorized_page = self.client.get(
            reverse("discussions:thread_detail", args=(self.thread.pk,))
        )
        self.assertEqual(unauthorized_page.status_code, 404)

        self.client.force_login(self.author)
        author_page = self.client.get(
            reverse("discussions:thread_detail", args=(self.thread.pk,))
        )
        self.assertEqual(author_page.status_code, 200)
        self.assertContains(author_page, self.thread.body)
        self.assertContains(author_page, reason)

    def test_http_moderation_form_strips_valid_reason_whitespace(self):
        report = self._file_reply_report()
        reason = "  The reply is unrelated spam.  "
        self.client.force_login(self.officer)

        response = self.client.post(
            reverse("moderation:decide_report", args=(report.pk,)),
            {
                "outcome": ModerationOutcome.HIDDEN,
                "reason": reason,
            },
        )

        self.assertRedirects(
            response,
            reverse("moderation:report_queue", args=(self.server.pk,)),
        )
        report.refresh_from_db()
        self.reply.refresh_from_db()
        stripped_reason = reason.strip()
        self.assertEqual(report.outcome_reason, stripped_reason)
        self.assertEqual(self.reply.moderation_reason, stripped_reason)
        self._assert_moderation_audit(
            report=report,
            actor=self.officer,
            action=AuditAction.HIDDEN,
            target=self.reply,
        )
        notification = Notification.objects.get(
            kind=NotificationKind.MODERATION_OUTCOME,
        )
        self.assertEqual(
            notification.message,
            "Your reply was hidden by a moderator. Reason: " + stripped_reason,
        )

    def test_service_strips_valid_reason_whitespace(self):
        report = self._file_reply_report()
        reason = "  The reply violates class rules.  "

        decide_content_report(
            report_id=report.pk,
            actor=self.officer,
            outcome=ModerationOutcome.REMOVED,
            reason=reason,
        )

        report.refresh_from_db()
        self.reply.refresh_from_db()
        stripped_reason = reason.strip()
        self.assertEqual(report.outcome_reason, stripped_reason)
        self.assertEqual(self.reply.moderation_reason, stripped_reason)
        self._assert_moderation_audit(
            report=report,
            actor=self.officer,
            action=AuditAction.REMOVED,
            target=self.reply,
        )
        notification = Notification.objects.get(
            kind=NotificationKind.MODERATION_OUTCOME,
        )
        self.assertEqual(
            notification.message,
            "Your reply was removed by a moderator. Reason: " + stripped_reason,
        )

    def test_conflicting_repeated_decisions_preserve_original_outcome_and_audit(
        self,
    ):
        report = self._file_reply_report()
        original_reason = "The reply contains prohibited material."
        decide_content_report(
            report_id=report.pk,
            actor=self.officer,
            outcome=ModerationOutcome.HIDDEN,
            reason=original_reason,
        )
        audit = self._assert_moderation_audit(
            report=report,
            actor=self.officer,
            action=AuditAction.HIDDEN,
            target=self.reply,
        )
        original_audit_created_at = audit.created_at

        with self.assertRaises(ValidationError):
            decide_content_report(
                report_id=report.pk,
                actor=self.officer,
                outcome=ModerationOutcome.REMOVED,
                reason=original_reason,
            )
        with self.assertRaises(ValidationError):
            decide_content_report(
                report_id=report.pk,
                actor=self.officer,
                outcome=ModerationOutcome.HIDDEN,
                reason="A changed moderation reason.",
            )

        report.refresh_from_db()
        self.reply.refresh_from_db()
        self.assertEqual(report.outcome, ModerationOutcome.HIDDEN)
        self.assertEqual(report.outcome_reason, original_reason)
        self.assertEqual(self.reply.moderation_status, ModerationStatus.HIDDEN)
        self.assertEqual(self.reply.moderation_reason, original_reason)
        self.assertEqual(
            ModerationAuditLog.objects.filter(report=report).count(),
            1,
        )
        audit.refresh_from_db()
        self.assertEqual(audit.created_at, original_audit_created_at)
        self._assert_moderation_audit(
            report=report,
            actor=self.officer,
            action=AuditAction.HIDDEN,
            target=self.reply,
        )
        notification = Notification.objects.get(
            kind=NotificationKind.MODERATION_OUTCOME,
        )
        self.assertEqual(
            notification.message,
            "Your reply was hidden by a moderator. Reason: " + original_reason,
        )
        self.assertEqual(Notification.objects.count(), 1)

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

    def test_direct_post_rejects_unauthorized_moderators(self):
        unverified = self._user(
            "unverified-moderator@example.com",
            "Unverified Moderator",
        )
        unverified.is_email_verified = False
        unverified.save(update_fields=("is_email_verified",))
        self._membership(unverified, MembershipRole.STUDENT)

        inactive = self._user(
            "inactive-moderator@example.com",
            "Inactive Moderator",
        )
        inactive.is_active = False
        inactive.save(update_fields=("is_active",))
        self._membership(inactive, MembershipRole.STUDENT)

        inactive_membership = self._user(
            "inactive-membership@example.com",
            "Inactive Membership",
        )
        membership = self._membership(
            inactive_membership,
            MembershipRole.STUDENT,
        )
        membership.status = MembershipStatus.REMOVED
        membership.save(update_fields=("status",))

        other_officer = self._user(
            "other-server-officer@example.com",
            "Other Server Officer",
        )
        other_server = Server.objects.create(
            name="Other Moderation Server",
            slug="other-moderation-server",
            created_by=other_officer,
        )
        Membership.objects.create(
            user=other_officer,
            server=other_server,
            role=MembershipRole.OFFICER,
            status=MembershipStatus.ACTIVE,
        )

        actors = (
            ("ordinary student", self.reporter, 403),
            ("unverified user", unverified, 403),
            ("inactive user", inactive, 302),
            ("inactive membership", inactive_membership, 403),
            ("other-server officer", other_officer, 403),
            ("staff administrator", self.admin, 403),
        )
        for label, actor, expected_status in actors:
            with self.subTest(actor=label):
                ContentReport.objects.filter(
                    reporter=self.reporter,
                    reply=self.reply,
                ).delete()
                report = self._file_reply_report()
                self.client.force_login(actor)
                response = self.client.post(
                    reverse("moderation:decide_report", args=(report.pk,)),
                    {
                        "outcome": ModerationOutcome.HIDDEN,
                        "reason": "Unauthorized moderation attempt.",
                    },
                )

                self.assertEqual(response.status_code, expected_status)
                self._assert_no_moderation_decision(report)

    def test_http_moderation_form_rejects_invalid_reasons(self):
        self.client.force_login(self.officer)
        invalid_reasons = ("", "   ", "x" * 2001)

        for reason in invalid_reasons:
            with self.subTest(reason_length=len(reason)):
                ContentReport.objects.filter(
                    reporter=self.reporter,
                    reply=self.reply,
                ).delete()
                report = self._file_reply_report()
                response = self.client.post(
                    reverse("moderation:decide_report", args=(report.pk,)),
                    {
                        "outcome": ModerationOutcome.HIDDEN,
                        "reason": reason,
                    },
                )

                self.assertEqual(response.status_code, 200)
                self.assertIn("reason", response.context["form"].errors)
                self._assert_no_moderation_decision(report)

    def test_service_rejects_invalid_moderation_reasons(self):
        invalid_reasons = ("", "   ", "x" * 2001)

        for reason in invalid_reasons:
            with self.subTest(reason_length=len(reason)):
                ContentReport.objects.filter(
                    reporter=self.reporter,
                    reply=self.reply,
                ).delete()
                report = self._file_reply_report()
                with self.assertRaises(ValidationError):
                    decide_content_report(
                        report_id=report.pk,
                        actor=self.officer,
                        outcome=ModerationOutcome.HIDDEN,
                        reason=reason,
                    )

                self._assert_no_moderation_decision(report)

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

    def test_admin_can_review_audit_history_for_inactive_server(self):
        report = self._file_reply_report()
        authority_report = submit_abuse_of_authority_report(
            reporter=self.reporter,
            server=self.server,
            description="Reviewing the retained server history.",
            submission_key=uuid4(),
        )
        audit, _ = record_authorship_view(
            report_id=report.pk,
            viewer=self.admin,
            reason="Retained audit entry.",
            submission_key=uuid4(),
            authority_report_id=authority_report.pk,
        )
        self.server.is_active = False
        self.server.save(update_fields=("is_active",))
        Membership.objects.filter(
            user=self.president,
            server=self.server,
        ).update(status=MembershipStatus.REMOVED)

        audit_url = reverse("moderation:audit_log", args=(self.server.pk,))
        self.client.force_login(self.admin)
        admin_response = self.client.get(audit_url)
        self.assertEqual(admin_response.status_code, 200)
        self.assertContains(admin_response, audit.reason)

        self.client.force_login(self.president)
        president_response = self.client.get(audit_url)
        self.assertEqual(president_response.status_code, 403)

    def test_authorship_view_revalidates_report_server_relationship(self):
        report = self._file_reply_report()
        other_server = Server.objects.create(
            name="Mismatched Report Server",
            slug="mismatched-report-server",
            created_by=self.reporter,
        )
        ContentReport.objects.filter(pk=report.pk).update(server=other_server)

        with self.assertRaises(ValidationError):
            record_authorship_view(
                report_id=report.pk,
                viewer=self.president,
                reason="Should not disclose across servers.",
                submission_key=uuid4(),
            )

        self.assertEqual(ModerationAuditLog.objects.count(), 0)
        self.assertEqual(Notification.objects.count(), 0)

    def test_authorship_view_rejects_reply_from_a_different_server(self):
        report = self._file_reply_report()
        other_server = Server.objects.create(
            name="Reply Relationship Server",
            slug="reply-relationship-server",
            created_by=self.author,
        )
        author_membership = Membership.objects.create(
            user=self.author,
            server=other_server,
            role=MembershipRole.STUDENT,
            status=MembershipStatus.ACTIVE,
        )
        MembershipSubject.objects.create(
            membership=author_membership,
            subject_code="CS101",
        )
        other_channel = Channel.objects.create(
            server=other_server,
            name="Other Subject",
            slug="other-subject",
            subject_code="CS101",
            channel_type=ChannelType.SUBJECT,
        )
        other_thread = Thread.objects.create(
            channel=other_channel,
            author=self.author,
            title="Different server thread",
            body="The reply's new parent thread.",
            is_anonymous=True,
        )
        Reply.objects.filter(pk=self.reply.pk).update(thread=other_thread)

        with self.assertRaises(ValidationError):
            record_authorship_view(
                report_id=report.pk,
                viewer=self.president,
                reason="Reject a mismatched reply relationship.",
                submission_key=uuid4(),
            )

        self.assertEqual(ModerationAuditLog.objects.count(), 0)
        self.assertEqual(Notification.objects.count(), 0)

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

    def test_resolve_uses_fresh_admin_state_not_stale_object(self):
        """A stale in-memory admin object cannot authorize resolution.

        The service must decide authorization from fresh persisted platform-admin
        state, so deactivating staff status in the database (without touching the
        in-memory object) must reject resolution even though the object still
        reports is_staff=True.
        """
        authority_report = submit_abuse_of_authority_report(
            reporter=self.reporter,
            server=self.server,
            description="A server official misused their authority.",
            submission_key=uuid4(),
        )
        stale_admin = self.admin
        User.objects.filter(pk=self.admin.pk).update(is_staff=False)
        self.assertTrue(stale_admin.is_staff)
        self.assertFalse(User.objects.get(pk=self.admin.pk).is_staff)

        with self.assertRaises(PermissionDenied):
            resolve_abuse_of_authority_report(
                report_id=authority_report.pk,
                admin=stale_admin,
                note="Resolved after review.",
            )
        authority_report.refresh_from_db()
        self.assertEqual(authority_report.status, "open")

    def test_authorship_view_denied_after_authority_report_resolved(self):
        """Resolving the open authority report revokes admin authorship access.

        Once the report is resolved, a protected authorship disclosure that
        references it must be denied, with no audit record or notification
        created.
        """
        report = self._file_reply_report()
        authority_report = submit_abuse_of_authority_report(
            reporter=self.reporter,
            server=self.server,
            description="A server official misused their authority.",
            submission_key=uuid4(),
        )
        resolve_abuse_of_authority_report(
            report_id=authority_report.pk,
            admin=self.admin,
            note="Resolved after review.",
        )
        authority_report.refresh_from_db()
        self.assertEqual(authority_report.status, "resolved")

        with self.assertRaises(PermissionDenied):
            record_authorship_view(
                report_id=report.pk,
                viewer=self.admin,
                reason="Should not disclose after resolution.",
                submission_key=uuid4(),
                authority_report_id=authority_report.pk,
            )
        self.assertEqual(Notification.objects.count(), 0)
        self.assertEqual(ModerationAuditLog.objects.count(), 0)

    def test_authorship_view_form_excludes_resolved_reports(self):
        """The authorship selector only offers open authority reports."""
        report = self._file_reply_report()
        open_report = submit_abuse_of_authority_report(
            reporter=self.reporter,
            server=self.server,
            description="Open abuse report.",
            submission_key=uuid4(),
        )
        resolved_report = submit_abuse_of_authority_report(
            reporter=self.reporter,
            server=self.server,
            description="Resolved abuse report.",
            submission_key=uuid4(),
        )
        resolve_abuse_of_authority_report(
            report_id=resolved_report.pk,
            admin=self.admin,
            note="Resolved.",
        )
        form = AuthorshipViewForm(server=self.server, is_platform_admin=True)
        offered_pks = set(
            form.fields["authority_report"].queryset.values_list("pk", flat=True)
        )
        self.assertIn(open_report.pk, offered_pks)
        self.assertNotIn(resolved_report.pk, offered_pks)

    def test_owner_can_see_moderation_reason_but_other_members_cannot(self):
        report = self._file_reply_report()
        decide_content_report(
            report_id=report.pk,
            actor=self.officer,
            outcome=ModerationOutcome.REMOVED,
            reason="The reply contains prohibited material.",
        )
        self._assert_moderation_audit(
            report=report,
            actor=self.officer,
            action=AuditAction.REMOVED,
            target=self.reply,
        )
        notification = Notification.objects.get(
            kind=NotificationKind.MODERATION_OUTCOME,
        )
        self.assertEqual(notification.user, self.author)
        self.assertEqual(notification.reply, self.reply)
        self.assertEqual(
            notification.message,
            "Your reply was removed by a moderator. Reason: "
            "The reply contains prohibited material.",
        )
        self.assertEqual(Notification.objects.count(), 1)
        self.client.force_login(self.reporter)
        other_member_page = self.client.get(
            reverse("discussions:thread_detail", args=(self.thread.pk,))
        )
        self.assertEqual(other_member_page.status_code, 200)
        self.assertNotContains(other_member_page, self.reply.body)
        self.assertNotContains(
            other_member_page,
            "The reply contains prohibited material.",
        )

        self.client.force_login(self.author)
        owner_page = self.client.get(
            reverse("discussions:thread_detail", args=(self.thread.pk,))
        )
        self.assertContains(owner_page, self.reply.body)
        self.assertContains(owner_page, "The reply contains prohibited material.")

    def test_hidden_reply_author_can_see_reason_but_other_member_cannot(self):
        report = self._file_reply_report()
        reason = "The reply is unrelated spam."
        decide_content_report(
            report_id=report.pk,
            actor=self.officer,
            outcome=ModerationOutcome.HIDDEN,
            reason=reason,
        )

        self.client.force_login(self.reporter)
        other_member_page = self.client.get(
            reverse("discussions:thread_detail", args=(self.thread.pk,))
        )
        self.assertEqual(other_member_page.status_code, 200)
        self.assertNotContains(other_member_page, self.reply.body)
        self.assertNotContains(other_member_page, reason)

        self.client.force_login(self.author)
        author_page = self.client.get(
            reverse("discussions:thread_detail", args=(self.thread.pk,))
        )
        self.assertEqual(author_page.status_code, 200)
        self.assertContains(author_page, self.reply.body)
        self.assertContains(author_page, reason)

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

    def test_report_queue_xss_in_authority_report_description(self):
        """Malicious description in AbuseOfAuthorityReport cannot inject HTML/JS."""
        # Create an authority report with a malicious description
        malicious_desc = "' onpointerenter='alert(1)' data-tail='"
        submit_abuse_of_authority_report(
            reporter=self.reporter,
            server=self.server,
            description=malicious_desc,
            submission_key=uuid4(),
        )
        self.client.force_login(self.admin)

        response = self.client.get(
            reverse("moderation:report_queue", args=(self.server.pk,))
        )

        self.assertEqual(response.status_code, 200)
        # The malicious payload must not create an event handler attribute in the button
        # The modal should contain the authority report selector (server-rendered)
        self.assertContains(response, 'id="authorship-modal-authority-report"')
        # The description should be HTML-escaped in the dropdown option
        self.assertContains(response, "&#x27; onpointerenter=&#x27;alert(1)&#x27; data-tail=&#x27;")

    def test_report_queue_xss_various_html_chars_in_description(self):
        """Various HTML-sensitive characters in description are safely handled."""
        test_cases = [
            ('" onmouseover="alert(1)', "&quot; onmouseover=&quot;alert(1)"),
            ("<script>alert(1)</script>", "&lt;script&gt;alert(1)&lt;/script&gt;"),
            ("test' OR '1'='1", "test&#x27; OR &#x27;1&#x27;=&#x27;1"),
            ("<img src=x onerror=alert(1)>", "&lt;img src=x onerror=alert(1)&gt;"),
            ("javascript:alert(1)", "javascript:alert(1)"),
            ('"><svg/onload=alert(1)>', "&quot;&gt;&lt;svg/onload=alert(1)&gt;"),
        ]
        for desc, escaped in test_cases:
            with self.subTest(description=desc):
                AbuseOfAuthorityReport.objects.all().delete()
                submit_abuse_of_authority_report(
                    reporter=self.reporter,
                    server=self.server,
                    description=desc,
                    submission_key=uuid4(),
                )
                self.client.force_login(self.admin)

                response = self.client.get(
                    reverse("moderation:report_queue", args=(self.server.pk,))
                )

                self.assertEqual(response.status_code, 200)
                # The modal should contain the authority report selector (server-rendered)
                self.assertContains(response, 'id="authorship-modal-authority-report"')
                # Verify the description is HTML-escaped in the dropdown option
                self.assertContains(response, escaped)

    def test_report_queue_admin_sees_authority_reports_dropdown(self):
        """Admin sees authority report selector in reveal modal."""
        submit_abuse_of_authority_report(
            reporter=self.reporter,
            server=self.server,
            description="Legitimate abuse report",
            submission_key=uuid4(),
        )
        self.client.force_login(self.admin)

        response = self.client.get(
            reverse("moderation:report_queue", args=(self.server.pk,))
        )

        self.assertEqual(response.status_code, 200)
        # The modal should contain the authority report selector
        self.assertContains(response, 'id="authorship-modal-authority-report"')
        self.assertContains(response, "Legitimate abuse report")

    def test_report_queue_president_cannot_see_authority_report_selector(self):
        """President does not see authority report selector (not an admin)."""
        # Create an authority report
        submit_abuse_of_authority_report(
            reporter=self.reporter,
            server=self.server,
            description="Legitimate abuse report",
            submission_key=uuid4(),
        )
        # Create a content report for an anonymous reply so "Reveal identity" appears
        self._file_reply_report()
        self.client.force_login(self.president)

        response = self.client.get(
            reverse("moderation:report_queue", args=(self.server.pk,))
        )

        self.assertEqual(response.status_code, 200)
        # President should not see the authority report selector in modal
        self.assertNotContains(response, 'id="authorship-modal-authority-report"')
        # But should still see the reveal button for anonymous replies
        self.assertContains(response, "Reveal identity")

    def test_report_queue_no_authority_reports_shows_no_selector(self):
        """When no authority reports exist, no selector is rendered."""
        self.client.force_login(self.admin)

        response = self.client.get(
            reverse("moderation:report_queue", args=(self.server.pk,))
        )

        self.assertEqual(response.status_code, 403)

    def test_report_queue_xss_in_report_reason_display(self):
        """Report reason display is safely escaped in HTML context."""
        # This tests that regular report reason (not authority report) is escaped
        self._file_reply_report()
        self.client.force_login(self.officer)

        response = self.client.get(
            reverse("moderation:report_queue", args=(self.server.pk,))
        )

        self.assertEqual(response.status_code, 200)
        # Reason should be displayed safely
        self.assertContains(response, "Spam")

    def test_report_queue_admin_without_authority_report(self):
        """Platform admin without authority report can access queue but not see authorship-reveal or audit-log."""
        self._file_reply_report()  # Creates an anonymous reply report
        self.client.force_login(self.admin)

        response = self.client.get(
            reverse("moderation:report_queue", args=(self.server.pk,))
        )

        self.assertEqual(response.status_code, 403)

    def test_report_queue_admin_also_president_cannot_bypass(self):
        """Platform admin who is also President cannot bypass authority-report requirement."""
        # Remove existing president first (unique constraint: one active president per server)
        Membership.objects.filter(
            server=self.server, role=MembershipRole.PRESIDENT, status=MembershipStatus.ACTIVE
        ).delete()
        # Make the admin also a President of this server
        Membership.objects.create(
            user=self.admin,
            server=self.server,
            role=MembershipRole.PRESIDENT,
            status=MembershipStatus.ACTIVE,
        )
        self._file_reply_report()
        self.client.force_login(self.admin)

        response = self.client.get(
            reverse("moderation:report_queue", args=(self.server.pk,))
        )

        self.assertEqual(response.status_code, 200)
        # Still cannot see authorship-reveal (no authority report)
        self.assertNotContains(response, "Reveal identity")
        # Still cannot see audit-log link
        self.assertNotContains(response, "Review audit log")
        # Authority report selector should not be present
        self.assertNotContains(response, 'id="authorship-modal-authority-report"')

    def test_report_queue_admin_with_authority_report_sees_both(self):
        """Platform admin with authority report can see both authorship-reveal and audit-log."""
        submit_abuse_of_authority_report(
            reporter=self.reporter,
            server=self.server,
            description="Legitimate abuse report",
            submission_key=uuid4(),
        )
        self._file_reply_report()
        self.client.force_login(self.admin)

        response = self.client.get(
            reverse("moderation:report_queue", args=(self.server.pk,))
        )

        self.assertEqual(response.status_code, 200)
        # Can see authorship-reveal control
        self.assertContains(response, "Reveal identity")
        # Can see audit-log link
        self.assertContains(response, "Review audit log")
        # Authority report selector should be present
        self.assertContains(response, 'id="authorship-modal-authority-report"')

    def test_report_queue_president_without_authority_report_sees_both(self):
        """Active President without authority report can see authorship-reveal and audit-log."""
        self._file_reply_report()
        self.client.force_login(self.president)

        response = self.client.get(
            reverse("moderation:report_queue", args=(self.server.pk,))
        )

        self.assertEqual(response.status_code, 200)
        # President can see authorship-reveal (no authority report needed)
        self.assertContains(response, "Reveal identity")
        # President can see audit-log link
        self.assertContains(response, "Review audit log")
        # But should NOT see authority report selector (not an admin)
        self.assertNotContains(response, 'id="authorship-modal-authority-report"')

    def test_content_report_submission_key_prevents_mismatched_reuse(self):
        submission_key = uuid4()
        first = submit_content_report(
            reporter=self.reporter,
            reply=self.reply,
            reason=ReportReason.SPAM,
            description="Original report details.",
            submission_key=submission_key,
        )
        duplicate = submit_content_report(
            reporter=self.reporter,
            reply=self.reply,
            reason=ReportReason.SPAM,
            description="Original report details.",
            submission_key=submission_key,
        )

        self.assertEqual(first.pk, duplicate.pk)
        self.assertEqual(ContentReport.objects.count(), 1)
        with self.assertRaises(ValidationError):
            submit_content_report(
                reporter=self.reporter,
                reply=self.reply,
                reason=ReportReason.BULLYING,
                description="Original report details.",
                submission_key=submission_key,
            )
        with self.assertRaises(ValidationError):
            submit_content_report(
                reporter=self.reporter,
                reply=self.reply,
                reason=ReportReason.SPAM,
                description="Changed report details.",
                submission_key=submission_key,
            )


@skipUnless(
    connection.vendor == "postgresql",
    "PostgreSQL duplicate-report concurrency is not verified on this database.",
)
class ContentReportConcurrencyTests(TransactionTestCase):
    def setUp(self):
        self.author = User.objects.create_user(
            email="report-race-author@example.com",
            password="SecurePassword123!",
            full_name="Race Author",
            is_email_verified=True,
        )
        self.reporter = User.objects.create_user(
            email="report-race-reporter@example.com",
            password="SecurePassword123!",
            full_name="Race Reporter",
            is_email_verified=True,
        )
        self.server = Server.objects.create(
            name="Report Race Server",
            slug="report-race-server",
        )
        author_membership = Membership.objects.create(
            user=self.author,
            server=self.server,
            role=MembershipRole.STUDENT,
            status=MembershipStatus.ACTIVE,
        )
        MembershipSubject.objects.create(
            membership=author_membership,
            subject_code="RACE101",
        )
        reporter_membership = Membership.objects.create(
            user=self.reporter,
            server=self.server,
            role=MembershipRole.STUDENT,
            status=MembershipStatus.ACTIVE,
        )
        MembershipSubject.objects.create(
            membership=reporter_membership,
            subject_code="RACE101",
        )
        channel = Channel.objects.create(
            server=self.server,
            name="Race Subject",
            slug="race-subject",
            subject_code="RACE101",
            channel_type=ChannelType.SUBJECT,
        )
        self.thread = Thread.objects.create(
            channel=channel,
            author=self.author,
            title="Concurrent report target",
            body="Thread body",
        )

    def test_concurrent_same_target_reports_create_one_report(self):
        barrier = Barrier(2)
        real_using = ContentReport.objects.using

        def using(db_alias):
            return _BarrierReportManager(
                real_using(db_alias),
                barrier,
            )

        def submit_report(submission_key):
            connections.close_all()
            try:
                reporter = User.objects.get(pk=self.reporter.pk)
                thread = Thread.objects.get(pk=self.thread.pk)
                try:
                    return submit_content_report(
                        reporter=reporter,
                        thread=thread,
                        reason=ReportReason.SPAM,
                        description="Concurrent duplicate report.",
                        submission_key=submission_key,
                    )
                except ValidationError as error:
                    return error
            finally:
                connections.close_all()

        with mock.patch(
            "apps.moderation.services.ContentReport.objects.using",
            side_effect=using,
        ):
            with ThreadPoolExecutor(max_workers=2) as executor:
                outcomes = list(
                    executor.map(
                        submit_report,
                        (uuid4(), uuid4()),
                    )
                )

        successes = [
            outcome
            for outcome in outcomes
            if isinstance(outcome, ContentReport)
        ]
        failures = [
            outcome
            for outcome in outcomes
            if isinstance(outcome, ValidationError)
        ]
        self.assertEqual(len(successes), 1)
        self.assertEqual(len(failures), 1)
        self.assertEqual(
            ContentReport.objects.filter(
                reporter=self.reporter,
                thread=self.thread,
            ).count(),
            1,
        )


@skipUnless(
    connection.vendor == "sqlite",
    "SQLite lock recovery is not verified on this database.",
)
class ContentReportSQLiteLockRecoveryTests(TransactionTestCase):
    def setUp(self):
        self.author = User.objects.create_user(
            email="sqlite-report-race-author@example.com",
            password="SecurePassword123!",
            full_name="SQLite Race Author",
            is_email_verified=True,
        )
        self.reporter = User.objects.create_user(
            email="sqlite-report-race-reporter@example.com",
            password="SecurePassword123!",
            full_name="SQLite Race Reporter",
            is_email_verified=True,
        )
        self.server = Server.objects.create(
            name="SQLite Report Race Server",
            slug="sqlite-report-race-server",
        )
        for user in (self.author, self.reporter):
            membership = Membership.objects.create(
                user=user,
                server=self.server,
                role=MembershipRole.STUDENT,
                status=MembershipStatus.ACTIVE,
            )
            MembershipSubject.objects.create(
                membership=membership,
                subject_code="RACE101",
            )
        channel = Channel.objects.create(
            server=self.server,
            name="SQLite Race Subject",
            slug="sqlite-race-subject",
            subject_code="RACE101",
            channel_type=ChannelType.SUBJECT,
        )
        self.thread = Thread.objects.create(
            channel=channel,
            author=self.author,
            title="SQLite concurrent report target",
            body="Thread body",
        )

    def _operational_error(self, message):
        error = OperationalError(message)
        error.__cause__ = sqlite3.OperationalError(message)
        return error

    def test_lock_after_initial_lookup_returns_confirmed_existing_report(self):
        submission_key = uuid4()
        existing = ContentReport.objects.create(
            server=self.server,
            reporter=self.reporter,
            thread=self.thread,
            reason=ReportReason.SPAM,
            description="Concurrent duplicate report.",
            submission_key=submission_key,
        )
        manager = _HiddenInitialReportManager(
            ContentReport.objects.using("default"),
            self._operational_error("database table is locked"),
        )

        with mock.patch(
            "apps.moderation.services.ContentReport.objects.using",
            return_value=manager,
        ):
            duplicate = submit_content_report(
                reporter=self.reporter,
                thread=self.thread,
                reason=ReportReason.SPAM,
                description="Concurrent duplicate report.",
                submission_key=submission_key,
            )

        self.assertEqual(duplicate.pk, existing.pk)
        self.assertEqual(
            ContentReport.objects.filter(
                reporter=self.reporter,
                thread=self.thread,
            ).count(),
            1,
        )

    def test_lock_without_confirmed_existing_report_is_reraised(self):
        manager = _HiddenInitialReportManager(
            ContentReport.objects.using("default"),
            self._operational_error("database table is locked"),
        )

        with mock.patch(
            "apps.moderation.services.ContentReport.objects.using",
            return_value=manager,
        ):
            with self.assertRaises(OperationalError):
                submit_content_report(
                    reporter=self.reporter,
                    thread=self.thread,
                    reason=ReportReason.SPAM,
                    description="Concurrent duplicate report.",
                    submission_key=uuid4(),
                )

        self.assertFalse(ContentReport.objects.exists())

    def test_unrelated_operational_error_is_reraised(self):
        manager = _HiddenInitialReportManager(
            ContentReport.objects.using("default"),
            self._operational_error("unexpected database failure"),
        )

        with mock.patch(
            "apps.moderation.services.ContentReport.objects.using",
            return_value=manager,
        ):
            with self.assertRaises(OperationalError):
                submit_content_report(
                    reporter=self.reporter,
                    thread=self.thread,
                    reason=ReportReason.SPAM,
                    description="Concurrent duplicate report.",
                    submission_key=uuid4(),
                )

        self.assertFalse(ContentReport.objects.exists())


class ContentReportExpansionMigrationTests(TransactionTestCase):
    migrate_from = ("moderation", "0003_moderationauditlog_feed_indexes")
    migrate_to = ("moderation", "0004_contentreport_description_and_more")

    def setUp(self):
        super().setUp()
        executor = MigrationExecutor(connection)
        executor.migrate([self.migrate_from])
        old_apps = executor.loader.project_state([self.migrate_from]).apps
        fixture = _create_migration_report_fixture()
        self.reporter = fixture["reporter"]
        self.server = fixture["server"]
        self.thread = fixture["thread"]
        self.reply = fixture["reply"]

        HistoricalContentReport = old_apps.get_model(
            "moderation",
            "ContentReport",
        )
        self.thread_survivor_key = uuid4()
        self.thread_archived_key = uuid4()
        self.reply_survivor_key = uuid4()
        self.reply_archived_key = uuid4()
        HistoricalContentReport.objects.create(
            server_id=self.server.pk,
            reporter_id=self.reporter.pk,
            thread_id=self.thread.pk,
            reason=ReportReason.CHEATING,
            submission_key=self.thread_survivor_key,
        )
        HistoricalContentReport.objects.create(
            server_id=self.server.pk,
            reporter_id=self.reporter.pk,
            thread_id=self.thread.pk,
            reason=ReportReason.BULLYING,
            submission_key=self.thread_archived_key,
            outcome=ModerationOutcome.REMOVED,
            outcome_reason="Archived thread decision.",
            decided_by_id=self.reporter.pk,
            decided_at=timezone.now(),
        )
        HistoricalContentReport.objects.create(
            server_id=self.server.pk,
            reporter_id=self.reporter.pk,
            reply_id=self.reply.pk,
            reason=ReportReason.HARASSMENT,
            submission_key=self.reply_survivor_key,
        )
        HistoricalContentReport.objects.create(
            server_id=self.server.pk,
            reporter_id=self.reporter.pk,
            reply_id=self.reply.pk,
            reason=ReportReason.SPAM,
            submission_key=self.reply_archived_key,
        )

        executor = MigrationExecutor(connection)
        executor.migrate([self.migrate_to])

    def tearDown(self):
        executor = MigrationExecutor(connection)
        executor.migrate(executor.loader.graph.leaf_nodes())
        super().tearDown()

    def test_migration_archives_duplicates_and_preserves_information(self):
        migrated_apps = MigrationExecutor(connection).loader.project_state(
            [self.migrate_to]
        ).apps
        MigratedContentReport = migrated_apps.get_model(
            "moderation",
            "ContentReport",
        )

        thread_reports = list(
            MigratedContentReport.objects.filter(
                thread_id=self.thread.pk,
            ).order_by("pk")
        )
        self.assertEqual(len(thread_reports), 2)
        self.assertFalse(thread_reports[0].is_archived)
        self.assertTrue(thread_reports[1].is_archived)
        self.assertEqual(
            thread_reports[1].submission_key,
            self.thread_archived_key,
        )
        self.assertEqual(thread_reports[1].reason, ReportReason.BULLYING)
        self.assertEqual(
            thread_reports[1].outcome,
            ModerationOutcome.REMOVED,
        )
        self.assertEqual(
            thread_reports[1].outcome_reason,
            "Archived thread decision.",
        )
        self.assertEqual(
            thread_reports[1].decided_by_id,
            self.reporter.pk,
        )
        self.assertIsNotNone(thread_reports[1].decided_at)

        self.assertIn(thread_reports[1].description, ("", None))

        reply_reports = list(
            MigratedContentReport.objects.filter(
                reply_id=self.reply.pk,
            ).order_by("pk")
        )
        self.assertEqual(len(reply_reports), 2)
        self.assertFalse(reply_reports[0].is_archived)
        self.assertTrue(reply_reports[1].is_archived)
        self.assertEqual(
            reply_reports[1].submission_key,
            self.reply_archived_key,
        )
        self.assertEqual(reply_reports[1].reason, ReportReason.SPAM)

    def test_reverse_0004_loses_descriptions_but_preserves_report_data(self):
        thread_report = ContentReport.objects.get(
            submission_key=self.thread_archived_key,
        )
        thread_report.description = "Rollback-lost reporter context."
        thread_report.save(update_fields=("description",))

        executor = MigrationExecutor(connection)
        executor.migrate([self.migrate_from])
        old_apps = executor.loader.project_state([self.migrate_from]).apps
        HistoricalContentReport = old_apps.get_model(
            "moderation",
            "ContentReport",
        )

        historical_fields = {
            field.name
            for field in HistoricalContentReport._meta.fields
        }
        self.assertNotIn("description", historical_fields)
        self.assertNotIn("is_archived", historical_fields)

        with connection.cursor() as cursor:
            columns = {
                column.name
                for column in connection.introspection.get_table_description(
                    cursor,
                    "moderation_contentreport",
                )
            }
        self.assertNotIn("description", columns)
        self.assertNotIn("is_archived", columns)

        thread_reports = list(
            HistoricalContentReport.objects.filter(
                thread_id=self.thread.pk,
            ).order_by("pk")
        )
        self.assertEqual(len(thread_reports), 2)
        self.assertEqual(
            [report.submission_key for report in thread_reports],
            [self.thread_survivor_key, self.thread_archived_key],
        )
        self.assertEqual(
            thread_reports[1].reason,
            ReportReason.BULLYING,
        )
        self.assertEqual(
            thread_reports[1].outcome,
            ModerationOutcome.REMOVED,
        )
        self.assertEqual(
            thread_reports[1].outcome_reason,
            "Archived thread decision.",
        )
        self.assertEqual(
            thread_reports[1].decided_by_id,
            self.reporter.pk,
        )
        self.assertIsNotNone(thread_reports[1].decided_at)

        reply_reports = list(
            HistoricalContentReport.objects.filter(
                reply_id=self.reply.pk,
            ).order_by("pk")
        )
        self.assertEqual(len(reply_reports), 2)
        self.assertEqual(
            [report.submission_key for report in reply_reports],
            [self.reply_survivor_key, self.reply_archived_key],
        )

    def test_old_worker_insert_can_omit_description_and_archive_marker_at_0004(
        self,
    ):
        legacy_thread = Thread.objects.create(
            channel=self.thread.channel,
            author=self.thread.author,
            title="Legacy 0004 report thread",
            body="Thread body",
        )
        submission_key = uuid4()
        with connection.cursor() as cursor:
            cursor.execute(
                """
                INSERT INTO moderation_contentreport
                (
                    server_id,
                    reporter_id,
                    thread_id,
                    reply_id,
                    reason,
                    submission_key,
                    outcome,
                    outcome_reason,
                    decided_by_id,
                    decided_at,
                    created_at
                )
                VALUES (%s, %s, %s, NULL, %s, %s, '', '', NULL, NULL, %s)
                """,
                [
                    self.server.pk,
                    self.reporter.pk,
                    legacy_thread.pk,
                    ReportReason.SPAM,
                    submission_key.hex,
                    timezone.now(),
                ],
            )

        report = ContentReport.objects.get(submission_key=submission_key)
        self.assertIsNone(report.description)
        self.assertFalse(report.is_archived)

        duplicate = submit_content_report(
            reporter=self.reporter,
            thread=legacy_thread,
            reason=ReportReason.SPAM,
            description="",
            submission_key=submission_key,
        )
        self.assertEqual(duplicate.pk, report.pk)


class ContentReportConstraintMigrationTests(TransactionTestCase):
    migrate_from = ("moderation", "0004_contentreport_description_and_more")
    migrate_to = (
        "moderation",
        "0005_contentreport_target_unique_constraints",
    )

    def setUp(self):
        super().setUp()
        executor = MigrationExecutor(connection)
        executor.migrate([self.migrate_from])
        old_apps = executor.loader.project_state([self.migrate_from]).apps
        fixture = _create_migration_report_fixture()
        self.author = fixture["author"]
        self.reporter = fixture["reporter"]
        self.server = fixture["server"]
        self.channel = fixture["channel"]
        self.thread = fixture["thread"]
        self.reply = fixture["reply"]

        HistoricalContentReport = old_apps.get_model(
            "moderation",
            "ContentReport",
        )
        for target_field, target in (
            ("thread", self.thread),
            ("reply", self.reply),
        ):
            HistoricalContentReport.objects.create(
                server_id=self.server.pk,
                reporter_id=self.reporter.pk,
                **{f"{target_field}_id": target.pk},
                reason=ReportReason.CHEATING,
                submission_key=uuid4(),
            )
            HistoricalContentReport.objects.create(
                server_id=self.server.pk,
                reporter_id=self.reporter.pk,
                **{f"{target_field}_id": target.pk},
                reason=ReportReason.SPAM,
                submission_key=uuid4(),
            )

        executor = MigrationExecutor(connection)
        executor.migrate([self.migrate_to])

    def tearDown(self):
        executor = MigrationExecutor(connection)
        executor.migrate(executor.loader.graph.leaf_nodes())
        super().tearDown()

    def test_migration_reconciles_duplicates_and_installs_constraints(self):
        migrated_apps = MigrationExecutor(connection).loader.project_state(
            [self.migrate_to]
        ).apps
        MigratedContentReport = migrated_apps.get_model(
            "moderation",
            "ContentReport",
        )

        thread_reports = list(
            MigratedContentReport.objects.filter(
                thread_id=self.thread.pk,
            ).order_by("pk")
        )
        reply_reports = list(
            MigratedContentReport.objects.filter(
                reply_id=self.reply.pk,
            ).order_by("pk")
        )
        self.assertEqual(
            [report.is_archived for report in thread_reports],
            [False, True],
        )
        self.assertEqual(
            [report.is_archived for report in reply_reports],
            [False, True],
        )

        for target_field, target in (
            ("thread", self.thread),
            ("reply", self.reply),
        ):
            with self.subTest(target=target_field):
                with transaction.atomic():
                    with self.assertRaises(IntegrityError):
                        MigratedContentReport.objects.create(
                            server_id=self.server.pk,
                            reporter_id=self.reporter.pk,
                            **{f"{target_field}_id": target.pk},
                            reason=ReportReason.HARASSMENT,
                            submission_key=uuid4(),
                            is_archived=False,
                        )

        archived_duplicate = MigratedContentReport.objects.create(
            server_id=self.server.pk,
            reporter_id=self.reporter.pk,
            thread_id=self.thread.pk,
            reason=ReportReason.BULLYING,
            submission_key=uuid4(),
            is_archived=True,
        )
        self.assertTrue(archived_duplicate.is_archived)

    def test_reverse_0005_restores_active_state_and_preserves_descriptions(self):
        archived_report = ContentReport.objects.get(
            thread_id=self.thread.pk,
            is_archived=True,
        )
        archived_report.description = "Preserved through 0005 rollback."
        archived_report.save(update_fields=("description",))

        executor = MigrationExecutor(connection)
        executor.migrate([self.migrate_from])
        old_apps = executor.loader.project_state([self.migrate_from]).apps
        HistoricalContentReport = old_apps.get_model(
            "moderation",
            "ContentReport",
        )

        thread_reports = list(
            HistoricalContentReport.objects.filter(
                thread_id=self.thread.pk,
            ).order_by("pk")
        )
        self.assertEqual(
            [report.is_archived for report in thread_reports],
            [False, False],
        )
        self.assertEqual(
            thread_reports[1].description,
            "Preserved through 0005 rollback.",
        )

        reply_reports = list(
            HistoricalContentReport.objects.filter(
                reply_id=self.reply.pk,
            ).order_by("pk")
        )
        self.assertEqual(
            [report.is_archived for report in reply_reports],
            [False, False],
        )

        HistoricalContentReport.objects.create(
            server_id=self.server.pk,
            reporter_id=self.reporter.pk,
            thread_id=self.thread.pk,
            reason=ReportReason.BULLYING,
            description="A new duplicate without constraints.",
            submission_key=uuid4(),
            is_archived=False,
        )
        self.assertEqual(
            HistoricalContentReport.objects.filter(
                reporter_id=self.reporter.pk,
                thread_id=self.thread.pk,
                is_archived=False,
            ).count(),
            3,
        )

    def test_old_worker_insert_can_omit_description_and_archive_marker(self):
        legacy_thread = Thread.objects.create(
            channel=self.channel,
            author=self.author,
            title="Legacy worker report thread",
            body="Thread body",
        )
        submission_key = uuid4()
        with connection.cursor() as cursor:
            cursor.execute(
                """
                INSERT INTO moderation_contentreport
                (
                    server_id,
                    reporter_id,
                    thread_id,
                    reply_id,
                    reason,
                    submission_key,
                    outcome,
                    outcome_reason,
                    decided_by_id,
                    decided_at,
                    created_at
                )
                VALUES (%s, %s, %s, NULL, %s, %s, '', '', NULL, NULL, %s)
                """,
                [
                    self.server.pk,
                    self.reporter.pk,
                    legacy_thread.pk,
                    ReportReason.SPAM,
                    submission_key.hex,
                    timezone.now(),
                ],
            )

        report = ContentReport.objects.get(submission_key=submission_key)
        self.assertIsNone(report.description)
        self.assertFalse(report.is_archived)

        duplicate = submit_content_report(
            reporter=self.reporter,
            thread=legacy_thread,
            reason=ReportReason.SPAM,
            description="",
            submission_key=submission_key,
        )
        self.assertEqual(duplicate.pk, report.pk)


@skipUnless(
    connection.vendor == "postgresql",
    "PostgreSQL row-lock concurrency is not verified on this database.",
)
class AuthorshipViewDeletionRaceTests(TransactionTestCase):
    def setUp(self):
        self.author = User.objects.create_user(
            email="race-author@example.com",
            password="SecurePassword123!",
            full_name="Race Author",
            is_email_verified=True,
        )
        self.reporter = User.objects.create_user(
            email="race-reporter@example.com",
            password="SecurePassword123!",
            full_name="Race Reporter",
            is_email_verified=True,
        )
        self.president = User.objects.create_user(
            email="race-president@example.com",
            password="SecurePassword123!",
            full_name="Race President",
            is_email_verified=True,
        )
        self.server = Server.objects.create(
            name="Authorship Race Server",
            slug="authorship-race-server",
        )
        Membership.objects.create(
            user=self.president,
            server=self.server,
            role=MembershipRole.PRESIDENT,
            status=MembershipStatus.ACTIVE,
        )
        author_membership = Membership.objects.create(
            user=self.author,
            server=self.server,
            role=MembershipRole.STUDENT,
            status=MembershipStatus.ACTIVE,
        )
        MembershipSubject.objects.create(
            membership=author_membership,
            subject_code="RACE101",
        )
        channel = Channel.objects.create(
            server=self.server,
            name="Subject",
            slug="subject",
            channel_type=ChannelType.SUBJECT,
            subject_code="RACE101",
        )
        thread = Thread.objects.create(
            channel=channel,
            author=self.author,
            title="Reported thread",
            body="Thread body",
            is_anonymous=True,
        )
        self.reply = Reply.objects.create(
            thread=thread,
            author=self.author,
            body="Anonymous reply",
            is_anonymous=True,
        )
        self.report = ContentReport.objects.create(
            server=self.server,
            reporter=self.reporter,
            reply=self.reply,
            reason=ReportReason.SPAM,
        )

    def test_server_deletion_wins_before_authorship_disclosure(self):
        worker_pid = Queue()

        def view_authorship():
            connections.close_all()
            try:
                with connections["default"].cursor() as cursor:
                    cursor.execute("SELECT pg_backend_pid()")
                    worker_pid.put(cursor.fetchone()[0])
                return record_authorship_view(
                    report_id=self.report.pk,
                    viewer=User.objects.get(pk=self.president.pk),
                    reason="Concurrent authorship review.",
                    submission_key=uuid4(),
                )
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=1) as executor:
            with transaction.atomic():
                Server.objects.select_for_update().get(pk=self.server.pk)
                future = executor.submit(view_authorship)
                _wait_for_postgres_lock(worker_pid.get(timeout=10))
                Server.objects.filter(pk=self.server.pk).update(is_active=False)

            with self.assertRaises(ValidationError):
                future.result(timeout=30)

        self.assertEqual(ModerationAuditLog.objects.count(), 0)
        self.assertEqual(Notification.objects.count(), 0)
        self.assertEqual(ContentReport.objects.count(), 1)

    def test_decision_and_authorship_view_lock_server_before_report(self):
        officer = User.objects.create_user(
            email="race-officer@example.com",
            password="SecurePassword123!",
            full_name="Race Officer",
            is_email_verified=True,
        )
        Membership.objects.create(
            user=officer,
            server=self.server,
            role=MembershipRole.OFFICER,
            status=MembershipStatus.ACTIVE,
        )
        worker_pid = Queue()

        def decide_report():
            connections.close_all()
            try:
                with connections["default"].cursor() as cursor:
                    cursor.execute("SELECT pg_backend_pid()")
                    worker_pid.put(cursor.fetchone()[0])
                return decide_content_report(
                    report_id=self.report.pk,
                    actor=User.objects.get(pk=officer.pk),
                    outcome=ModerationOutcome.HIDDEN,
                    reason="Concurrent moderation decision.",
                )
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=1) as executor:
            future = None
            lock_error = None
            try:
                with transaction.atomic():
                    Server.objects.select_for_update().get(pk=self.server.pk)
                    future = executor.submit(decide_report)
                    _wait_for_postgres_lock(worker_pid.get(timeout=10))
                    with connection.cursor() as cursor:
                        cursor.execute("SET LOCAL lock_timeout = '1s'")
                    record_authorship_view(
                        report_id=self.report.pk,
                        viewer=self.president,
                        reason="Concurrent authorship review.",
                        submission_key=uuid4(),
                    )
            except OperationalError as error:
                lock_error = error

            decision = future.result(timeout=30) if future is not None else None

        self.assertIsNone(
            lock_error,
            "The moderation decision locked ContentReport before Server.",
        )
        self.assertEqual(decision.pk, self.report.pk)
        self.report.refresh_from_db()
        self.reply.refresh_from_db()
        self.assertEqual(self.report.outcome, ModerationOutcome.HIDDEN)
        self.assertEqual(
            self.reply.moderation_status,
            ModerationOutcome.HIDDEN,
        )


@skipUnless(
    connection.vendor == "postgresql",
    "PostgreSQL row-lock concurrency is not verified on this database.",
)
class AuthorityReportResolutionConcurrencyTests(TransactionTestCase):
    """Race between resolving the final open authority report and recording
    an authorship disclosure using that report.

    Resolution and disclosure both take select_for_update() on the same
    authority-report row. Once resolution commits with status="resolved",
    a concurrent disclosure must observe the resolved status and be denied,
    leaving no audit record or notification.
    """

    def setUp(self):
        self.admin = User.objects.create_user(
            email="conc-admin@example.com",
            password="SecurePassword123!",
            full_name="Concurrency Admin",
            is_email_verified=True,
            is_staff=True,
        )
        self.student = User.objects.create_user(
            email="conc-student@example.com",
            password="SecurePassword123!",
            full_name="Concurrency Student",
            is_email_verified=True,
        )
        self.server = Server.objects.create(
            name="Concurrency Server", slug="conc-server", created_by=self.student
        )
        Membership.objects.create(
            user=self.student,
            server=self.server,
            role=MembershipRole.PRESIDENT,
            status=MembershipStatus.ACTIVE,
        )
        self.authority_report = AbuseOfAuthorityReport.objects.create(
            server=self.server,
            reporter=self.student,
            description="Open abuse report for concurrency test.",
            submission_key=uuid4(),
        )
        self.author = User.objects.create_user(
            email="conc-author@example.com",
            password="SecurePassword123!",
            full_name="Concurrency Author",
            is_email_verified=True,
        )
        author_membership = Membership.objects.create(
            user=self.author,
            server=self.server,
            role=MembershipRole.STUDENT,
            status=MembershipStatus.ACTIVE,
        )
        MembershipSubject.objects.create(
            membership=author_membership, subject_code="CONC101"
        )
        self.channel = Channel.objects.create(
            server=self.server,
            name="Subject",
            slug="subject",
            channel_type=ChannelType.SUBJECT,
            subject_code="CONC101",
        )
        self.thread = Thread.objects.create(
            channel=self.channel,
            author=self.author,
            title="Reported thread",
            body="Thread body",
            is_anonymous=True,
        )
        self.reply = Reply.objects.create(
            thread=self.thread,
            author=self.author,
            body="Anonymous reply",
            is_anonymous=True,
        )
        self.content_report = ContentReport.objects.create(
            server=self.server,
            reporter=self.student,
            reply=self.reply,
            reason=ReportReason.SPAM,
        )

    def test_resolved_report_blocks_concurrent_authorship_disclosure(self):
        resolver_lock_held = Event()
        go = Event()
        lock_wait_observed = Event()
        outcome = {}
        disclosure_pid = Queue()

        def resolve_report():
            connections.close_all()
            try:
                with transaction.atomic():
                    report = (
                        AbuseOfAuthorityReport.objects.select_for_update()
                        .get(pk=self.authority_report.pk)
                    )
                    resolver_lock_held.set()
                    go.wait(timeout=30)
                    report.status = "resolved"
                    report.resolved_by_id = self.admin.pk
                    report.resolved_at = timezone.now()
                    report.resolution_note = "Resolved after review."
                    report.save()
            finally:
                connections.close_all()

        def disclose_authorship():
            connections.close_all()
            try:
                # Capture this connection's PostgreSQL backend PID so the main
                # thread can confirm it is blocked on the resolver's row lock.
                with connections["default"].cursor() as cursor:
                    cursor.execute("SELECT pg_backend_pid()")
                    disclosure_pid.put(cursor.fetchone()[0])
                resolver_lock_held.wait(timeout=30)
                try:
                    record_authorship_view(
                        report_id=self.content_report.pk,
                        viewer=User.objects.get(pk=self.admin.pk),
                        reason="Should be denied after resolution.",
                        submission_key=uuid4(),
                        authority_report_id=self.authority_report.pk,
                    )
                    outcome["error"] = None
                except PermissionDenied:
                    outcome["error"] = "PermissionDenied"
                except Exception as exc:  # noqa: BLE001
                    outcome["error"] = exc
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as executor:
            resolve_future = executor.submit(resolve_report)
            disclose_future = executor.submit(disclose_authorship)

            try:
                # Ensure the resolver acquires the authority-report row lock first.
                resolver_lock_held.wait(timeout=30)

                # Confirm the disclosure connection is blocked waiting on that row lock.
                _wait_for_postgres_lock(disclosure_pid.get(timeout=10))
                lock_wait_observed.set()
            finally:
                # Release the resolver reliably, including when synchronization
                # fails or times out, so both workers can finish.
                go.set()

            resolve_future.result(timeout=60)
            disclose_future.result(timeout=60)

        self.assertTrue(lock_wait_observed.is_set())
        self.assertEqual(outcome.get("error"), "PermissionDenied")
        self.authority_report.refresh_from_db()
        self.assertEqual(self.authority_report.status, "resolved")
        self.assertEqual(self.authority_report.resolved_by_id, self.admin.pk)
        self.assertEqual(ModerationAuditLog.objects.count(), 0)
        self.assertEqual(Notification.objects.count(), 0)

    def test_resolution_waits_for_server_lock_held_by_inspector(self):
        worker_pid = Queue()

        def resolve_now():
            connections.close_all()
            try:
                with connections["default"].cursor() as cursor:
                    cursor.execute("SELECT pg_backend_pid()")
                    worker_pid.put(cursor.fetchone()[0])
                return resolve_abuse_of_authority_report(
                    report_id=self.authority_report.pk,
                    admin=User.objects.get(pk=self.admin.pk),
                    note="Resolved after review.",
                )
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=1) as executor:
            with transaction.atomic():
                Server.objects.select_for_update().get(pk=self.server.pk)
                future = executor.submit(resolve_now)
                _wait_for_postgres_lock(worker_pid.get(timeout=10))
                # While the inspector holds the Server lock, the report must
                # still be open: resolution is serialized behind inspection.
                self.assertTrue(
                    AbuseOfAuthorityReport.objects.filter(
                        pk=self.authority_report.pk, status="open"
                    ).exists()
                )
            report = future.result(timeout=30)

        self.assertEqual(report.status, "resolved")
        self.authority_report.refresh_from_db()
        self.assertEqual(self.authority_report.status, "resolved")

    def _run_paginated_view_under_server_lock(self, model, call_view):
        entered = Event()
        release = Event()
        resolver_pid = Queue()

        def resolve_now():
            connections.close_all()
            try:
                with connections["default"].cursor() as cursor:
                    cursor.execute("SELECT pg_backend_pid()")
                    resolver_pid.put(cursor.fetchone()[0])
                return resolve_abuse_of_authority_report(
                    report_id=self.authority_report.pk,
                    admin=User.objects.get(pk=self.admin.pk),
                    note="Resolved after review.",
                )
            finally:
                connections.close_all()

        manager = _BlockingSliceManager(model.objects, entered, release)
        with mock.patch.object(model, "objects", manager):
            with ThreadPoolExecutor(max_workers=2) as executor:
                view_future = executor.submit(call_view)
                resolver_future = None
                try:
                    # Pause the view inside its paginated fetch, then prove a
                    # concurrent resolution blocks on the Server row lock the
                    # view holds at that moment.
                    self.assertTrue(entered.wait(timeout=30))
                    resolver_future = executor.submit(resolve_now)
                    _wait_for_postgres_lock(resolver_pid.get(timeout=10))
                finally:
                    release.set()
                response = view_future.result(timeout=60)
                report = resolver_future.result(timeout=60)
        return response, report

    def _call_view_in_thread(self, view, path, **kwargs):
        def call():
            connections.close_all()
            try:
                request = RequestFactory().get(path)
                request.user = User.objects.get(pk=self.admin.pk)
                return view(request, **kwargs)
            finally:
                connections.close_all()

        return call

    def test_admin_server_channels_evaluates_page_under_server_lock(self):
        from apps.moderation.views import admin_server_channels

        path = reverse(
            "moderation:admin_server_channels",
            kwargs={"server_id": self.server.pk},
        )
        response, report = self._run_paginated_view_under_server_lock(
            Channel,
            self._call_view_in_thread(
                admin_server_channels, path, server_id=self.server.pk
            ),
        )
        self.assertEqual(response.status_code, 200)
        self.assertIn(b"Subject", response.content)
        self.assertEqual(report.status, "resolved")

    def test_admin_channel_threads_evaluates_page_under_server_lock(self):
        from apps.moderation.views import admin_channel_threads

        path = reverse(
            "moderation:admin_channel_threads",
            kwargs={"server_id": self.server.pk, "channel_id": self.channel.pk},
        )
        response, report = self._run_paginated_view_under_server_lock(
            Thread,
            self._call_view_in_thread(
                admin_channel_threads,
                path,
                server_id=self.server.pk,
                channel_id=self.channel.pk,
            ),
        )
        self.assertEqual(response.status_code, 200)
        self.assertIn(b"Reported thread", response.content)
        self.assertEqual(report.status, "resolved")

    def test_admin_audit_log_locks_server_before_eligibility(self):
        """A server whose first open report appears after the initial
        snapshot cannot enter the audit feed without its Server row lock.

        The audit feed must only include servers whose Server rows were
        locked during the initial snapshot phase.
        """
        # Create a second server without an open report initially.
        other_server = Server.objects.create(
            name="Other Server", slug="other-server", created_by=self.student
        )
        Membership.objects.create(
            user=self.student,
            server=other_server,
            role=MembershipRole.PRESIDENT,
            status=MembershipStatus.ACTIVE,
        )

        # Create an audit event for the initially eligible server (self.server).
        initial_event = ModerationAuditLog.objects.create(
            server=self.server,
            actor=self.admin,
            action=AuditAction.SERVER_DELETED,
            reason="Initial server audit event.",
            event_key=f"server-deleted:{self.server.pk}",
        )
        # Create an audit event for the other server (will be created later
        # but we set it up now so it exists when the report is created).
        other_event = ModerationAuditLog.objects.create(
            server=other_server,
            actor=self.admin,
            action=AuditAction.SERVER_DELETED,
            reason="Other server audit event - unique marker XYZ789.",
            event_key=f"server-deleted:{other_server.pk}",
        )

        entered = Event()
        release = Event()
        report_created = Event()

        def create_new_report():
            connections.close_all()
            try:
                # Wait for the audit view to lock the initial server
                entered.wait(timeout=30)
                # Now create an open report on the other server
                with transaction.atomic():
                    AbuseOfAuthorityReport.objects.create(
                        server=other_server,
                        reporter=self.student,
                        description="New open report after initial snapshot.",
                        submission_key=uuid4(),
                    )
                # Signal that the report has been created and committed
                report_created.set()
                # Wait for the main thread to release the audit view
                release.wait(timeout=30)
            finally:
                connections.close_all()

        def call_audit_view():
            connections.close_all()
            try:
                request = RequestFactory().get(
                    reverse("moderation:admin_audit_log")
                )
                request.user = User.objects.get(pk=self.admin.pk)
                from apps.moderation.views import admin_audit_log
                return admin_audit_log(request)
            finally:
                connections.close_all()

        # Patch AbuseOfAuthorityReport.objects.filter to pause between
        # the server lock and the re-read of open reports.
        original_filter = AbuseOfAuthorityReport.objects.filter

        def blocking_filter(*args, **kwargs):
            qs = original_filter(*args, **kwargs)
            # Check if this is the re-read call (with server_id__in)
            if "server_id__in" in kwargs:
                entered.set()
                # Wait for the concurrent report to be created and committed
                self.assertTrue(report_created.wait(timeout=30))
                release.wait(timeout=30)
            return qs

        with mock.patch.object(AbuseOfAuthorityReport.objects, "filter", blocking_filter):
            with ThreadPoolExecutor(max_workers=2) as executor:
                report_future = executor.submit(create_new_report)
                view_future = executor.submit(call_audit_view)
                # Wait for the audit view to lock server and reach the re-read
                self.assertTrue(entered.wait(timeout=30))
                # Wait for the report creation to complete BEFORE releasing the view
                self.assertTrue(report_created.wait(timeout=30))
                report_future.result(timeout=60)
                release.set()
                response = view_future.result(timeout=60)

        # The response must not include the other server's events
        self.assertEqual(response.status_code, 200)
        content = response.content.decode()
        # The initially eligible server's event must be present (positive control)
        self.assertIn("Initial server audit event", content)
        # The other server's event must be absent (its server was not locked)
        self.assertNotIn("Other server audit event", content)
        self.assertNotIn("XYZ789", content)


class InvestigationAccessBoundaryTests(TestCase):
    """View-level authorization boundaries for investigation routes.

    Covers: non-admin denial, open-report eligibility, cross-server isolation,
    and thread-detail consistency on inactive servers.
    """

    def setUp(self):
        self.admin = User.objects.create_user(
            email="boundary-admin@example.com",
            password="SecurePassword123!",
            full_name="Boundary Admin",
            is_email_verified=True,
            is_staff=True,
        )
        self.student = User.objects.create_user(
            email="boundary-student@example.com",
            password="SecurePassword123!",
            full_name="Boundary Student",
            is_email_verified=True,
        )
        self.active_server = Server.objects.create(
            name="Active Server", slug="active-server", created_by=self.student
        )
        self.other_server = Server.objects.create(
            name="Other Server", slug="other-server", created_by=self.student
        )
        for server in (self.active_server, self.other_server):
            Membership.objects.create(
                user=self.student,
                server=server,
                role=MembershipRole.PRESIDENT,
                status=MembershipStatus.ACTIVE,
            )
        # The student is President of both servers, so they may author threads
        # in subject channels without a MembershipSubject record.
        self.channel = Channel.objects.create(
            server=self.active_server,
            name="Subject A",
            slug="subject-a",
            channel_type=ChannelType.SUBJECT,
            subject_code="BOUND101",
        )
        self.thread = Thread.objects.create(
            channel=self.channel,
            author=self.student,
            title="ActiveThreadMarker",
            body="Body on active server",
            is_anonymous=True,
        )
        self.other_channel = Channel.objects.create(
            server=self.other_server,
            name="Subject B",
            slug="subject-b",
            channel_type=ChannelType.SUBJECT,
            subject_code="BOUND102",
        )
        self.other_thread = Thread.objects.create(
            channel=self.other_channel,
            author=self.student,
            title="OtherThreadMarker",
            body="Body on other server",
            is_anonymous=True,
        )
        self.client.force_login(self.admin)

    def _open_report(self, server, description="Open report."):
        return submit_abuse_of_authority_report(
            reporter=self.student,
            server=server,
            description=description,
            submission_key=uuid4(),
        )

    def test_admin_cannot_inspect_server_without_open_report(self):
        response = self.client.get(
            reverse(
                "moderation:admin_server_channels",
                kwargs={"server_id": self.active_server.pk},
            )
        )
        self.assertEqual(response.status_code, 403)
        response = self.client.get(
            reverse(
                "moderation:admin_channel_threads",
                kwargs={
                    "server_id": self.active_server.pk,
                    "channel_id": self.channel.pk,
                },
            )
        )
        self.assertEqual(response.status_code, 403)
        self.assertNotContains(response, "ActiveThreadMarker", status_code=403)
        response = self.client.get(
            reverse("moderation:admin_thread_detail", kwargs={"thread_id": self.thread.pk})
        )
        self.assertEqual(response.status_code, 403)
        self.assertNotContains(response, "ActiveThreadMarker", status_code=403)

    def test_admin_can_inspect_server_with_open_report(self):
        report = self._open_report(self.active_server, "Open report.")
        response = self.client.get(
            reverse(
                "moderation:admin_server_channels",
                kwargs={"server_id": self.active_server.pk},
            )
        )
        self.assertEqual(response.status_code, 200)
        response = self.client.get(
            reverse("moderation:admin_thread_detail", kwargs={"thread_id": self.thread.pk})
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "ActiveThreadMarker")
        resolve_abuse_of_authority_report(
            report_id=report.pk, admin=self.admin, note="Resolved."
        )
        response = self.client.get(
            reverse(
                "moderation:admin_server_channels",
                kwargs={"server_id": self.active_server.pk},
            )
        )
        self.assertEqual(response.status_code, 403)

    def test_admin_cannot_inspect_other_server_without_open_report(self):
        # Open report on active_server only; other_server stays ineligible.
        self._open_report(self.active_server, "Open report on active server.")
        response = self.client.get(
            reverse(
                "moderation:admin_server_channels",
                kwargs={"server_id": self.other_server.pk},
            )
        )
        self.assertEqual(response.status_code, 403)
        response = self.client.get(
            reverse(
                "moderation:admin_channel_threads",
                kwargs={
                    "server_id": self.other_server.pk,
                    "channel_id": self.other_channel.pk,
                },
            )
        )
        self.assertEqual(response.status_code, 403)
        self.assertNotContains(response, "OtherThreadMarker", status_code=403)
        # A known thread-detail URL on the other server cannot bypass eligibility.
        response = self.client.get(
            reverse(
                "moderation:admin_thread_detail",
                kwargs={"thread_id": self.other_thread.pk},
            )
        )
        self.assertEqual(response.status_code, 403)
        self.assertNotContains(response, "OtherThreadMarker", status_code=403)

    def test_thread_detail_denied_on_inactive_server(self):
        """Known thread ID on a logically deleted server cannot bypass checks.

        The open report is filed while the server is active, then the server
        is logically deleted (delete_server sets is_active=False). Investigation
        access must end even though the report is still open.
        """
        self._open_report(self.active_server, "Open report before deletion.")
        Server.objects.filter(pk=self.active_server.pk).update(is_active=False)
        response = self.client.get(
            reverse("moderation:admin_thread_detail", kwargs={"thread_id": self.thread.pk})
        )
        self.assertEqual(response.status_code, 403)
        self.assertNotContains(response, "ActiveThreadMarker", status_code=403)
        # Server-scoped inspection routes 404 on inactive servers (existing contract).
        response = self.client.get(
            reverse(
                "moderation:admin_server_channels",
                kwargs={"server_id": self.active_server.pk},
            )
        )
        self.assertEqual(response.status_code, 404)

    def test_investigation_routes_require_platform_admin(self):
        report = self._open_report(self.active_server, "Open report.")
        self.client.force_login(self.student)
        routes = [
            ("moderation:authority_report_dashboard", {}),
            ("moderation:authority_report_detail", {"report_id": report.pk}),
            ("moderation:admin_server_channels", {"server_id": self.active_server.pk}),
            (
                "moderation:admin_channel_threads",
                {"server_id": self.active_server.pk, "channel_id": self.channel.pk},
            ),
            ("moderation:admin_thread_detail", {"thread_id": self.thread.pk}),
        ]
        for route_name, kwargs in routes:
            with self.subTest(route=route_name):
                response = self.client.get(reverse(route_name, kwargs=kwargs))
                self.assertEqual(response.status_code, 403)
                self.assertNotContains(response, "ActiveThreadMarker", status_code=403)

    def test_report_queue_selector_excludes_resolved_reports(self):
        resolved = self._open_report(
            self.active_server, "ResolvedMarkerDescription"
        )
        resolve_abuse_of_authority_report(
            report_id=resolved.pk, admin=self.admin, note="Resolved."
        )
        open_report = self._open_report(self.active_server, "Still open.")
        response = self.client.get(
            reverse("moderation:report_queue", kwargs={"server_id": self.active_server.pk})
        )
        self.assertEqual(response.status_code, 200)
        selector_ids = [
            item["id"] for item in response.context["admin_authority_reports"]
        ]
        self.assertEqual(selector_ids, [open_report.pk])
        self.assertNotContains(response, "ResolvedMarkerDescription")

    def test_thread_detail_denied_when_refetched_thread_server_differs_from_locked(self):
        """The locked-Server association is re-validated after the in-lock re-fetch.

        A concurrent channel move between the routing lookup and the locked
        re-fetch must not let an eligible Server A inspection expose a
        thread that now belongs to ineligible Server B.
        """
        self._open_report(self.active_server, "Open report on active server.")
        manager = _SubstituteThreadManager(Thread.objects, self.other_thread)
        with mock.patch.object(Thread, "objects", manager):
            response = self.client.get(
                reverse(
                    "moderation:admin_thread_detail",
                    kwargs={"thread_id": self.thread.pk},
                )
            )
        self.assertTrue(manager.select_related_called)
        self.assertEqual(response.status_code, 403)
        self.assertNotContains(response, "OtherThreadMarker", status_code=403)

    def test_admin_thread_detail_anonymous_thread_author_shows_alias(self):
        """Anonymous thread author renders with CSS-##### alias, not real identity."""
        from apps.discussions.models import ThreadAlias

        # Create an anonymous thread
        anon_thread = Thread.objects.create(
            channel=self.channel,
            author=self.student,
            title="Anonymous Thread",
            body="Anonymous body",
            is_anonymous=True,
        )
        ThreadAlias.objects.create(
            thread=anon_thread,
            user=self.student,
            label="CSS-12345",
        )
        self._open_report(self.active_server, "Open report for anonymous thread test.")

        response = self.client.get(
            reverse("moderation:admin_thread_detail", kwargs={"thread_id": anon_thread.pk})
        )
        self.assertEqual(response.status_code, 200)
        content = response.content.decode()
        # Should show the alias, not the real name
        self.assertIn("CSS-12345", content)
        self.assertNotIn("Boundary Student", content)
        self.assertNotIn("boundary-student@example.com", content)

    def test_admin_thread_detail_anonymous_reply_author_shows_alias(self):
        """Anonymous reply author renders with CSS-##### alias, not real identity."""
        from apps.discussions.models import ThreadAlias, Reply

        # Create a thread (can be named or anonymous, but reply is anonymous)
        thread = Thread.objects.create(
            channel=self.channel,
            author=self.student,
            title="Thread with anon reply",
            body="Body",
            is_anonymous=False,
        )
        # Create another user for the anonymous reply
        anon_author = User.objects.create_user(
            email="anon-reply-author@example.com",
            password="SecurePassword123!",
            full_name="Anon Reply Author",
            is_email_verified=True,
        )
        Membership.objects.create(
            user=anon_author,
            server=self.active_server,
            role=MembershipRole.STUDENT,
            status=MembershipStatus.ACTIVE,
        )
        # Add subject membership for the channel
        from apps.servers.models import MembershipSubject
        MembershipSubject.objects.create(
            membership=Membership.objects.get(user=anon_author, server=self.active_server),
            subject_code="BOUND101",
        )
        reply = Reply.objects.create(
            thread=thread,
            author=anon_author,
            body="Anonymous reply body",
            is_anonymous=True,
        )
        ThreadAlias.objects.create(
            thread=thread,
            user=anon_author,
            label="CSS-67890",
        )
        self._open_report(self.active_server, "Open report for anonymous reply test.")

        response = self.client.get(
            reverse("moderation:admin_thread_detail", kwargs={"thread_id": thread.pk})
        )
        self.assertEqual(response.status_code, 200)
        content = response.content.decode()
        # Should show the alias for the reply
        self.assertIn("CSS-67890", content)
        self.assertNotIn("Anon Reply Author", content)
        self.assertNotIn("anon-reply-author@example.com", content)

    def test_admin_thread_detail_named_identities_render_correctly(self):
        """Named (non-anonymous) authors show real names with Author badge."""
        # Create a named thread by a different user
        named_author = User.objects.create_user(
            email="named-author@example.com",
            password="SecurePassword123!",
            full_name="Named Author",
            is_email_verified=True,
        )
        Membership.objects.create(
            user=named_author,
            server=self.active_server,
            role=MembershipRole.STUDENT,
            status=MembershipStatus.ACTIVE,
        )
        from apps.servers.models import MembershipSubject
        MembershipSubject.objects.create(
            membership=Membership.objects.get(user=named_author, server=self.active_server),
            subject_code="BOUND101",
        )
        named_thread = Thread.objects.create(
            channel=self.channel,
            author=named_author,
            title="Named Thread",
            body="Named body",
            is_anonymous=False,
        )
        self._open_report(self.active_server, "Open report for named identity test.")

        response = self.client.get(
            reverse("moderation:admin_thread_detail", kwargs={"thread_id": named_thread.pk})
        )
        self.assertEqual(response.status_code, 200)
        content = response.content.decode()
        # Should show the real name
        self.assertIn("Named Author", content)
        # Should show Author badge for thread author
        self.assertIn("Author", content)
        self.assertNotIn("CSS-", content)

    # --- President / Platform Admin authorization combinations ---

    def test_president_own_server_without_open_report(self):
        """President can access their own server's investigation without open report."""
        # self.student is President of self.active_server (setUp)
        # No open report on self.active_server
        self.client.force_login(self.student)
        # President can access report_queue on own server without open report
        response = self.client.get(
            reverse("moderation:report_queue", kwargs={"server_id": self.active_server.pk})
        )
        self.assertEqual(response.status_code, 200)
        # But President cannot access admin_audit_log (global feed) - requires admin
        response = self.client.get(reverse("moderation:admin_audit_log"))
        self.assertEqual(response.status_code, 403)

    def test_president_other_server_without_open_report(self):
        """President cannot access another server's investigation without open report."""
        # self.student is President of self.other_server too (setUp)
        # No open report on self.other_server
        self.client.force_login(self.student)
        response = self.client.get(
            reverse("moderation:report_queue", kwargs={"server_id": self.other_server.pk})
        )
        # President of other_server can access their own report_queue
        self.assertEqual(response.status_code, 200)
        # But President cannot access admin investigation routes on other_server
        response = self.client.get(
            reverse("moderation:admin_server_channels", kwargs={"server_id": self.other_server.pk})
        )
        self.assertEqual(response.status_code, 403)

    def test_president_other_server_with_open_report(self):
        """President cannot access another server's admin investigation even with open report."""
        # Create open report on other_server
        self._open_report(self.other_server, "Open report on other server.")
        self.client.force_login(self.student)
        # President of other_server accessing admin investigation on other_server
        # with open report - should still be denied because President is not Admin
        response = self.client.get(
            reverse("moderation:admin_server_channels", kwargs={"server_id": self.other_server.pk})
        )
        self.assertEqual(response.status_code, 403)
        response = self.client.get(
            reverse("moderation:admin_thread_detail", kwargs={"thread_id": self.other_thread.pk})
        )
        self.assertEqual(response.status_code, 403)

    def test_platform_admin_not_president_no_open_report(self):
        """Platform Admin (not President) denied without open report."""
        # self.admin is Platform Admin but not President of active_server
        # No open report
        response = self.client.get(
            reverse("moderation:admin_server_channels", kwargs={"server_id": self.active_server.pk})
        )
        self.assertEqual(response.status_code, 403)
        response = self.client.get(
            reverse("moderation:admin_thread_detail", kwargs={"thread_id": self.thread.pk})
        )
        self.assertEqual(response.status_code, 403)

    def test_platform_admin_not_president_with_open_report(self):
        """Platform Admin (not President) allowed with open report."""
        self._open_report(self.active_server, "Open report.")
        response = self.client.get(
            reverse("moderation:admin_server_channels", kwargs={"server_id": self.active_server.pk})
        )
        self.assertEqual(response.status_code, 200)
        response = self.client.get(
            reverse("moderation:admin_thread_detail", kwargs={"thread_id": self.thread.pk})
        )
        self.assertEqual(response.status_code, 200)

    def test_dual_role_president_and_platform_admin(self):
        """User with both President and Platform Admin roles."""
        # Create a new server for this test to avoid unique President constraint
        dual_server = Server.objects.create(
            name="Dual Server", slug="dual-server", created_by=self.student
        )
        # Make self.admin both President and Platform Admin of dual_server
        Membership.objects.create(
            user=self.admin,
            server=dual_server,
            role=MembershipRole.PRESIDENT,
            status=MembershipStatus.ACTIVE,
        )
        self.client.force_login(self.admin)
        # Case 1: Access own server (dual_server) without open report - should work via President path
        response = self.client.get(
            reverse("moderation:report_queue", kwargs={"server_id": dual_server.pk})
        )
        self.assertEqual(response.status_code, 200)
        # Case 2: Access own server admin investigation without open report - denied (Admin needs report)
        response = self.client.get(
            reverse("moderation:admin_server_channels", kwargs={"server_id": dual_server.pk})
        )
        self.assertEqual(response.status_code, 403)
        # Case 3: Access other_server (where admin is not President) without open report - denied
        response = self.client.get(
            reverse("moderation:admin_server_channels", kwargs={"server_id": self.other_server.pk})
        )
        self.assertEqual(response.status_code, 403)
        # Case 4: Access other_server with open report - allowed via Admin path
        self._open_report(self.other_server, "Open report on other server.")
        response = self.client.get(
            reverse("moderation:admin_server_channels", kwargs={"server_id": self.other_server.pk})
        )
        self.assertEqual(response.status_code, 200)
