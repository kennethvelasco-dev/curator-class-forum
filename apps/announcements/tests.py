
"""Tests for announcement forms and publishing permissions."""

import sqlite3
import uuid
from html.parser import HTMLParser
from urllib.parse import parse_qs, urlparse
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core import signing
from django.db import (
    IntegrityError,
    OperationalError,
    ProgrammingError,
    connection,
    transaction,
)
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from apps.announcements import services as announcement_services
from apps.announcements.forms import AnnouncementForm
from apps.announcements.models import (
    CALENDAR_TAGS,
    Announcement,
    AnnouncementTag,
    CalendarEvent,
    ClassStatus,
)
from apps.announcements.pagination import ANNOUNCEMENT_CURSOR_SALT
from apps.channels.models import Channel, ChannelType
from apps.discussions.models import Thread
from apps.notifications.models import Notification
from apps.notifications import services as notification_services
from apps.servers.models import (
    Membership,
    MembershipRole,
    MembershipStatus,
    MembershipSubject,
    Server,
)


User = get_user_model()


class SimulatedSQLiteError(Exception):
    def __init__(self, error_code):
        super().__init__("simulated SQLite database error")
        self.sqlite_errorcode = error_code


class AnnouncementArticleParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.articles = {}
        self.current_article_id = None

    def handle_starttag(self, tag, attrs):
        if tag == "article":
            article_id = dict(attrs).get("id", "")
            if article_id.startswith("announcement-"):
                self.current_article_id = article_id
                self.articles[article_id] = []

    def handle_data(self, data):
        if self.current_article_id is not None:
            self.articles[self.current_article_id].append(data)

    def handle_endtag(self, tag):
        if tag == "article":
            self.current_article_id = None


class AnnouncementPaginationLinkParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.in_subject_announcement_pagination = False
        self.links = {}

    def handle_starttag(self, tag, attrs):
        attributes = dict(attrs)
        if tag == "nav":
            self.in_subject_announcement_pagination = (
                attributes.get("aria-label")
                == "Subject announcement pagination"
            )
        elif self.in_subject_announcement_pagination and tag == "a":
            self.links[attributes.get("rel")] = attributes.get("href")

    def handle_endtag(self, tag):
        if tag == "nav":
            self.in_subject_announcement_pagination = False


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
            data=self.valid_data(tag=AnnouncementTag.QUIZ),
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

    def test_form_rejects_blank_required_title_and_body(self):
        form = AnnouncementForm(
            data=self.valid_data(title="", body=""),
            server=self.server,
        )

        self.assertFalse(form.is_valid())
        self.assertIn("title", form.errors)
        self.assertIn("body", form.errors)

    def test_form_enforces_title_and_location_length_boundaries(self):
        boundary_cases = (
            ("title", 255, True),
            ("title", 256, False),
            ("location_or_link", 500, True),
            ("location_or_link", 501, False),
        )

        for field, length, expected_validity in boundary_cases:
            with self.subTest(field=field, length=length):
                form = AnnouncementForm(
                    data=self.valid_data(**{field: "x" * length}),
                    server=self.server,
                )

                self.assertEqual(form.is_valid(), expected_validity, form.errors)

    def test_form_accepts_leap_day_and_clock_boundaries(self):
        for event_date, event_time in (
            ("2028-02-29", "00:00"),
            ("2026-12-31", "23:59"),
        ):
            with self.subTest(event_date=event_date, event_time=event_time):
                form = AnnouncementForm(
                    data=self.valid_data(
                        tag=AnnouncementTag.QUIZ,
                        event_date=event_date,
                        event_time=event_time,
                    ),
                    server=self.server,
                )

                self.assertTrue(form.is_valid(), form.errors)

    def test_form_rejects_invalid_date_and_clock_boundaries(self):
        invalid_schedules = (
            (
                {"event_date": "2026-02-29", "event_time": "09:30"},
                "event_date",
            ),
            (
                {"event_date": "2026-12-10", "event_time": "24:00"},
                "event_time",
            ),
        )

        for schedule, expected_error in invalid_schedules:
            with self.subTest(schedule=schedule):
                form = AnnouncementForm(
                    data=self.valid_data(
                        tag=AnnouncementTag.QUIZ,
                        **schedule,
                    ),
                    server=self.server,
                )

                self.assertFalse(form.is_valid())
                self.assertIn(expected_error, form.errors)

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

    def test_dated_announcement_tags_require_date_and_time(self):
        for tag in CALENDAR_TAGS:
            with self.subTest(tag=tag):
                form = AnnouncementForm(
                    data=self.valid_data(
                        tag=tag,
                        class_status=(
                            ClassStatus.HELD
                            if tag == AnnouncementTag.CLASS_STATUS
                            else ""
                        ),
                        event_date="",
                        event_time="",
                    ),
                    server=self.server,
                )

                self.assertFalse(form.is_valid())
                self.assertIn("event_date", form.errors)
                self.assertIn("event_time", form.errors)

    def test_general_and_learning_material_allow_missing_date_and_time(self):
        for tag in (
            AnnouncementTag.GENERAL,
            AnnouncementTag.LEARNING_MATERIAL,
        ):
            with self.subTest(tag=tag):
                form = AnnouncementForm(
                    data=self.valid_data(tag=tag),
                    server=self.server,
                )

                self.assertTrue(form.is_valid(), form.errors)
                self.assertIsNone(form.cleaned_data["event_date"])
                self.assertIsNone(form.cleaned_data["event_time"])

    def test_optional_schedule_fields_must_be_provided_together(self):
        partial_schedules = (
            ({"event_date": "2026-12-10", "event_time": ""}, "event_time"),
            ({"event_date": "", "event_time": "09:30"}, "event_date"),
        )

        for schedule, expected_error in partial_schedules:
            with self.subTest(schedule=schedule):
                form = AnnouncementForm(
                    data=self.valid_data(
                        tag=AnnouncementTag.GENERAL,
                        **schedule,
                    ),
                    server=self.server,
                )

                self.assertFalse(form.is_valid())
                self.assertIn(expected_error, form.errors)

    def test_all_class_status_subchoices_are_valid(self):
        for class_status in ClassStatus.values:
            with self.subTest(class_status=class_status):
                form = AnnouncementForm(
                    data=self.valid_data(
                        tag=AnnouncementTag.CLASS_STATUS,
                        class_status=class_status,
                        event_date="2026-12-10",
                        event_time="09:30",
                    ),
                    server=self.server,
                )

                self.assertTrue(form.is_valid(), form.errors)

    def test_non_class_status_announcement_rejects_class_status(self):
        form = AnnouncementForm(
            data=self.valid_data(
                tag=AnnouncementTag.QUIZ,
                class_status=ClassStatus.HELD,
                event_date="2026-12-10",
                event_time="09:30",
            ),
            server=self.server,
        )

        self.assertFalse(form.is_valid())
        self.assertIn("class_status", form.errors)

    def test_form_rejects_unsupported_announcement_tag(self):
        form = AnnouncementForm(
            data=self.valid_data(
                tag="unsupported",
                event_date="2026-12-10",
                event_time="09:30",
            ),
            server=self.server,
        )

        self.assertFalse(form.is_valid())
        self.assertIn("tag", form.errors)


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
        self.announcements_channel = Channel.objects.create(
            server=self.server,
            name="Announcements",
            slug="announcements",
            channel_type=ChannelType.ANNOUNCEMENTS,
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

    def announcement_edit_data(self, announcement, **overrides):
        data = {
            "submission_id": str(uuid.uuid4()),
            "version_token": "",
            "subject_channel": announcement.subject_channel_id,
            "title": announcement.title,
            "body": announcement.body,
            "tag": announcement.tag,
            "class_status": announcement.class_status,
            "event_date": "2026-12-10",
            "event_time": "09:30",
            "location_or_link": announcement.location_or_link,
        }
        data.update(overrides)
        return data

    def announcement_edit_version_token(self, announcement):
        response = self.client.get(self.announcement_edit_url(announcement))
        self.assertEqual(response.status_code, 200)
        return response.context["version_token"]

    def announcement_edit_url(self, announcement, server=None):
        return reverse(
            "announcements:edit",
            kwargs={
                "server_id": (server or self.server).pk,
                "announcement_id": announcement.pk,
            },
        )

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

    def test_each_announcement_tag_can_be_published(self):
        self.client.force_login(self.officer)

        for tag in AnnouncementTag.values:
            with self.subTest(tag=tag):
                data = self.announcement_data()
                title = f"Announcement for {tag}"
                data["title"] = title
                data["tag"] = tag
                if tag == AnnouncementTag.CLASS_STATUS:
                    data["class_status"] = ClassStatus.HELD

                response = self.client.post(self.url, data)

                self.assertRedirects(
                    response,
                    self.channel_announcements_url(),
                )
                announcement = Announcement.objects.get(title=title)
                self.assertEqual(announcement.tag, tag)

        self.assertEqual(Announcement.objects.count(), len(AnnouncementTag))

    def test_invalid_submission_does_not_publish_announcement(self):
        self.client.force_login(self.officer)
        data = self.announcement_data()
        data["event_date"] = ""

        response = self.client.post(self.url, data)

        self.assertEqual(response.status_code, 200)
        self.assertIn("event_date", response.context["form"].errors)
        self.assertEqual(Announcement.objects.count(), 0)

    def test_unsupported_tag_submission_creates_no_announcement_or_notification(
        self,
    ):
        self.client.force_login(self.officer)
        data = self.announcement_data()
        data["tag"] = "unsupported"

        response = self.client.post(self.url, data)

        self.assertEqual(response.status_code, 200)
        self.assertIn("tag", response.context["form"].errors)
        self.assertEqual(Announcement.objects.count(), 0)
        self.assertEqual(Notification.objects.count(), 0)

    def test_published_announcement_is_immediately_available_in_feed(self):
        self.client.force_login(self.officer)
        publish_response = self.client.post(
            self.url,
            self.announcement_data(),
        )
        self.assertRedirects(
            publish_response,
            self.channel_announcements_url(),
        )

        feed_response = self.client.get(self.channel_announcements_url())

        self.assertEqual(feed_response.status_code, 200)
        self.assertContains(feed_response, "Upcoming Quiz")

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
        self.assertEqual(Notification.objects.count(), 1)

    def test_publishing_notifies_only_active_members_with_subject_access(self):
        student_membership = Membership.objects.get(
            user=self.student,
            server=self.server,
        )
        MembershipSubject.objects.create(
            membership=student_membership,
            subject_code=self.channel.subject_code,
        )
        restricted_student = self.create_user("restricted-student")
        self.add_membership(restricted_student, MembershipRole.STUDENT)
        unverified_membership = self.add_membership(
            self.unverified,
            MembershipRole.STUDENT,
        )
        MembershipSubject.objects.create(
            membership=unverified_membership,
            subject_code=self.channel.subject_code,
        )
        inactive_student = self.create_user("inactive-student")
        inactive_student.is_active = False
        inactive_student.save(update_fields=("is_active",))
        inactive_membership = self.add_membership(
            inactive_student,
            MembershipRole.STUDENT,
        )
        MembershipSubject.objects.create(
            membership=inactive_membership,
            subject_code=self.channel.subject_code,
        )
        other_server = Server.objects.create(
            name="Other Class",
            slug="other-class",
            created_by=self.president,
        )
        external_student = self.create_user("external-student")
        external_membership = Membership.objects.create(
            user=external_student,
            server=other_server,
            role=MembershipRole.STUDENT,
        )
        MembershipSubject.objects.create(
            membership=external_membership,
            subject_code=self.channel.subject_code,
        )
        self.client.force_login(self.officer)

        response = self.client.post(self.url, self.announcement_data())

        self.assertRedirects(response, self.channel_announcements_url())
        announcement = Announcement.objects.get()
        notifications = list(
            Notification.objects.filter(announcement=announcement)
            .select_related("user")
        )

        self.assertEqual(
            {notification.user_id for notification in notifications},
            {self.president.pk, self.student.pk},
        )
        self.assertTrue(
            all(
                notification.kind
                == Notification.Kind.ANNOUNCEMENT_PUBLISHED
                and not notification.is_read
                and notification.target_url
                == reverse(
                    "channels:subject",
                    kwargs={
                        "server_id": self.server.pk,
                        "channel_id": self.channel.pk,
                    },
                )
                for notification in notifications
            )
        )
        self.assertFalse(
            Notification.objects.filter(user=self.officer).exists()
        )
        self.assertFalse(
            Notification.objects.filter(user=restricted_student).exists()
        )
        self.assertFalse(
            Notification.objects.filter(user=self.unverified).exists()
        )
        self.assertFalse(
            Notification.objects.filter(user=inactive_student).exists()
        )
        self.assertFalse(
            Notification.objects.filter(user=external_student).exists()
        )
        self.assertTrue(
            all(
                self.officer.email not in notification.message
                for notification in notifications
            )
        )

    def test_editing_announcement_notifies_accessible_recipients(self):
        student_membership = Membership.objects.get(
            user=self.student,
            server=self.server,
        )
        MembershipSubject.objects.create(
            membership=student_membership,
            subject_code=self.channel.subject_code,
        )
        self.client.force_login(self.officer)
        publish_response = self.client.post(
            self.url,
            self.announcement_data(),
        )
        self.assertRedirects(
            publish_response,
            self.channel_announcements_url(),
        )
        announcement = Announcement.objects.get()
        version_token = self.announcement_edit_version_token(announcement)

        edit_response = self.client.post(
            self.announcement_edit_url(announcement),
            self.announcement_edit_data(
                announcement,
                version_token=version_token,
                title="Updated Quiz",
            ),
        )

        self.assertRedirects(edit_response, self.channel_announcements_url())
        announcement.refresh_from_db()
        edited_notifications = list(
            Notification.objects.filter(
                announcement=announcement,
                kind=Notification.Kind.ANNOUNCEMENT_EDITED,
            )
        )
        self.assertEqual(announcement.title, "Updated Quiz")
        self.assertEqual(
            {notification.user_id for notification in edited_notifications},
            {self.president.pk, self.student.pk},
        )
        self.assertTrue(
            all(
                notification.announcement_id == announcement.pk
                and not notification.is_read
                and notification.target_url
                == reverse(
                    "channels:subject",
                    kwargs={
                        "server_id": self.server.pk,
                        "channel_id": self.channel.pk,
                    },
                )
                for notification in edited_notifications
            )
        )
        self.assertFalse(
            Notification.objects.filter(
                user=self.officer,
                kind=Notification.Kind.ANNOUNCEMENT_EDITED,
            ).exists()
        )

    def test_publish_notification_failure_rolls_back_announcement_and_event(self):
        self.client.force_login(self.officer)
        original_dispatch = notification_services.notify_announcement_published

        def dispatch_then_fail(announcement):
            created = original_dispatch(announcement)
            self.assertTrue(created)
            raise RuntimeError("simulated notification failure")

        with patch(
            "apps.announcements.views.notify_announcement_published",
            side_effect=dispatch_then_fail,
        ):
            with self.assertRaisesRegex(
                RuntimeError,
                "simulated notification failure",
            ):
                self.client.post(self.url, self.announcement_data())

        self.assertEqual(Announcement.objects.count(), 0)
        self.assertEqual(CalendarEvent.objects.count(), 0)
        self.assertEqual(Notification.objects.count(), 0)

    def test_edit_notification_failure_rolls_back_announcement_and_event(self):
        self.client.force_login(self.officer)
        publish_response = self.client.post(
            self.url,
            self.announcement_data(),
        )
        self.assertRedirects(
            publish_response,
            self.channel_announcements_url(),
        )
        announcement = Announcement.objects.get()
        event = CalendarEvent.objects.get(announcement=announcement)
        version_token = self.announcement_edit_version_token(announcement)
        original_dispatch = notification_services.notify_announcement_edited

        def dispatch_then_fail(edited_announcement, *, version_token):
            created = original_dispatch(
                edited_announcement,
                version_token=version_token,
            )
            self.assertTrue(created)
            raise RuntimeError("simulated notification failure")

        with patch.object(
            announcement_services,
            "notify_announcement_edited",
            side_effect=dispatch_then_fail,
        ):
            with self.assertRaisesRegex(
                RuntimeError,
                "simulated notification failure",
            ):
                self.client.post(
                    self.announcement_edit_url(announcement),
                    self.announcement_edit_data(
                        announcement,
                        version_token=version_token,
                        title="Updated Quiz",
                        event_date="2026-12-17",
                    ),
                )

        announcement.refresh_from_db()
        event.refresh_from_db()
        self.assertEqual(announcement.title, "Upcoming Quiz")
        self.assertEqual(announcement.event_date.isoformat(), "2026-12-10")
        self.assertEqual(event.announcement_id, announcement.pk)
        self.assertFalse(
            Notification.objects.filter(
                announcement=announcement,
                kind=Notification.Kind.ANNOUNCEMENT_EDITED,
            ).exists()
        )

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

    def create_published_announcement(self, channel=None, title=None):
        return Announcement.objects.create(
            subject_channel=channel or self.channel,
            author=self.officer,
            title=title or "Published Class Update",
            body="The next class will cover chapter two.",
            tag=AnnouncementTag.GENERAL,
            class_status="",
            event_date="2026-12-10",
            event_time="09:30",
        )

    def announcement_feed_url(self, server=None):
        return reverse(
            "announcements:feed",
            kwargs={"server_id": (server or self.server).pk},
        )

    def channel_announcements_url(self):
        return reverse(
            "announcements:channel",
            kwargs={
                "server_id": self.server.pk,
                "channel_id": self.channel.pk,
            },
        )

    def subject_page_url(self, channel=None, server=None):
        return reverse(
            "channels:subject",
            kwargs={
                "server_id": (server or self.server).pk,
                "channel_id": (channel or self.channel).pk,
            },
        )

    def test_central_feed_groups_subjects_and_omits_empty_groups(self):
        algebra = Channel.objects.create(
            server=self.server,
            name="Algebra",
            slug="MATH101",
            subject_code="MATH101",
            channel_type=ChannelType.SUBJECT,
        )
        Channel.objects.create(
            server=self.server,
            name="Biology",
            slug="BIO101",
            subject_code="BIO101",
            channel_type=ChannelType.SUBJECT,
        )
        self.create_published_announcement(title="Computer Science notice")
        self.create_published_announcement(
            title="Second Computer Science notice",
        )
        self.create_published_announcement(
            channel=algebra,
            title="Algebra notice",
        )
        self.client.force_login(self.officer)

        response = self.client.get(self.announcement_feed_url())

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            [group["subject"].name for group in response.context["groups"]],
            ["Algebra", "Computer Science"],
        )
        self.assertEqual(len(response.context["groups"]), 2)
        computer_science_group = next(
            group
            for group in response.context["groups"]
            if group["subject"] == self.channel
        )
        self.assertCountEqual(
            [
                announcement.title
                for announcement in computer_science_group["announcements"]
            ],
            ["Computer Science notice", "Second Computer Science notice"],
        )
        self.assertContains(response, "Algebra notice")
        self.assertContains(response, "Computer Science notice")
        self.assertContains(response, "Second Computer Science notice")
        self.assertNotContains(response, "Biology")

    def test_student_central_feed_only_shows_approved_subjects(self):
        algebra = Channel.objects.create(
            server=self.server,
            name="Algebra",
            slug="MATH101",
            subject_code="MATH101",
            channel_type=ChannelType.SUBJECT,
        )
        membership = Membership.objects.get(
            user=self.student,
            server=self.server,
        )
        MembershipSubject.objects.create(
            membership=membership,
            subject_code="CS101",
            subject_name="Computer Science",
        )
        self.create_published_announcement(title="Enrolled subject notice")
        self.create_published_announcement(
            channel=algebra,
            title="Unenrolled subject notice",
        )
        self.client.force_login(self.student)

        response = self.client.get(self.announcement_feed_url())

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Enrolled subject notice")
        self.assertNotContains(response, "Unenrolled subject notice")

    def test_central_feed_requires_access_to_server_announcements_channel(self):
        visitor = self.create_user("visitor")
        self.client.force_login(visitor)

        response = self.client.get(self.announcement_feed_url())

        self.assertEqual(response.status_code, 404)

    def test_active_president_can_read_announcements_from_own_subjects(self):
        algebra = Channel.objects.create(
            server=self.server,
            name="Algebra",
            slug="MATH101",
            subject_code="MATH101",
            channel_type=ChannelType.SUBJECT,
        )
        self.create_published_announcement(title="Computer Science update")
        self.create_published_announcement(
            channel=algebra,
            title="Algebra update",
        )
        self.client.force_login(self.president)

        response = self.client.get(self.announcement_feed_url())

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            [group["subject"].name for group in response.context["groups"]],
            ["Algebra", "Computer Science"],
        )
        self.assertContains(response, "Algebra update")
        self.assertContains(response, "Computer Science update")

    def test_central_feed_isolated_from_other_servers(self):
        other_server = Server.objects.create(
            name="Other Class",
            slug="other-class",
            created_by=self.president,
        )
        Membership.objects.create(
            user=self.officer,
            server=other_server,
            role=MembershipRole.OFFICER,
        )
        other_channel = Channel.objects.create(
            server=other_server,
            name="Physics",
            slug="PHY101",
            subject_code="PHY101",
            channel_type=ChannelType.SUBJECT,
        )
        self.create_published_announcement(
            title="Current server notice",
        )
        self.create_published_announcement(
            channel=other_channel,
            title="Other server notice",
        )
        self.client.force_login(self.officer)

        response = self.client.get(self.announcement_feed_url())

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Current server notice")
        self.assertNotContains(response, "Other server notice")

    def test_central_feed_paginates_twenty_rows_in_stable_order(self):
        announcements = [
            self.create_published_announcement(title=f"Notice {index:02}")
            for index in range(21)
        ]
        fixed_time = timezone.now()
        Announcement.objects.filter(
            pk__in=[item.pk for item in announcements],
        ).update(created_at=fixed_time)
        expected_ids = list(
            Announcement.objects.filter(subject_channel=self.channel)
            .order_by("-created_at", "-pk")
            .values_list("pk", flat=True)
        )
        self.client.force_login(self.officer)

        first_page = self.client.get(self.announcement_feed_url())
        second_page = self.client.get(
            self.announcement_feed_url()
            + first_page.context["feed_page"].next_url
        )

        self.assertEqual(first_page.status_code, 200)
        self.assertEqual(second_page.status_code, 200)
        self.assertEqual(first_page.context["feed_page"].paginator.per_page, 20)
        self.assertEqual(
            [item.pk for item in first_page.context["feed_page"].object_list],
            expected_ids[:20],
        )
        self.assertEqual(
            [item.pk for item in second_page.context["feed_page"].object_list],
            expected_ids[20:],
        )
        self.assertEqual(
            self.client.get(
                self.announcement_feed_url(),
                {"page": "2"},
            ).status_code,
            404,
        )
        self.assertEqual(
            self.client.get(
                self.announcement_feed_url(),
                {"page": "3"},
            ).status_code,
            404,
        )
        self.assertEqual(
            self.client.get(
                self.announcement_feed_url(),
                {"page": "9" * 5000},
            ).status_code,
            404,
        )

    def test_central_feed_cursor_rejects_reuse_with_a_different_page(self):
        for index in range(21):
            self.create_published_announcement(title=f"Cursor notice {index:02}")
        self.client.force_login(self.officer)

        first_page = self.client.get(self.announcement_feed_url())
        self.assertEqual(first_page.status_code, 200)
        cursor = parse_qs(
            urlparse(first_page.context["feed_page"].next_url).query
        )["cursor"][0]
        response = self.client.get(
            self.announcement_feed_url(),
            {"page": "3", "cursor": cursor},
        )

        self.assertEqual(response.status_code, 404)

    def test_central_feed_cursor_rejects_missing_invalid_or_tampered_page(self):
        for index in range(21):
            self.create_published_announcement(title=f"Cursor notice {index:02}")
        self.client.force_login(self.officer)

        first_page = self.client.get(self.announcement_feed_url())
        self.assertEqual(first_page.status_code, 200)
        cursor = parse_qs(
            urlparse(first_page.context["feed_page"].next_url).query
        )["cursor"][0]
        payload = signing.loads(cursor, salt=ANNOUNCEMENT_CURSOR_SALT)
        invalid_payloads = []
        missing_page = payload.copy()
        missing_page.pop("page")
        invalid_payloads.append(("missing", missing_page))
        invalid_page = payload.copy()
        invalid_page["page"] = "2"
        invalid_payloads.append(("invalid", invalid_page))

        for label, invalid_cursor_payload in invalid_payloads:
            with self.subTest(page_value=label):
                invalid_cursor = signing.dumps(
                    invalid_cursor_payload,
                    salt=ANNOUNCEMENT_CURSOR_SALT,
                    compress=True,
                )
                response = self.client.get(
                    self.announcement_feed_url(),
                    {"page": "2", "cursor": invalid_cursor},
                )
                self.assertEqual(response.status_code, 404)

        signed_payload, signature = cursor.rsplit(":", 1)
        tampered_signature = (
            "A" if signature[0] != "A" else "B"
        ) + signature[1:]
        tampered_cursor = "{}:{}".format(
            signed_payload,
            tampered_signature,
        )
        response = self.client.get(
            self.announcement_feed_url(),
            {"page": "2", "cursor": tampered_cursor},
        )
        self.assertEqual(response.status_code, 404)

    def test_central_feed_cursor_survives_publish_move_and_delete(self):
        original_announcements = [
            self.create_published_announcement(title=f"Notice {index:02}")
            for index in range(25)
        ]
        fixed_time = timezone.now()
        Announcement.objects.filter(
            pk__in=[item.pk for item in original_announcements],
        ).update(created_at=fixed_time)
        original_ids = list(
            Announcement.objects.filter(subject_channel=self.channel)
            .order_by("-created_at", "-pk")
            .values_list("pk", flat=True)
        )
        self.client.force_login(self.officer)

        first_page = self.client.get(self.announcement_feed_url())
        self.assertEqual(first_page.status_code, 200)
        self.assertTrue(first_page.context["feed_page"].has_next())

        moved_announcement = first_page.context["feed_page"].object_list[0]
        deleted_announcement = first_page.context["feed_page"].object_list[1]
        later_subject = Channel.objects.create(
            server=self.server,
            name="Zoology",
            slug="BIO101",
            subject_code="BIO101",
            channel_type=ChannelType.SUBJECT,
        )
        Announcement.objects.filter(pk=moved_announcement.pk).update(
            subject_channel=later_subject,
        )
        Announcement.objects.filter(pk=deleted_announcement.pk).delete()
        self.create_published_announcement(title="Newer announcement")

        second_page = self.client.get(
            self.announcement_feed_url()
            + first_page.context["feed_page"].next_url
        )

        self.assertEqual(second_page.status_code, 200)
        self.assertEqual(
            [announcement.pk for announcement in second_page.context["feed_page"].object_list],
            original_ids[20:],
        )

    def test_previous_cursor_on_page_one_does_not_expose_another_previous_page(self):
        for index in range(21):
            self.create_published_announcement(title=f"Boundary notice {index:02}")
        self.client.force_login(self.officer)

        first_page = self.client.get(self.announcement_feed_url())
        self.assertEqual(first_page.status_code, 200)
        second_page = self.client.get(
            self.announcement_feed_url()
            + first_page.context["feed_page"].next_url
        )
        self.assertEqual(second_page.status_code, 200)
        self.assertEqual(second_page.context["feed_page"].number, 2)
        self.assertTrue(second_page.context["feed_page"].has_previous())
        self.assertTrue(second_page.context["feed_page"].previous_url)

        announcement_data = self.announcement_data()
        announcement_data["title"] = "New announcement after page load"
        publish_response = self.client.post(self.url, announcement_data)
        self.assertRedirects(publish_response, self.channel_announcements_url())
        self.assertEqual(Announcement.objects.count(), 22)

        page_one = self.client.get(
            self.announcement_feed_url()
            + second_page.context["feed_page"].previous_url
        )
        feed_page = page_one.context["feed_page"]

        self.assertEqual(page_one.status_code, 200)
        self.assertEqual(feed_page.number, 1)
        self.assertFalse(feed_page.has_previous())
        self.assertEqual(feed_page.previous_url, "")
        self.assertNotContains(page_one, 'rel="prev"')

    def test_subject_page_shows_announcement_without_creating_a_duplicate(self):
        announcement = self.create_published_announcement()
        self.client.force_login(self.officer)

        central_response = self.client.get(self.announcement_feed_url())
        subject_response = self.client.get(self.subject_page_url())

        self.assertEqual(central_response.status_code, 200)
        self.assertEqual(subject_response.status_code, 200)
        self.assertContains(central_response, announcement.title)
        self.assertContains(subject_response, announcement.title)
        self.assertContains(subject_response, "Officer")
        self.assertNotContains(subject_response, self.officer.email)
        self.assertEqual(
            Announcement.objects.filter(pk=announcement.pk).count(),
            1,
        )

    def test_inactive_announcement_author_displays_deleted_account(self):
        self.create_published_announcement()
        self.client.force_login(self.president)

        self.officer.is_active = False
        self.officer.save(update_fields=("is_active",))
        response = self.client.get(self.subject_page_url())

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Deleted account")
        self.assertNotContains(response, self.officer.full_name)

        self.officer.is_active = True
        self.officer.save(update_fields=("is_active",))
        restored_response = self.client.get(self.subject_page_url())

        self.assertEqual(restored_response.status_code, 200)
        self.assertContains(restored_response, self.officer.full_name)

    def test_enrolled_student_can_read_announcement_on_subject_page(self):
        membership = Membership.objects.get(
            user=self.student,
            server=self.server,
        )
        MembershipSubject.objects.create(
            membership=membership,
            subject_code=self.channel.subject_code,
            subject_name=self.channel.name,
        )
        self.create_published_announcement(title="Student-visible update")
        self.client.force_login(self.student)

        response = self.client.get(self.subject_page_url())

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Student-visible update")

    def test_subject_page_announcement_pagination_is_independent(self):
        announcements = [
            self.create_published_announcement(
                title=f"Subject notice {index:02}",
            )
            for index in range(21)
        ]
        Announcement.objects.filter(
            pk__in=[announcement.pk for announcement in announcements],
        ).update(created_at=timezone.now())
        self.client.force_login(self.officer)

        first_page = self.client.get(self.subject_page_url())
        response = self.client.get(
            self.subject_page_url()
            + first_page.context["announcement_pagination"]["next_url"]
        )

        self.assertEqual(first_page.status_code, 200)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["pagination"]["number"], 1)
        self.assertEqual(response.context["announcement_page"].number, 2)
        self.assertContains(response, "Subject notice 00")
        self.assertNotContains(response, "Subject notice 20")

    def test_subject_feed_cursor_rejects_reuse_with_a_different_page(self):
        for index in range(21):
            self.create_published_announcement(title=f"Cursor notice {index:02}")
        self.client.force_login(self.officer)

        first_page = self.client.get(self.subject_page_url())
        self.assertEqual(first_page.status_code, 200)
        query = parse_qs(
            urlparse(
                first_page.context["announcement_pagination"]["next_url"]
            ).query
        )
        response = self.client.get(
            self.subject_page_url(),
            {
                "page": query["page"][0],
                "snapshot": query["snapshot"][0],
                "announcement_page": "3",
                "announcement_cursor": query["announcement_cursor"][0],
            },
        )

        self.assertEqual(response.status_code, 404)

    def test_announcement_pagination_urls_preserve_discussion_page_and_snapshot(self):
        for index in range(41):
            self.create_published_announcement(
                title=f"Pagination update {index:02}",
            )
        for index in range(21):
            Thread.objects.create(
                channel=self.channel,
                author=self.officer,
                title=f"Discussion {index:02}",
                body="Discussion body.",
            )
        self.client.force_login(self.officer)
        initial_response = self.client.get(self.subject_page_url())
        snapshot = initial_response.context["pagination"]["snapshot"]

        discussion_page_two = self.client.get(
            self.subject_page_url()
            + initial_response.context["pagination"]["next_url"]
        )
        response = self.client.get(
            self.subject_page_url()
            + discussion_page_two.context["announcement_pagination"][
                "next_url"
            ]
        )

        self.assertEqual(discussion_page_two.status_code, 200)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["pagination"]["number"], 2)
        self.assertEqual(response.context["announcement_page"].number, 2)
        parser = AnnouncementPaginationLinkParser()
        parser.feed(response.content.decode())
        for key, expected_announcement_page in (
            ("prev", "1"),
            ("next", "3"),
        ):
            with self.subTest(pagination_link=key):
                self.assertIn(key, parser.links)
                query = parse_qs(
                    urlparse(parser.links[key]).query
                )
                self.assertEqual(
                    query["page"],
                    ["2"],
                )
                self.assertEqual(
                    query["snapshot"],
                    [snapshot],
                )
                self.assertEqual(
                    query["announcement_page"],
                    [expected_announcement_page],
                )
                self.assertTrue(query["announcement_cursor"][0])

    def test_unenrolled_student_cannot_read_subject_page_announcements(self):
        self.create_published_announcement()
        self.client.force_login(self.student)

        response = self.client.get(self.subject_page_url())

        self.assertEqual(response.status_code, 404)

    def test_edited_announcement_label_appears_in_both_feeds(self):
        announcement = self.create_published_announcement()
        announcement.is_edited = True
        announcement.save(update_fields=("is_edited",))
        self.client.force_login(self.officer)

        central_response = self.client.get(self.announcement_feed_url())
        subject_response = self.client.get(self.subject_page_url())

        for response in (central_response, subject_response):
            self.assertEqual(response.status_code, 200)
            parser = AnnouncementArticleParser()
            parser.feed(response.content.decode())
            self.assertIn(
                "(Edited)",
                "".join(parser.articles[f"announcement-{announcement.pk}"]),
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

    def test_officer_can_edit_announcement_in_place(self):
        announcement = self.create_published_announcement()
        self.client.force_login(self.officer)
        version_token = self.announcement_edit_version_token(announcement)
        original_author = announcement.author
        original_created_at = announcement.created_at
        original_pk = announcement.pk

        response = self.client.post(
            self.announcement_edit_url(announcement),
            self.announcement_edit_data(
                announcement,
                version_token=version_token,
                title="Updated Class Announcement",
                body="The updated class details.",
            ),
        )

        self.assertRedirects(response, self.channel_announcements_url())
        announcement.refresh_from_db()
        self.assertEqual(Announcement.objects.count(), 1)
        self.assertEqual(announcement.pk, original_pk)
        self.assertEqual(announcement.title, "Updated Class Announcement")
        self.assertEqual(announcement.author, original_author)
        self.assertEqual(announcement.created_at, original_created_at)
        self.assertTrue(announcement.is_edited)

    def test_president_can_edit_announcement(self):
        announcement = self.create_published_announcement()
        self.client.force_login(self.president)
        version_token = self.announcement_edit_version_token(announcement)

        response = self.client.post(
            self.announcement_edit_url(announcement),
            self.announcement_edit_data(
                announcement,
                version_token=version_token,
                title="President's Updated Announcement",
            ),
        )

        self.assertRedirects(response, self.channel_announcements_url())
        announcement.refresh_from_db()
        self.assertEqual(announcement.title, "President's Updated Announcement")
        self.assertTrue(announcement.is_edited)

    def test_authorized_member_can_open_edit_form(self):
        announcement = self.create_published_announcement()
        self.client.force_login(self.officer)

        response = self.client.get(self.announcement_edit_url(announcement))

        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, "announcements/create.html")
        self.assertContains(response, "Save Changes")
        self.assertEqual(
            response.context["form"].instance.pk,
            announcement.pk,
        )

    def test_invalid_edit_does_not_change_announcement_or_mark_it_edited(self):
        announcement = self.create_published_announcement()
        original_title = announcement.title
        self.client.force_login(self.officer)
        version_token = self.announcement_edit_version_token(announcement)
        data = self.announcement_edit_data(
            announcement,
            version_token=version_token,
            title="Invalid Updated Announcement",
            event_time="",
        )

        response = self.client.post(
            self.announcement_edit_url(announcement),
            data,
        )

        self.assertEqual(response.status_code, 200)
        self.assertIn("event_time", response.context["form"].errors)
        announcement.refresh_from_db()
        self.assertEqual(announcement.title, original_title)
        self.assertFalse(announcement.is_edited)

    def test_invalid_edit_response_preserves_the_submitted_version_token(self):
        announcement = self.create_published_announcement()
        self.client.force_login(self.officer)
        version_token = self.announcement_edit_version_token(announcement)

        response = self.client.post(
            self.announcement_edit_url(announcement),
            self.announcement_edit_data(
                announcement,
                version_token=version_token,
                event_time="",
            ),
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["version_token"], version_token)

    def test_invalid_edit_retry_cannot_overwrite_a_newer_database_version(self):
        announcement = self.create_published_announcement()
        self.client.force_login(self.officer)
        version_token = self.announcement_edit_version_token(announcement)
        invalid_data = self.announcement_edit_data(
            announcement,
            version_token=version_token,
            title="Stale editor draft",
            event_time="",
        )
        original_is_valid = AnnouncementForm.is_valid

        def validate_then_save_newer_edit(form):
            is_valid = original_is_valid(form)
            if not is_valid:
                Announcement.objects.filter(pk=announcement.pk).update(
                    title="Newer saved edit",
                    body="Saved by another editor.",
                    is_edited=True,
                )
            return is_valid

        with patch.object(
            AnnouncementForm,
            "is_valid",
            new=validate_then_save_newer_edit,
        ):
            invalid_response = self.client.post(
                self.announcement_edit_url(announcement),
                invalid_data,
            )

        self.assertEqual(invalid_response.status_code, 200)
        self.assertEqual(
            invalid_response.context["version_token"],
            version_token,
        )
        persisted = Announcement.objects.get(pk=announcement.pk)
        self.assertFalse(
            announcement_services.is_current_announcement_version(
                invalid_response.context["version_token"],
                persisted,
                self.server.pk,
            )
        )

        retry_data = invalid_data.copy()
        retry_data["event_time"] = "09:30"
        retry_response = self.client.post(
            self.announcement_edit_url(announcement),
            retry_data,
        )

        self.assertEqual(retry_response.status_code, 200)
        self.assertContains(retry_response, "changed after you opened it")
        persisted.refresh_from_db()
        self.assertEqual(persisted.title, "Newer saved edit")
        self.assertEqual(persisted.body, "Saved by another editor.")
        self.assertTrue(persisted.is_edited)

    def test_compare_and_swap_rejects_a_concurrent_saved_version(self):
        announcement = self.create_published_announcement()
        stale_snapshot = Announcement.objects.get(pk=announcement.pk)
        Announcement.objects.filter(pk=announcement.pk).update(
            title="Winning concurrent edit",
            is_edited=True,
        )

        updated_count = announcement_services._compare_and_swap_announcement(
            stale_snapshot,
            self.server.pk,
            {
                "title": "Losing concurrent edit",
                "is_edited": True,
            },
            using="default",
        )

        self.assertEqual(updated_count, 0)
        announcement.refresh_from_db()
        self.assertEqual(announcement.title, "Winning concurrent edit")
        self.assertTrue(announcement.is_edited)

    def test_sqlite_lock_conflict_returns_stale_response_without_losing_winner(self):
        if connection.vendor != "sqlite":
            self.skipTest("SQLite-specific lock handling.")

        announcement = self.create_published_announcement()
        Announcement.objects.filter(pk=announcement.pk).update(
            title="Winning saved edit",
            body="The committed winning version.",
            is_edited=True,
        )
        self.client.force_login(self.officer)
        version_token = self.announcement_edit_version_token(announcement)
        database_error = OperationalError("simulated SQLite busy")
        database_error.__cause__ = SimulatedSQLiteError(sqlite3.SQLITE_BUSY)

        with patch.object(
            announcement_services,
            "_compare_and_swap_announcement",
            side_effect=database_error,
        ):
            response = self.client.post(
                self.announcement_edit_url(announcement),
                self.announcement_edit_data(
                    announcement,
                    version_token=version_token,
                    title="Losing edit",
                ),
            )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "changed after you opened it")
        announcement.refresh_from_db()
        self.assertEqual(announcement.title, "Winning saved edit")
        self.assertEqual(announcement.body, "The committed winning version.")

    def test_unrelated_sqlite_operational_error_is_not_reported_as_stale(self):
        if connection.vendor != "sqlite":
            self.skipTest("SQLite-specific error classification.")

        announcement = self.create_published_announcement()
        self.client.force_login(self.officer)
        version_token = self.announcement_edit_version_token(announcement)
        database_error = OperationalError("simulated SQLite I/O failure")
        database_error.__cause__ = SimulatedSQLiteError(sqlite3.SQLITE_IOERR)

        with patch.object(
            announcement_services,
            "_compare_and_swap_announcement",
            side_effect=database_error,
        ):
            with self.assertRaises(OperationalError):
                self.client.post(
                    self.announcement_edit_url(announcement),
                    self.announcement_edit_data(
                        announcement,
                        version_token=version_token,
                        title="Should not be saved",
                    ),
                )

        announcement.refresh_from_db()
        self.assertEqual(announcement.title, "Published Class Update")
        self.assertFalse(announcement.is_edited)

    def test_stale_edit_form_cannot_overwrite_a_newer_edit(self):
        announcement = self.create_published_announcement()
        self.client.force_login(self.officer)

        first_form = self.client.get(self.announcement_edit_url(announcement))
        stale_form = self.client.get(self.announcement_edit_url(announcement))
        first_token = first_form.context["version_token"]
        stale_token = stale_form.context["version_token"]
        self.assertEqual(
            signing.loads(
                first_token,
                salt=announcement_services.VERSION_TOKEN_SALT,
            ),
            signing.loads(
                stale_token,
                salt=announcement_services.VERSION_TOKEN_SALT,
            ),
        )

        first_response = self.client.post(
            self.announcement_edit_url(announcement),
            self.announcement_edit_data(
                announcement,
                version_token=first_token,
                title="First editor title",
                body="First editor body",
            ),
        )
        self.assertRedirects(first_response, self.channel_announcements_url())

        stale_response = self.client.post(
            self.announcement_edit_url(announcement),
            self.announcement_edit_data(
                announcement,
                version_token=stale_token,
                title="Stale editor title",
                body="Stale editor body",
                event_date="2027-01-15",
            ),
        )

        self.assertEqual(stale_response.status_code, 200)
        self.assertContains(stale_response, "changed after you opened it")
        announcement.refresh_from_db()
        self.assertEqual(announcement.title, "First editor title")
        self.assertEqual(announcement.body, "First editor body")
        self.assertEqual(announcement.event_date.isoformat(), "2026-12-10")
        self.assertTrue(announcement.is_edited)

    def test_tampered_edit_version_token_is_rejected(self):
        announcement = self.create_published_announcement()
        self.client.force_login(self.officer)
        version_token = self.announcement_edit_version_token(announcement)

        response = self.client.post(
            self.announcement_edit_url(announcement),
            self.announcement_edit_data(
                announcement,
                version_token=f"{version_token}tampered",
                title="Tampered token edit",
            ),
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "changed after you opened it")
        announcement.refresh_from_db()
        self.assertEqual(announcement.title, "Published Class Update")
        self.assertFalse(announcement.is_edited)

    def test_no_op_edit_does_not_mark_announcement_as_edited(self):
        announcement = self.create_published_announcement()
        self.client.force_login(self.officer)
        version_token = self.announcement_edit_version_token(announcement)

        response = self.client.post(
            self.announcement_edit_url(announcement),
            self.announcement_edit_data(
                announcement,
                version_token=version_token,
            ),
        )

        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.url, self.channel_announcements_url())
        feed_response = self.client.get(response.url)
        self.assertContains(feed_response, "No changes were made.")
        announcement.refresh_from_db()
        self.assertFalse(announcement.is_edited)

    def test_edited_content_and_badge_are_visible_in_feed(self):
        announcement = self.create_published_announcement()
        self.client.force_login(self.officer)
        version_token = self.announcement_edit_version_token(announcement)

        edit_response = self.client.post(
            self.announcement_edit_url(announcement),
            self.announcement_edit_data(
                announcement,
                version_token=version_token,
                title="Edited Feed Announcement",
            ),
        )
        self.assertRedirects(edit_response, self.channel_announcements_url())

        feed_response = self.client.get(self.channel_announcements_url())

        self.assertContains(feed_response, "Edited Feed Announcement")
        self.assertContains(feed_response, "(Edited)")
        self.assertContains(feed_response, "Posted:")

    def test_feed_shows_edited_badge_only_for_edited_announcements(self):
        edited = self.create_published_announcement()
        edited.is_edited = True
        edited.save(update_fields=("is_edited",))
        unedited = self.create_published_announcement()
        self.client.force_login(self.officer)

        response = self.client.get(self.channel_announcements_url())

        parser = AnnouncementArticleParser()
        parser.feed(response.content.decode())
        self.assertIn(
            "(Edited)",
            "".join(parser.articles[f"announcement-{edited.pk}"]),
        )
        self.assertNotIn(
            "(Edited)",
            "".join(parser.articles[f"announcement-{unedited.pk}"]),
        )

    def test_edit_action_is_visible_only_to_authorized_members(self):
        announcement = self.create_published_announcement()
        self.client.force_login(self.officer)

        officer_response = self.client.get(self.channel_announcements_url())
        edit_link = f'href="{self.announcement_edit_url(announcement)}"'
        self.assertContains(officer_response, edit_link)

        membership = Membership.objects.get(
            user=self.student,
            server=self.server,
        )
        MembershipSubject.objects.create(
            membership=membership,
            subject_code=self.channel.subject_code,
            subject_name="Computer Science",
        )
        self.client.force_login(self.student)
        feed_response = self.client.get(self.channel_announcements_url())
        self.assertEqual(feed_response.status_code, 200)
        self.assertContains(feed_response, "Published Class Update")
        self.assertNotContains(feed_response, edit_link)

    def test_student_cannot_edit_announcement(self):
        announcement = self.create_published_announcement()
        membership = Membership.objects.get(
            user=self.student,
            server=self.server,
        )
        MembershipSubject.objects.create(
            membership=membership,
            subject_code=self.channel.subject_code,
            subject_name="Computer Science",
        )
        self.client.force_login(self.student)
        feed_response = self.client.get(self.channel_announcements_url())
        self.assertEqual(feed_response.status_code, 200)
        self.assertContains(feed_response, "Published Class Update")

        get_response = self.client.get(self.announcement_edit_url(announcement))
        post_response = self.client.post(
            self.announcement_edit_url(announcement),
            self.announcement_edit_data(
                announcement,
                title="Unauthorized Edit",
            ),
        )

        self.assertEqual(get_response.status_code, 404)
        self.assertEqual(post_response.status_code, 404)
        announcement.refresh_from_db()
        self.assertEqual(announcement.title, "Published Class Update")
        self.assertFalse(announcement.is_edited)

    def test_unauthenticated_user_cannot_edit_announcement(self):
        announcement = self.create_published_announcement()

        get_response = self.client.get(self.announcement_edit_url(announcement))
        post_response = self.client.post(
            self.announcement_edit_url(announcement),
            self.announcement_edit_data(
                announcement,
                title="Unauthenticated Edit",
            ),
        )

        self.assertEqual(get_response.status_code, 302)
        self.assertEqual(post_response.status_code, 302)
        announcement.refresh_from_db()
        self.assertEqual(announcement.title, "Published Class Update")
        self.assertFalse(announcement.is_edited)

    def test_unverified_user_cannot_edit_announcement(self):
        announcement = self.create_published_announcement()
        self.client.force_login(self.unverified)

        response = self.client.post(
            self.announcement_edit_url(announcement),
            self.announcement_edit_data(
                announcement,
                title="Unverified Edit",
            ),
        )

        self.assertEqual(response.status_code, 403)
        announcement.refresh_from_db()
        self.assertEqual(announcement.title, "Published Class Update")
        self.assertFalse(announcement.is_edited)

    def test_inactive_user_cannot_edit_announcement(self):
        announcement = self.create_published_announcement()
        self.client.force_login(self.officer)
        User.objects.filter(pk=self.officer.pk).update(is_active=False)

        response = self.client.post(
            self.announcement_edit_url(announcement),
            self.announcement_edit_data(
                announcement,
                title="Inactive User Edit",
            ),
        )

        self.assertNotEqual(response.status_code, 200)
        announcement.refresh_from_db()
        self.assertEqual(announcement.title, "Published Class Update")
        self.assertFalse(announcement.is_edited)

    def test_removed_member_cannot_edit_announcement(self):
        announcement = self.create_published_announcement()
        self.client.force_login(self.officer)
        Membership.objects.filter(
            user=self.officer,
            server=self.server,
        ).update(status=MembershipStatus.REMOVED)

        response = self.client.post(
            self.announcement_edit_url(announcement),
            self.announcement_edit_data(
                announcement,
                title="Removed Member Edit",
            ),
        )

        self.assertEqual(response.status_code, 404)
        announcement.refresh_from_db()
        self.assertEqual(announcement.title, "Published Class Update")
        self.assertFalse(announcement.is_edited)

    def test_invalid_edit_cancel_link_keeps_original_subject_channel(self):
        announcement = self.create_published_announcement()
        other_channel = Channel.objects.create(
            server=self.server,
            name="Mathematics",
            slug="MATH101",
            subject_code="MATH101",
            channel_type=ChannelType.SUBJECT,
        )
        self.client.force_login(self.officer)
        version_token = self.announcement_edit_version_token(announcement)
        original_channel_url = self.channel_announcements_url()

        response = self.client.post(
            self.announcement_edit_url(announcement),
            self.announcement_edit_data(
                announcement,
                version_token=version_token,
                subject_channel=other_channel.pk,
                event_time="",
            ),
        )

        self.assertEqual(response.status_code, 200)
        self.assertIn("event_time", response.context["form"].errors)
        self.assertContains(response, f'href="{original_channel_url}"')
        self.assertNotContains(
            response,
            reverse(
                "announcements:channel",
                kwargs={
                    "server_id": self.server.pk,
                    "channel_id": other_channel.pk,
                },
            ),
        )
        announcement.refresh_from_db()
        self.assertEqual(announcement.subject_channel, self.channel)

    def test_valid_edit_can_move_announcement_to_another_server_subject_channel(self):
        announcement = self.create_published_announcement()
        other_channel = Channel.objects.create(
            server=self.server,
            name="Mathematics",
            slug="MATH101",
            subject_code="MATH101",
            channel_type=ChannelType.SUBJECT,
        )
        self.client.force_login(self.officer)
        version_token = self.announcement_edit_version_token(announcement)

        response = self.client.post(
            self.announcement_edit_url(announcement),
            self.announcement_edit_data(
                announcement,
                version_token=version_token,
                subject_channel=other_channel.pk,
            ),
        )

        self.assertRedirects(
            response,
            reverse(
                "announcements:channel",
                kwargs={
                    "server_id": self.server.pk,
                    "channel_id": other_channel.pk,
                },
            ),
        )
        announcement.refresh_from_db()
        self.assertEqual(announcement.subject_channel, other_channel)
        self.assertTrue(announcement.is_edited)

    def test_officer_from_another_server_cannot_edit_announcement(self):
        announcement = self.create_published_announcement()
        other_officer = self.create_user("other-officer")
        other_server = Server.objects.create(
            name="Other Class",
            slug="other-class",
            created_by=self.president,
        )
        Membership.objects.create(
            user=other_officer,
            server=other_server,
            role=MembershipRole.OFFICER,
        )
        self.client.force_login(other_officer)

        response = self.client.post(
            self.announcement_edit_url(announcement),
            self.announcement_edit_data(
                announcement,
                title="Cross-Server Edit",
            ),
        )

        self.assertEqual(response.status_code, 404)
        announcement.refresh_from_db()
        self.assertEqual(announcement.title, "Published Class Update")
        self.assertFalse(announcement.is_edited)

    def test_announcement_id_cannot_be_accessed_through_another_server_url(self):
        announcement = self.create_published_announcement()
        other_server = Server.objects.create(
            name="Other Class",
            slug="other-class",
            created_by=self.president,
        )
        Membership.objects.create(
            user=self.officer,
            server=other_server,
            role=MembershipRole.OFFICER,
        )
        self.client.force_login(self.officer)

        response = self.client.post(
            self.announcement_edit_url(announcement, server=other_server),
            self.announcement_edit_data(
                announcement,
                title="Wrong Server URL Edit",
            ),
        )

        self.assertEqual(response.status_code, 404)
        announcement.refresh_from_db()
        self.assertEqual(announcement.title, "Published Class Update")
        self.assertFalse(announcement.is_edited)

    def test_post_cannot_move_announcement_to_another_server_channel(self):
        announcement = self.create_published_announcement()
        other_server = Server.objects.create(
            name="Other Class",
            slug="other-class",
            created_by=self.president,
        )
        other_channel = Channel.objects.create(
            server=other_server,
            name="Mathematics",
            slug="MATH101",
            subject_code="MATH101",
            channel_type=ChannelType.SUBJECT,
        )
        self.client.force_login(self.officer)

        response = self.client.post(
            self.announcement_edit_url(announcement),
            self.announcement_edit_data(
                announcement,
                subject_channel=other_channel.pk,
                title="Wrong Channel Edit",
            ),
        )

        self.assertEqual(response.status_code, 200)
        self.assertIn(
            "subject_channel",
            response.context["form"].errors,
        )
        announcement.refresh_from_db()
        self.assertEqual(announcement.subject_channel, self.channel)
        self.assertEqual(announcement.title, "Published Class Update")
        self.assertFalse(announcement.is_edited)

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
        expected_exception = (
            ProgrammingError
            if connection.vendor == "postgresql"
            else IntegrityError
        )
        with self.assertRaises(expected_exception):
            with transaction.atomic():
                self.create_announcement(
                    subject_channel=self.default_channel,
                )

    def test_database_prevents_subject_channel_type_change_with_announcements(self):
        self.create_announcement()

        expected_exception = (
            ProgrammingError
            if connection.vendor == "postgresql"
            else IntegrityError
        )
        with self.assertRaises(expected_exception):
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

        expected_exception = (
            ProgrammingError
            if connection.vendor == "postgresql"
            else IntegrityError
        )
        with self.assertRaises(expected_exception):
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
