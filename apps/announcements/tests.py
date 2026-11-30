
"""Tests for announcement forms and publishing permissions."""

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from apps.announcements.forms import AnnouncementForm
from apps.announcements.models import Announcement, AnnouncementTag, ClassStatus
from apps.channels.models import Channel, ChannelType
from apps.servers.models import (
    Membership,
    MembershipRole,
    Server,
)


User = get_user_model()


class AnnouncementFormTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(
            email="officer@example.com",
            password="test-password",
            full_name="Test Officer",
            is_email_verified=True,
        )
        self.server = Server.objects.create(
            name="Test Class",
            slug="test-class",
            created_by=self.user,
        )
        self.channel = Channel.objects.create(
            server=self.server,
            name="Computer Science",
            slug="CS101",
            subject_code="CS101",
            channel_type=ChannelType.SUBJECT,
        )
        self.other_server = Server.objects.create(
            name="Other Class",
            slug="other-class",
            created_by=self.user,
        )
        self.other_channel = Channel.objects.create(
            server=self.other_server,
            name="Mathematics",
            slug="MATH101",
            subject_code="MATH101",
            channel_type=ChannelType.SUBJECT,
        )

    def valid_data(self, **overrides):
        data = {
            "subject_channel": self.channel.pk,
            "title": "Test Announcement",
            "body": "This is a test announcement.",
            "tag": AnnouncementTag.GENERAL,
            "class_status": "",
            "event_date": "",
            "event_time": "",
            "location_or_link": "",
        }
        data.update(overrides)
        return data

    def test_form_contains_all_nine_announcement_tags(self):
        form = AnnouncementForm(server=self.server)

        available_tags = {
            value
            for value, label in form.fields["tag"].choices
            if value
        }

        self.assertEqual(available_tags, set(AnnouncementTag.values))

    def test_form_only_lists_subject_channels_from_selected_server(self):
        form = AnnouncementForm(server=self.server)

        available_channels = set(
            form.fields["subject_channel"].queryset.values_list(
                "pk",
                flat=True,
            )
        )

        self.assertEqual(available_channels, {self.channel.pk})
        self.assertNotIn(self.other_channel.pk, available_channels)

    def test_form_rejects_subject_channel_from_another_server(self):
        form = AnnouncementForm(
            data=self.valid_data(subject_channel=self.other_channel.pk),
            server=self.server,
        )

        self.assertFalse(form.is_valid())
        self.assertIn("subject_channel", form.errors)

    def test_form_requires_date_and_time(self):
        form = AnnouncementForm(
            data=self.valid_data(),
            server=self.server,
        )

        self.assertFalse(form.is_valid())
        self.assertIn("event_date", form.errors)
        self.assertIn("event_time", form.errors)

    def test_form_accepts_date_and_time_together(self):
        form = AnnouncementForm(
            data=self.valid_data(
                event_date="2026-12-10",
                event_time="09:30",
            ),
            server=self.server,
        )

        self.assertTrue(form.is_valid(), form.errors)

    def test_class_status_announcement_requires_a_status(self):
        form = AnnouncementForm(
            data=self.valid_data(tag=AnnouncementTag.CLASS_STATUS),
            server=self.server,
        )

        self.assertFalse(form.is_valid())
        self.assertIn("class_status", form.errors)

    def test_class_status_announcement_accepts_a_status(self):
        form = AnnouncementForm(
            data=self.valid_data(
                tag=AnnouncementTag.CLASS_STATUS,
                class_status=ClassStatus.HELD,
                event_date="2026-12-10",
                event_time="09:30",
        ),
        server=self.server,
    )

        self.assertTrue(form.is_valid(), form.errors)

    def test_all_announcement_tags_require_date_and_time(self):
        for tag in AnnouncementTag.values:
            with self.subTest(tag=tag):
                form = AnnouncementForm(
                    data=self.valid_data(
                        tag=tag,
                        event_date="",
                        event_time="",
                    ),
                    server=self.server,
                )

                self.assertFalse(form.is_valid())
                self.assertIn("event_date", form.errors)
                self.assertIn("event_time", form.errors)
    def test_all_announcement_tags_require_date_and_time(self):
        for tag in AnnouncementTag.values:
            with self.subTest(tag=tag):
                form = AnnouncementForm(
                    data=self.valid_data(
                        tag=tag,
                        event_date="",
                        event_time="",
                    ),
                    server=self.server,
                )

                self.assertFalse(form.is_valid())
                self.assertIn("event_date", form.errors)
                self.assertIn("event_time", form.errors)

