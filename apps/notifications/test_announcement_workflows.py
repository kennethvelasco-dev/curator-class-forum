"""Integration tests for announcement-view notification dispatch (Issue #42)."""

import datetime
import uuid

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from apps.announcements.models import Announcement, AnnouncementTag
from apps.channels.models import Channel, ChannelType
from apps.notifications.models import Notification, NotificationKind
from apps.servers.models import (
    Membership,
    MembershipRole,
    MembershipSubject,
    Server,
)


class AnnouncementNotificationWorkflowTests(TestCase):
    def setUp(self):
        user_model = get_user_model()
        self.president = user_model.objects.create_user(
            email="president@iskolarngbayan.pup.edu.ph",
            password="StrongPass123",
            full_name="President",
            is_email_verified=True,
        )
        self.officer = user_model.objects.create_user(
            email="officer@iskolarngbayan.pup.edu.ph",
            password="StrongPass123",
            full_name="Officer",
            is_email_verified=True,
        )
        self.student = user_model.objects.create_user(
            email="student@iskolarngbayan.pup.edu.ph",
            password="StrongPass123",
            full_name="Student",
            is_email_verified=True,
        )
        self.server = Server.objects.create(
            name="Notification Test Class",
            is_active=True,
            created_by=self.president,
        )
        self.channel = Channel.objects.create(
            server=self.server,
            name="Computer Science",
            slug="CS101",
            channel_type=ChannelType.SUBJECT,
            subject_code="CS101",
            subject_code_normalized="cs101",
        )
        Membership.objects.create(
            user=self.president,
            server=self.server,
            role=MembershipRole.PRESIDENT,
        )
        Membership.objects.create(
            user=self.officer,
            server=self.server,
            role=MembershipRole.OFFICER,
        )
        student_membership = Membership.objects.create(
            user=self.student,
            server=self.server,
            role=MembershipRole.STUDENT,
        )
        MembershipSubject.objects.create(
            membership=student_membership,
            subject_code="CS101",
            subject_code_normalized="cs101",
        )
        self.create_url = reverse(
            "announcements:create",
            kwargs={"server_id": self.server.pk},
        )

    def create_data(self, **overrides):
        data = {
            "submission_id": str(uuid.uuid4()),
            "subject_channel": self.channel.pk,
            "title": "Upcoming Quiz",
            "body": "The quiz covers the first three lessons.",
            "tag": AnnouncementTag.QUIZ,
            "class_status": "",
            "event_date": "2026-12-10",
            "event_time": "09:30",
            "location_or_link": "",
        }
        data.update(overrides)
        return data

    def create_announcement(self):
        return Announcement.objects.create(
            subject_channel=self.channel,
            author=self.officer,
            submission_id=uuid.uuid4(),
            title="Existing Announcement",
            body="Original details",
            tag=AnnouncementTag.QUIZ,
            event_date=datetime.date(2026, 12, 10),
            event_time=datetime.time(9, 30),
            location_or_link="",
        )

    def test_create_view_dispatches_after_commit(self):
        self.client.force_login(self.officer)
        with self.captureOnCommitCallbacks(execute=True) as callbacks:
            response = self.client.post(self.create_url, self.create_data())

        self.assertEqual(response.status_code, 302)
        self.assertEqual(len(callbacks), 1)
        notification = Notification.objects.get(recipient=self.student)
        self.assertEqual(
            notification.notification_type,
            NotificationKind.ANNOUNCEMENT_PUBLISHED,
        )
        self.assertIn(str(self.server.pk), notification.link)
        self.assertEqual(Notification.objects.filter(recipient=self.officer).count(), 0)

    def test_create_view_does_not_dispatch_uncommitted_callback(self):
        self.client.force_login(self.officer)
        with self.captureOnCommitCallbacks(execute=False) as callbacks:
            response = self.client.post(self.create_url, self.create_data())

        self.assertEqual(response.status_code, 302)
        self.assertEqual(len(callbacks), 1)
        self.assertEqual(Notification.objects.count(), 0)

    def test_changed_edit_view_dispatches_and_noop_edit_does_not(self):
        announcement = self.create_announcement()
        self.client.force_login(self.officer)
        edit_url = reverse(
            "announcements:edit",
            kwargs={
                "server_id": self.server.pk,
                "announcement_id": announcement.pk,
            },
        )
        get_response = self.client.get(edit_url)
        version_token = get_response.context["version_token"]
        unchanged_data = self.create_data(
            submission_id=str(uuid.uuid4()),
            version_token=version_token,
            title=announcement.title,
            body=announcement.body,
            tag=announcement.tag,
            event_date="2026-12-10",
            event_time="09:30",
        )
        unchanged_data["subject_channel"] = self.channel.pk
        unchanged_data["class_status"] = ""
        unchanged_data["location_or_link"] = ""
        no_op_response = self.client.post(edit_url, unchanged_data)
        self.assertEqual(no_op_response.status_code, 302)
        self.assertEqual(Notification.objects.count(), 0)

        get_response = self.client.get(edit_url)
        changed_data = self.create_data(
            submission_id=str(uuid.uuid4()),
            version_token=get_response.context["version_token"],
            title="Updated Announcement",
            body="Updated details",
        )
        changed_data["subject_channel"] = self.channel.pk
        with self.captureOnCommitCallbacks(execute=True):
            changed_response = self.client.post(edit_url, changed_data)

        self.assertEqual(changed_response.status_code, 302)
        notification = Notification.objects.get(recipient=self.student)
        self.assertEqual(
            notification.notification_type,
            NotificationKind.ANNOUNCEMENT_EDITED,
        )
