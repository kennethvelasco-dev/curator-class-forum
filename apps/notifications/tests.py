"""Issue #42 notification foundation tests against baseline 95015ed."""

import datetime
import uuid
from unittest.mock import PropertyMock, patch

from django.contrib.auth import get_user_model
from django.db import IntegrityError, OperationalError, transaction
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from apps.announcements.models import Announcement, AnnouncementTag
from apps.announcements.services import make_announcement_version_token
from apps.channels.models import Channel, ChannelType
from apps.discussions.anonymity.posting import publish_post
from apps.discussions.models import Reply, Thread
from apps.notifications.models import Notification, NotificationKind
from apps.notifications.services import (
    create_notification,
    dispatch_domain_event,
    notify_announcement,
    notify_authorship_view,
    notify_moderation_outcome,
    notify_reply_created,
)
from apps.servers.models import (
    Membership,
    MembershipRole,
    MembershipStatus,
    MembershipSubject,
    Server,
)
from core.sprint4_integrations import get_channel_member_ids


def _make_subject_channel(server, *, code="CS 101", slug="subj"):
    return Channel.objects.create(
        server=server,
        name=code,
        slug=slug,
        channel_type=ChannelType.SUBJECT,
        subject_code=code,
        subject_code_normalized=code.casefold(),
    )


def _make_announcement(channel, author, *, title="Quiz next week"):
    return Announcement.objects.create(
        subject_channel=channel,
        author=author,
        submission_id=uuid.uuid4(),
        title=title,
        body="Details",
        tag=AnnouncementTag.QUIZ,
        event_date=datetime.date(2026, 12, 10),
        event_time=datetime.time(9, 0),
    )


class NotificationServiceTests(TestCase):
    def setUp(self):
        um = get_user_model()
        self.user = um.objects.create_user(
            email="student@iskolarngbayan.pup.edu.ph",
            password="StrongPass123",
            full_name="Student One",
            is_email_verified=True,
        )
        self.actor = um.objects.create_user(
            email="officer@iskolarngbayan.pup.edu.ph",
            password="StrongPass123",
            full_name="Officer One",
            is_email_verified=True,
        )

    def test_create_returns_created_flag(self):
        first, created = create_notification(
            recipient=self.user,
            actor=self.actor,
            kind=NotificationKind.MODERATION,
            message="A moderation action affected your content.",
            idempotency_key="moderation:flag:1",
        )
        self.assertTrue(created)
        self.assertEqual(first.title, "Moderation outcome")
        self.assertEqual(first.notification_type, NotificationKind.MODERATION)
        self.assertEqual(first.link, first.get_absolute_url())
        second, created_again = create_notification(
            recipient=self.user,
            actor=self.actor,
            kind=NotificationKind.MODERATION,
            message="A moderation action affected your content.",
            idempotency_key="moderation:flag:1",
        )
        self.assertFalse(created_again)
        self.assertEqual(first.pk, second.pk)
        self.assertEqual(Notification.objects.count(), 1)

    def test_actor_does_not_notify_themselves(self):
        item, created = create_notification(
            recipient=self.actor,
            actor=self.actor,
            kind=NotificationKind.REPLY,
            message="New reply.",
            idempotency_key="reply:self",
        )
        self.assertIsNone(item)
        self.assertFalse(created)

    def test_moderation_requires_outcome_key(self):
        with self.assertRaises(ValueError):
            notify_moderation_outcome(
                recipient=self.user,
                actor=self.actor,
                target=None,
                message="Removed",
                outcome_key="",
            )

    def test_moderation_notification_is_idempotent_and_excludes_actor(self):
        notification, created = notify_moderation_outcome(
            recipient=self.user,
            actor=self.actor,
            target=None,
            message="Your content was moderated.",
            outcome_key="moderation-event-1",
        )
        self.assertTrue(created)
        self.assertEqual(notification.recipient_id, self.user.pk)

        duplicate, duplicate_created = notify_moderation_outcome(
            recipient=self.user,
            actor=self.actor,
            target=None,
            message="Your content was moderated.",
            outcome_key="moderation-event-1",
        )
        self.assertFalse(duplicate_created)
        self.assertEqual(duplicate.pk, notification.pk)

        self_notification, self_created = notify_moderation_outcome(
            recipient=self.actor,
            actor=self.actor,
            target=None,
            message="Your content was moderated.",
            outcome_key="moderation-event-2",
        )
        self.assertIsNone(self_notification)
        self.assertFalse(self_created)

    def test_unmatched_integrity_error_is_not_suppressed(self):
        with patch.object(
            Notification.objects,
            "get_or_create",
            side_effect=IntegrityError("unexpected constraint failure"),
        ):
            with self.assertRaises(IntegrityError):
                create_notification(
                    recipient=self.user,
                    actor=self.actor,
                    kind=NotificationKind.MODERATION,
                    message="A moderation action affected your content.",
                    idempotency_key="moderation:unexpected-error",
                )

    def test_related_object_database_errors_are_not_suppressed(self):
        notification = Notification(
            recipient=self.user,
            kind=NotificationKind.ANNOUNCEMENT_PUBLISHED,
            message="New announcement.",
            announcement_id=1,
        )
        with patch.object(
            Notification,
            "announcement",
            new=PropertyMock(side_effect=OperationalError("database unavailable")),
        ):
            with self.assertRaises(OperationalError):
                notification.get_absolute_url()

    def test_partial_kind_update_keeps_notification_type_in_sync(self):
        notification, _ = create_notification(
            recipient=self.user,
            actor=self.actor,
            kind=NotificationKind.MODERATION,
            message="A moderation action affected your content.",
            idempotency_key="moderation:partial-update",
        )

        notification.kind = NotificationKind.REPLY
        notification.save(update_fields=("kind",))
        notification.refresh_from_db()

        self.assertEqual(notification.kind, NotificationKind.REPLY)
        self.assertEqual(notification.notification_type, NotificationKind.REPLY)

        notification.kind = NotificationKind.AUTHORSHIP_VIEW
        notification.save(update_fields=("notification_type",))
        notification.refresh_from_db()

        self.assertEqual(notification.kind, NotificationKind.AUTHORSHIP_VIEW)
        self.assertEqual(
            notification.notification_type,
            NotificationKind.AUTHORSHIP_VIEW,
        )


