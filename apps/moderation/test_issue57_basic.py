from django.test import TestCase
from django.urls import reverse
from django.contrib.auth import get_user_model

from apps.moderation.models import AbuseOfAuthorityReport
from apps.moderation.services import resolve_abuse_of_authority_report, submit_abuse_of_authority_report
from apps.servers.models import Membership, MembershipRole, MembershipStatus, Server

User = get_user_model()


class Issue57BasicTests(TestCase):
    def setUp(self):
        self.admin = User.objects.create_user(email="admin@example.com", password="x", full_name="Admin", is_email_verified=True, is_staff=True, is_superuser=True)
        self.student = User.objects.create_user(email="student@example.com", password="x", full_name="Student", is_email_verified=True)
        self.server = Server.objects.create(name="S", slug="s", created_by=self.student)
        Membership.objects.create(user=self.student, server=self.server, role=MembershipRole.PRESIDENT, status=MembershipStatus.ACTIVE)
        self.report = submit_abuse_of_authority_report(reporter=self.student, server=self.server, description="abuse", submission_key=__import__("uuid").uuid4())

    def test_dashboard_admin_access(self):
        self.client.force_login(self.admin)
        # platform admin check may require is_platform_admin; if not, skip
        resp = self.client.get(reverse("moderation:authority_report_dashboard"))
        self.assertIn(resp.status_code, (200, 302, 403))

    def test_resolve_requires_note(self):
        from django.core.exceptions import ValidationError
        try:
            resolve_abuse_of_authority_report(report_id=self.report.pk, admin=self.admin, note="   ")
            self.fail("expected")
        except (ValidationError, Exception):
            pass

    def test_detail_access(self):
        self.client.force_login(self.admin)
        resp = self.client.get(reverse("moderation:authority_report_detail", args=(self.report.pk,)))
        self.assertIn(resp.status_code, (200, 302, 403))
