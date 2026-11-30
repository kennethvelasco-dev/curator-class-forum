from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from apps.channels.models import Channel, ChannelType
from apps.discussions.anonymity.models import ThreadAlias
from apps.discussions.models import Reply, Thread
from apps.servers.models import (
    Membership,
    MembershipRole,
    MembershipStatus,
    MembershipSubject,
    Server,
)


User = get_user_model()


class ThreadReplyWorkflowTests(TestCase):
    def setUp(self):
        self.author = self._user("detail-author@example.com", "Detail Author")
        self.member = self._user("detail-member@example.com", "Detail Member")
        self.outsider = self._user("detail-outsider@example.com", "Detail Outsider")
        self.server = Server.objects.create(
            name="Detail Server",
            slug="detail-server",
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
                subject_code="detail",
            )
        self.channel = Channel.objects.create(
            server=self.server,
            name="Detail Subject",
            slug="detail",
            subject_code="detail",
            channel_type=ChannelType.SUBJECT,
        )
        self.thread = Thread.objects.create(
            channel=self.channel,
            author=self.author,
            title="Thread detail",
            body="Thread body",
        )
        self.url = reverse("discussions:thread_detail", args=[self.thread.pk])
        self.client.force_login(self.member)

    def _user(self, email, full_name):
        user = User.objects.create_user(
            email=email,
            password="TestPassword123!",
            full_name=full_name,
        )
        user.is_email_verified = True
        user.save(update_fields=["is_email_verified"])
        return user

    def test_member_can_submit_reply_and_count_updates(self):
        response = self.client.post(self.url, {"body": "A helpful answer"})

        self.assertRedirects(response, self.url)
        reply = Reply.objects.get(thread=self.thread)
        self.assertEqual(reply.author, self.member)
        page = self.client.get(self.url)
        self.assertEqual(page.context["reply_count"], 1)
        self.assertContains(page, "Show replies (1)")
        self.assertContains(page, "A helpful answer")

    def test_anonymous_reply_uses_thread_alias_display(self):
        response = self.client.post(
            self.url,
            {"body": "An anonymous answer", "is_anonymous": "on"},
        )

        self.assertRedirects(response, self.url)
        reply = Reply.objects.get(thread=self.thread)
        alias = ThreadAlias.objects.get(thread=self.thread, user=self.member)
        page = self.client.get(self.url)
        self.assertContains(page, alias.label)
        self.assertNotContains(page, "Detail Member")
        self.assertTrue(reply.is_anonymous)

    def test_replies_are_single_level_chronological_and_hidden_by_default(self):
        Reply.objects.create(
            thread=self.thread,
            author=self.member,
            body="First chronological reply",
        )
        Reply.objects.create(
            thread=self.thread,
            author=self.author,
            body="Second chronological reply",
        )

        response = self.client.get(self.url)

        self.assertContains(response, 'aria-expanded="false"')
        self.assertContains(response, 'id="reply-list" class="reply-list" hidden')
        self.assertLess(
            response.content.index(b"First chronological reply"),
            response.content.index(b"Second chronological reply"),
        )
        self.assertEqual(len(response.context["reply_items"]), 2)

    def test_nonmember_cannot_view_or_reply(self):
        self.client.force_login(self.outsider)

        get_response = self.client.get(self.url)
        post_response = self.client.post(self.url, {"body": "Unauthorized"})

        self.assertEqual(get_response.status_code, 404)
        self.assertEqual(post_response.status_code, 404)
        self.assertFalse(Reply.objects.filter(body="Unauthorized").exists())
