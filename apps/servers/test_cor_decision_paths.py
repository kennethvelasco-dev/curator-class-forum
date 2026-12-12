"""Issue #52 — CoR decision-path regression matrix.

Covers the ten decision paths from the Issue #52 plan (section 7.2).
Where an existing test already proves a path end-to-end (HTTP response +
physical file absence + cleanup status), this module records the reference
and adds only the gaps.

Paths already covered by pre-existing tests (do not duplicate):
  P1 Admin approves server request
      -> AdminServerRequestPhysicalDeletionTests.test_approval_physically_deletes_cor_file
  P2 Admin rejects server request
      -> AdminServerRequestPhysicalDeletionTests.test_rejection_physically_deletes_cor_file
  P6 Storage deletion fails, decision stays, cleanup retryable
      -> AdminServerRequestCleanupTests.test_cleanup_failure_keeps_decision_and_retryable_status
        (and equivalent join-request tests)
  P7 Concurrent decisions (PostgreSQL)
      -> AdminServerRequestConcurrencyTests.test_concurrent_decisions_commit_only_one_choice
  P8 Legacy / null file reference
      -> test_join_requests.JoinRequestServiceTests.test_null_cor_reference_uses_existing_cleanup_without_storage
        + test_cor_cleanup legacy backfill tests

This module focuses on:
  - Positive-control pattern (file must exist before decision)
  - Join-request approve / reject physical deletion (P3, P4) if not already
    asserted at the storage layer after the HTTP response
  - Server-deletion rejection of pending join requests (P5)
  - Resubmit after rejection (P9)
  - Pending file must not be deleted by unrelated actions (P10)
"""

from __future__ import annotations

import io
import tempfile
import uuid

from django.contrib.auth import get_user_model
from django.core.files.base import ContentFile
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, TransactionTestCase, override_settings
from django.urls import reverse
from pypdf import PdfWriter

from apps.servers.models import (
    CorCleanupStatus,
    JoinRequest,
    JoinRequestSubject,
    Membership,
    MembershipRole,
    MembershipStatus,
    RequestStatus,
    Server,
)
from apps.servers.services.server_requests import decide_join_request
from apps.servers.storage import (
    get_cor_storage,
    parse_cor_ref,
    save_cor,
)


User = get_user_model()


def _pdf_content(label: str = "CoR") -> ContentFile:
    return ContentFile(
        f"%PDF-1.4 synthetic {label} {uuid.uuid4().hex}".encode("utf-8"),
        name="registration.pdf",
    )


def _valid_pdf_bytes() -> bytes:
    """Return a minimal, pypdf-parseable PDF for form-backed uploads."""
    writer = PdfWriter()
    writer.add_blank_page(width=72, height=72)
    output = io.BytesIO()
    writer.write(output)
    return output.getvalue()


class _TempCorStorageMixin:
    """Shared temporary private CoR storage for decision-path tests."""

    def setUp(self):
        super().setUp()
        self.storage_tempdir = tempfile.TemporaryDirectory()
        self.addCleanup(self.storage_tempdir.cleanup)
        storage_settings = override_settings(
            PRIVATE_COR_STORAGE_ROOT=self.storage_tempdir.name,
            PRIVATE_COR_STORAGE_BACKEND="filesystem",
        )
        storage_settings.enable()
        self.addCleanup(storage_settings.disable)
        self.storage = get_cor_storage()


