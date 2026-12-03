from django.contrib.auth import get_user_model
from django.db import IntegrityError, transaction
from django.test import TestCase
from django.urls import reverse

from apps.announcements.models import Announcement, AnnouncementTag
from apps.channels.models import Channel, ChannelType
from apps.notifications.models import Notification
from apps.notifications.services import (
    mark_notification_as_read,
    notify_announcement_edited,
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
            message="Private notice for the second recipient",
        )

    def make_notification(self, user, event_key, message=None):
        return Notification.objects.create(
            user=user,
            kind=Notification.Kind.ANNOUNCEMENT_PUBLISHED,
            message=message or "New announcement: Class update",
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

    def test_announcement_edit_dispatch_is_idempotent_per_recipient(self):
        first_dispatch = notify_announcement_edited(
            self.announcement,
            version_token="edit-version-1",
        )
        second_dispatch = notify_announcement_edited(
            self.announcement,
            version_token="edit-version-1",
        )

        self.assertEqual(len(first_dispatch), 1)
        self.assertEqual(second_dispatch, [])
        self.assertEqual(
            Notification.objects.filter(
                user=self.first_user,
                kind=Notification.Kind.ANNOUNCEMENT_EDITED,
            ).count(),
            1,
        )

    def test_inbox_only_displays_notifications_for_the_signed_in_user(self):
        self.client.force_login(self.first_user)

        response = self.client.get(reverse("notifications:inbox"))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, self.first_notification.message)
        self.assertNotContains(response, self.second_notification.message)

    def test_inbox_requires_login_and_verified_email(self):
        inbox_url = reverse("notifications:inbox")
        anonymous_response = self.client.get(inbox_url)
        self.assertEqual(anonymous_response.status_code, 302)
        self.assertIn(reverse("accounts:login"), anonymous_response["Location"])

        unverified_user = User.objects.create_user(
            email="notification-unverified@example.com",
            password="StrongPass123",
            full_name="Unverified User",
        )
        self.client.force_login(unverified_user)

        unverified_response = self.client.get(inbox_url)

        self.assertEqual(unverified_response.status_code, 403)

    def test_mark_read_is_post_only_and_recipient_scoped(self):
        self.client.force_login(self.first_user)
        mark_read_url = reverse(
            "notifications:mark_read",
            kwargs={"notification_id": self.first_notification.pk},
        )

        unread_inbox = self.client.get(reverse("notifications:inbox"))
        self.assertContains(unread_inbox, "Mark as read")

        get_response = self.client.get(mark_read_url)
        self.assertEqual(get_response.status_code, 405)

        post_response = self.client.post(mark_read_url)
        self.assertRedirects(post_response, reverse("notifications:inbox"))
        read_inbox = self.client.get(reverse("notifications:inbox"))
        self.assertContains(read_inbox, "<p>Read</p>")
        self.assertNotContains(read_inbox, "Mark as read")
        self.first_notification.refresh_from_db()
        self.assertTrue(self.first_notification.is_read)

        other_user_url = reverse(
            "notifications:mark_read",
            kwargs={"notification_id": self.second_notification.pk},
        )
        other_user_response = self.client.post(other_user_url)
        self.assertEqual(other_user_response.status_code, 404)
        self.second_notification.refresh_from_db()
        self.assertFalse(self.second_notification.is_read)

    def test_duplicate_user_event_key_is_rejected_by_database(self):
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                self.make_notification(
                    self.first_user,
                    self.first_notification.event_key,
                )
