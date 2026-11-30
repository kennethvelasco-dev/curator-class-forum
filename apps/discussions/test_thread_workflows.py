from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone
from datetime import timedelta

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


class DiscussionThreadWorkflowTests(TestCase):
    def setUp(self):
        self.author = User.objects.create_user(
            email="thread-author@example.com",
            password="TestPassword123!",
            full_name="Thread Author",
        )
        self.other = User.objects.create_user(
            email="thread-other@example.com",
            password="TestPassword123!",
            full_name="Thread Other",
        )
        for user in (self.author, self.other):
            user.is_email_verified = True
            user.save(update_fields=["is_email_verified"])

        self.server = Server.objects.create(
            name="Workflow Server",
            slug="workflow-server",
            created_by=self.author,
        )
        for user in (self.author, self.other):
            membership = Membership.objects.create(
                user=user,
                server=self.server,
                role=MembershipRole.STUDENT,
                status=MembershipStatus.ACTIVE,
            )
            MembershipSubject.objects.create(
                membership=membership,
                subject_code="workflow",
            )

        self.channel = Channel.objects.create(
            server=self.server,
            name="Workflow Subject",
            slug="workflow",
            subject_code="workflow",
            channel_type=ChannelType.SUBJECT,
        )
        self.client.force_login(self.author)

    def test_feed_sorts_by_last_reply_and_hides_replies(self):
        older = Thread.objects.create(
            channel=self.channel,
            author=self.author,
            title="Older thread",
            body="Older body",
        )
        newer = Thread.objects.create(
            channel=self.channel,
            author=self.author,
            title="Recently replied thread",
            body="Newer body",
        )
        Reply.objects.create(
            thread=newer,
            author=self.other,
            body="A reply that should not appear in the feed",
        )

        Thread.objects.filter(pk=older.pk).update(
            created_at=timezone.now() - timedelta(days=2)
        )
        response = self.client.get(
            reverse(
                "channels:subject",
                args=[self.server.pk, self.channel.pk],
            )
        )

        self.assertEqual(response.status_code, 200)
        items = response.context["thread_items"]
        self.assertEqual(items[0]["title"], "Recently replied thread")
        self.assertEqual(items[0]["reply_count"], 1)
        self.assertNotContains(response, "A reply that should not appear in the feed")

    def test_thread_detail_accepts_single_level_reply(self):
        thread = Thread.objects.create(
            channel=self.channel,
            author=self.author,
            title="Question",
            body="Question body",
        )
        detail_url = reverse("discussions:thread_detail", args=[thread.pk])

        response = self.client.post(detail_url, {"body": "First reply"})

        self.assertRedirects(response, detail_url)
        reply = Reply.objects.get(thread=thread)
        self.assertEqual(reply.body, "First reply")
        self.assertEqual(reply.author, self.author)

    def test_original_author_can_edit_thread_and_reply(self):
        thread = Thread.objects.create(
            channel=self.channel,
            author=self.author,
            title="Original title",
            body="Original body",
        )
        reply = Reply.objects.create(
            thread=thread,
            author=self.author,
            body="Original reply",
        )

        thread_response = self.client.post(
            reverse("discussions:edit_thread", args=[thread.pk]),
            {"title": "Updated title", "body": "Updated body"},
        )
        reply_response = self.client.post(
            reverse("discussions:edit_reply", args=[reply.pk]),
            {"body": "Updated reply"},
        )

        self.assertEqual(thread_response.status_code, 302)
        self.assertEqual(reply_response.status_code, 302)
        thread.refresh_from_db()
        reply.refresh_from_db()
        self.assertTrue(thread.is_edited)
        self.assertTrue(reply.is_edited)
        detail = self.client.get(
            reverse("discussions:thread_detail", args=[thread.pk])
        )
        self.assertContains(detail, "(Edited)")

    def test_non_author_cannot_edit_thread_or_reply(self):
        thread = Thread.objects.create(
            channel=self.channel,
            author=self.author,
            title="Private edit",
            body="Original body",
        )
        reply = Reply.objects.create(
            thread=thread,
            author=self.author,
            body="Original reply",
        )
        self.client.force_login(self.other)

        thread_response = self.client.post(
            reverse("discussions:edit_thread", args=[thread.pk]),
            {"title": "Unauthorized", "body": "Unauthorized"},
        )
        reply_response = self.client.post(
            reverse("discussions:edit_reply", args=[reply.pk]),
            {"body": "Unauthorized"},
        )

        self.assertEqual(thread_response.status_code, 403)
        self.assertEqual(reply_response.status_code, 403)