class JoinRequestPhysicalDecisionPathTests(_TempCorStorageMixin, TransactionTestCase):
    """P3 / P4 — President join-request decisions with physical deletion."""

    def setUp(self):
        super().setUp()
        self.president = User.objects.create_user(
            email=f"president-{uuid.uuid4().hex[:8]}@example.test",
            password="Test-password-123",
            full_name="Path President",
            is_email_verified=True,
        )
        self.student = User.objects.create_user(
            email=f"student-{uuid.uuid4().hex[:8]}@example.test",
            password="Test-password-123",
            full_name="Path Student",
            is_email_verified=True,
        )
        self.server = Server.objects.create(
            name="Decision Path Server",
            slug=f"path-{uuid.uuid4().hex[:10]}",
        )
        Membership.objects.create(
            user=self.president,
            server=self.server,
            role=MembershipRole.PRESIDENT,
            status=MembershipStatus.ACTIVE,
        )

    def _store_and_create_pending(self):
        cor_name = save_cor(_pdf_content("join-pending"), storage=self.storage)
        cor_key = parse_cor_ref(cor_name).key
        self.assertTrue(
            self.storage.exists(cor_key),
            "Positive control: file must exist before decision",
        )
        join_request = JoinRequest.objects.create(
            user=self.student,
            server=self.server,
            student_number=f"SN-{uuid.uuid4().hex[:6]}",
            status=RequestStatus.PENDING,
            cor_file=cor_name,
            cor_cleanup_status=CorCleanupStatus.NOT_REQUIRED,
        )
        # A real join request always carries confirmed subject entries
        # (created by create_join_request); approval validates them.
        JoinRequestSubject.objects.create(
            join_request=join_request,
            subject_code="CS 201 - 2-1",
        )
        JoinRequestSubject.objects.create(
            join_request=join_request,
            subject_code="MTH 101 - A",
        )
        return join_request, cor_key

    def test_p3_president_approval_physically_deletes_cor(self):
        """P3: Join request approved by President — file gone after decision."""
        join_request, cor_key = self._store_and_create_pending()

        self.client.force_login(self.president)
        response = self.client.post(
            reverse("servers:decide_join_request", args=[join_request.pk]),
            {"decision": "approved", "decision_reason": "Subjects match CoR"},
        )
        self.assertEqual(response.status_code, 302)

        join_request.refresh_from_db()
        self.assertEqual(join_request.status, RequestStatus.APPROVED)
        self.assertIsNone(join_request.cor_file)
        self.assertEqual(join_request.cor_cleanup_status, CorCleanupStatus.COMPLETE)
        self.assertFalse(
            self.storage.exists(cor_key),
            "CoR file must be physically absent after successful approval cleanup",
        )
        self.assertTrue(
            Membership.objects.filter(user=self.student, server=self.server).exists()
        )

    def test_p4_president_rejection_physically_deletes_cor(self):
        """P4: Join request rejected by President — file gone, no membership."""
        join_request, cor_key = self._store_and_create_pending()

        self.client.force_login(self.president)
        response = self.client.post(
            reverse("servers:decide_join_request", args=[join_request.pk]),
            {
                "decision": "rejected",
                "decision_reason": "CoR section does not match",
            },
        )
        self.assertEqual(response.status_code, 302)

        join_request.refresh_from_db()
        self.assertEqual(join_request.status, RequestStatus.REJECTED)
        self.assertEqual(join_request.decision_reason, "CoR section does not match")
        self.assertIsNone(join_request.cor_file)
        self.assertEqual(join_request.cor_cleanup_status, CorCleanupStatus.COMPLETE)
        self.assertFalse(self.storage.exists(cor_key))
        self.assertFalse(
            Membership.objects.filter(user=self.student, server=self.server).exists()
        )


class ServerDeletionPendingJoinPathTests(_TempCorStorageMixin, TransactionTestCase):
    """P5 — Server deletion rejects pending join requests and removes files."""

    def setUp(self):
        super().setUp()
        from apps.servers.services.server_deletion import delete_server

        self.delete_server = delete_server
        self.admin = User.objects.create_user(
            email=f"admin-{uuid.uuid4().hex[:8]}@example.test",
            password="Test-password-123",
            full_name="Platform Admin",
            is_email_verified=True,
            is_staff=True,
            is_superuser=True,
        )
        self.student = User.objects.create_user(
            email=f"student-{uuid.uuid4().hex[:8]}@example.test",
            password="Test-password-123",
            full_name="Pending Student",
            is_email_verified=True,
        )
        self.server = Server.objects.create(
            name="Deletion Path Server",
            slug=f"del-{uuid.uuid4().hex[:10]}",
        )

    def test_p5_server_deletion_rejects_pending_and_deletes_cor(self):
        cor_name = save_cor(_pdf_content("pending-on-delete"), storage=self.storage)
        cor_key = parse_cor_ref(cor_name).key
        self.assertTrue(self.storage.exists(cor_key))

        pending = JoinRequest.objects.create(
            user=self.student,
            server=self.server,
            student_number=f"SN-{uuid.uuid4().hex[:6]}",
            status=RequestStatus.PENDING,
            cor_file=cor_name,
            cor_cleanup_status=CorCleanupStatus.NOT_REQUIRED,
        )

        self.delete_server(
            server_id=self.server.pk,
            actor=self.admin,
            reason="Class dissolved — regression path P5",
        )

        pending.refresh_from_db()
        self.assertEqual(pending.status, RequestStatus.REJECTED)
        self.assertIsNone(pending.cor_file)
        self.assertEqual(pending.cor_cleanup_status, CorCleanupStatus.COMPLETE)
        self.assertFalse(
            self.storage.exists(cor_key),
            "Pending CoR must be removed when server deletion rejects the request",
        )


