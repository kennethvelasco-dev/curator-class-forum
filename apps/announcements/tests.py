
"""Tests for announcement forms and publishing permissions."""

import uuid

from django.contrib.auth import get_user_model
from django.db import IntegrityError, transaction
from django.test import TestCase
from django.urls import reverse

from apps.announcements.forms import AnnouncementForm
from apps.announcements.models import Announcement, AnnouncementTag, ClassStatus
from apps.channels.models import Channel, ChannelType
from apps.servers.models import (
    Membership,
    MembershipRole,
    MembershipStatus,
    MembershipSubject,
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
            "submission_id": str(uuid.uuid4()),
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
            "submission_id": str(uuid.uuid4()),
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

        self.assertRedirects(response, self.channel_announcements_url())

        announcement = Announcement.objects.get()
        self.assertEqual(announcement.author, self.officer)
        self.assertEqual(announcement.subject_channel.server, self.server)
        self.assertEqual(announcement.subject_channel, self.channel)
        self.assertEqual(announcement.tag, AnnouncementTag.QUIZ)

    def test_president_can_publish_announcement(self):
        self.client.force_login(self.president)

        response = self.client.post(
            self.url,
            self.announcement_data(),
        )

        self.assertRedirects(response, self.channel_announcements_url())

        announcement = Announcement.objects.get()
        self.assertEqual(announcement.author, self.president)

    def test_duplicate_submission_does_not_create_another_announcement(self):
        self.client.force_login(self.officer)
        data = self.announcement_data()

        first_response = self.client.post(self.url, data)
        second_response = self.client.post(self.url, data)

        self.assertRedirects(first_response, self.channel_announcements_url())
        self.assertRedirects(second_response, self.channel_announcements_url())
        self.assertEqual(Announcement.objects.count(), 1)

    def test_submission_uuid_cannot_be_reused_by_another_user(self):
        data = self.announcement_data()

        self.client.force_login(self.officer)
        first_response = self.client.post(self.url, data)
        self.assertRedirects(first_response, self.channel_announcements_url())

        self.client.force_login(self.president)
        second_response = self.client.post(self.url, data)

        self.assertEqual(second_response.status_code, 200)
        self.assertEqual(Announcement.objects.count(), 1)

    def test_removed_officer_cannot_publish_announcement(self):
        self.client.force_login(self.officer)

        Membership.objects.filter(
            user=self.officer,
            server=self.server,
        ).update(status=MembershipStatus.REMOVED)

        response = self.client.post(
            self.url,
            self.announcement_data(),
        )

        self.assertEqual(response.status_code, 404)
        self.assertEqual(Announcement.objects.count(), 0)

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
    def create_published_announcement(self):
        return Announcement.objects.create(
            subject_channel=self.channel,
            author=self.officer,
            title="Published Class Update",
            body="The next class will cover chapter two.",
            tag=AnnouncementTag.GENERAL,
            class_status="",
            event_date="2026-12-10",
            event_time="09:30",
        )

    def channel_announcements_url(self):
        return reverse(
            "announcements:channel",
            kwargs={
                "server_id": self.server.pk,
                "channel_id": self.channel.pk,
            },
        )

    def test_enrolled_student_can_read_channel_announcements(self):
        membership = Membership.objects.get(
            user=self.student,
            server=self.server,
        )
        MembershipSubject.objects.create(
            membership=membership,
            subject_code="CS101",
            subject_name="Computer Science",
        )
        self.create_published_announcement()
        self.client.force_login(self.student)

        response = self.client.get(self.channel_announcements_url())

        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, "announcements/channel.html")
        self.assertContains(response, "Published Class Update")
        self.assertContains(response, "chapter two")

    def test_unenrolled_student_cannot_read_channel_announcements(self):
        self.create_published_announcement()
        self.client.force_login(self.student)

        response = self.client.get(self.channel_announcements_url())

        self.assertEqual(response.status_code, 404)

    def test_officer_can_read_channel_announcements(self):
        self.create_published_announcement()
        self.client.force_login(self.officer)

        response = self.client.get(self.channel_announcements_url())

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Published Class Update")

    def test_president_can_read_channel_announcements(self):
        self.create_published_announcement()
        self.client.force_login(self.president)

        response = self.client.get(self.channel_announcements_url())

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Published Class Update")

class AnnouncementDatabaseConstraintTests(TestCase):
    def setUp(self):
        self.author = User.objects.create_user(
            email="database-test@example.com",
            password="test-password",
            full_name="Database Test",
            is_email_verified=True,
        )
        self.server = Server.objects.create(
            name="Database Test Class",
            slug="database-test-class",
            created_by=self.author,
        )
        self.subject_channel = Channel.objects.create(
            server=self.server,
            name="Computer Science",
            slug="CS101",
            subject_code="CS101",
            channel_type=ChannelType.SUBJECT,
        )
        self.default_channel = Channel.objects.create(
            server=self.server,
            name="Announcements",
            slug="announcements",
            channel_type=ChannelType.ANNOUNCEMENTS,
        )

    def create_announcement(self, **overrides):
        values = {
            "subject_channel": self.subject_channel,
            "author": self.author,
            "title": "Database Test Announcement",
            "body": "Testing database constraints.",
            "tag": AnnouncementTag.GENERAL,
            "class_status": "",
            "event_date": "2026-12-10",
            "event_time": "09:30",
        }
        values.update(overrides)
        return Announcement.objects.create(**values)

    def test_database_rejects_announcement_for_default_channel(self):
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                self.create_announcement(
                    subject_channel=self.default_channel,
                )

    def test_database_prevents_subject_channel_type_change_with_announcements(self):
        self.create_announcement()

        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                Channel.objects.filter(
                    pk=self.subject_channel.pk,
                ).update(
                    channel_type=ChannelType.CALENDAR,
                    subject_code=None,
                    subject_code_normalized=None,
                )

    def test_database_rejects_updating_announcement_to_default_channel(self):
        announcement = self.create_announcement()

        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                Announcement.objects.filter(
                    pk=announcement.pk,
                ).update(
                    subject_channel=self.default_channel,
                )

    def test_database_rejects_missing_schedule_values(self):
        for field in ("event_date", "event_time"):
            with self.subTest(field=field):
                values = {
                    "subject_channel": self.subject_channel,
                    "author": self.author,
                    "title": "Missing Schedule",
                    "body": "Testing required schedule values.",
                    "tag": AnnouncementTag.GENERAL,
                    "class_status": "",
                    "event_date": "2026-12-10",
                    "event_time": "09:30",
                }
                values[field] = None

                with self.assertRaises(IntegrityError):
                    with transaction.atomic():
                        Announcement.objects.create(**values)

    def test_database_rejects_invalid_announcement_tag(self):
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                self.create_announcement(tag="invalid_tag")

    def test_database_rejects_invalid_class_status(self):
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                self.create_announcement(
                    tag=AnnouncementTag.CLASS_STATUS,
                    class_status="invalid_status",
                )

    def test_database_rejects_class_status_for_non_status_tag(self):
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                self.create_announcement(
                    tag=AnnouncementTag.QUIZ,
                    class_status=ClassStatus.HELD,
                )
