"""Blocker 6: thread/reply publication rejects inactive servers at write boundary."""

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.test import TestCase

from apps.channels.models import Channel, ChannelType
from apps.discussions.anonymity.posting import publish_post
from apps.discussions.models import Reply, Thread
from apps.servers.models import Membership, MembershipRole, MembershipStatus, Server

User = get_user_model()


class PublicationAgainstDeletedServerTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(
            email="poster@example.com",
            password="TestPassword123",
            full_name="Poster",
            is_email_verified=True,
        )
        self.server = Server.objects.create(
            name="Pub Lock Server",
            section="1A",
            slug="pub-lock-server",
            created_by=self.user,
        )
        self.channel = Channel.objects.create(
            server=self.server,
            name="Subject",
            slug="subject",
            channel_type=ChannelType.SUBJECT,
            subject_code="CS101",
        )
        Membership.objects.create(
            user=self.user,
            server=self.server,
            role=MembershipRole.PRESIDENT,
            status=MembershipStatus.ACTIVE,
        )
        self.thread = Thread.objects.create(
            channel=self.channel,
            author=self.user,
            title="Existing",
            body="Body",
        )

    def test_thread_publish_rejects_inactive_server(self):
        self.server.is_active = False
        self.server.save(update_fields=["is_active"])
        with self.assertRaises(ValidationError):
            publish_post(
                Thread(channel=self.channel, title="Should not publish", body="Body"),
                author=self.user,
                is_anonymous=False,
            )
        self.assertFalse(Thread.objects.filter(title="Should not publish").exists())

    def test_reply_publish_rejects_inactive_server(self):
        self.server.is_active = False
        self.server.save(update_fields=["is_active"])
        with self.assertRaises(ValidationError):
            publish_post(
                Reply(thread=self.thread, body="Should not publish"),
                author=self.user,
                is_anonymous=False,
                submission_key="unique-key-1",
            )
        self.assertFalse(Reply.objects.filter(body="Should not publish").exists())

    def test_publish_succeeds_on_active_server(self):
        thread = publish_post(
            Thread(channel=self.channel, title="Active publish", body="Body"),
            author=self.user,
            is_anonymous=False,
        )
        self.assertIsNotNone(thread.pk)
        self.assertEqual(thread.title, "Active publish")