class AnnouncementNotificationTests(TestCase):
    def setUp(self):
        um = get_user_model()
        self.server = Server.objects.create(name="BSIT 4-1", is_active=True)
        self.channel = _make_subject_channel(self.server)
        self.member = um.objects.create_user(
            email="mem@iskolarngbayan.pup.edu.ph",
            password="StrongPass123",
            full_name="Member",
            is_email_verified=True,
        )
        self.publisher = um.objects.create_user(
            email="pub@iskolarngbayan.pup.edu.ph",
            password="StrongPass123",
            full_name="Publisher",
            is_email_verified=True,
        )
        sm = Membership.objects.create(
            user=self.member,
            server=self.server,
            role=MembershipRole.STUDENT,
            status=MembershipStatus.ACTIVE,
        )
        MembershipSubject.objects.create(
            membership=sm,
            subject_code="CS 101",
            subject_code_normalized="cs 101",
        )
        Membership.objects.create(
            user=self.publisher,
            server=self.server,
            role=MembershipRole.PRESIDENT,
            status=MembershipStatus.ACTIVE,
        )

    def test_publish_notifies_channel_members_and_excludes_actor(self):
        announcement = _make_announcement(self.channel, self.publisher)
        created = notify_announcement(
            announcement,
            edited=False,
            actor=self.publisher,
        )
        self.assertEqual(created, 1)
        note = Notification.objects.get()
        self.assertEqual(note.recipient_id, self.member.pk)
        self.assertEqual(note.kind, NotificationKind.ANNOUNCEMENT_PUBLISHED)
        self.assertEqual(note.announcement_id, announcement.pk)
        # Idempotent retry does not inflate the created count.
        self.assertEqual(
            notify_announcement(announcement, edited=False, actor=self.publisher),
            0,
        )
        self.assertEqual(Notification.objects.count(), 1)

    def test_edit_idempotency_uses_version_digest_not_updated_at(self):
        announcement = _make_announcement(self.channel, self.publisher)
        notify_announcement(announcement, edited=False, actor=self.publisher)
        announcement.title = "Quiz moved"
        announcement.is_edited = True
        announcement.save()
        created = notify_announcement(
            announcement,
            edited=True,
            actor=self.publisher,
        )
        self.assertEqual(created, 1)
        # Same post-edit state reuses the version digest key.
        self.assertEqual(
            notify_announcement(announcement, edited=True, actor=self.publisher),
            0,
        )
        # A further content change produces a new digest and a new notification.
        announcement.body = "New details"
        announcement.save()
        self.assertEqual(
            notify_announcement(announcement, edited=True, actor=self.publisher),
            1,
        )
        self.assertEqual(
            Notification.objects.filter(kind=NotificationKind.ANNOUNCEMENT_EDITED).count(),
            2,
        )

    def test_announcement_url_uses_subject_channel_server_not_target_id(self):
        announcement = _make_announcement(self.channel, self.publisher)
        notify_announcement(announcement, edited=False, actor=self.publisher)
        note = Notification.objects.get()
        url = note.get_absolute_url()
        expected = reverse(
            "announcements:channel",
            kwargs={
                "server_id": self.server.pk,
                "channel_id": self.channel.pk,
            },
        )
        self.assertEqual(url, expected)
        # target_id is announcement PK; must not appear as a lone server path.
        self.assertNotEqual(
            url,
            reverse("announcements:feed", kwargs={"server_id": announcement.pk}),
        )

    def test_dispatch_domain_event_publish(self):
        announcement = _make_announcement(self.channel, self.publisher)
        created = dispatch_domain_event(
            event_name="announcement.published",
            source_object=announcement,
            actor=self.publisher,
        )
        self.assertEqual(created, 1)


