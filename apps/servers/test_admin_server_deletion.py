"""Tests for platform Admin server deletion."""

from concurrent.futures import ThreadPoolExecutor
from queue import Queue
from time import monotonic, sleep
from unittest import skipUnless
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import OperationalError, connection, connections, transaction
from django.test import TestCase, TransactionTestCase
from django.urls import reverse

from apps.channels.models import Channel, ChannelType
from apps.discussions.models import Thread
from apps.moderation.models import ModerationAuditLog
from apps.servers.models import (
    CorCleanupStatus,
    JoinRequest,
    Membership,
    MembershipRole,
    MembershipStatus,
    RequestStatus,
    Server,
    ServerRequest,
)
from apps.servers.services.cor_cleanup import (
    CorCleanupOutcome,
    attempt_cor_cleanup,
)
from apps.servers.services.server_deletion import delete_server
from apps.servers.storage import CorDeletionResult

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


class AdminServerDeletionTests(TestCase):
    def setUp(self):
        self.admin = User.objects.create_user(
            email="admin@example.com",
            password="TestPassword123",
            full_name="Platform Admin",
            is_staff=True,
            is_email_verified=True,
        )
        self.server = Server.objects.create(
            name="Computer Science",
            section="3A",
            slug="computer-science",
            created_by=self.admin,
        )
        self.channel = Channel.objects.create(
            server=self.server,
            name="Algebra",
            slug="algebra",
            channel_type=ChannelType.SUBJECT,
            subject_code="MATH101",
        )
        self.membership = Membership.objects.create(
            user=self.admin,
            server=self.server,
            role=MembershipRole.PRESIDENT,
            status=MembershipStatus.ACTIVE,
        )
        self.thread = Thread.objects.create(
            channel=self.channel,
            author=self.admin,
            title="Week 1 discussion",
            body="Introductions.",
        )
        self.client.force_login(self.admin)

    def test_admin_can_delete_server(self):
        response = self.client.post(
            reverse("servers:admin_delete_server", args=[self.server.pk]),
            {"reason": "Server violates platform policy."},
        )
        self.assertEqual(response.status_code, 302)
        self.server.refresh_from_db()
        self.membership.refresh_from_db()
        self.assertFalse(self.server.is_active)
        self.assertTrue(Channel.objects.filter(pk=self.channel.pk).exists())
        self.assertTrue(Thread.objects.filter(pk=self.thread.pk).exists())
        self.assertEqual(self.membership.status, MembershipStatus.REMOVED)
        self.assertIsNotNone(self.membership.left_at)

    def test_permission_denied_from_deletion_service_returns_403(self):
        with patch(
            "apps.servers.views.delete_server",
            side_effect=PermissionDenied("Server deletion is forbidden."),
        ):
            response = self.client.post(
                reverse("servers:admin_delete_server", args=[self.server.pk]),
                {"reason": "Policy violation."},
            )

        self.assertEqual(response.status_code, 403)
        self.assertContains(
            response,
            "Server deletion is forbidden.",
            status_code=403,
        )

    def test_deleted_server_repeated_deletion_fails(self):
        self.client.post(
            reverse("servers:admin_delete_server", args=[self.server.pk]),
            {"reason": "First deletion."},
        )
        response = self.client.post(
            reverse("servers:admin_delete_server", args=[self.server.pk]),
            {"reason": "Second deletion."},
        )
        self.assertEqual(response.status_code, 400)

    def test_server_deletion_records_audit_entry(self):
        self.client.post(
            reverse("servers:admin_delete_server", args=[self.server.pk]),
            {"reason": "Server violates platform policy."},
        )

        audit = ModerationAuditLog.objects.get(
            actor=self.admin,
            action="server_deleted",
        )
        self.assertEqual(audit.reason, "Server violates platform policy.")
        self.assertEqual(audit.server_id, self.server.pk)

    def test_non_admin_cannot_delete_server(self):
        user = User.objects.create_user(
            email="president@example.com",
            password="TestPassword123",
            full_name="President User",
            is_email_verified=True,
        )
        Membership.objects.create(
            user=user,
            server=self.server,
            role=MembershipRole.STUDENT,
            status=MembershipStatus.ACTIVE,
        )
        self.client.force_login(user)

        response = self.client.post(
            reverse("servers:admin_delete_server", args=[self.server.pk]),
            {"reason": "Unauthorized."},
        )
        self.assertEqual(response.status_code, 403)
        self.assertTrue(Server.objects.filter(pk=self.server.pk).exists())

    def test_deleting_server_requires_reason(self):
        response = self.client.post(
            reverse("servers:admin_delete_server", args=[self.server.pk]),
            {"reason": ""},
        )
        self.assertEqual(response.status_code, 400)
        self.assertTrue(Server.objects.filter(pk=self.server.pk).exists())

    def test_nonexistent_server_returns_404(self):
        response = self.client.post(
            reverse("servers:admin_delete_server", args=[99999]),
            {"reason": "No such server."},
        )
        self.assertEqual(response.status_code, 404)

    def test_delete_server_service_requires_platform_admin(self):
        non_admin = User.objects.create_user(
            email="nonadmin@example.com",
            password="TestPassword123",
            full_name="Non Admin",
            is_email_verified=True,
        )
        with self.assertRaises(PermissionDenied):
            delete_server(
                server_id=self.server.pk,
                actor=non_admin,
                reason="Unauthorized attempt.",
            )

    def test_stale_admin_actor_cannot_delete_after_admin_access_is_revoked(self):
        stale_admin = User.objects.get(pk=self.admin.pk)
        User.objects.filter(pk=self.admin.pk).update(is_staff=False)

        with self.assertRaises(PermissionDenied):
            delete_server(
                server_id=self.server.pk,
                actor=stale_admin,
                reason="Stale authorization test.",
            )

        self.server.refresh_from_db()
        self.assertTrue(self.server.is_active)

    def test_delete_server_service_requires_reason(self):
        with self.assertRaises(ValidationError):
            delete_server(
                server_id=self.server.pk,
                actor=self.admin,
                reason="",
            )

    def test_delete_service_preserves_related_records_and_revokes_membership(self):
        delete_server(
            server_id=self.server.pk,
            actor=self.admin,
            reason="Policy violation.",
        )
        self.server.refresh_from_db()
        self.membership.refresh_from_db()
        self.assertFalse(self.server.is_active)
        self.assertTrue(Channel.objects.filter(server=self.server).exists())
        self.assertTrue(Membership.objects.filter(pk=self.membership.pk).exists())
        self.assertEqual(self.membership.status, MembershipStatus.REMOVED)
        self.assertTrue(Thread.objects.filter(channel=self.channel).exists())

    def test_deleted_server_cannot_be_used_for_channel_access(self):
        delete_server(
            server_id=self.server.pk,
            actor=self.admin,
            reason="Archive test.",
        )
        from apps.servers.services.access import get_accessible_channels_for_user

        channels = get_accessible_channels_for_user(self.admin, self.server)
        self.assertFalse(channels.filter(pk=self.channel.pk).exists())

    def test_deleting_server_rejects_pending_join_request(self):
        join_request = JoinRequest.objects.create(
            user=self.admin,
            server=self.server,
            student_number="2026-0001",
            status=RequestStatus.PENDING,
        )

        delete_server(
            server_id=self.server.pk,
            actor=self.admin,
            reason="CoR cleanup test.",
        )

        join_request.refresh_from_db()
        self.assertEqual(join_request.status, RequestStatus.REJECTED)
        self.assertEqual(join_request.reviewed_by, self.admin)

    def test_deletion_persists_cleanup_eligibility_for_rejected_and_final_requests(
        self,
    ):
        final_join = JoinRequest.objects.create(
            user=self.admin,
            server=self.server,
            student_number="20260011",
            status=RequestStatus.APPROVED,
            cor_file="fs:11111111111111111111111111111111.pdf",
        )
        pending_student = User.objects.create_user(
            email="pending-cor@example.com",
            password="TestPassword123",
            full_name="Pending CoR Student",
            is_email_verified=True,
        )
        pending_join = JoinRequest.objects.create(
            user=pending_student,
            server=self.server,
            student_number="20260012",
            status=RequestStatus.PENDING,
            cor_file="fs:22222222222222222222222222222222.pdf",
        )
        final_server_request = ServerRequest.objects.create(
            requester=self.admin,
            proposed_name=self.server.name,
            status=RequestStatus.APPROVED,
            cor_file="fs:33333333333333333333333333333333.pdf",
            created_server=self.server,
        )
        cleanup_states = []

        def capture_eligible_request(request_obj):
            request_obj.refresh_from_db()
            cleanup_states.append(
                (type(request_obj), request_obj.pk, request_obj.cor_cleanup_status)
            )
            return CorCleanupOutcome.STORAGE_FAILED_RETRYABLE

        with patch(
            "apps.servers.services.server_deletion.attempt_cor_cleanup",
            side_effect=capture_eligible_request,
        ):
            delete_server(
                server_id=self.server.pk,
                actor=self.admin,
                reason="Persist cleanup retry state.",
            )

        final_join.refresh_from_db()
        final_server_request.refresh_from_db()
        pending_join.refresh_from_db()
        self.assertEqual(final_join.cor_cleanup_status, CorCleanupStatus.PENDING)
        self.assertEqual(
            final_server_request.cor_cleanup_status,
            CorCleanupStatus.PENDING,
        )
        self.assertEqual(pending_join.status, RequestStatus.REJECTED)
        self.assertEqual(
            pending_join.cor_cleanup_status,
            CorCleanupStatus.PENDING,
        )
        self.assertEqual(
            cleanup_states,
            [
                (JoinRequest, final_join.pk, CorCleanupStatus.PENDING),
                (
                    ServerRequest,
                    final_server_request.pk,
                    CorCleanupStatus.PENDING,
                ),
                (JoinRequest, pending_join.pk, CorCleanupStatus.PENDING),
            ],
        )
        self.assertTrue(pending_join.cor_file)


