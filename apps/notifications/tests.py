from django.contrib.auth import get_user_model
from django.db import IntegrityError, transaction
from django.test import TestCase

from apps.announcements.models import Announcement, AnnouncementTag
from apps.channels.models import Channel, ChannelType
from apps.notifications.models import Notification
from apps.notifications.services import (
    mark_notification_as_read,
    notify_announcement_published,
)
from apps.servers.models import (
    Membership,
    MembershipRole,
    MembershipSubject,
    Server,
)


User = get_user_model()


class NotificationStateTests(TestCase):
    def setUp(self):
        self.author = User.objects.create_user(
            email="notification-author@example.com",
            password="StrongPass123",
            full_name="Announcement Author",
            is_email_verified=True,
        )
        self.first_user = User.objects.create_user(
            email="notification-first@example.com",
            password="StrongPass123",
            full_name="First Recipient",
            is_email_verified=True,
        )
        self.second_user = User.objects.create_user(
            email="notification-second@example.com",
            password="StrongPass123",
            full_name="Second Recipient",
            is_email_verified=True,
        )
        self.server = Server.objects.create(
            name="Notification Class",
            slug="notification-class",
            created_by=self.author,
        )
        Membership.objects.create(
            user=self.author,
            server=self.server,
            role=MembershipRole.PRESIDENT,
        )
        first_membership = Membership.objects.create(
            user=self.first_user,
            server=self.server,
            role=MembershipRole.STUDENT,
        )
        self.channel = Channel.objects.create(
            server=self.server,
            name="Computer Science",
            slug="CS101",
            subject_code="CS101",
            channel_type=ChannelType.SUBJECT,
        )
        self.announcement = Announcement.objects.create(
            subject_channel=self.channel,
            author=self.author,
            title="Class update",
            body="Read the update.",
            tag=AnnouncementTag.QUIZ,
            event_date="2026-12-10",
            event_time="09:30",
        )
        MembershipSubject.objects.create(
            membership=first_membership,
            subject_code=self.channel.subject_code,
        )
        self.first_notification = self.make_notification(
            self.first_user,
            "notification:one",
        )
        self.second_notification = self.make_notification(
            self.second_user,
            "notification:two",
        )

    def make_notification(self, user, event_key):
        return Notification.objects.create(
            user=user,
            kind=Notification.Kind.ANNOUNCEMENT_PUBLISHED,
            message="New announcement: Class update",
            event_key=event_key,
            announcement=self.announcement,
        )

    def test_notifications_start_unread_and_read_state_is_user_scoped(self):
        self.assertFalse(self.first_notification.is_read)
        self.assertFalse(self.second_notification.is_read)

        marked = mark_notification_as_read(
            user=self.first_user,
            notification_id=self.first_notification.pk,
        )

        self.assertTrue(marked.is_read)
        self.first_notification.refresh_from_db()
        self.second_notification.refresh_from_db()
        self.assertTrue(self.first_notification.is_read)
        self.assertFalse(self.second_notification.is_read)

    def test_user_cannot_mark_another_users_notification_as_read(self):
        with self.assertRaises(Notification.DoesNotExist):
            mark_notification_as_read(
                user=self.second_user,
                notification_id=self.first_notification.pk,
            )

        self.first_notification.refresh_from_db()
        self.assertFalse(self.first_notification.is_read)

    def test_announcement_dispatch_is_idempotent_per_recipient(self):
        first_dispatch = notify_announcement_published(self.announcement)
        second_dispatch = notify_announcement_published(self.announcement)

        self.assertEqual(len(first_dispatch), 1)
        self.assertEqual(second_dispatch, [])
        self.assertEqual(
            Notification.objects.filter(
                user=self.first_user,
                event_key="announcement:{}:published".format(
                    self.announcement.pk,
                ),
            ).count(),
            1,
        )

    def test_duplicate_user_event_key_is_rejected_by_database(self):
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                self.make_notification(
                    self.first_user,
                    self.first_notification.event_key,
                )
