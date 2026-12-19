"""Issue #52 — targeted anonymity identity-leak regression sweep.

Uses synthetic identities and real application views. Each request asserts an
expected response status before inspecting both response content and headers,
so a 500/redirect cannot silently turn a security assertion into a pass.
"""

from __future__ import annotations

import logging
import uuid

from django.contrib.auth import get_user_model
from django.test import Client, TestCase
from django.urls import reverse

from apps.discussions.anonymity.factories import (
    make_channel,
    make_reply,
    make_thread,
    make_user,
)
from apps.notifications.models import Notification
from apps.notifications.services import notify_reply_created
from apps.servers.models import (
    CorCleanupStatus,
    JoinRequest,
    JoinRequestSubject,
    Membership,
    MembershipRole,
    RequestStatus,
)
from apps.servers.storage import get_cor_storage, parse_cor_ref, save_cor
from apps.servers.test_cor_decision_paths import _pdf_content, _valid_pdf_bytes

User = get_user_model()

CANARY_NAME = "ZQXCanary Author"
CANARY_EMAIL = "zqx.canary@iskolarngbayan.pup.edu.ph"
CANARY_STUDENT_NUMBER = "ZQX-0001"


class _LogCapture(logging.Handler):
    def __init__(self):
        super().__init__(level=logging.DEBUG)
        self.records: list[str] = []

    def emit(self, record):
        self.records.append(self.format(record))


