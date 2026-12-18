"""Issue #52 — named-route classification and focused role-boundary tests.

The registry guard requires every named application route to have an explicit
access classification and a reversible URL definition. The HTTP tests below
exercise representative security-critical boundaries using exact expected
statuses; they do not pretend to exhaust every route/actor combination.
"""

from __future__ import annotations

from uuid import uuid4

from django.contrib.auth import get_user_model
from django.test import Client, TestCase
from django.urls import URLPattern, URLResolver, get_resolver, reverse

from apps.discussions.anonymity.factories import make_channel, make_user
from apps.moderation.services import (
    resolve_abuse_of_authority_report,
    submit_abuse_of_authority_report,
)
from apps.servers.models import Membership, MembershipRole


User = get_user_model()


def iter_named_routes(patterns=None, namespace=""):
    patterns = get_resolver().url_patterns if patterns is None else patterns
    for entry in patterns:
        if isinstance(entry, URLResolver):
            nested_namespace = namespace + (
                f"{entry.namespace}:" if entry.namespace else ""
            )
            yield from iter_named_routes(entry.url_patterns, nested_namespace)
        elif isinstance(entry, URLPattern) and entry.name:
            yield namespace + entry.name


PUBLIC_GET_ROUTES = frozenset(
    {
        "core:home",
        "accounts:login",
        "accounts:register",
        "accounts:registration_complete",
        "accounts:verify_email_form",
        "accounts:verify_email",
        "accounts:complete_registration_form",
        "accounts:complete_registration",
    }
)

ADMIN_ROUTES = frozenset(
    {
        "accounts:admin_account_management",
        "servers:admin_server_request_queue",
        "servers:decide_server_request",
        "servers:server_request_cor",
        "servers:admin_delete_server",
        "moderation:admin_audit_log",
        "moderation:authority_report_dashboard",
        "moderation:authority_report_detail",
        "moderation:admin_server_channels",
        "moderation:admin_channel_threads",
        "moderation:admin_thread_detail",
    }
)

PRESIDENT_SERVER_ROUTES = frozenset(
    {
        "servers:join_request_queue",
        "servers:decide_join_request",
        "servers:join_request_cor",
        "servers:server_member_list",
        "servers:change_member_role",
        "servers:transfer_presidency",
        "moderation:report_queue",
        "moderation:audit_log",
        "moderation:decide_report",
        "moderation:view_authorship",
        "channels:manage_forums",
        "channels:create_forum",
        "channels:edit_forum",
        "channels:delete_forum",
    }
)

AUTHENTICATED_ROUTES = frozenset(
    {
        "accounts:dashboard",
        "accounts:logout",
        "servers:server_request",
        "servers:join_request",
        "servers:switch_server",
        "channels:calendar_index",
        "channels:calendar",
        "channels:rules",
        "channels:subject",
        "channels:edit_subject",
        "channels:create_subject",
        "channels:create_thread",
        "channels:forum",
        "channels:create_forum_thread",
        "discussions:thread_detail",
        "discussions:edit_thread",
        "discussions:edit_reply",
        "announcements:feed",
        "announcements:channel",
        "announcements:edit",
        "announcements:create",
        "notifications:inbox",
        "notifications:summary",
        "notifications:open",
        "notifications:mark_read",
        "moderation:report_thread",
        "moderation:report_reply",
        "moderation:report_abuse_of_authority",
    }
)

# Complete path arguments for all routes that require them. The registry test
# calls reverse() for every discovered route, so missing kwargs fail loudly.
ROUTE_REVERSE_KWARGS = {
    "accounts:verify_email_form": {"user_id": 1},
    "accounts:verify_email": {"user_id": 1, "token": "unused"},
    "accounts:complete_registration_form": {"registration_id": 1},
    "accounts:complete_registration": {"registration_id": 1, "token": "unused"},
    "servers:decide_join_request": {"request_id": 1},
    "servers:join_request_cor": {"request_id": 1},
    "servers:decide_server_request": {"request_id": 1},
    "servers:server_request_cor": {"request_id": 1},
    "servers:server_member_list": {"server_id": 1},
    "servers:change_member_role": {"server_id": 1, "membership_id": 1},
    "servers:transfer_presidency": {"server_id": 1},
    "servers:admin_delete_server": {"server_id": 1},
    "channels:calendar": {"server_id": 1},
    "channels:rules": {"server_id": 1},
    "channels:subject": {"server_id": 1, "channel_id": 1},
    "channels:edit_subject": {"server_id": 1, "channel_id": 1},
    "channels:create_subject": {"server_id": 1},
    "channels:manage_forums": {"server_id": 1},
    "channels:create_forum": {"server_id": 1},
    "channels:forum": {"server_id": 1, "channel_id": 1},
    "channels:edit_forum": {"server_id": 1, "channel_id": 1},
    "channels:delete_forum": {"server_id": 1, "channel_id": 1},
    "channels:create_forum_thread": {"server_id": 1, "channel_id": 1},
    "channels:create_thread": {"server_id": 1, "channel_id": 1},
    "discussions:thread_detail": {"thread_id": 1},
    "discussions:edit_thread": {"thread_id": 1},
    "discussions:edit_reply": {"reply_id": 1},
    "announcements:feed": {"server_id": 1},
    "announcements:channel": {"server_id": 1, "channel_id": 1},
    "announcements:edit": {"server_id": 1, "announcement_id": 1},
    "announcements:create": {"server_id": 1},
    "moderation:report_thread": {"thread_id": 1},
    "moderation:report_reply": {"reply_id": 1},
    "moderation:report_queue": {"server_id": 1},
    "moderation:audit_log": {"server_id": 1},
    "moderation:decide_report": {"report_id": 1},
    "moderation:report_abuse_of_authority": {"server_id": 1},
    "moderation:view_authorship": {"report_id": 1},
    "moderation:authority_report_detail": {"report_id": 1},
    "moderation:admin_server_channels": {"server_id": 1},
    "moderation:admin_channel_threads": {"server_id": 1, "channel_id": 1},
    "moderation:admin_thread_detail": {"thread_id": 1},
    "notifications:open": {"notification_id": 1},
    "notifications:mark_read": {"notification_id": 1},
}

