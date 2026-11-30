from datetime import timedelta

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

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


class ThreadFeedTests(TestCase):
    def setUp(self):
        self.author = User.objects.create_user(
            email="feed-author@example.com",
            password="TestPassword123!",
            full_name="Feed Author",
        )
        self.replier = User.objects.create_user(
            email="feed-replier@example.com",
            password="TestPassword123!",
            full_name="Feed Replier",
        )
        for user in (self.author, self.replier):
            user.is_email_verified = True
            user.save(update_fields=["is_email_verified"])

        self.server = Server.objects.create(
            name="Feed Server",
            slug="feed-server",
            created_by=self.author,
        )
        for user in (self.author, self.replier):
            membership = Membership.objects.create(
                user=user,
                server=self.server,
                role=MembershipRole.STUDENT,
                status=MembershipStatus.ACTIVE,
            )
            MembershipSubject.objects.create(
                membership=membership,
                subject_code="feed",
            )
        self.channel = Channel.objects.create(
            server=self.server,
            name="Feed Subject",
            slug="feed",
            subject_code="feed",
            channel_type=ChannelType.SUBJECT,
        )
        self.client.force_login(self.author)
        self.url = reverse(
            "channels:subject",
            args=[self.server.pk, self.channel.pk],
        )

    def test_feed_shows_counts_and_sorts_by_recent_reply_without_showing_replies(self):
        older_thread = Thread.objects.create(
            channel=self.channel,
            author=self.author,
            title="Older thread",
            body="Older body",
        )
        recently_active = Thread.objects.create(
            channel=self.channel,
            author=self.author,
            title="Recently active thread",
            body="Recent body",
        )
        Reply.objects.create(
            thread=recently_active,
            author=self.replier,
            body="Reply body hidden from feed",
        )
        Thread.objects.filter(pk=older_thread.pk).update(
            created_at=timezone.now() - timedelta(days=2)
        )

        response = self.client.get(self.url)

        self.assertEqual(response.status_code, 200)
        items = response.context["thread_items"]
        self.assertEqual(items[0]["title"], "Recently active thread")
        self.assertEqual(items[0]["reply_count"], 1)
        self.assertEqual(items[1]["reply_count"], 0)
        self.assertContains(response, "Last activity")
        self.assertNotContains(response, "Reply body hidden from feed")

    def test_feed_paginates_twenty_threads_per_page(self):
        Thread.objects.bulk_create(
            [
                Thread(
                    channel=self.channel,
                    author=self.author,
                    title="Thread {}".format(index),
                    body="Body",
                )
                for index in range(21)
            ]
        )

        first_page = self.client.get(self.url)
        second_page = self.client.get(self.url, {"page": 2})

        self.assertEqual(len(first_page.context["thread_items"]), 20)
        self.assertEqual(len(second_page.context["thread_items"]), 1)
        self.assertEqual(first_page.context["page_obj"].paginator.num_pages, 2)
