
from unittest.mock import patch
from urllib.parse import parse_qs, urlparse
from uuid import uuid4

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from apps.announcements.models import Announcement, AnnouncementTag
from apps.channels.models import Channel, ChannelType
from apps.discussions.models import Reply, Thread
from apps.moderation.models import (
    AuditAction,
    ContentReport,
    ModerationAuditLog,
    ReportReason,
)
from apps.servers.models import (
    Membership,
    MembershipRole,
    MembershipStatus,
    Server,
)


User = get_user_model()


class SubjectChannelViewTests(TestCase):
    def setUp(self):
        self.officer = User.objects.create_user(
            email="officer@example.com",
            password="StrongPass123",
            full_name="Test Officer",
            is_email_verified=True,
        )
        self.student = User.objects.create_user(
            email="student@example.com",
            password="StrongPass123",
            full_name="Test Student",
            is_email_verified=True,
        )
        self.president = User.objects.create_user(
            email="president@example.com",
            password="StrongPass123",
            full_name="Test President",
            is_email_verified=True,
        )

        self.server = Server.objects.create(
            name="Class A",
            slug="class-a",
        )

        self.officer_membership = Membership.objects.create(
            user=self.officer,
            server=self.server,
            role=MembershipRole.OFFICER,
            status=MembershipStatus.ACTIVE,
        )
        Membership.objects.create(
            user=self.student,
            server=self.server,
            role=MembershipRole.STUDENT,
            status=MembershipStatus.ACTIVE,
        )
        Membership.objects.create(
            user=self.president,
            server=self.server,
            role=MembershipRole.PRESIDENT,
            status=MembershipStatus.ACTIVE,
        )

        self.channel = Channel.objects.create(
            server=self.server,
            name="Computer Science",
            slug="CS101",
            subject_code="CS101",
            channel_type=ChannelType.SUBJECT,
            professor_name="Professor Test",
            professor_email="professor@example.com",
            office_hours="Monday, 1 PM - 3 PM",
        )

    def test_officer_can_create_subject_channel(self):
        self.client.force_login(self.officer)

        response = self.client.post(
            reverse(
                "channels:create_subject",
                args=[self.server.pk],
            ),
            {
                "subject_code": "MATH201",
                "name": "Mathematics",
                "professor_name": "Professor Math",
                "professor_email": "math@example.com",
                "office_hours": "Tuesday, 1 PM - 3 PM",
            },
        )

        self.assertEqual(response.status_code, 302)
        self.assertTrue(
            Channel.objects.filter(
                server=self.server,
                slug="MATH201",
                channel_type=ChannelType.SUBJECT,
            ).exists()
        )

    def test_officer_can_create_channel_with_long_normalized_subject_code(self):
        self.client.force_login(self.officer)

        response = self.client.post(
            reverse(
                "channels:create_subject",
                args=[self.server.pk],
            ),
            {
                "subject_code": " " * 65 + "MATH201",
                "name": "Mathematics",
                "professor_name": "Professor Math",
                "professor_email": "math@example.com",
                "office_hours": "Tuesday, 1 PM - 3 PM",
            },
        )

        self.assertEqual(response.status_code, 302)
        channel = Channel.objects.get(
            server=self.server,
            slug="MATH201",
            channel_type=ChannelType.SUBJECT,
        )
        self.assertEqual(channel.slug, "MATH201")

    def test_student_cannot_create_subject_channel(self):
        self.client.force_login(self.student)

        response = self.client.post(
            reverse(
                "channels:create_subject",
                args=[self.server.pk],
            ),
            {
                "subject_code": "MATH201",
                "name": "Mathematics",
            },
        )

        self.assertEqual(response.status_code, 404)
        self.assertFalse(
            Channel.objects.filter(slug="MATH201").exists()
        )

    def test_demoted_officer_cannot_create_subject_channel(self):
        self.client.force_login(self.officer)

        def revoke_officer_after_initial_check(user, server):
            self.officer_membership.role = MembershipRole.STUDENT
            self.officer_membership.save(update_fields=["role"])
            return True

        with patch(
            "apps.channels.views.can_view_server_member_list",
            side_effect=revoke_officer_after_initial_check,
        ):
            response = self.client.post(
                reverse(
                    "channels:create_subject",
                    args=[self.server.pk],
                ),
                {
                    "subject_code": "MATH201",
                    "name": "Mathematics",
                    "professor_name": "",
                    "professor_email": "",
                    "office_hours": "",
                },
            )

        self.assertEqual(response.status_code, 404)
        self.officer_membership.refresh_from_db()
        self.assertEqual(self.officer_membership.role, MembershipRole.STUDENT)
        self.assertFalse(
            Channel.objects.filter(
                server=self.server,
                slug="MATH201",
                channel_type=ChannelType.SUBJECT,
            ).exists()
        )

    def test_duplicate_subject_code_is_rejected(self):
        self.client.force_login(self.officer)

        response = self.client.post(
            reverse(
                "channels:create_subject",
                args=[self.server.pk],
            ),
            {
                "subject_code": "CS101",
                "name": "Duplicate Computer Science",
                "professor_name": "",
                "professor_email": "",
                "office_hours": "",
            },
        )

        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.context["form"].has_error("subject_code"))
        self.assertEqual(
            Channel.objects.filter(
                server=self.server,
                slug="CS101",
            ).count(),
            1,
        )

    def test_officer_can_edit_subject_channel(self):
        self.client.force_login(self.officer)

        edit_url = reverse(
            "channels:edit_subject",
            args=[self.server.pk, self.channel.pk],
        )
        detail_response = self.client.get(
            reverse(
                "channels:subject",
                args=[self.server.pk, self.channel.pk],
            )
        )
        self.assertEqual(detail_response.status_code, 200)

        response = self.client.post(
            edit_url,
            {
                "edit_version": self.channel.edit_version,
                "name": "Updated Computer Science",
                "professor_name": "New Professor",
                "professor_email": "newprofessor@example.com",
                "office_hours": "Wednesday, 2 PM - 4 PM",
            },
            follow=True,
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.redirect_chain[-1][0],
            reverse(
                "channels:subject",
                args=[self.server.pk, self.channel.pk],
            ),
        )
        self.assertContains(response, "<h1>Updated Computer Science</h1>")

        self.channel.refresh_from_db()
        self.assertEqual(
            self.channel.name,
            "Updated Computer Science",
        )
        self.assertEqual(
            self.channel.professor_name,
            "New Professor",
        )
        self.assertEqual(self.channel.edit_version, 2)

    def test_edit_form_contains_current_edit_version(self):
        self.client.force_login(self.officer)

        response = self.client.get(
            reverse(
                "channels:edit_subject",
                args=[self.server.pk, self.channel.pk],
            )
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(
            response,
            f'name="edit_version" value="{self.channel.edit_version}"',
        )

    def test_stale_edit_is_rejected_without_overwriting_newer_values(self):
        self.client.force_login(self.officer)

        edit_url = reverse(
            "channels:edit_subject",
            args=[self.server.pk, self.channel.pk],
        )
        first_form = self.client.get(edit_url)
        second_form = self.client.get(edit_url)
        original_version = self.channel.edit_version

        self.assertContains(
            first_form,
            f'name="edit_version" value="{original_version}"',
        )
        self.assertContains(
            second_form,
            f'name="edit_version" value="{original_version}"',
        )

        first_response = self.client.post(
            edit_url,
            {
                "edit_version": original_version,
                "name": "First Update",
                "professor_name": "First Professor",
                "professor_email": "first@example.com",
                "office_hours": "Tuesday, 10 AM - 12 PM",
            },
        )
        self.assertEqual(first_response.status_code, 302)

        stale_response = self.client.post(
            edit_url,
            {
                "edit_version": original_version,
                "name": "Stale Update",
                "professor_name": "Stale Professor",
                "professor_email": "stale@example.com",
                "office_hours": "Friday, 2 PM - 4 PM",
            },
        )

        self.assertEqual(stale_response.status_code, 200)
        self.assertContains(
            stale_response,
            "Another officer has updated this channel. Reload this page "
            "before saving your changes.",
        )
        self.channel.refresh_from_db()
        self.assertEqual(self.channel.name, "First Update")
        self.assertEqual(self.channel.professor_name, "First Professor")
        self.assertEqual(self.channel.professor_email, "first@example.com")
        self.assertEqual(
            self.channel.office_hours,
            "Tuesday, 10 AM - 12 PM",
        )
        self.assertEqual(self.channel.edit_version, original_version + 1)

    def test_demoted_officer_cannot_edit_subject_channel(self):
        self.client.force_login(self.officer)

        def revoke_officer_after_initial_check(user, server):
            self.officer_membership.role = MembershipRole.STUDENT
            self.officer_membership.save(update_fields=["role"])
            return True

        with patch(
            "apps.channels.views.can_view_server_member_list",
            side_effect=revoke_officer_after_initial_check,
        ):
            response = self.client.post(
                reverse(
                    "channels:edit_subject",
                    args=[self.server.pk, self.channel.pk],
                ),
                {
                    "edit_version": self.channel.edit_version,
                    "name": "Unauthorized Update",
                    "professor_name": "Unauthorized Professor",
                    "professor_email": "unauthorized@example.com",
                    "office_hours": "Friday, 1 PM - 3 PM",
                },
            )

        self.assertEqual(response.status_code, 404)
        self.officer_membership.refresh_from_db()
        self.assertEqual(self.officer_membership.role, MembershipRole.STUDENT)
        self.channel.refresh_from_db()
        self.assertEqual(self.channel.name, "Computer Science")
        self.assertEqual(self.channel.professor_name, "Professor Test")
        self.assertEqual(
            self.channel.professor_email,
            "professor@example.com",
        )
        self.assertEqual(
            self.channel.office_hours,
            "Monday, 1 PM - 3 PM",
        )

    def test_president_can_edit_subject_channel_without_subject_access(self):
        self.client.force_login(self.president)

        response = self.client.post(
            reverse(
                "channels:edit_subject",
                args=[self.server.pk, self.channel.pk],
            ),
            {
                "edit_version": self.channel.edit_version,
                "name": "President Updated Computer Science",
                "professor_name": "President's Professor",
                "professor_email": "president.professor@example.com",
                "office_hours": "Thursday, 2 PM - 4 PM",
            },
            follow=True,
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.redirect_chain[-1][0],
            reverse(
                "channels:subject",
                args=[self.server.pk, self.channel.pk],
            ),
        )
        self.assertContains(response, "<h1>President Updated Computer Science</h1>")

        self.channel.refresh_from_db()
        self.assertEqual(self.channel.name, "President Updated Computer Science")

    def test_student_cannot_edit_subject_channel(self):
        self.client.force_login(self.student)

        response = self.client.post(
            reverse(
                "channels:edit_subject",
                args=[self.server.pk, self.channel.pk],
            ),
            {
                "name": "Unauthorized Update",
                "professor_name": "",
                "professor_email": "",
                "office_hours": "",
            },
        )

        self.assertEqual(response.status_code, 404)

        self.channel.refresh_from_db()
        self.assertEqual(self.channel.name, "Computer Science")

    def test_student_without_approved_subject_cannot_access_subject_channel(self):
        self.client.force_login(self.student)

        response = self.client.get(
            reverse(
                "channels:subject",
                args=[self.server.pk, self.channel.pk],
            )
        )

        self.assertEqual(response.status_code, 404)

    def test_discussion_pagination_preserves_announcement_page_and_cursor(self):
        announcements = [
            Announcement.objects.create(
                subject_channel=self.channel,
                author=self.officer,
                title=f"Subject notice {index:02}",
                body="Announcement body.",
                tag=AnnouncementTag.GENERAL,
                class_status="",
                event_date="2026-12-10",
                event_time="09:30",
            )
            for index in range(21)
        ]
        fixed_time = timezone.now()
        Announcement.objects.filter(
            pk__in=[announcement.pk for announcement in announcements],
        ).update(created_at=fixed_time)
        Thread.objects.bulk_create(
            [
                Thread(
                    channel=self.channel,
                    author=self.officer,
                    title=f"Discussion {index:02}",
                    body="Discussion body.",
                )
                for index in range(21)
            ]
        )
        self.client.force_login(self.officer)

        first_page = self.client.get(
            reverse("channels:subject", args=[self.server.pk, self.channel.pk])
        )
        self.assertEqual(first_page.status_code, 200)
        first_discussion_query = parse_qs(
            urlparse(first_page.context["pagination"]["next_url"]).query
        )
        self.assertNotIn("announcement_page", first_discussion_query)
        self.assertNotIn("announcement_cursor", first_discussion_query)
        announcement_page_two = self.client.get(
            reverse("channels:subject", args=[self.server.pk, self.channel.pk])
            + first_page.context["announcement_pagination"]["next_url"]
        )
        self.assertEqual(announcement_page_two.status_code, 200)
        expected_announcement_ids = [
            announcement.pk
            for announcement in announcement_page_two.context[
                "announcement_page"
            ].object_list
        ]
        discussion_next_url = announcement_page_two.context[
            "pagination"
        ]["next_url"]
        query = parse_qs(urlparse(discussion_next_url).query)

        self.assertEqual(query["page"], ["2"])
        self.assertEqual(
            query["snapshot"],
            [announcement_page_two.context["pagination"]["snapshot"]],
        )
        self.assertEqual(query["announcement_page"], ["2"])
        self.assertTrue(query["announcement_cursor"][0])

        followed_discussion_page = self.client.get(
            reverse("channels:subject", args=[self.server.pk, self.channel.pk])
            + discussion_next_url
        )

        self.assertEqual(followed_discussion_page.status_code, 200)
        self.assertEqual(
            followed_discussion_page.context["pagination"]["number"],
            2,
        )
        self.assertEqual(
            followed_discussion_page.context["announcement_page"].number,
            2,
        )
        self.assertEqual(
            [
                announcement.pk
                for announcement in followed_discussion_page.context[
                    "announcement_page"
                ].object_list
            ],
            expected_announcement_ids,
        )

    def test_invalid_announcement_page_remains_rejected(self):
        self.client.force_login(self.officer)

        response = self.client.get(
            reverse("channels:subject", args=[self.server.pk, self.channel.pk]),
            {"announcement_page": "invalid"},
        )

        self.assertEqual(response.status_code, 404)

    def test_cannot_edit_subject_channel_from_another_server(self):
        other_server = Server.objects.create(
            name="Class B",
            slug="class-b",
        )
        other_channel = Channel.objects.create(
            server=other_server,
            name="Physics",
            slug="PHY101",
            subject_code="PHY101",
            channel_type=ChannelType.SUBJECT,
        )

        self.client.force_login(self.officer)

        response = self.client.post(
            reverse(
                "channels:edit_subject",
                args=[self.server.pk, other_channel.pk],
            ),
            {
                "name": "Unauthorized Physics Update",
                "professor_name": "",
                "professor_email": "",
                "office_hours": "",
            },
        )

        self.assertEqual(response.status_code, 404)

        other_channel.refresh_from_db()
        self.assertEqual(other_channel.name, "Physics")


class ForumChannelViewTests(TestCase):
    def setUp(self):
        self.officer = User.objects.create_user(
            email="forum-officer@example.com",
            password="StrongPass123",
            full_name="Forum Officer",
            is_email_verified=True,
        )
        self.president = User.objects.create_user(
            email="forum-president@example.com",
            password="StrongPass123",
            full_name="Forum President",
            is_email_verified=True,
        )
        self.student = User.objects.create_user(
            email="forum-student@example.com",
            password="StrongPass123",
            full_name="Forum Student",
            is_email_verified=True,
        )
        self.server = Server.objects.create(
            name="Forum Class",
            slug="forum-class",
        )
        self.officer_membership = Membership.objects.create(
            user=self.officer,
            server=self.server,
            role=MembershipRole.OFFICER,
            status=MembershipStatus.ACTIVE,
        )
        Membership.objects.create(
            user=self.president,
            server=self.server,
            role=MembershipRole.PRESIDENT,
            status=MembershipStatus.ACTIVE,
        )
        Membership.objects.create(
            user=self.student,
            server=self.server,
            role=MembershipRole.STUDENT,
            status=MembershipStatus.ACTIVE,
        )

    def create_forum_channel(self):
        return Channel.objects.create(
            server=self.server,
            name="General Discussion",
            slug="general-discussion",
            channel_type=ChannelType.FORUM,
        )

    def test_officer_can_create_forum_channel(self):
        self.client.force_login(self.officer)

        response = self.client.post(
            reverse("channels:create_forum", args=[self.server.pk]),
            {
                "name": "Study Hall",
                "slug": "Study-Hall",
            },
        )

        self.assertEqual(response.status_code, 302)
        channel = Channel.objects.get(
            server=self.server,
            channel_type=ChannelType.FORUM,
        )
        self.assertEqual(channel.name, "Study Hall")
        self.assertEqual(channel.slug, "study-hall")

    def test_president_can_edit_forum_channel(self):
        channel = self.create_forum_channel()
        self.client.force_login(self.president)

        response = self.client.post(
            reverse(
                "channels:edit_forum",
                args=[self.server.pk, channel.pk],
            ),
            {
                "edit_version": channel.edit_version,
                "name": "General Q&A",
                "slug": "general-q-and-a",
            },
        )

        self.assertEqual(response.status_code, 302)
        channel.refresh_from_db()
        self.assertEqual(channel.name, "General Q&A")
        self.assertEqual(channel.slug, "general-q-and-a")

    def test_officer_can_archive_forum_channel_and_preserve_history(self):
        channel = self.create_forum_channel()
        thread = Thread.objects.create(
            channel=channel,
            author=self.officer,
            title="Retained forum thread",
            body="Retained thread body.",
        )
        reply = Reply.objects.create(
            thread=thread,
            author=self.officer,
            body="Retained reply body.",
        )
        report = ContentReport.objects.create(
            server=self.server,
            reporter=self.officer,
            thread=thread,
            reason=ReportReason.SPAM,
            description="Retained report.",
        )
        audit = ModerationAuditLog.objects.create(
            server=self.server,
            actor=self.officer,
            thread=thread,
            report=report,
            action=AuditAction.REMOVED,
            reason="Retained moderation decision.",
            event_key=f"forum-archive-test:{uuid4()}",
        )
        self.client.force_login(self.officer)

        response = self.client.post(
            reverse(
                "channels:delete_forum",
                args=[self.server.pk, channel.pk],
            )
        )

        self.assertEqual(response.status_code, 302)
        channel.refresh_from_db()
        self.assertTrue(channel.is_archived)
        self.assertTrue(Thread.objects.filter(pk=thread.pk).exists())
        self.assertTrue(Reply.objects.filter(pk=reply.pk).exists())
        self.assertTrue(ContentReport.objects.filter(pk=report.pk).exists())
        self.assertTrue(ModerationAuditLog.objects.filter(pk=audit.pk).exists())

        manage_response = self.client.get(
            reverse("channels:manage_forums", args=[self.server.pk])
        )
        self.assertNotContains(manage_response, channel.name)

        dashboard_response = self.client.get(reverse("accounts:dashboard"))
        self.assertNotContains(
            dashboard_response,
            reverse("channels:forum", args=[self.server.pk, channel.pk]),
        )

        create_thread_response = self.client.post(
            reverse(
                "channels:create_forum_thread",
                args=[self.server.pk, channel.pk],
            ),
            {
                "title": "Archived channel thread",
                "body": "This must not be created.",
            },
        )
        reply_response = self.client.post(
            reverse("discussions:thread_detail", args=[thread.pk]),
            {
                "submission_key": str(uuid4()),
                "body": "This reply must not be created.",
            },
        )

        self.assertEqual(create_thread_response.status_code, 404)
        self.assertEqual(reply_response.status_code, 404)
        self.assertFalse(
            Thread.objects.filter(title="Archived channel thread").exists()
        )
        self.assertFalse(
            Reply.objects.filter(body="This reply must not be created.").exists()
        )

    def test_forum_channel_supports_thread_creation(self):
        channel = self.create_forum_channel()
        self.client.force_login(self.officer)

        response = self.client.post(
            reverse(
                "channels:create_forum_thread",
                args=[self.server.pk, channel.pk],
            ),
            {
                "title": "Forum question",
                "body": "A generic forum discussion.",
            },
        )

        self.assertRedirects(
            response,
            reverse(
                "channels:forum",
                args=[self.server.pk, channel.pk],
            ),
        )
        self.assertTrue(
            Thread.objects.filter(
                channel=channel,
                title="Forum question",
            ).exists()
        )

    def test_student_cannot_create_edit_or_delete_forum_channel(self):
        channel = self.create_forum_channel()
        self.client.force_login(self.student)

        create_response = self.client.post(
            reverse("channels:create_forum", args=[self.server.pk]),
            {"name": "Student Channel", "slug": "student-channel"},
        )
        edit_response = self.client.post(
            reverse(
                "channels:edit_forum",
                args=[self.server.pk, channel.pk],
            ),
            {
                "edit_version": channel.edit_version,
                "name": "Unauthorized Edit",
                "slug": "unauthorized-edit",
            },
        )
        delete_response = self.client.post(
            reverse(
                "channels:delete_forum",
                args=[self.server.pk, channel.pk],
            )
        )

        self.assertEqual(create_response.status_code, 404)
        self.assertEqual(edit_response.status_code, 404)
        self.assertEqual(delete_response.status_code, 404)
        self.assertTrue(Channel.objects.filter(pk=channel.pk).exists())

    def test_demoted_officer_cannot_manage_forum_channel(self):
        channel = self.create_forum_channel()
        self.officer_membership.role = MembershipRole.STUDENT
        self.officer_membership.save(update_fields=["role"])
        self.client.force_login(self.officer)

        response = self.client.post(
            reverse(
                "channels:edit_forum",
                args=[self.server.pk, channel.pk],
            ),
            {
                "edit_version": channel.edit_version,
                "name": "Demoted Officer Edit",
                "slug": "demoted-officer-edit",
            },
        )

        self.assertEqual(response.status_code, 404)
        channel.refresh_from_db()
        self.assertEqual(channel.name, "General Discussion")

    def test_archiving_forum_does_not_affect_subject_channel(self):
        forum = self.create_forum_channel()
        subject = Channel.objects.create(
            server=self.server,
            name="Computer Science",
            slug="CS101",
            subject_code="CS101",
            channel_type=ChannelType.SUBJECT,
        )
        self.client.force_login(self.officer)

        response = self.client.post(
            reverse(
                "channels:delete_forum",
                args=[self.server.pk, forum.pk],
            )
        )

        self.assertEqual(response.status_code, 302)
        subject.refresh_from_db()
        self.assertFalse(subject.is_archived)
        subject_response = self.client.get(
            reverse(
                "channels:subject",
                args=[self.server.pk, subject.pk],
            )
        )
        self.assertEqual(subject_response.status_code, 200)

    def test_cross_server_membership_does_not_grant_management(self):
        other_server = Server.objects.create(
            name="Other Forum Class",
            slug="other-forum-class",
        )
        self.client.force_login(self.officer)

        response = self.client.post(
            reverse("channels:create_forum", args=[other_server.pk]),
            {"name": "Cross Server", "slug": "cross-server"},
        )

        self.assertEqual(response.status_code, 404)
        self.assertFalse(
            Channel.objects.filter(
                server=other_server,
                channel_type=ChannelType.FORUM,
            ).exists()
        )

    def test_system_channel_cannot_be_managed_as_forum_channel(self):
        rules = Channel.objects.create(
            server=self.server,
            name="Rules",
            slug="rules",
            channel_type=ChannelType.RULES,
        )
        self.client.force_login(self.officer)

        edit_response = self.client.post(
            reverse(
                "channels:edit_forum",
                args=[self.server.pk, rules.pk],
            ),
            {
                "edit_version": rules.edit_version,
                "name": "Changed Rules",
                "slug": "changed-rules",
            },
        )
        delete_response = self.client.post(
            reverse(
                "channels:delete_forum",
                args=[self.server.pk, rules.pk],
            )
        )

        self.assertEqual(edit_response.status_code, 404)
        self.assertEqual(delete_response.status_code, 404)
        rules.refresh_from_db()
        self.assertEqual(rules.name, "Rules")
