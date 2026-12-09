"""Issue #59 — Audit log viewer authorization, presentation, and read-only tests."""

from datetime import timedelta
from uuid import uuid4

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from apps.channels.models import Channel, ChannelType
from apps.discussions.models import Reply, Thread
from apps.moderation.audit import (
    build_audit_display_rows,
    parse_account_event_user_id,
    parse_server_deleted_event_server_id,
    _content_target_label,
    _server_deletion_target_label,
)
from apps.moderation.models import (
    AbuseOfAuthorityReport,
    AuditAction,
    ContentReport,
    ModerationAuditLog,
    ReportReason,
)
from apps.servers.models import (
    Membership,
    MembershipRole,
    MembershipStatus,
    MembershipSubject,
    Server,
)

User = get_user_model()


class AuditEventKeyParserTests(TestCase):
    def test_parses_pr98_account_deactivated_key(self):
        user_id = 42
        key = f"account-deactivated:{user_id}:{uuid4()}"
        self.assertEqual(
            parse_account_event_user_id(
                key,
                action=AuditAction.ACCOUNT_DEACTIVATED,
            ),
            user_id,
        )

    def test_parses_pr98_account_restored_key(self):
        user_id = 7
        key = f"account-restored:{user_id}:{uuid4()}"
        self.assertEqual(
            parse_account_event_user_id(
                key,
                action=AuditAction.ACCOUNT_RESTORED,
            ),
            user_id,
        )

    def test_rejects_malformed_and_mismatched_keys(self):
        self.assertIsNone(parse_account_event_user_id(""))
        self.assertIsNone(parse_account_event_user_id("account-deactivated:abc:not-a-uuid"))
        self.assertIsNone(
            parse_account_event_user_id(
                f"account-deactivated:1:{uuid4()}",
                action=AuditAction.ACCOUNT_RESTORED,
            )
        )
        self.assertIsNone(
            parse_account_event_user_id(
                "server-deleted:9",
                action=AuditAction.SERVER_DELETED,
            )
        )

    def test_parses_server_deleted_event_key(self):
        self.assertEqual(parse_server_deleted_event_server_id("server-deleted:42"), 42)
        self.assertIsNone(parse_server_deleted_event_server_id("server-deleted:abc"))
        self.assertIsNone(parse_server_deleted_event_server_id(""))


class ContentTargetLabelTests(TestCase):
    def test_thread_label_retains_id_with_title(self):
        class _Thread:
            title = "Shared Title"

        class _Entry:
            thread_id = 11
            reply_id = None
            thread = _Thread()
            reply = None

        self.assertEqual(
            _content_target_label(_Entry(), include_titles=True),
            "Thread #11: Shared Title",
        )

    def test_reply_labels_retain_distinct_ids(self):
        class _Thread:
            title = "Shared Title"

        class _Reply:
            thread = _Thread()

        class _E1:
            thread_id = None
            reply_id = 22
            thread = None
            reply = _Reply()

        class _E2:
            thread_id = None
            reply_id = 23
            thread = None
            reply = _Reply()

        a = _content_target_label(_E1(), include_titles=True)
        b = _content_target_label(_E2(), include_titles=True)
        self.assertEqual(a, "Reply #22 in: Shared Title")
        self.assertEqual(b, "Reply #23 in: Shared Title")
        self.assertNotEqual(a, b)


class ServerDeletionTargetLabelTests(TestCase):
    def test_existing_server_uses_name(self):
        class _Server:
            pk = 5
            name = "Live Server"

        class _Entry:
            server = _Server()
            server_id = 5
            event_key = "server-deleted:5"

        self.assertEqual(_server_deletion_target_label(_Entry()), "Live Server")

    def test_deleted_server_recovers_id(self):
        class _Entry:
            server = None
            server_id = None
            event_key = "server-deleted:99"

        self.assertEqual(
            _server_deletion_target_label(_Entry()),
            "Server #99 (deleted)",
        )

    def test_malformed_key_unavailable(self):
        class _Entry:
            server = None
            server_id = None
            event_key = "not-valid"

        self.assertEqual(
            _server_deletion_target_label(_Entry()),
            "Server target unavailable",
        )


