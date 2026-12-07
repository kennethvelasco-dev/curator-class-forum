"""Tests for platform Admin server deletion."""

from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.exceptions import PermissionDenied, ValidationError
from django.test import TestCase
from django.urls import reverse

from apps.channels.models import Channel, ChannelType
from apps.discussions.models import Thread
from apps.moderation.models import ModerationAuditLog
from apps.servers.models import (
    JoinRequest,
    Membership,
    MembershipRole,
    MembershipStatus,
    RequestStatus,
    Server,
)
from apps.servers.services.server_deletion import delete_server

User = get_user_model()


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