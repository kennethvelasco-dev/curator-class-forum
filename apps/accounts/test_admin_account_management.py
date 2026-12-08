"""Tests for platform Admin account deactivation/restoration."""

from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from unittest import skipUnless
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.contrib.sessions.models import Session
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import connection, connections
from django.test import TestCase, TransactionTestCase
from django.urls import reverse

from apps.accounts.services import deactivate_account, restore_account
from apps.moderation.models import ModerationAuditLog

User = get_user_model()


class AdminAccountDeactivationTests(TestCase):
    def setUp(self):
        self.admin = User.objects.create_user(
            email="admin@example.com",
            password="TestPassword123",
            full_name="Platform Admin",
            is_staff=True,
            is_email_verified=True,
        )
        self.target = User.objects.create_user(
            email="target@example.com",
            password="TestPassword123",
            full_name="Target User",
            is_email_verified=True,
        )
        self.client.force_login(self.admin)

    def test_admin_can_deactivate_account(self):
        response = self.client.post(
            reverse("accounts:admin_account_management"),
            {
                "target_user_id": self.target.pk,
                "action": "deactivate",
                "reason": "Policy violation.",
            },
        )
        self.assertEqual(response.status_code, 302)
        self.target.refresh_from_db()
        self.assertFalse(self.target.is_active)

    def test_permission_denied_from_account_service_returns_403(self):
        with patch(
            "apps.accounts.views.deactivate_account",
            side_effect=PermissionDenied("Account operation is forbidden."),
        ):
            response = self.client.post(
                reverse("accounts:admin_account_management"),
                {
                    "target_user_id": self.target.pk,
                    "action": "deactivate",
                    "reason": "Policy violation.",
                },
            )

        self.assertEqual(response.status_code, 403)
        self.assertContains(
            response,
            "Account operation is forbidden.",
            status_code=403,
        )

    def test_admin_can_restore_deactivated_account(self):
        self.target.is_active = False
        self.target.save()

        response = self.client.post(
            reverse("accounts:admin_account_management"),
            {
                "target_user_id": self.target.pk,
                "action": "restore",
                "reason": "Appeal granted.",
            },
        )
        self.assertEqual(response.status_code, 302)
        self.target.refresh_from_db()
        self.assertTrue(self.target.is_active)

    def test_non_admin_cannot_access_account_management(self):
        user = User.objects.create_user(
            email="student@example.com",
            password="TestPassword123",
            full_name="Student User",
            is_email_verified=True,
        )
        self.client.force_login(user)

        response = self.client.get(reverse("accounts:admin_account_management"))
        self.assertEqual(response.status_code, 403)

    def test_unauthenticated_cannot_access_account_management(self):
        self.client.logout()
        response = self.client.get(reverse("accounts:admin_account_management"))
        self.assertEqual(response.status_code, 302)
        self.assertIn(reverse("accounts:login"), response["Location"])

    def test_invalid_account_identifier_returns_bad_request(self):
        response = self.client.post(
            reverse("accounts:admin_account_management"),
            {
                "target_user_id": "not-an-id",
                "action": "deactivate",
                "reason": "Invalid identifier test.",
            },
        )
        self.assertEqual(response.status_code, 400)

    def test_missing_account_identifier_returns_not_found(self):
        response = self.client.post(
            reverse("accounts:admin_account_management"),
            {
                "target_user_id": "999999",
                "action": "deactivate",
                "reason": "Missing account test.",
            },
        )
        self.assertEqual(response.status_code, 404)

    def test_admin_cannot_deactivate_self(self):
        response = self.client.post(
            reverse("accounts:admin_account_management"),
            {
                "target_user_id": self.admin.pk,
                "action": "deactivate",
                "reason": "No reason.",
            },
        )
        self.assertEqual(response.status_code, 400)
        self.admin.refresh_from_db()
        self.assertTrue(self.admin.is_active)

    def test_deactivating_already_deactivated_account_fails(self):
        self.target.is_active = False
        self.target.save()

        response = self.client.post(
            reverse("accounts:admin_account_management"),
            {
                "target_user_id": self.target.pk,
                "action": "deactivate",
                "reason": "Again.",
            },
        )
        self.assertEqual(response.status_code, 400)

    def test_restoring_already_active_account_fails(self):
        response = self.client.post(
            reverse("accounts:admin_account_management"),
            {
                "target_user_id": self.target.pk,
                "action": "restore",
                "reason": "No need.",
            },
        )
        self.assertEqual(response.status_code, 400)

    def test_deactivation_records_audit_entry(self):
        self.client.post(
            reverse("accounts:admin_account_management"),
            {
                "target_user_id": self.target.pk,
                "action": "deactivate",
                "reason": "Policy violation.",
            },
        )
        self.target.refresh_from_db()
        self.assertFalse(self.target.is_active)

        audit = ModerationAuditLog.objects.get(
            actor=self.admin,
            action="account_deactivated",
        )
        self.assertIsNone(audit.server_id)
        self.assertEqual(audit.reason, "Policy violation.")

    def test_restoration_records_audit_entry(self):
        self.target.is_active = False
        self.target.save()

        self.client.post(
            reverse("accounts:admin_account_management"),
            {
                "target_user_id": self.target.pk,
                "action": "restore",
                "reason": "Appeal granted.",
            },
        )

        audit = ModerationAuditLog.objects.get(
            actor=self.admin,
            action="account_restored",
        )
        self.assertIsNone(audit.server_id)
        self.assertEqual(audit.reason, "Appeal granted.")

    def test_deactivate_restore_deactivate_creates_distinct_audit_events(self):
        deactivate_account(
            user_id=self.target.pk,
            actor=self.admin,
            reason="First deactivation.",
        )
        restore_account(
            user_id=self.target.pk,
            actor=self.admin,
            reason="Restoration.",
        )
        deactivate_account(
            user_id=self.target.pk,
            actor=self.admin,
            reason="Second deactivation.",
        )

        audits = list(
            ModerationAuditLog.objects.filter(actor=self.admin).order_by("pk")
        )
        self.assertEqual(
            [audit.action for audit in audits],
            [
                "account_deactivated",
                "account_restored",
                "account_deactivated",
            ],
        )
        self.assertEqual(len({audit.event_key for audit in audits}), 3)
        expected_prefixes = (
            f"account-deactivated:{self.target.pk}:",
            f"account-restored:{self.target.pk}:",
            f"account-deactivated:{self.target.pk}:",
        )
        for audit, expected_prefix in zip(audits, expected_prefixes):
            self.assertTrue(audit.event_key.startswith(expected_prefix))

    def test_deactivation_service_requires_platform_admin(self):
        non_admin = User.objects.create_user(
            email="nonadmin@example.com",
            password="TestPassword123",
            full_name="Non Admin",
            is_email_verified=True,
        )
        with self.assertRaises(PermissionDenied):
            deactivate_account(
                user_id=self.target.pk,
                actor=non_admin,
                reason="Unauthorized attempt.",
            )

    def test_stale_admin_cannot_deactivate_after_staff_access_is_revoked(self):
        stale_admin = User.objects.get(pk=self.admin.pk)
        User.objects.filter(pk=self.admin.pk).update(is_staff=False)
        inactive_target = User.objects.create_user(
            email="inactive-target@example.com",
            password="TestPassword123",
            full_name="Inactive Target",
            is_active=False,
            is_email_verified=True,
        )

        with self.assertRaises(PermissionDenied):
            deactivate_account(
                user_id=self.target.pk,
                actor=stale_admin,
                reason="Stale admin authorization test.",
            )
        with self.assertRaises(PermissionDenied):
            restore_account(
                user_id=inactive_target.pk,
                actor=stale_admin,
                reason="Stale admin authorization test.",
            )

        self.target.refresh_from_db()
        inactive_target.refresh_from_db()
        self.assertTrue(self.target.is_active)
        self.assertFalse(inactive_target.is_active)

    def test_deactivation_service_requires_reason(self):
        with self.assertRaises(ValidationError):
            deactivate_account(
                user_id=self.target.pk,
                actor=self.admin,
                reason="",
            )

    def test_deactivation_service_prevents_self_deactivation(self):
        with self.assertRaises(ValidationError):
            deactivate_account(
                user_id=self.admin.pk,
                actor=self.admin,
                reason="Self-deactivation.",
            )

    def test_deactivated_account_cannot_login(self):
        deactivate_account(
            user_id=self.target.pk,
            actor=self.admin,
            reason="Login restriction test.",
        )

        login_client = self.client.__class__()
        response = login_client.post(
            reverse("accounts:login"),
            {
                "username": self.target.email,
                "password": "TestPassword123",
            },
        )
        self.assertNotIn("_auth_user_id", login_client.session)
        self.assertEqual(response.status_code, 200)

    def test_deactivation_deletes_existing_database_session(self):
        target_client = self.client.__class__()
        target_client.force_login(self.target)
        target_session_key = target_client.session.session_key
        self.assertTrue(target_session_key)
        self.assertTrue(Session.objects.filter(session_key=target_session_key).exists())

        deactivate_account(
            user_id=self.target.pk,
            actor=self.admin,
            reason="Session invalidation test.",
        )

        self.assertFalse(Session.objects.filter(session_key=target_session_key).exists())

        response = target_client.get(reverse("accounts:dashboard"))
        self.assertEqual(response.status_code, 302)

    def test_old_session_stays_invalid_after_restore_and_new_session_works(self):
        old_client = self.client.__class__()
        old_client.force_login(self.target)

        with patch("apps.accounts.services._invalidate_db_sessions_for_user"):
            deactivate_account(
                user_id=self.target.pk,
                actor=self.admin,
                reason="Invalidate prior sessions.",
            )
        restore_account(
            user_id=self.target.pk,
            actor=self.admin,
            reason="Restore access.",
        )

        old_response = old_client.get(reverse("accounts:dashboard"))
        self.assertEqual(old_response.status_code, 302)

        self.target.refresh_from_db()
        new_client = self.client.__class__()
        new_client.force_login(self.target)
        new_response = new_client.get(reverse("accounts:dashboard"))
        self.assertEqual(new_response.status_code, 200)

    def test_session_sweep_failure_does_not_undo_deactivation(self):
        with (
            patch(
                "apps.accounts.services._invalidate_db_sessions_for_user",
                side_effect=RuntimeError("session storage unavailable"),
            ),
            self.assertLogs("apps.accounts.services", level="WARNING"),
        ):
            deactivate_account(
                user_id=self.target.pk,
                actor=self.admin,
                reason="Session cleanup failure test.",
            )

        self.target.refresh_from_db()
        self.assertFalse(self.target.is_active)
        self.assertEqual(self.target.session_auth_version, 1)