class ServerDeletionCorCleanupRetryTests(TransactionTestCase):
    def setUp(self):
        self.admin = User.objects.create_user(
            email="cor-cleanup-admin@example.com",
            password="TestPassword123",
            full_name="CoR Cleanup Admin",
            is_staff=True,
            is_email_verified=True,
        )
        self.server = Server.objects.create(
            name="CoR Cleanup Server",
            slug="cor-cleanup-server",
        )
        self.request = JoinRequest.objects.create(
            user=self.admin,
            server=self.server,
            student_number="20260013",
            status=RequestStatus.PENDING,
            cor_file="fs:44444444444444444444444444444444.pdf",
        )

    def test_failed_pending_join_cor_cleanup_remains_retryable(self):
        with patch(
            "apps.servers.services.cor_cleanup.delete_cor",
            side_effect=OSError("storage unavailable"),
        ):
            delete_server(
                server_id=self.server.pk,
                actor=self.admin,
                reason="Retry CoR cleanup after deletion.",
            )

        self.request.refresh_from_db()
        self.assertEqual(self.request.status, RequestStatus.REJECTED)
        self.assertEqual(
            self.request.cor_cleanup_status,
            CorCleanupStatus.PENDING,
        )
        self.assertEqual(self.request.cor_cleanup_attempts, 1)
        self.assertIsNotNone(self.request.cor_file)

        with patch(
            "apps.servers.services.cor_cleanup.delete_cor",
            return_value=CorDeletionResult.DELETED,
        ):
            outcome = attempt_cor_cleanup(self.request)

        self.request.refresh_from_db()
        self.assertEqual(outcome, CorCleanupOutcome.DELETED)
        self.assertEqual(
            self.request.cor_cleanup_status,
            CorCleanupStatus.COMPLETE,
        )
        self.assertEqual(self.request.cor_cleanup_attempts, 2)
        self.assertIsNone(self.request.cor_file)