class AuditLogViewerAuthorizationTests(TestCase):
    def setUp(self):
        self.student = self._user("student@example.com", "Student User")
        self.officer = self._user("officer@example.com", "Officer User")
        self.president_a = self._user("pres-a@example.com", "President A")
        self.president_b = self._user("pres-b@example.com", "President B")
        self.admin = self._user("admin@example.com", "Platform Admin", staff=True)
        self.server_a = Server.objects.create(
            name="Server A",
            section="1A",
            slug="server-a",
            created_by=self.president_a,
        )
        self.server_b = Server.objects.create(
            name="Server B",
            section="1B",
            slug="server-b",
            created_by=self.president_b,
        )
        Membership.objects.create(
            user=self.student,
            server=self.server_a,
            role=MembershipRole.STUDENT,
            status=MembershipStatus.ACTIVE,
        )
        Membership.objects.create(
            user=self.officer,
            server=self.server_a,
            role=MembershipRole.OFFICER,
            status=MembershipStatus.ACTIVE,
        )
        Membership.objects.create(
            user=self.president_a,
            server=self.server_a,
            role=MembershipRole.PRESIDENT,
            status=MembershipStatus.ACTIVE,
        )
        Membership.objects.create(
            user=self.president_b,
            server=self.server_b,
            role=MembershipRole.PRESIDENT,
            status=MembershipStatus.ACTIVE,
        )
        self.server_url = reverse(
            "moderation:audit_log",
            args=(self.server_a.pk,),
        )
        self.global_url = reverse("moderation:admin_audit_log")

    def _user(self, email, full_name, *, staff=False):
        return User.objects.create_user(
            email=email,
            password="SecurePassword123!",
            full_name=full_name,
            is_email_verified=True,
            is_staff=staff,
        )

    def test_anonymous_redirected_to_login_for_server_and_global(self):
        for url in (self.server_url, self.global_url):
            response = self.client.get(url)
            self.assertEqual(response.status_code, 302)
            self.assertIn("/accounts/login/", response.url)

    def test_unverified_user_denied_server_audit(self):
        unverified = User.objects.create_user(
            email="unverified@example.com",
            password="SecurePassword123!",
            full_name="Unverified",
            is_email_verified=False,
        )
        other = Server.objects.create(
            name="Unverified Server",
            section="9Z",
            slug="unverified-server",
            created_by=unverified,
        )
        Membership.objects.create(
            user=unverified,
            server=other,
            role=MembershipRole.PRESIDENT,
            status=MembershipStatus.ACTIVE,
        )
        self.client.force_login(unverified)
        response = self.client.get(
            reverse("moderation:audit_log", args=(other.pk,))
        )
        self.assertEqual(response.status_code, 403)

    def test_student_and_officer_denied_server_audit(self):
        for user in (self.student, self.officer):
            self.client.force_login(user)
            response = self.client.get(self.server_url)
            self.assertEqual(response.status_code, 403)

    def test_president_cannot_access_other_server_audit(self):
        self.client.force_login(self.president_b)
        response = self.client.get(self.server_url)
        self.assertEqual(response.status_code, 403)

    def test_president_denied_global_admin_audit(self):
        self.client.force_login(self.president_a)
        response = self.client.get(self.global_url)
        self.assertEqual(response.status_code, 403)

    def test_admin_can_access_global_audit(self):
        self.client.force_login(self.admin)
        response = self.client.get(self.global_url)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Audit log")

    def test_revoked_staff_denied_global_audit(self):
        self.admin.is_staff = False
        self.admin.save(update_fields=["is_staff"])
        self.client.force_login(self.admin)
        response = self.client.get(self.global_url)
        self.assertEqual(response.status_code, 403)

    def test_president_can_access_own_server_audit(self):
        ModerationAuditLog.objects.create(
            server=self.server_a,
            actor=self.president_a,
            action=AuditAction.SERVER_DELETED,
            reason="Hide spam.",
            event_key=f"server-deleted-test:{self.server_a.pk}:{uuid4()}",
        )
        self.client.force_login(self.president_a)
        response = self.client.get(self.server_url)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Actor:")
        self.assertContains(response, "Hide spam.")
        self.assertNotContains(response, "Viewer:")

    def test_revoked_president_cannot_read_audit_after_role_change(self):
        ModerationAuditLog.objects.create(
            server=self.server_a,
            actor=self.officer,
            action=AuditAction.SERVER_DELETED,
            reason="Sensitive history.",
            event_key=f"server-deleted-authz:{self.server_a.pk}:{uuid4()}",
        )
        Membership.objects.filter(user=self.president_a, server=self.server_a).update(
            role=MembershipRole.STUDENT
        )
        Membership.objects.filter(user=self.officer, server=self.server_a).update(
            role=MembershipRole.PRESIDENT
        )
        self.client.force_login(self.president_a)
        response = self.client.get(self.server_url)
        self.assertEqual(response.status_code, 403)