DECLARED_APPLICATION_ROUTES = (
    PUBLIC_GET_ROUTES
    | ADMIN_ROUTES
    | PRESIDENT_SERVER_ROUTES
    | AUTHENTICATED_ROUTES
)


class RouteRegistryGuardTests(TestCase):
    def test_every_named_application_route_is_classified_and_reversible(self):
        discovered = {
            name for name in iter_named_routes() if not name.startswith("admin:")
        }
        self.assertSetEqual(
            discovered,
            DECLARED_APPLICATION_ROUTES,
            msg=(
                "Route classification drift. Missing declarations: "
                f"{sorted(discovered - DECLARED_APPLICATION_ROUTES)}; "
                "stale declarations: "
                f"{sorted(DECLARED_APPLICATION_ROUTES - discovered)}."
            ),
        )
        for route_name in sorted(discovered):
            with self.subTest(route=route_name):
                reverse(route_name, kwargs=ROUTE_REVERSE_KWARGS.get(route_name, {}))


class RoutePermissionMatrixTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.password = "Test-password-123"
        cls.student = make_user(
            name="Matrix Student", email="matrix.student@example.edu"
        )
        cls.no_membership = make_user(
            name="No Membership", email="matrix.no.membership@example.edu"
        )
        cls.officer = make_user(
            name="Matrix Officer", email="matrix.officer@example.edu"
        )
        cls.president = make_user(
            name="Matrix President", email="matrix.president@example.edu"
        )
        cls.other_president = make_user(
            name="Other Matrix President", email="other.matrix.pres@example.edu"
        )
        cls.admin = User.objects.create_user(
            email="matrix.admin@example.edu",
            password=cls.password,
            full_name="Matrix Admin",
            is_email_verified=True,
            is_staff=True,
        )
        cls.unverified = User.objects.create_user(
            email="unverified@example.edu",
            password=cls.password,
            full_name="Unverified User",
            is_email_verified=False,
        )
        cls.deactivated = User.objects.create_user(
            email="deactivated@example.edu",
            password=cls.password,
            full_name="Deactivated User",
            is_email_verified=True,
            is_active=False,
        )
        cls.channel = make_channel(
            members=[cls.student, cls.officer, cls.president]
        )
        cls.server = cls.channel.server
        Membership.objects.filter(user=cls.officer, server=cls.server).update(
            role=MembershipRole.OFFICER
        )
        Membership.objects.filter(user=cls.president, server=cls.server).update(
            role=MembershipRole.PRESIDENT
        )
        other_channel = make_channel(members=[cls.other_president])
        cls.other_channel = other_channel
        cls.other_server = other_channel.server
        Membership.objects.filter(
            user=cls.other_president, server=cls.other_server
        ).update(role=MembershipRole.PRESIDENT)

    def _client(self, user=None, *, enforce_csrf_checks=False):
        client = Client(enforce_csrf_checks=enforce_csrf_checks)
        if user is not None:
            client.force_login(user)
        return client

    def test_dashboard_requires_login_and_allows_verified_student(self):
        self.assertEqual(
            self._client().get(reverse("accounts:dashboard")).status_code,
            302,
        )
        self.assertEqual(
            self._client(self.student).get(reverse("accounts:dashboard")).status_code,
            200,
        )

    def test_unverified_user_is_denied_dashboard(self):
        response = self._client(self.unverified).get(reverse("accounts:dashboard"))
        self.assertEqual(response.status_code, 403)

    def test_platform_admin_boundary_is_enforced(self):
        path = reverse("servers:admin_server_request_queue")
        self.assertEqual(self._client(self.student).get(path).status_code, 403)
        self.assertEqual(self._client(self.president).get(path).status_code, 403)
        self.assertEqual(self._client(self.admin).get(path).status_code, 200)

    def test_account_admin_boundary_is_enforced(self):
        path = reverse("accounts:admin_account_management")
        self.assertEqual(self._client(self.student).get(path).status_code, 403)
        self.assertEqual(self._client(self.admin).get(path).status_code, 200)

    def test_join_queue_is_limited_to_presidents(self):
        path = reverse("servers:join_request_queue")
        self.assertEqual(self._client(self.student).get(path).status_code, 403)
        self.assertEqual(self._client(self.officer).get(path).status_code, 403)
        self.assertEqual(self._client(self.president).get(path).status_code, 200)

    def test_member_list_is_server_scoped(self):
        path = reverse("servers:server_member_list", kwargs={"server_id": self.server.pk})
        self.assertEqual(self._client(self.president).get(path).status_code, 200)
        self.assertEqual(self._client(self.officer).get(path).status_code, 200)
        self.assertEqual(self._client(self.student).get(path).status_code, 404)
        self.assertEqual(self._client(self.no_membership).get(path).status_code, 404)
        self.assertEqual(self._client(self.other_president).get(path).status_code, 404)
        self.assertEqual(self._client(self.admin).get(path).status_code, 404)

    def test_notification_inbox_requires_login_and_allows_verified_student(self):
        path = reverse("notifications:inbox")
        self.assertEqual(self._client().get(path).status_code, 302)
        self.assertEqual(self._client(self.student).get(path).status_code, 200)

    def test_deactivated_user_cannot_authenticate(self):
        client = Client()
        self.assertFalse(
            client.login(email=self.deactivated.email, password=self.password)
        )
        self.assertEqual(
            client.get(reverse("accounts:dashboard")).status_code,
            302,
        )

    def test_logout_post_without_csrf_token_is_rejected(self):
        client = self._client(self.student, enforce_csrf_checks=True)
        response = client.post(reverse("accounts:logout"))
        self.assertEqual(response.status_code, 403)

    def test_get_only_admin_queue_rejects_delete_method(self):
        response = self._client(self.admin).delete(
            reverse("servers:admin_server_request_queue")
        )
        self.assertEqual(response.status_code, 405)

    def test_investigation_routes_require_platform_admin(self):
        """Ordinary authenticated users cannot access investigation pages."""
        routes = [
            ("moderation:authority_report_dashboard", {}),
            ("moderation:authority_report_detail", {"report_id": 1}),
            ("moderation:admin_server_channels", {"server_id": self.server.pk}),
            (
                "moderation:admin_channel_threads",
                {"server_id": self.server.pk, "channel_id": self.channel.pk},
            ),
            ("moderation:admin_thread_detail", {"thread_id": 1}),
        ]
        for route_name, kwargs in routes:
            with self.subTest(route=route_name):
                self.assertEqual(
                    self._client(self.student).get(
                        reverse(route_name, kwargs=kwargs)
                    ).status_code,
                    403,
                )

    def test_admin_investigation_requires_open_authority_report(self):
        """Platform Admin cannot inspect a server with no open authority report."""
        # No open report on self.server → admin denied on inspection routes.
        self.assertEqual(
            self._client(self.admin).get(
                reverse("moderation:admin_server_channels", kwargs={"server_id": self.server.pk})
            ).status_code,
            403,
        )
        self.assertEqual(
            self._client(self.admin).get(
                reverse(
                    "moderation:admin_channel_threads",
                    kwargs={"server_id": self.server.pk, "channel_id": self.channel.pk},
                )
            ).status_code,
            403,
        )

        # Create an open report → admin allowed.
        report = submit_abuse_of_authority_report(
            reporter=self.student,
            server=self.server,
            description="Open abuse report.",
            submission_key=uuid4(),
        )
        self.assertEqual(
            self._client(self.admin).get(
                reverse("moderation:admin_server_channels", kwargs={"server_id": self.server.pk})
            ).status_code,
            200,
        )

        # Resolve the report → admin denied again.
        resolve_abuse_of_authority_report(
            report_id=report.pk,
            admin=self.admin,
            note="Resolved after review.",
        )
        self.assertEqual(
            self._client(self.admin).get(
                reverse("moderation:admin_server_channels", kwargs={"server_id": self.server.pk})
            ).status_code,
            403,
        )

    def test_admin_investigation_is_cross_server_isolated(self):
        """Admin authorized for Server A cannot inspect Server B."""
        # Open report on self.server only.
        submit_abuse_of_authority_report(
            reporter=self.student,
            server=self.server,
            description="Open abuse report on server A.",
            submission_key=uuid4(),
        )

        # Admin can access server A routes.
        self.assertEqual(
            self._client(self.admin).get(
                reverse("moderation:admin_server_channels", kwargs={"server_id": self.server.pk})
            ).status_code,
            200,
        )

        # Admin cannot access server B routes (no open report on server B).
        self.assertEqual(
            self._client(self.admin).get(
                reverse("moderation:admin_server_channels", kwargs={"server_id": self.other_server.pk})
            ).status_code,
            403,
        )

        # Even with a known channel ID on server B, access is denied.
        self.assertEqual(
            self._client(self.admin).get(
                reverse(
                    "moderation:admin_channel_threads",
                    kwargs={"server_id": self.other_server.pk, "channel_id": self.other_channel.pk},
                )
            ).status_code,
            403,
        )
