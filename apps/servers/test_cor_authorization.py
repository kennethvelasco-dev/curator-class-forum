"""Authorization regression tests for CoR document-viewing routes.

Covers servers:server_request_cor (verified platform Admin) and
servers:join_request_cor (verified President of the relevant server).

Per Issue #54, anonymous and unauthorized direct requests to both file
endpoints return HTTP 403 or 404, never a 302 login redirect.
"""

import tempfile
from urllib.parse import urlsplit

from django.contrib.auth import get_user_model
from django.core.files.base import ContentFile
from django.test import TestCase, override_settings
from django.urls import reverse

from apps.servers.models import (
    JoinRequest,
    Membership,
    MembershipRole,
    MembershipStatus,
    RequestStatus,
    Server,
    ServerRequest,
)
from apps.servers.storage import get_cor_storage, parse_cor_ref, save_cor


User = get_user_model()


class _CorAuthorizationMixin:
    """Shared setup for private CoR storage and a stored reference."""

    def _setup_storage(self):
        self.storage_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.storage_dir.cleanup)
        settings_override = override_settings(
            PRIVATE_COR_STORAGE_ROOT=self.storage_dir.name,
            PRIVATE_COR_STORAGE_BACKEND="filesystem",
        )
        settings_override.enable()
        self.addCleanup(settings_override.disable)
        self.storage = get_cor_storage()

    def _store_cor(self, content=b"%PDF-1.4 test CoR content"):
        return save_cor(
            ContentFile(content, name="registration.pdf"),
            storage=self.storage,
        )


class ServerRequestCorAuthorizationTests(_CorAuthorizationMixin, TestCase):
    """Authorization for servers:server_request_cor (verified Admin).

    Access requires an authenticated user with a verified institutional
    email address AND active platform staff status. Platform Admin does
    not bypass the email-verification requirement.
    """

    def setUp(self):
        self._setup_storage()
        self.admin = User.objects.create_user(
            email="admin@example.com",
            password="StrongPassword1",
            full_name="Platform Admin",
            is_email_verified=True,
            is_staff=True,
        )
        self.unverified_admin = User.objects.create_user(
            email="unverified-admin@example.com",
            password="StrongPassword1",
            full_name="Unverified Admin",
            is_email_verified=False,
            is_staff=True,
        )
        self.ordinary_user = User.objects.create_user(
            email="user@example.com",
            password="StrongPassword1",
            full_name="Ordinary User",
            is_email_verified=True,
        )
        self.unverified_ordinary_user = User.objects.create_user(
            email="unverified-user@example.com",
            password="StrongPassword1",
            full_name="Unverified User",
            is_email_verified=False,
        )
        self.requester = User.objects.create_user(
            email="requester@example.com",
            password="StrongPassword1",
            full_name="Requester",
            is_email_verified=True,
        )
        self.cor_content = b"%PDF-1.4 test CoR content"
        cor_ref = self._store_cor(content=self.cor_content)
        self.request_obj = ServerRequest.objects.create(
            requester=self.requester,
            proposed_name="Computer Science",
            proposed_section="3A",
            cor_file=cor_ref,
        )
        self.url = reverse(
            "servers:server_request_cor", args=[self.request_obj.pk]
        )
        self.cor_key = parse_cor_ref(cor_ref).key

    def _assert_no_storage_reference(self, response):
        response_url = getattr(response, "url", None) or ""
        self.assertNotIn(self.cor_key, response_url)
        self.assertNotIn(self.request_obj.cor_file, response_url)
        content = response.content.decode(errors="ignore")
        self.assertNotIn(self.cor_key, content)
        self.assertNotIn(self.request_obj.cor_file, content)
        disposition = response.get("Content-Disposition", "")
        self.assertNotIn(self.cor_key, disposition)
        self.assertNotIn(self.request_obj.cor_file, disposition)

    def test_anonymous_user_receives_403(self):
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 403)
        self.assertNotIn(self.cor_content, response.content)
        self._assert_no_storage_reference(response)

    def test_unverified_ordinary_user_receives_403(self):
        self.client.force_login(self.unverified_ordinary_user)
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 403)
        self.assertNotIn(self.cor_content, response.content)
        self._assert_no_storage_reference(response)
        self.request_obj.refresh_from_db()
        self.assertEqual(self.request_obj.status, RequestStatus.PENDING)

    def test_unverified_platform_administrator_receives_403(self):
        """Platform Admin status must not bypass email verification."""
        self.client.force_login(self.unverified_admin)
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 403)
        self.assertNotIn(self.cor_content, response.content)
        self._assert_no_storage_reference(response)
        self.request_obj.refresh_from_db()
        self.assertEqual(self.request_obj.status, RequestStatus.PENDING)

    def test_verified_non_admin_receives_403(self):
        self.client.force_login(self.ordinary_user)
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 403)
        self.assertNotIn(self.cor_content, response.content)
        self._assert_no_storage_reference(response)
        self.request_obj.refresh_from_db()
        self.assertEqual(self.request_obj.status, RequestStatus.PENDING)

    def test_authorized_administrator_retrieves_pending_cor(self):
        self.client.force_login(self.admin)
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        self.assertIn("private", response["Cache-Control"])
        self.assertIn("no-store", response["Cache-Control"])
        content = b"".join(response.streaming_content)
        self.assertIn(b"%PDF-1.4 test CoR content", content)
        self.assertNotIn(self.cor_key.encode(), content)
        self.assertNotIn(self.request_obj.cor_file.encode(), content)
        self.assertNotIn(
            self.cor_key.encode(),
            response.get("Content-Disposition", "").encode(),
        )
        self.assertNotIn(
            "http", response.get("Content-Disposition", "")
        )
        self.request_obj.refresh_from_db()
        self.assertEqual(self.request_obj.status, RequestStatus.PENDING)

    def test_decided_server_request_is_not_accessible(self):
        """A decided request must not be served merely because the user
        is a verified Admin; the request must still be pending."""
        self.request_obj.status = RequestStatus.APPROVED
        self.request_obj.reviewed_by = self.admin
        from django.utils import timezone

        self.request_obj.reviewed_at = timezone.now()
        self.request_obj.save()
        self.client.force_login(self.admin)
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 404)
        self.assertNotIn(self.cor_content, response.content)
        self.request_obj.refresh_from_db()
        self.assertEqual(self.request_obj.status, RequestStatus.APPROVED)