class AnonymityLeakSweepTests(TestCase):
    """Anonymous authorship remains pseudonymous on representative views."""

    @classmethod
    def setUpTestData(cls):
        cls.canary = make_user(name=CANARY_NAME, email=CANARY_EMAIL)
        cls.peer = make_user(name="Peer Observer", email="peer.observer@example.edu")
        cls.outsider = make_user(name="Outside Student", email="outsider@example.edu")
        cls.officer = make_user(name="Server Officer", email="officer@example.edu")
        cls.president = make_user(name="Server President", email="president@example.edu")
        cls.other_president = make_user(
            name="Other President", email="other.president@example.edu"
        )
        cls.admin = User.objects.create_user(
            email="platform.admin@example.edu",
            password="Test-password-123",
            full_name="Platform Admin",
            is_email_verified=True,
            is_staff=True,
        )

        cls.channel = make_channel(
            members=[cls.canary, cls.peer, cls.officer, cls.president]
        )
        cls.server = cls.channel.server
        Membership.objects.filter(user=cls.officer, server=cls.server).update(
            role=MembershipRole.OFFICER
        )
        Membership.objects.filter(user=cls.president, server=cls.server).update(
            role=MembershipRole.PRESIDENT
        )

        other_channel = make_channel(members=[cls.other_president])
        cls.other_server = other_channel.server
        Membership.objects.filter(
            user=cls.other_president, server=cls.other_server
        ).update(role=MembershipRole.PRESIDENT)

        # Create a valid canary JoinRequest that satisfies create_join_request invariants:
        # - User without active membership in the relevant server
        # - Valid subjects
        # - Valid CoR reference
        # The canary user is not a member of cls.server yet (only in channel via make_channel)
        # but we need a JoinRequest for a server where they have no membership.
        # Use cls.other_server where canary has no membership.
        storage = get_cor_storage()
        cor_name = save_cor(_pdf_content("canary-join"), storage=storage)
        cor_key = parse_cor_ref(cor_name).key

        cls.canary_join_request = JoinRequest.objects.create(
            user=cls.canary,
            server=cls.other_server,
            student_number=CANARY_STUDENT_NUMBER,
            status=RequestStatus.PENDING,
            cor_file=cor_name,
            cor_cleanup_status=CorCleanupStatus.NOT_REQUIRED,
        )
        JoinRequestSubject.objects.create(
            join_request=cls.canary_join_request,
            subject_code="CS 201 - 2-1",
        )
        JoinRequestSubject.objects.create(
            join_request=cls.canary_join_request,
            subject_code="MTH 101 - A",
        )

        cls.anon_thread = make_thread(
            cls.canary,
            channel=cls.channel,
            anonymous=True,
            title="Anonymous question about midterms",
            body="Canary anonymous body token should stay hidden",
        )
        cls.anon_reply = make_reply(
            cls.anon_thread,
            cls.canary,
            anonymous=True,
            body="Canary anonymous reply body",
        )
        cls.named_thread = make_thread(
            cls.canary,
            channel=cls.channel,
            anonymous=False,
            title="Named announcement of office hours",
            body="This named post is the positive control",
        )
        make_reply(
            cls.anon_thread,
            cls.peer,
            anonymous=False,
            body="Peer reply to anonymous thread",
        )
        # Give the peer a real notification whose target is an anonymous reply
        # by the canary. This prevents the notification checks from passing on
        # an empty inbox.
        cls.notification_thread = make_thread(
            cls.peer,
            channel=cls.channel,
            anonymous=False,
            title="Notification privacy check",
            body="A thread used to exercise recipient-scoped notifications",
        )
        cls.notification_reply = make_reply(
            cls.notification_thread,
            cls.canary,
            anonymous=True,
            body="Anonymous reply that triggers a peer notification",
        )
        notify_reply_created(cls.notification_reply)

        # Seed moderation report for canary's anonymous content
        from apps.moderation.models import ContentReport, ModerationAuditLog, AuditAction, ReportReason

        cls.canary_report = ContentReport.objects.create(
            reporter=cls.peer,
            server=cls.server,
            thread=cls.anon_thread,
            reason=ReportReason.HARASSMENT,
        )

        # Seed audit log entry for canary (president viewed canary's authorship)
        cls.canary_audit = ModerationAuditLog.objects.create(
            actor=cls.president,
            action=AuditAction.AUTHORSHIP_VIEWED,
            server=cls.server,
            reply=cls.anon_reply,
            report=cls.canary_report,
            reason="President viewed authorship of anonymous reply",
            event_key=f"canary-audit-{uuid.uuid4().hex[:16]}",
        )

    def _canary_tokens(self):
        return (
            CANARY_NAME,
            CANARY_EMAIL,
            CANARY_EMAIL.split("@", 1)[0],
            CANARY_STUDENT_NUMBER,
        )

    def _assert_no_canary(self, response, *, context=""):
        body = response.content.decode("utf-8", errors="replace")
        headers = "\n".join(f"{key}: {value}" for key, value in response.items())

        # Include cookie names and values.
        cookie_parts = []
        for key, morsel in response.cookies.items():
            cookie_parts.append(f"{key}: {morsel.value}")
        cookie_str = "\n".join(cookie_parts)

        combined = f"{body}\n{headers}\n{cookie_str}".casefold()
        for token in self._canary_tokens():
            self.assertNotIn(
                token.casefold(),
                combined,
                f"Canary token {token!r} leaked ({context}); "
                f"HTTP {response.status_code}.",
            )

    def _get(self, user, path, *, follow=False):
        client = Client()
        if user is not None:
            client.force_login(user)
        return client.get(path, follow=follow)

    def test_positive_control_named_post_exposes_canary_name(self):
        response = self._get(
            self.peer,
            reverse("discussions:thread_detail", args=[self.named_thread.pk]),
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, CANARY_NAME)

    def test_anonymous_thread_detail_hides_canary_from_same_server_member(self):
        response = self._get(
            self.peer,
            reverse("discussions:thread_detail", args=[self.anon_thread.pk]),
        )
        self.assertEqual(response.status_code, 200)
        self._assert_no_canary(response, context="same-server student thread detail")

    def test_anonymous_thread_detail_hides_canary_from_server_officers(self):
        for actor, label in (
            (self.officer, "officer"),
            (self.president, "president"),
        ):
            with self.subTest(actor=label):
                response = self._get(
                    actor,
                    reverse("discussions:thread_detail", args=[self.anon_thread.pk]),
                )
                self.assertEqual(response.status_code, 200)
                self._assert_no_canary(response, context=f"{label} thread detail")

    def test_anonymous_and_cross_server_users_cannot_access_thread(self):
        path = reverse("discussions:thread_detail", args=[self.anon_thread.pk])
        anonymous_response = self._get(None, path, follow=True)
        self.assertEqual(anonymous_response.status_code, 200)
        self.assertTrue(anonymous_response.redirect_chain)
        self._assert_no_canary(anonymous_response, context="anonymous login redirect")

        for actor, label in (
            (self.outsider, "unrelated student"),
            (self.other_president, "other-server president"),
            (self.admin, "platform admin without membership"),
        ):
            with self.subTest(actor=label):
                response = self._get(actor, path)
                self.assertEqual(response.status_code, 404)
                self._assert_no_canary(response, context=f"denied thread detail: {label}")

    def test_notification_views_do_not_leak_canary(self):
        self.assertTrue(Notification.objects.filter(user=self.peer).exists())
        for route_name in ("notifications:inbox", "notifications:summary"):
            with self.subTest(route=route_name):
                response = self._get(self.peer, reverse(route_name))
                self.assertEqual(response.status_code, 200)
                self._assert_no_canary(response, context=route_name)

    def test_moderation_and_audit_views_do_not_leak_canary(self):
        cases = (
            (self.president, "moderation:report_queue", [self.server.pk]),
            (self.president, "moderation:audit_log", [self.server.pk]),
            (self.admin, "moderation:admin_audit_log", []),
        )
        for actor, route_name, args in cases:
            with self.subTest(route=route_name):
                response = self._get(actor, reverse(route_name, args=args))
                self.assertEqual(response.status_code, 200)
                self._assert_no_canary(response, context=route_name)

    def test_dashboard_does_not_leak_another_users_canary_identity(self):
        response = self._get(self.peer, reverse("accounts:dashboard"))
        self.assertEqual(response.status_code, 200)
        self._assert_no_canary(response, context="dashboard")

    def test_forbidden_and_not_found_responses_do_not_leak_canary(self):
        existing = reverse("discussions:thread_detail", args=[self.anon_thread.pk])
        missing = reverse("discussions:thread_detail", args=[99999991])
        for path in (existing, missing):
            with self.subTest(path=path):
                response = self._get(self.outsider, path)
                self.assertEqual(response.status_code, 404)
                self._assert_no_canary(response, context="404 response")

    def test_application_logs_do_not_record_canary_identity_during_sweep(self):
        handler = _LogCapture()
        root = logging.getLogger()
        original_level = root.level
        root.setLevel(logging.DEBUG)
        root.addHandler(handler)
        try:
            # Exercise endpoints with explicit status assertions
            response1 = self._get(
                self.peer,
                reverse("discussions:thread_detail", args=[self.anon_thread.pk]),
            )
            self.assertEqual(response1.status_code, 200)

            response2 = self._get(self.peer, reverse("notifications:inbox"))
            self.assertEqual(response2.status_code, 200)

            captured = "\n".join(handler.records).casefold()
            for token in self._canary_tokens():
                self.assertNotIn(token.casefold(), captured)
        finally:
            root.removeHandler(handler)
            root.setLevel(original_level)