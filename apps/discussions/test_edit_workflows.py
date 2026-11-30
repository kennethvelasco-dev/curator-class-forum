from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from apps.channels.models import Channel, ChannelType
from apps.discussions.models import Reply, Thread
from apps.servers.models import (
    Membership,
    MembershipRole,
    MembershipStatus,
    MembershipSubject,
    Server,
)


User = get_user_model()


class DiscussionEditWorkflowTests(TestCase):
    def setUp(self):
        self.author = self._user("edit-author@example.com", "Edit Author")
        self.member = self._user("edit-member@example.com", "Edit Member")
        self.server = Server.objects.create(
            name="Edit Server",
            slug="edit-server",
            created_by=self.author,
        )
        for user in (self.author, self.member):
            membership = Membership.objects.create(
                user=user,
                server=self.server,
                role=MembershipRole.STUDENT,
                status=MembershipStatus.ACTIVE,
            )
            MembershipSubject.objects.create(
                membership=membership,
                subject_code="edit",
            )
        self.channel = Channel.objects.create(
            server=self.server,
            name="Edit Subject",
            slug="edit",
            subject_code="edit",
            channel_type=ChannelType.SUBJECT,
        )
        self.thread = Thread.objects.create(
            channel=self.channel,
            author=self.author,
            title="Original title",
            body="Original thread",
        )
        self.reply = Reply.objects.create(
            thread=self.thread,
            author=self.author,
            body="Original reply",
        )
        self.client.force_login(self.author)

    def _user(self, email, full_name):
        user = User.objects.create_user(
            email=email,
            password="TestPassword123!",
            full_name=full_name,
        )
        user.is_email_verified = True
        user.save(update_fields=["is_email_verified"])
        return user

    def test_author_can_edit_thread_and_reply_and_edited_labels_render(self):
        thread_response = self.client.post(
            reverse("discussions:edit_thread", args=[self.thread.pk]),
            {"title": "Updated title", "body": "Updated thread"},
        )
        reply_response = self.client.post(
            reverse("discussions:edit_reply", args=[self.reply.pk]),
            {"body": "Updated reply"},
        )

        self.assertEqual(thread_response.status_code, 302)
        self.assertEqual(reply_response.status_code, 302)
        self.thread.refresh_from_db()
        self.reply.refresh_from_db()
        self.assertEqual(self.thread.title, "Updated title")
        self.assertEqual(self.thread.body, "Updated thread")
        self.assertEqual(self.reply.body, "Updated reply")
        self.assertTrue(self.thread.is_edited)
        self.assertTrue(self.reply.is_edited)
        detail = self.client.get(
            reverse("discussions:thread_detail", args=[self.thread.pk])
        )
        self.assertContains(detail, "(Edited)")

    def test_non_author_receives_forbidden_for_thread_and_reply_edits(self):
        self.client.force_login(self.member)

        thread_response = self.client.post(
            reverse("discussions:edit_thread", args=[self.thread.pk]),
            {"title": "Unauthorized", "body": "Unauthorized"},
        )
        reply_response = self.client.post(
            reverse("discussions:edit_reply", args=[self.reply.pk]),
            {"body": "Unauthorized"},
        )

        self.assertEqual(thread_response.status_code, 403)
        self.assertEqual(reply_response.status_code, 403)
        self.thread.refresh_from_db()
        self.reply.refresh_from_db()
        self.assertEqual(self.thread.title, "Original title")
        self.assertEqual(self.reply.body, "Original reply")
        self.assertFalse(self.thread.is_edited)
        self.assertFalse(self.reply.is_edited)

    def test_edit_forms_reject_blank_content(self):
        thread_response = self.client.post(
            reverse("discussions:edit_thread", args=[self.thread.pk]),
            {"title": "  ", "body": "Updated"},
        )
        reply_response = self.client.post(
            reverse("discussions:edit_reply", args=[self.reply.pk]),
            {"body": "  "},
        )

        self.assertEqual(thread_response.status_code, 200)
        self.assertEqual(reply_response.status_code, 200)
        self.thread.refresh_from_db()
        self.reply.refresh_from_db()
        self.assertEqual(self.thread.title, "Original title")
        self.assertEqual(self.reply.body, "Original reply")