class ReplyNotificationTests(TestCase):
    def setUp(self):
        um = get_user_model()
        self.thread_author = um.objects.create_user(
            email="author@iskolarngbayan.pup.edu.ph",
            password="StrongPass123",
            full_name="Thread Author",
            is_email_verified=True,
        )
        self.prior = um.objects.create_user(
            email="prior@iskolarngbayan.pup.edu.ph",
            password="StrongPass123",
            full_name="Prior Replier",
            is_email_verified=True,
        )
        self.replier = um.objects.create_user(
            email="new@iskolarngbayan.pup.edu.ph",
            password="StrongPass123",
            full_name="New Replier",
            is_email_verified=True,
        )
        self.server = Server.objects.create(name="BSIT 3-1", is_active=True)
        self.channel = _make_subject_channel(self.server, code="IT 201", slug="prog")
        for user in (self.thread_author, self.prior, self.replier):
            m = Membership.objects.create(
                user=user,
                server=self.server,
                role=MembershipRole.STUDENT,
                status=MembershipStatus.ACTIVE,
            )
            MembershipSubject.objects.create(
                membership=m,
                subject_code="IT 201",
                subject_code_normalized="it 201",
            )
        self.thread = publish_post(
            Thread(channel=self.channel, title="Exam tips", body="Body"),
            author=self.thread_author,
            is_anonymous=False,
        )
        publish_post(
            Reply(thread=self.thread, body="Earlier"),
            author=self.prior,
            is_anonymous=False,
        )

    def test_reply_notifies_thread_author_and_prior_authors(self):
        Notification.objects.all().delete()
        reply = publish_post(
            Reply(thread=self.thread, body="Later"),
            author=self.replier,
            is_anonymous=False,
        )
        created = notify_reply_created(reply)
        self.assertEqual(created, 2)
        recipients = set(
            Notification.objects.filter(kind=NotificationKind.REPLY).values_list(
                "recipient_id", flat=True
            )
        )
        self.assertEqual(recipients, {self.thread_author.pk, self.prior.pk})

    def test_publish_post_queues_notification_on_commit(self):
        Notification.objects.all().delete()
        with self.captureOnCommitCallbacks(execute=True):
            publish_post(
                Reply(thread=self.thread, body="On commit"),
                author=self.replier,
                is_anonymous=False,
            )
        self.assertTrue(
            Notification.objects.filter(
                kind=NotificationKind.REPLY,
                recipient=self.thread_author,
            ).exists()
        )

    def test_authorship_view_notification_is_idempotent_and_excludes_author(self):
        reply = Reply.objects.get(thread=self.thread, author=self.prior)
        notification, created = notify_authorship_view(
            author=self.prior,
            viewer=self.thread_author,
            reply=reply,
            event_key="authorship-audit-1",
        )
        self.assertTrue(created)
        self.assertEqual(notification.recipient_id, self.prior.pk)
        self.assertEqual(notification.actor_id, self.thread_author.pk)

        duplicate, duplicate_created = notify_authorship_view(
            author=self.prior,
            viewer=self.thread_author,
            reply=reply,
            event_key="authorship-audit-1",
        )
        self.assertFalse(duplicate_created)
        self.assertEqual(duplicate.pk, notification.pk)

        self_notification, self_created = notify_authorship_view(
            author=self.prior,
            viewer=self.prior,
            reply=reply,
            event_key="authorship-audit-2",
        )
        self.assertIsNone(self_notification)
        self.assertFalse(self_created)

    def test_reply_notification_is_discarded_when_posting_rolls_back(self):
        Notification.objects.all().delete()
        with self.captureOnCommitCallbacks(execute=True) as callbacks:
            with self.assertRaisesRegex(RuntimeError, "rollback"):
                with transaction.atomic():
                    publish_post(
                        Reply(thread=self.thread, body="Rolled back"),
                        author=self.replier,
                        is_anonymous=False,
                    )
                    raise RuntimeError("rollback")

        self.assertEqual(callbacks, [])
        self.assertEqual(
            Notification.objects.filter(kind=NotificationKind.REPLY).count(),
            0,
        )