@skipUnless(
    connection.vendor == "postgresql",
    "PostgreSQL row-lock concurrency is not verified on this database.",
)
class AdminDeactivationConcurrencyTests(TransactionTestCase):
    def test_concurrent_mutual_deactivation_preserves_an_active_admin(self):
        first_admin = User.objects.create_user(
            email="first-admin@example.com",
            password="TestPassword123",
            full_name="First Admin",
            is_staff=True,
            is_email_verified=True,
        )
        second_admin = User.objects.create_user(
            email="second-admin@example.com",
            password="TestPassword123",
            full_name="Second Admin",
            is_staff=True,
            is_email_verified=True,
        )
        barrier = Barrier(2)

        def deactivate(actor_id, target_id):
            connections.close_all()
            try:
                actor = User.objects.get(pk=actor_id)
                barrier.wait(timeout=10)
                deactivate_account(
                    user_id=target_id,
                    actor=actor,
                    reason="Concurrent admin-removal test.",
                )
                return "deactivated"
            except (PermissionDenied, ValidationError):
                return "denied"
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as executor:
            futures = (
                executor.submit(
                    deactivate,
                    first_admin.pk,
                    second_admin.pk,
                ),
                executor.submit(
                    deactivate,
                    second_admin.pk,
                    first_admin.pk,
                ),
            )
            outcomes = [future.result(timeout=30) for future in futures]

        self.assertEqual(outcomes.count("deactivated"), 1)
        self.assertEqual(outcomes.count("denied"), 1)
        self.assertEqual(
            User.objects.filter(is_active=True, is_staff=True).count(),
            1,
        )