@skipUnless(
    connection.vendor == "postgresql",
    "PostgreSQL row-lock concurrency is not verified on this database.",
)
class ServerDeletionAuthorizationRaceTests(TransactionTestCase):
    def setUp(self):
        self.admin = User.objects.create_user(
            email="delete-race-admin@example.com",
            password="TestPassword123",
            full_name="Delete Race Admin",
            is_staff=True,
            is_email_verified=True,
        )
        self.server = Server.objects.create(
            name="Delete Authorization Race",
            slug="delete-authorization-race",
        )

    def test_admin_revocation_wins_before_server_deletion(self):
        worker_pid = Queue()

        def delete_as_admin():
            connections.close_all()
            try:
                with connections["default"].cursor() as cursor:
                    cursor.execute("SELECT pg_backend_pid()")
                    worker_pid.put(cursor.fetchone()[0])
                actor = User.objects.get(pk=self.admin.pk)
                try:
                    delete_server(
                        server_id=self.server.pk,
                        actor=actor,
                        reason="Concurrent authorization revocation.",
                    )
                except PermissionDenied:
                    return "denied"
                return "deleted"
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=1) as executor:
            with transaction.atomic():
                User.objects.select_for_update().get(pk=self.admin.pk)
                future = executor.submit(delete_as_admin)
                _wait_for_postgres_lock(worker_pid.get(timeout=10))
                User.objects.filter(pk=self.admin.pk).update(is_staff=False)

            self.assertEqual(future.result(timeout=30), "denied")

        self.server.refresh_from_db()
        self.assertTrue(self.server.is_active)

    def test_server_lock_precedes_unrelated_admin_locks(self):
        unrelated_admin = User.objects.create_user(
            email="unrelated-admin@example.com",
            password="TestPassword123",
            full_name="Unrelated Admin",
            is_staff=True,
            is_email_verified=True,
        )
        worker_pid = Queue()

        def delete_as_admin():
            connections.close_all()
            try:
                with connections["default"].cursor() as cursor:
                    cursor.execute("SELECT pg_backend_pid()")
                    worker_pid.put(cursor.fetchone()[0])
                return delete_server(
                    server_id=self.server.pk,
                    actor=User.objects.get(pk=self.admin.pk),
                    reason="Verify Server-first locking.",
                )
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=1) as executor:
            future = None
            lock_error = None
            try:
                with transaction.atomic():
                    Server.objects.select_for_update().get(pk=self.server.pk)
                    future = executor.submit(delete_as_admin)
                    _wait_for_postgres_lock(worker_pid.get(timeout=10))
                    with connection.cursor() as cursor:
                        cursor.execute("SET LOCAL lock_timeout = '1s'")
                    User.objects.select_for_update().get(pk=unrelated_admin.pk)
            except OperationalError as error:
                lock_error = error

            if future is not None:
                result = future.result(timeout=30)
            else:
                result = None

        self.assertIsNone(
            lock_error,
            "Server deletion locked unrelated Admin rows before the Server.",
        )
        self.assertEqual(result, self.server.name)
        self.server.refresh_from_db()
        self.assertFalse(self.server.is_active)