class ChannelMemberIdsTests(TestCase):
    def setUp(self):
        um = get_user_model()
        self.server = Server.objects.create(name="BSIT 2-1", is_active=True)
        self.subject = _make_subject_channel(self.server, code="MATH 1", slug="math")
        self.announcements = Channel.objects.create(
            server=self.server,
            name="Announcements",
            slug="ann",
            channel_type=ChannelType.ANNOUNCEMENTS,
        )
        self.student = um.objects.create_user(
            email="stu@iskolarngbayan.pup.edu.ph",
            password="StrongPass123",
            full_name="Student",
            is_email_verified=True,
        )
        self.officer = um.objects.create_user(
            email="off@iskolarngbayan.pup.edu.ph",
            password="StrongPass123",
            full_name="Officer",
            is_email_verified=True,
        )
        self.outsider = um.objects.create_user(
            email="out@iskolarngbayan.pup.edu.ph",
            password="StrongPass123",
            full_name="Outsider",
            is_email_verified=True,
        )
        sm = Membership.objects.create(
            user=self.student,
            server=self.server,
            role=MembershipRole.STUDENT,
            status=MembershipStatus.ACTIVE,
        )
        MembershipSubject.objects.create(
            membership=sm,
            subject_code="MATH 1",
            subject_code_normalized="math 1",
        )
        Membership.objects.create(
            user=self.officer,
            server=self.server,
            role=MembershipRole.OFFICER,
            status=MembershipStatus.ACTIVE,
        )
        Membership.objects.create(
            user=self.outsider,
            server=self.server,
            role=MembershipRole.STUDENT,
            status=MembershipStatus.ACTIVE,
        )

    def test_subject_channel_is_access_filtered(self):
        self.assertEqual(
            set(get_channel_member_ids(channel=self.subject)),
            {self.student.pk, self.officer.pk},
        )

    def test_default_channel_includes_all_active_members(self):
        self.assertEqual(
            set(get_channel_member_ids(channel=self.announcements)),
            {self.student.pk, self.officer.pk, self.outsider.pk},
        )


class NotificationCenterTests(TestCase):
    def setUp(self):
        user_model = get_user_model()
        self.user = user_model.objects.create_user(
            email="center@iskolarngbayan.pup.edu.ph",
            password="StrongPass123",
            full_name="Center User",
            is_email_verified=True,
        )
        self.other = user_model.objects.create_user(
            email="other@iskolarngbayan.pup.edu.ph",
            password="StrongPass123",
            full_name="Other User",
            is_email_verified=True,
        )
        self.notification = Notification.objects.create(
            recipient=self.user,
            kind=NotificationKind.MODERATION,
            message="A moderation outcome was recorded.",
            link="/notifications/",
        )

    def test_history_is_private_and_paginated(self):
        self.client.force_login(self.user)
        response = self.client.get(reverse("notifications:history"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "A moderation outcome was recorded.")
        self.assertContains(response, "Mark read")

        self.client.force_login(self.other)
        response = self.client.get(reverse("notifications:history"))
        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, "A moderation outcome was recorded.")

    def test_mark_read_requires_post_and_owner(self):
        url = reverse(
            "notifications:mark_read",
            kwargs={"notification_id": self.notification.pk},
        )
        self.client.force_login(self.user)
        response = self.client.get(url)
        self.assertEqual(response.status_code, 405)
        response = self.client.post(url)
        self.assertEqual(response.status_code, 302)

        self.notification.refresh_from_db()
        self.assertTrue(self.notification.is_read)
        self.assertIsNotNone(self.notification.read_at)

        self.client.force_login(self.other)
        response = self.client.post(url)
        self.assertEqual(response.status_code, 404)

    def test_mark_read_rejects_external_notification_destination(self):
        self.notification.link = "https://outside.example/path"
        self.notification.save(update_fields=("link",))
        self.client.force_login(self.user)

        response = self.client.post(
            reverse(
                "notifications:mark_read",
                kwargs={"notification_id": self.notification.pk},
            )
        )

        self.assertRedirects(response, reverse("notifications:history"))