class ResubmitAndPendingSafetyTests(_TempCorStorageMixin, TransactionTestCase):
    """P9 resubmit after rejection; P10 pending files are not deleted early.

    Uses TransactionTestCase so the decision transaction commits and the
    CoR cleanup scheduled with transaction.on_commit() actually runs,
    mirroring the production request/response cycle (see P1/P2/P4).
    """

    def setUp(self):
        super().setUp()
        self.student = User.objects.create_user(
            email=f"student-{uuid.uuid4().hex[:8]}@example.test",
            password="Test-password-123",
            full_name="Resubmit Student",
            is_email_verified=True,
        )
        self.other = User.objects.create_user(
            email=f"other-{uuid.uuid4().hex[:8]}@example.test",
            password="Test-password-123",
            full_name="Other User",
            is_email_verified=True,
        )
        self.server = Server.objects.create(
            name="Resubmit Server",
            slug=f"resub-{uuid.uuid4().hex[:10]}",
        )
        self.president = User.objects.create_user(
            email=f"president-{uuid.uuid4().hex[:8]}@example.test",
            password="Test-password-123",
            full_name="Resubmit President",
            is_email_verified=True,
        )
        Membership.objects.create(
            user=self.president,
            server=self.server,
            role=MembershipRole.PRESIDENT,
            status=MembershipStatus.ACTIVE,
        )

    def test_p9_rejected_requester_can_resubmit_through_submission_view(self):
        """P9: Real rejection cleanup is followed by a real HTTP resubmission."""
        old_name = save_cor(_pdf_content("old submission"), storage=self.storage)
        old_key = parse_cor_ref(old_name).key
        rejected = JoinRequest.objects.create(
            user=self.student,
            server=self.server,
            student_number="SN-OLD",
            status=RequestStatus.PENDING,
            cor_file=old_name,
            cor_cleanup_status=CorCleanupStatus.NOT_REQUIRED,
        )
        self.assertTrue(self.storage.exists(old_key), "Old-file positive control")

        decide_join_request(
            request_id=rejected.pk,
            reviewer=self.president,
            decision=RequestStatus.REJECTED,
            decision_reason="Previous rejection",
        )
        rejected.refresh_from_db()
        self.assertEqual(rejected.status, RequestStatus.REJECTED)
        self.assertIsNone(rejected.cor_file)
        self.assertFalse(self.storage.exists(old_key))

        self.client.force_login(self.student)
        upload = SimpleUploadedFile(
            "registration.pdf",
            _valid_pdf_bytes(),
            content_type="application/pdf",
        )
        response = self.client.post(
            reverse("servers:join_request"),
            {
                "server": str(self.server.pk),
                "registered_name": self.student.full_name,
                "student_number": "20260002",
                "subject_entries": "CS 201 - 2-1\nMTH 101 - A",
                "cor_file": upload,
            },
            follow=True,
        )
        self.assertEqual(response.status_code, 200)
        new_request = JoinRequest.objects.get(
            user=self.student,
            server=self.server,
            status=RequestStatus.PENDING,
        )
        new_key = parse_cor_ref(new_request.cor_file).key
        self.assertTrue(self.storage.exists(new_key))
        self.assertNotEqual(new_key, old_key)
        self.assertNotEqual(new_request.pk, rejected.pk)

        rejected.refresh_from_db()
        self.assertEqual(rejected.status, RequestStatus.REJECTED)
        self.assertFalse(self.storage.exists(old_key))
        self.assertEqual(new_request.status, RequestStatus.PENDING)

    def test_p10_real_unrelated_views_do_not_remove_pending_cor(self):
        """P10: Queue viewing and another user's dashboard preserve pending CoR."""
        cor_name = save_cor(_pdf_content("still-pending"), storage=self.storage)
        cor_key = parse_cor_ref(cor_name).key
        self.assertTrue(self.storage.exists(cor_key), "Pending-file positive control")
        pending = JoinRequest.objects.create(
            user=self.student,
            server=self.server,
            student_number=f"SN-{uuid.uuid4().hex[:6]}",
            status=RequestStatus.PENDING,
            cor_file=cor_name,
            cor_cleanup_status=CorCleanupStatus.NOT_REQUIRED,
        )

        self.client.force_login(self.president)
        queue_response = self.client.get(reverse("servers:join_request_queue"))
        self.assertEqual(queue_response.status_code, 200)
        self.assertEqual(len(queue_response.context["review_items"]), 1)

        other_client = self.client_class()
        other_client.force_login(self.other)
        dashboard_response = other_client.get(reverse("accounts:dashboard"))
        self.assertEqual(dashboard_response.status_code, 200)

        pending.refresh_from_db()
        self.assertEqual(pending.status, RequestStatus.PENDING)
        self.assertEqual(pending.cor_file, cor_name)
        self.assertTrue(self.storage.exists(cor_key))


