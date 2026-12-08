"""Blocker 6: thread/reply publication rejects inactive servers at write boundary."""

from concurrent.futures import ThreadPoolExecutor
from queue import Queue
from time import monotonic, sleep
from unittest import skipUnless
from unittest.mock import patch
from uuid import uuid4

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.db import OperationalError, connection, connections, transaction
from django.test import TestCase, TransactionTestCase
from django.urls import reverse

from apps.channels.models import Channel, ChannelType
from apps.discussions.anonymity.posting import publish_post
from apps.discussions.models import Reply, Thread
from apps.servers.models import Membership, MembershipRole, MembershipStatus, Server

User = get_user_model()


def _wait_for_postgres_lock(pid, timeout=10):
    deadline = monotonic() + timeout
    while monotonic() < deadline:
        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT wait_event_type FROM pg_stat_activity WHERE pid = %s",
                [pid],
            )
            row = cursor.fetchone()
        if row and row[0] == "Lock":
            return
        sleep(0.02)
    raise AssertionError("Worker did not block on a PostgreSQL row lock.")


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
                submission_key=uuid4(),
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

    def test_thread_post_after_deactivation_during_publication_returns_404(self):
        self.client.force_login(self.user)
        original_publish_post = publish_post

        def deactivate_then_publish(post, **kwargs):
            Server.objects.filter(pk=self.server.pk).update(is_active=False)
            return original_publish_post(post, **kwargs)

        with patch(
            "apps.discussions.views.publish_post",
            side_effect=deactivate_then_publish,
        ):
            response = self.client.post(
                reverse(
                    "channels:create_thread",
                    args=(self.server.pk, self.channel.pk),
                ),
                {
                    "title": "Post after deactivation",
                    "body": "This must not publish.",
                },
            )

        self.assertEqual(response.status_code, 404)
        self.assertFalse(
            Thread.objects.filter(title="Post after deactivation").exists()
        )


@skipUnless(
    connection.vendor == "postgresql",
    "PostgreSQL row-lock concurrency is not verified on this database.",
)
class PublicationServerDeletionRaceTests(TransactionTestCase):
    def setUp(self):
        self.user = User.objects.create_user(
            email="concurrent-poster@example.com",
            password="TestPassword123",
            full_name="Concurrent Poster",
            is_email_verified=True,
        )
        self.server = Server.objects.create(
            name="Concurrent Publication Server",
            slug="concurrent-publication-server",
        )
        self.channel = Channel.objects.create(
            server=self.server,
            name="Subject",
            slug="subject",
            channel_type=ChannelType.SUBJECT,
            subject_code="RACE101",
        )
        Membership.objects.create(
            user=self.user,
            server=self.server,
            role=MembershipRole.PRESIDENT,
            status=MembershipStatus.ACTIVE,
        )
        self.parent_thread = Thread.objects.create(
            channel=self.channel,
            author=self.user,
            title="Existing",
            body="Existing body",
        )

    def _assert_publish_waits_for_server_deletion(self, post_kind):
        worker_pid = Queue()

        def publish():
            connections.close_all()
            try:
                with connections["default"].cursor() as cursor:
                    cursor.execute("SELECT pg_backend_pid()")
                    worker_pid.put(cursor.fetchone()[0])
                author = User.objects.get(pk=self.user.pk)
                channel = Channel.objects.get(pk=self.channel.pk)
                if post_kind == "thread":
                    post = Thread(
                        channel=channel,
                        title="Concurrent publication",
                        body="Must not publish",
                    )
                else:
                    parent = Thread.objects.get(pk=self.parent_thread.pk)
                    post = Reply(thread=parent, body="Must not publish")
                return publish_post(
                    post,
                    author=author,
                    is_anonymous=False,
                    submission_key=uuid4() if post_kind == "reply" else None,
                )
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=1) as executor:
            with transaction.atomic():
                Server.objects.select_for_update().get(pk=self.server.pk)
                future = executor.submit(publish)
                _wait_for_postgres_lock(worker_pid.get(timeout=10))
                Server.objects.filter(pk=self.server.pk).update(is_active=False)

            with self.assertRaises(ValidationError):
                future.result(timeout=30)

        if post_kind == "thread":
            self.assertFalse(
                Thread.objects.filter(title="Concurrent publication").exists()
            )
        else:
            self.assertFalse(Reply.objects.filter(body="Must not publish").exists())

    def test_thread_publish_waits_for_deletion_and_rechecks_server(self):
        self._assert_publish_waits_for_server_deletion("thread")

    def test_reply_publish_waits_for_deletion_and_rechecks_server(self):
        self._assert_publish_waits_for_server_deletion("reply")

    def test_reply_publication_and_thread_edit_use_server_first_lock_order(self):
        worker_pid = Queue()

        def publish_reply():
            connections.close_all()
            try:
                with connections["default"].cursor() as cursor:
                    cursor.execute("SELECT pg_backend_pid()")
                    worker_pid.put(cursor.fetchone()[0])
                author = User.objects.get(pk=self.user.pk)
                thread = Thread.objects.get(pk=self.parent_thread.pk)
                return publish_post(
                    Reply(thread=thread, body="Reply published during edit"),
                    author=author,
                    is_anonymous=False,
                    submission_key=uuid4(),
                )
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=1) as executor:
            future = None
            lock_error = None
            try:
                with transaction.atomic():
                    Server.objects.select_for_update().get(pk=self.server.pk)
                    future = executor.submit(publish_reply)
                    _wait_for_postgres_lock(worker_pid.get(timeout=10))
                    with connection.cursor() as cursor:
                        cursor.execute("SET LOCAL lock_timeout = '1s'")
                    thread = Thread.objects.select_for_update().get(
                        pk=self.parent_thread.pk,
                    )
                    thread.body = "Edited while reply publication waits."
                    thread.save(update_fields=("body", "updated_at"))
            except OperationalError as error:
                lock_error = error

            published = future.result(timeout=30) if future is not None else None

        self.assertIsNone(
            lock_error,
            "Reply publication locked the Thread before waiting on its Server.",
        )
        self.assertIsNotNone(published.pk)
        self.parent_thread.refresh_from_db()
        self.assertEqual(
            self.parent_thread.body,
            "Edited while reply publication waits.",
        )
        self.assertTrue(
            Reply.objects.filter(
                thread=self.parent_thread,
                body="Reply published during edit",
            ).exists()
        )