class JoinRequestCorAuthorizationTests(_CorAuthorizationMixin, TestCase):
    """Authorization for servers:join_request_cor (verified President).

    Access requires an authenticated, verified user who is the active
    President of the request's server. Platform Admin status does not
    grant access.
    """

    def setUp(self):
        self._setup_storage()
        self.server = Server.objects.create(
            name="Class A", slug="class-a"
        )
        self.president = User.objects.create_user(
            email="president@example.com",
            password="StrongPassword1",
            full_name="Server President",
            is_email_verified=True,
        )
        Membership.objects.create(
            user=self.president,
            server=self.server,
            role=MembershipRole.PRESIDENT,
            status=MembershipStatus.ACTIVE,
        )
        self.other_president = User.objects.create_user(
            email="other-president@example.com",
            password="StrongPassword1",
            full_name="Other President",
            is_email_verified=True,
        )
        self.other_server = Server.objects.create(
            name="Class B", slug="class-b"
        )
        Membership.objects.create(
            user=self.other_president,
            server=self.other_server,
            role=MembershipRole.PRESIDENT,
            status=MembershipStatus.ACTIVE,
        )
        self.student = User.objects.create_user(
            email="student@example.com",
            password="StrongPassword1",
            full_name="Student",
            is_email_verified=True,
        )
        self.unverified_student = User.objects.create_user(
            email="unverified-student@example.com",
            password="StrongPassword1",
            full_name="Unverified Student",
            is_email_verified=False,
        )
        self.unverified_admin = User.objects.create_user(
            email="unverified-admin@example.com",
            password="StrongPassword1",
            full_name="Unverified Admin",
            is_email_verified=False,
            is_staff=True,
        )
        self.cor_content = b"%PDF-1.4 test CoR content"
        cor_ref = self._store_cor(content=self.cor_content)
        self.request_obj = JoinRequest.objects.create(
            user=self.student,
            server=self.server,
            student_number="20240001",
            cor_file=cor_ref,
            status=RequestStatus.PENDING,
        )
        self.url = reverse(
            "servers:join_request_cor", args=[self.request_obj.pk]
        )
        self.cor_key = parse_cor_ref(cor_ref).key

    def _assert_no_storage_reference(self, response):
        response_url = getattr(response, "url", None) or ""
        self.assertNotIn(self.cor_key, response_url)
        self.assertNotIn(self.request_obj.cor_file, response_url)
        content = response.content.decode(errors="ignore")
        self.assertNotIn(self.cor_key, content)
        self.assertNotIn(self.request_obj.cor_file, content)
        disposition = response.get("Content-Disposition", "")
        self.assertNotIn(self.cor_key, disposition)
        self.assertNotIn(self.request_obj.cor_file, disposition)

    def test_anonymous_user_receives_403(self):
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 403)
        self.assertNotIn(self.cor_content, response.content)
        self._assert_no_storage_reference(response)

    def test_unverified_student_receives_403(self):
        self.client.force_login(self.unverified_student)
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 403)
        self.assertNotIn(self.cor_content, response.content)
        self._assert_no_storage_reference(response)
        self.request_obj.refresh_from_db()
        self.assertEqual(self.request_obj.status, RequestStatus.PENDING)

    def test_unverified_platform_administrator_receives_403(self):
        """Platform Admin status does not grant CoR access."""
        self.client.force_login(self.unverified_admin)
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 403)
        self.assertNotIn(self.cor_content, response.content)
        self._assert_no_storage_reference(response)
        self.request_obj.refresh_from_db()
        self.assertEqual(self.request_obj.status, RequestStatus.PENDING)

    def test_verified_student_is_not_president_receives_404(self):
        self.client.force_login(self.student)
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 404)
        self.assertNotIn(self.cor_content, response.content)
        self._assert_no_storage_reference(response)
        self.request_obj.refresh_from_db()
        self.assertEqual(self.request_obj.status, RequestStatus.PENDING)

    def test_verified_president_of_other_server_receives_404(self):
        self.client.force_login(self.other_president)
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 404)
        self.assertNotIn(self.cor_content, response.content)
        self._assert_no_storage_reference(response)
        self.request_obj.refresh_from_db()
        self.assertEqual(self.request_obj.status, RequestStatus.PENDING)

    def test_authorized_president_retrieves_pending_cor(self):
        self.client.force_login(self.president)
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        self.assertIn("private", response["Cache-Control"])
        self.assertIn("no-store", response["Cache-Control"])
        content = b"".join(response.streaming_content)
        self.assertIn(b"%PDF-1.4 test CoR content", content)
        self.assertNotIn(self.cor_key.encode(), content)
        self.assertNotIn(self.request_obj.cor_file.encode(), content)
        self.assertNotIn(
            self.cor_key.encode(),
            response.get("Content-Disposition", "").encode(),
        )
        self.assertNotIn(
            "http", response.get("Content-Disposition", "")
        )
        self.request_obj.refresh_from_db()
        self.assertEqual(self.request_obj.status, RequestStatus.PENDING)

    def test_decided_join_request_is_not_accessible(self):
        """A decided request must not be served merely because the user
        is the verified President; the request must still be pending."""
        from django.utils import timezone

        self.request_obj.status = RequestStatus.APPROVED
        self.request_obj.reviewed_by = self.president
        self.request_obj.reviewed_at = timezone.now()
        self.request_obj.save()
        self.client.force_login(self.president)
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 404)
        self.assertNotIn(self.cor_content, response.content)
        self.request_obj.refresh_from_db()
        self.assertEqual(self.request_obj.status, RequestStatus.APPROVED)