class AuditLogViewerContentTests(TestCase):
    def setUp(self):
        self.admin = User.objects.create_user(
            email="admin@example.com",
            password="SecurePassword123!",
            full_name="Platform Admin",
            is_email_verified=True,
            is_staff=True,
        )
        self.president = User.objects.create_user(
            email="pres@example.com",
            password="SecurePassword123!",
            full_name="Class President",
            is_email_verified=True,
        )
        self.target_user = User.objects.create_user(
            email="target@example.com",
            password="SecurePassword123!",
            full_name="Target Account",
            is_email_verified=True,
        )
        self.recorded_actor = User.objects.create_user(
            email="actor@example.com",
            password="SecurePassword123!",
            full_name="Recorded Actor",
            is_email_verified=True,
        )
        self.anonymous_author = User.objects.create_user(
            email="anon-author@example.com",
            password="SecurePassword123!",
            full_name="Secret Anonymous Author",
            is_email_verified=True,
        )
        self.unreported_server = Server.objects.create(
            name="Unreported Server",
            section="3B",
            slug="unreported-server",
            created_by=self.president,
        )
        self.server = Server.objects.create(
            name="Audit Server",
            section="2A",
            slug="audit-server",
            created_by=self.president,
        )
        Membership.objects.create(
            user=self.president,
            server=self.server,
            role=MembershipRole.PRESIDENT,
            status=MembershipStatus.ACTIVE,
        )
        target_membership = Membership.objects.create(
            user=self.target_user,
            server=self.server,
            role=MembershipRole.STUDENT,
            status=MembershipStatus.ACTIVE,
        )
        self.channel = Channel.objects.create(
            server=self.server,
            name="Subject",
            slug="subject",
            subject_code="CS101",
            channel_type=ChannelType.SUBJECT,
        )
        MembershipSubject.objects.create(
            membership=target_membership,
            subject_code="CS101",
        )
        self.thread = Thread.objects.create(
            channel=self.channel,
            author=self.president,
            title="Sensitive title",
            body="Body",
        )
        Membership.objects.create(
            user=self.anonymous_author,
            server=self.server,
            role=MembershipRole.STUDENT,
            status=MembershipStatus.ACTIVE,
        )
        MembershipSubject.objects.create(
            membership=Membership.objects.get(user=self.anonymous_author, server=self.server),
            subject_code="CS101",
        )
        self.reply = Reply.objects.create(
            thread=self.thread,
            author=self.anonymous_author,
            body="Anonymous body",
            is_anonymous=True,
        )
        AbuseOfAuthorityReport.objects.create(
            server=self.server,
            reporter=self.president,
            description="Abuse on Audit Server.",
            submission_key=uuid4(),
        )
        self.report = ContentReport.objects.create(
            server=self.server,
            reporter=self.president,
            reply=self.reply,
            reason=ReportReason.SPAM,
            submission_key=uuid4(),
        )

    def test_global_feed_includes_pr98_and_moderation_events(self):
        now = timezone.now()
        ModerationAuditLog.objects.create(
            server=self.server,
            actor=self.president,
            reply=self.reply,
            report=self.report,
            action=AuditAction.AUTHORSHIP_VIEWED,
            reason="Need identity.",
            event_key=f"authorship-view:{uuid4()}",
            created_at=now,
        )
        ModerationAuditLog.objects.create(
            server=self.server,
            actor=self.president,
            reply=self.reply,
            report=self.report,
            action=AuditAction.HIDDEN,
            reason="Hide content.",
            event_key=f"moderation-report:hide:{uuid4()}",
            created_at=now - timedelta(seconds=1),
        )
        ModerationAuditLog.objects.create(
            server=self.server,
            actor=self.president,
            reply=self.reply,
            report=self.report,
            action=AuditAction.REMOVED,
            reason="Remove content.",
            event_key=f"moderation-report:remove:{uuid4()}",
            created_at=now - timedelta(seconds=2),
        )
        ModerationAuditLog.objects.create(
            server=None,
            actor=self.admin,
            action=AuditAction.ACCOUNT_DEACTIVATED,
            reason="Policy violation.",
            event_key=f"account-deactivated:{self.target_user.pk}:{uuid4()}",
            created_at=now - timedelta(seconds=3),
        )
        ModerationAuditLog.objects.create(
            server=None,
            actor=self.admin,
            action=AuditAction.ACCOUNT_RESTORED,
            reason="Appeal accepted.",
            event_key=f"account-restored:{self.target_user.pk}:{uuid4()}",
            created_at=now - timedelta(seconds=4),
        )
        ModerationAuditLog.objects.create(
            server=self.server,
            actor=self.admin,
            action=AuditAction.SERVER_DELETED,
            reason="End of term.",
            event_key=f"server-deleted:{self.server.pk}",
            created_at=now - timedelta(seconds=5),
        )

        self.client.force_login(self.admin)
        response = self.client.get(reverse("moderation:admin_audit_log"))
        self.assertEqual(response.status_code, 200)
        content = response.content.decode()
        self.assertIn("Authorship viewed", content)
        self.assertIn("Content hidden", content)
        self.assertIn("Content removed", content)
        self.assertIn("Account deactivated", content)
        self.assertIn("Account restored", content)
        self.assertIn("Server deleted", content)
        self.assertIn("Target Account", content)
        self.assertIn("Platform", content)
        # Global feed must not expose post titles or authorship identity wording
        self.assertNotIn("Sensitive title", content)
        self.assertNotIn("Anonymous body", content)
        self.assertNotIn("Secret Anonymous Author", content)

    def test_server_feed_shows_actor_not_viewer_and_handles_null_targets(self):
        ModerationAuditLog.objects.create(
            server=self.server,
            actor=self.recorded_actor,
            action=AuditAction.SERVER_DELETED,
            reason="Server closed.",
            event_key=f"server-deleted:{self.server.pk}",
        )
        self.client.force_login(self.president)
        response = self.client.get(
            reverse("moderation:audit_log", args=(self.server.pk,))
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Actor:")
        self.assertContains(response, "Recorded Actor")
        self.assertNotContains(response, "Viewer:")
        self.assertContains(response, "Server closed.")

    def test_account_action_with_server_fk_is_not_platform(self):
        """Account lifecycle actions with a non-null server are not platform events.

        They appear only when the associated server is independently reported.
        """
        ModerationAuditLog.objects.create(
            server=self.unreported_server,
            actor=self.admin,
            action=AuditAction.ACCOUNT_DEACTIVATED,
            reason="Account action on unreported server.",
            event_key=f"account-deactivated:{self.target_user.pk}:{uuid4()}",
        )
        ModerationAuditLog.objects.create(
            server=self.server,
            actor=self.admin,
            action=AuditAction.ACCOUNT_RESTORED,
            reason="Account action on reported server.",
            event_key=f"account-restored:{self.target_user.pk}:{uuid4()}",
        )
        ModerationAuditLog.objects.create(
            server=None,
            actor=self.admin,
            action=AuditAction.ACCOUNT_DEACTIVATED,
            reason="Genuine platform account event.",
            event_key=f"account-deactivated:{self.target_user.pk}:{uuid4()}",
        )

        self.client.force_login(self.admin)
        response = self.client.get(reverse("moderation:admin_audit_log"))
        content = response.content.decode()
        self.assertIn("Genuine platform account event.", content)
        self.assertIn("Account action on reported server.", content)
        self.assertNotIn("Account action on unreported server.", content)

    def test_admin_global_feed_hides_unreported_server_events(self):
        # Live FK on unreported server — must stay hidden
        ModerationAuditLog.objects.create(
            server=self.unreported_server,
            actor=self.admin,
            action=AuditAction.SERVER_DELETED,
            reason="Hidden unreported server event.",
            event_key=f"server-deleted-live-unrep:{self.unreported_server.pk}",
        )
        # Live FK on reported server — visible via server_id membership in reported set
        ModerationAuditLog.objects.create(
            server=self.server,
            actor=self.admin,
            action=AuditAction.SERVER_DELETED,
            reason="Visible reported server event.",
            event_key=f"server-deleted-live-rep:{self.server.pk}",
        )
        # Genuine platform event — always visible (action classification, not null FK)
        ModerationAuditLog.objects.create(
            server=None,
            actor=self.admin,
            action=AuditAction.ACCOUNT_DEACTIVATED,
            reason="Platform event always visible.",
            event_key=f"account-deactivated:{self.target_user.pk}:{uuid4()}",
        )
        # SET_NULL simulation: null FK + production event_key for reported server
        deleted_reported = ModerationAuditLog.objects.create(
            server=self.server,
            actor=self.admin,
            action=AuditAction.SERVER_DELETED,
            reason="Deleted reported server event.",
            event_key=f"server-deleted-tmp-rep:{self.server.pk}",
        )
        ModerationAuditLog.objects.filter(pk=deleted_reported.pk).update(
            server=None,
            event_key=f"server-deleted:{self.server.pk}",
        )
        # SET_NULL simulation for unreported server
        deleted_unreported = ModerationAuditLog.objects.create(
            server=self.unreported_server,
            actor=self.admin,
            action=AuditAction.SERVER_DELETED,
            reason="Deleted unreported server event.",
            event_key=f"server-deleted-tmp-unrep:{self.unreported_server.pk}",
        )
        ModerationAuditLog.objects.filter(pk=deleted_unreported.pk).update(
            server=None,
            event_key=f"server-deleted:{self.unreported_server.pk}",
        )
        # Malformed identity — fail closed (not a platform action)
        ModerationAuditLog.objects.create(
            server=None,
            actor=self.admin,
            action=AuditAction.SERVER_DELETED,
            reason="Malformed deleted-server identity.",
            event_key=f"server-deleted-bad:{uuid4()}",
        )

        self.client.force_login(self.admin)
        response = self.client.get(reverse("moderation:admin_audit_log"))
        content = response.content.decode()
        self.assertIn("Visible reported server event.", content)
        self.assertIn("Platform event always visible.", content)
        self.assertIn("Deleted reported server event.", content)
        self.assertNotIn("Hidden unreported server event.", content)
        self.assertNotIn("Deleted unreported server event.", content)
        self.assertNotIn("Malformed deleted-server identity.", content)

    def test_deleted_account_fallback_label(self):
        missing_id = 999999
        entry = ModerationAuditLog.objects.create(
            server=None,
            actor=self.admin,
            action=AuditAction.ACCOUNT_DEACTIVATED,
            reason="Removed account.",
            event_key=f"account-deactivated:{missing_id}:{uuid4()}",
        )
        rows = build_audit_display_rows([entry], global_feed=True, include_titles=False)
        self.assertEqual(rows[0].target_label, "Account no longer available")

    def test_ordering_newest_first_with_pk_tiebreak(self):
        base = timezone.now()
        older = ModerationAuditLog.objects.create(
            server=self.server,
            actor=self.president,
            reply=self.reply,
            report=self.report,
            action=AuditAction.HIDDEN,
            reason="Older",
            event_key=f"order-older:{uuid4()}",
        )
        ModerationAuditLog.objects.filter(pk=older.pk).update(created_at=base)
        newer_low = ModerationAuditLog.objects.create(
            server=self.server,
            actor=self.president,
            reply=self.reply,
            report=self.report,
            action=AuditAction.HIDDEN,
            reason="Newer low pk",
            event_key=f"order-new-low:{uuid4()}",
        )
        newer_high = ModerationAuditLog.objects.create(
            server=self.server,
            actor=self.president,
            reply=self.reply,
            report=self.report,
            action=AuditAction.HIDDEN,
            reason="Newer high pk",
            event_key=f"order-new-high:{uuid4()}",
        )
        ModerationAuditLog.objects.filter(
            pk__in=(newer_low.pk, newer_high.pk)
        ).update(created_at=base + timedelta(seconds=10))

        self.client.force_login(self.president)
        response = self.client.get(
            reverse("moderation:audit_log", args=(self.server.pk,))
        )
        body = response.content.decode()
        self.assertLess(body.index("Newer high pk"), body.index("Newer low pk"))
        self.assertLess(body.index("Newer low pk"), body.index("Older"))

    def test_invalid_page_and_action_are_safe(self):
        ModerationAuditLog.objects.create(
            server=self.server,
            actor=self.recorded_actor,
            action=AuditAction.SERVER_DELETED,
            reason="Seeded visible event.",
            event_key=f"server-deleted-seed:{self.server.pk}:{uuid4()}",
        )
        ModerationAuditLog.objects.create(
            server=None,
            actor=self.admin,
            action=AuditAction.ACCOUNT_DEACTIVATED,
            reason="Seeded platform event.",
            event_key=f"account-deactivated:{self.target_user.pk}:{uuid4()}",
        )
        self.client.force_login(self.president)
        response = self.client.get(
            reverse("moderation:audit_log", args=(self.server.pk,)),
            {"page": "not-a-number", "action": "not-a-real-action"},
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Seeded visible event.")

        self.client.force_login(self.admin)
        response = self.client.get(
            reverse("moderation:admin_audit_log"),
            {"page": "9999", "action": "%%%"},
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Seeded platform event.")

    def test_query_count_does_not_scale_with_page_size(self):
        from django.db import connection
        from django.test.utils import CaptureQueriesContext

        def seed(n):
            ModerationAuditLog.objects.filter(
                action=AuditAction.ACCOUNT_DEACTIVATED,
                server__isnull=True,
            ).delete()
            for i in range(n):
                ModerationAuditLog.objects.create(
                    server=None,
                    actor=self.admin,
                    action=AuditAction.ACCOUNT_DEACTIVATED,
                    reason=f"Reason {i}",
                    event_key=f"account-deactivated:{self.target_user.pk}:{uuid4()}",
                )

        self.client.force_login(self.admin)
        seed(1)
        self.client.get(reverse("moderation:admin_audit_log"))

        seed(1)
        with CaptureQueriesContext(connection) as small_ctx:
            r1 = self.client.get(reverse("moderation:admin_audit_log"))
        self.assertEqual(r1.status_code, 200)

        seed(12)
        with CaptureQueriesContext(connection) as large_ctx:
            r2 = self.client.get(reverse("moderation:admin_audit_log"))
        self.assertEqual(r2.status_code, 200)
        self.assertLessEqual(
            len(large_ctx) - len(small_ctx),
            3,
            f"Query count grew too much: small={len(small_ctx)} large={len(large_ctx)}",
        )

    def test_read_only_methods_rejected(self):
        self.client.force_login(self.admin)
        url = reverse("moderation:admin_audit_log")
        for method in ("post", "put", "delete"):
            response = getattr(self.client, method)(url)
            self.assertEqual(response.status_code, 405)

        self.client.force_login(self.president)
        server_url = reverse("moderation:audit_log", args=(self.server.pk,))
        for method in ("post", "put", "delete"):
            response = getattr(self.client, method)(server_url)
            self.assertEqual(response.status_code, 405)

    def test_audit_model_admin_is_read_only(self):
        """PR #99 registered ModerationAuditLog for staff inspection; keep it read-only."""
        from django.contrib import admin
        from django.contrib.auth.models import AnonymousUser
        from django.test import RequestFactory

        self.assertIn(ModerationAuditLog, admin.site._registry)
        model_admin = admin.site._registry[ModerationAuditLog]
        factory = RequestFactory()
        request = factory.get("/admin/")
        request.user = self.admin
        self.assertFalse(model_admin.has_add_permission(request))
        self.assertFalse(model_admin.has_change_permission(request))
        self.assertFalse(model_admin.has_delete_permission(request))
        request.user = AnonymousUser()
        self.assertFalse(model_admin.has_view_permission(request))