class DecisionPathTraceabilityTests(TestCase):
    """Verify every external CoR path reference names a discoverable test."""

    EXPECTED_PATHS = {
        "P1": (
            "apps.servers.test_admin_server_request_review",
            "AdminServerRequestPhysicalDeletionTests",
            "test_approval_physically_deletes_cor_file",
        ),
        "P2": (
            "apps.servers.test_admin_server_request_review",
            "AdminServerRequestPhysicalDeletionTests",
            "test_rejection_physically_deletes_cor_file",
        ),
        "P3": (
            "apps.servers.test_cor_decision_paths",
            "JoinRequestPhysicalDecisionPathTests",
            "test_p3_president_approval_physically_deletes_cor",
        ),
        "P4": (
            "apps.servers.test_cor_decision_paths",
            "JoinRequestPhysicalDecisionPathTests",
            "test_p4_president_rejection_physically_deletes_cor",
        ),
        "P5": (
            "apps.servers.test_cor_decision_paths",
            "ServerDeletionPendingJoinPathTests",
            "test_p5_server_deletion_rejects_pending_and_deletes_cor",
        ),
        "P6": (
            "apps.servers.test_admin_server_request_review",
            "AdminServerRequestCleanupTests",
            "test_cleanup_failure_keeps_decision_and_retryable_status",
        ),
        "P7": (
            "apps.servers.test_admin_server_request_review",
            "AdminServerRequestConcurrencyTests",
            "test_concurrent_decisions_commit_only_one_choice",
        ),
        "P8": (
            "apps.servers.test_join_requests",
            "JoinRequestServiceTests",
            "test_null_cor_reference_uses_existing_cleanup_without_storage",
        ),
        "P9": (
            "apps.servers.test_cor_decision_paths",
            "ResubmitAndPendingSafetyTests",
            "test_p9_rejected_requester_can_resubmit_through_submission_view",
        ),
        "P10": (
            "apps.servers.test_cor_decision_paths",
            "ResubmitAndPendingSafetyTests",
            "test_p10_real_unrelated_views_do_not_remove_pending_cor",
        ),
    }

    def test_all_ten_paths_resolve_to_discoverable_test_methods(self):
        from importlib import import_module
        from unittest import TestCase as BaseTestCase, defaultTestLoader

        self.assertSetEqual(set(self.EXPECTED_PATHS), {f"P{i}" for i in range(1, 11)})
        for path_id, (module_name, class_name, method_name) in self.EXPECTED_PATHS.items():
            with self.subTest(path=path_id):
                module = import_module(module_name)
                test_class = getattr(module, class_name)
                self.assertTrue(issubclass(test_class, BaseTestCase))
                self.assertIn(
                    method_name,
                    defaultTestLoader.getTestCaseNames(test_class),
                )