class AnnouncementPublishingTests(TestCase):
    def setUp(self):
        self.president = self.create_user("president")
        self.officer = self.create_user("officer")
        self.student = self.create_user("student")
        self.unverified = self.create_user(
            "unverified",
            is_email_verified=False,
        )

        self.server = Server.objects.create(
            name="Test Class",
            slug="test-class",
            created_by=self.president,
        )

        self.channel = Channel.objects.create(
            server=self.server,
            name="Computer Science",
            slug="CS101",
            subject_code="CS101",
            channel_type=ChannelType.SUBJECT,
        )

        self.add_membership(self.president, MembershipRole.PRESIDENT)
        self.add_membership(self.officer, MembershipRole.OFFICER)
        self.add_membership(self.student, MembershipRole.STUDENT)

        self.url = reverse(
            "announcements:create",
            kwargs={"server_id": self.server.pk},
        )

    def create_user(self, name, is_email_verified=True):
        return User.objects.create_user(
            email=f"{name}@example.com",
            password="test-password",
            full_name=name.title(),
            is_email_verified=is_email_verified,
        )

    def add_membership(self, user, role):
        return Membership.objects.create(
            user=user,
            server=self.server,
            role=role,
        )

    def announcement_data(self):
        return {
            "subject_channel": self.channel.pk,
            "title": "Upcoming Quiz",
            "body": "The quiz will cover the first three lessons.",
            "tag": AnnouncementTag.QUIZ,
            "class_status": "",
            "event_date": "2026-12-10",
            "event_time": "09:30",
            "location_or_link": "",
        }

    def test_officer_can_open_announcement_form(self):
        self.client.force_login(self.officer)

        response = self.client.get(self.url)

        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, "announcements/create.html")

    def test_president_can_open_announcement_form(self):
        self.client.force_login(self.president)

        response = self.client.get(self.url)

        self.assertEqual(response.status_code, 200)

    def test_officer_can_publish_announcement(self):
        self.client.force_login(self.officer)

        response = self.client.post(
            self.url,
            self.announcement_data(),
        )

        self.assertRedirects(response, self.url)

        announcement = Announcement.objects.get()
        self.assertEqual(announcement.author, self.officer)
        self.assertEqual(announcement.server, self.server)
        self.assertEqual(announcement.subject_channel, self.channel)
        self.assertEqual(announcement.tag, AnnouncementTag.QUIZ)

    def test_president_can_publish_announcement(self):
        self.client.force_login(self.president)

        response = self.client.post(
            self.url,
            self.announcement_data(),
        )

        self.assertRedirects(response, self.url)

        announcement = Announcement.objects.get()
        self.assertEqual(announcement.author, self.president)

    def test_student_cannot_open_announcement_form(self):
        self.client.force_login(self.student)

        response = self.client.get(self.url)

        self.assertEqual(response.status_code, 404)

    def test_student_cannot_publish_announcement(self):
        self.client.force_login(self.student)

        response = self.client.post(
            self.url,
            self.announcement_data(),
        )

        self.assertEqual(response.status_code, 404)
        self.assertEqual(Announcement.objects.count(), 0)

    def test_unverified_user_cannot_publish_announcement(self):
        self.client.force_login(self.unverified)

        response = self.client.post(
            self.url,
            self.announcement_data(),
        )

        self.assertEqual(response.status_code, 403)
        self.assertEqual(Announcement.objects.count(), 0)
