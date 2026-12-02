"""Tests for announcement-backed calendar events and read-only views."""

from datetime import date, time
from unittest.mock import patch
import uuid

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.test import TestCase
from django.urls import reverse

from apps.announcements.calendar import sync_calendar_event
from apps.announcements.models import (
    Announcement,
    AnnouncementTag,
    CalendarEvent,
    ClassStatus,
)
from apps.announcements.services import (
    edit_announcement,
    make_announcement_version_token,
)
from apps.channels.models import Channel, ChannelType
from apps.servers.models import (
    Membership,
    MembershipRole,
    MembershipSubject,
    Server,
)


User = get_user_model()


class CalendarFixtureMixin:
    def setUp(self):
        self.user = User.objects.create_user(
            email="calendar-president@example.com",
            password="StrongPass123",
            full_name="Calendar President",
            is_email_verified=True,
        )
        self.server = Server.objects.create(
            name="Calendar Class",
            slug="calendar-class",
            created_by=self.user,
        )
        self.membership = Membership.objects.create(
            user=self.user,
            server=self.server,
            role=MembershipRole.PRESIDENT,
        )
        self.subject = Channel.objects.create(
            server=self.server,
            name="Computer Science",
            slug="CS101",
            subject_code="CS101",
            channel_type=ChannelType.SUBJECT,
        )
        self.other_subject = Channel.objects.create(
            server=self.server,
            name="Mathematics",
            slug="MATH201",
            subject_code="MATH201",
            channel_type=ChannelType.SUBJECT,
        )
        self.calendar_channel = Channel.objects.create(
            server=self.server,
            name="Calendar",
            slug="calendar",
            channel_type=ChannelType.CALENDAR,
        )

    def make_announcement(self, **overrides):
        values = {
            "subject_channel": self.subject,
            "author": self.user,
            "title": "Upcoming Quiz",
            "body": "Review the assigned chapters.",
            "tag": AnnouncementTag.QUIZ,
            "class_status": "",
            "event_date": date(2026, 12, 10),
            "event_time": time(9, 30),
            "location_or_link": "Room 201",
        }
        values.update(overrides)
        announcement = Announcement(**values)
        announcement.full_clean()
        announcement.save()
        return announcement


class CalendarEventModelTests(CalendarFixtureMixin, TestCase):
    def test_one_calendar_event_per_announcement(self):
        announcement = self.make_announcement()
        CalendarEvent.objects.create(
            announcement=announcement,
            status=CalendarEvent.Status.SCHEDULED,
        )

        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                CalendarEvent.objects.create(
                    announcement=announcement,
                    status=CalendarEvent.Status.SCHEDULED,
                )

    def test_scheduled_and_cancelled_statuses_satisfy_database_constraints(self):
        scheduled = self.make_announcement(title="Scheduled Quiz")
        cancelled = self.make_announcement(title="Cancelled Quiz")

        scheduled_event = CalendarEvent.objects.create(
            announcement=scheduled,
            status=CalendarEvent.Status.SCHEDULED,
        )
        cancelled_event = CalendarEvent.objects.create(
            announcement=cancelled,
            status=CalendarEvent.Status.CANCELLED,
            cancelled_at=scheduled.created_at,
        )

        self.assertEqual(scheduled_event.status, CalendarEvent.Status.SCHEDULED)
        self.assertEqual(cancelled_event.status, CalendarEvent.Status.CANCELLED)

    def test_database_rejects_invalid_status_and_inconsistent_cancel_timestamp(self):
        announcement = self.make_announcement()
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                CalendarEvent.objects.create(
                    announcement=announcement,
                    status="pending",
                )

        announcement = self.make_announcement(title="Missing cancellation time")
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                CalendarEvent.objects.create(
                    announcement=announcement,
                    status=CalendarEvent.Status.CANCELLED,
                )


class CalendarSynchronizationTests(CalendarFixtureMixin, TestCase):
    def test_eligible_announcement_sync_is_idempotent(self):
        announcement = self.make_announcement()

        first = sync_calendar_event(announcement=announcement)
        second = sync_calendar_event(announcement=announcement)

        self.assertEqual(first.pk, second.pk)
        self.assertEqual(CalendarEvent.objects.filter(announcement=announcement).count(), 1)

    def test_general_and_learning_material_do_not_create_calendar_events(self):
        for tag in (AnnouncementTag.GENERAL, AnnouncementTag.LEARNING_MATERIAL):
            with self.subTest(tag=tag):
                announcement = self.make_announcement(tag=tag)

                self.assertIsNone(sync_calendar_event(announcement=announcement))

        self.assertEqual(CalendarEvent.objects.count(), 0)

    def test_class_status_held_and_rescheduled_are_scheduled(self):
        for class_status in (ClassStatus.HELD, ClassStatus.RESCHEDULED):
            with self.subTest(class_status=class_status):
                announcement = self.make_announcement(
                    tag=AnnouncementTag.CLASS_STATUS,
                    class_status=class_status,
                )

                event = sync_calendar_event(announcement=announcement)

                self.assertEqual(event.status, CalendarEvent.Status.SCHEDULED)
                self.assertIsNone(event.cancelled_at)

    def test_class_status_not_held_is_cancelled_idempotently(self):
        announcement = self.make_announcement(
            tag=AnnouncementTag.CLASS_STATUS,
            class_status=ClassStatus.NOT_HELD,
        )

        event = sync_calendar_event(announcement=announcement)
        original_cancelled_at = event.cancelled_at
        repeated = sync_calendar_event(announcement=announcement)

        self.assertEqual(repeated.pk, event.pk)
        self.assertEqual(repeated.status, CalendarEvent.Status.CANCELLED)
        self.assertEqual(repeated.cancelled_at, original_cancelled_at)

    def test_edit_updates_the_existing_event_through_announcement_fields(self):
        announcement = self.make_announcement()
        event = sync_calendar_event(announcement=announcement)
        version_token = make_announcement_version_token(
            announcement,
            self.server.pk,
        )
        updated_date = date(2026, 12, 17)
        updated_time = time(11, 0)

        channel, changed = edit_announcement(
            user=self.user,
            server_id=self.server.pk,
            announcement_id=announcement.pk,
            version_token=version_token,
            cleaned_data={
                "subject_channel": self.other_subject,
                "title": "Rescheduled Quiz",
                "body": "Updated coverage.",
                "tag": AnnouncementTag.QUIZ,
                "class_status": "",
                "event_date": updated_date,
                "event_time": updated_time,
                "location_or_link": "Room 305",
            },
        )

        self.assertTrue(changed)
        self.assertEqual(channel, self.other_subject)
        announcement.refresh_from_db()
        event.refresh_from_db()
        self.assertEqual(event.pk, CalendarEvent.objects.get().pk)
        self.assertEqual(event.announcement.title, "Rescheduled Quiz")
        self.assertEqual(event.announcement.event_date, updated_date)
        self.assertEqual(event.announcement.event_time, updated_time)
        self.assertEqual(event.announcement.location_or_link, "Room 305")
        self.assertEqual(event.announcement.subject_channel, self.other_subject)

    def test_changing_to_general_removes_the_existing_event(self):
        for tag in (AnnouncementTag.GENERAL, AnnouncementTag.LEARNING_MATERIAL):
            with self.subTest(tag=tag):
                announcement = self.make_announcement()
                event = sync_calendar_event(announcement=announcement)
                announcement.tag = tag
                announcement.full_clean()
                announcement.save()

                result = sync_calendar_event(announcement=announcement)

                self.assertIsNone(result)
                self.assertFalse(CalendarEvent.objects.filter(pk=event.pk).exists())

    def test_failed_edit_rolls_back_announcement_and_calendar_state(self):
        announcement = self.make_announcement()
        event = sync_calendar_event(announcement=announcement)
        version_token = make_announcement_version_token(
            announcement,
            self.server.pk,
        )

        with patch(
            "apps.announcements.services.sync_calendar_event",
            side_effect=ValidationError("Calendar synchronization failed."),
        ):
            with self.assertRaises(ValidationError):
                edit_announcement(
                    user=self.user,
                    server_id=self.server.pk,
                    announcement_id=announcement.pk,
                    version_token=version_token,
                    cleaned_data={
                        "subject_channel": self.subject,
                        "title": "A failed update",
                        "body": announcement.body,
                        "tag": AnnouncementTag.QUIZ,
                        "class_status": "",
                        "event_date": date(2026, 12, 18),
                        "event_time": time(10, 0),
                        "location_or_link": "Room 202",
                    },
                )

        announcement.refresh_from_db()
        event.refresh_from_db()
        self.assertEqual(announcement.title, "Upcoming Quiz")
        self.assertEqual(announcement.event_date, date(2026, 12, 10))
        self.assertEqual(event.status, CalendarEvent.Status.SCHEDULED)
        self.assertEqual(CalendarEvent.objects.count(), 1)


class AnnouncementCalendarCreationTests(CalendarFixtureMixin, TestCase):
    def setUp(self):
        super().setUp()
        self.create_url = reverse(
            "announcements:create",
            kwargs={"server_id": self.server.pk},
        )
        self.client.force_login(self.user)

    def announcement_data(self, **overrides):
        values = {
            "submission_id": str(uuid.uuid4()),
            "subject_channel": self.subject.pk,
            "title": "New Quiz",
            "body": "Review chapters one and two.",
            "tag": AnnouncementTag.QUIZ,
            "class_status": "",
            "event_date": "2026-12-20",
            "event_time": "13:00",
            "location_or_link": "Room 110",
        }
        values.update(overrides)
        return values

    def test_publishing_eligible_announcement_creates_one_calendar_event(self):
        response = self.client.post(self.create_url, self.announcement_data())

        self.assertEqual(response.status_code, 302)
        self.assertEqual(CalendarEvent.objects.count(), 1)
        event = CalendarEvent.objects.get()
        self.assertEqual(event.status, CalendarEvent.Status.SCHEDULED)

    def test_general_and_learning_material_publications_create_no_event(self):
        for tag in (AnnouncementTag.GENERAL, AnnouncementTag.LEARNING_MATERIAL):
            with self.subTest(tag=tag):
                response = self.client.post(
                    self.create_url,
                    self.announcement_data(
                        tag=tag,
                        title="Announcement {}".format(tag),
                    ),
                )
                self.assertEqual(response.status_code, 302)
                self.assertFalse(
                    CalendarEvent.objects.filter(
                        announcement__tag=tag,
                    ).exists()
                )

    def test_repeated_publication_submission_does_not_duplicate_event(self):
        data = self.announcement_data()

        first = self.client.post(self.create_url, data)
        second = self.client.post(self.create_url, data)

        self.assertEqual(first.status_code, 302)
        self.assertEqual(second.status_code, 302)
        self.assertEqual(Announcement.objects.count(), 1)
        self.assertEqual(CalendarEvent.objects.count(), 1)


class CalendarViewTests(CalendarFixtureMixin, TestCase):
    def setUp(self):
        super().setUp()
        self.student = User.objects.create_user(
            email="calendar-student@example.com",
            password="StrongPass123",
            full_name="Calendar Student",
            is_email_verified=True,
        )
        membership = Membership.objects.create(
            user=self.student,
            server=self.server,
            role=MembershipRole.STUDENT,
        )
        MembershipSubject.objects.create(
            membership=membership,
            subject_code="CS101",
        )
        self.client.force_login(self.student)
        self.url = reverse(
            "channels:calendar",
            kwargs={"server_id": self.server.pk},
        )

    def make_server_event(self, *, channel, title, status=CalendarEvent.Status.SCHEDULED):
        announcement = self.make_announcement(
            subject_channel=channel,
            title=title,
        )
        event = CalendarEvent.objects.create(
            announcement=announcement,
            status=status,
            cancelled_at=(
                announcement.created_at
                if status == CalendarEvent.Status.CANCELLED
                else None
            ),
        )
        return event

    def test_authorized_member_can_view_calendar(self):
        self.make_server_event(channel=self.subject, title="Accessible Quiz")

        response = self.client.get(self.url)

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Accessible Quiz")
        self.assertTemplateUsed(response, "channels/calendar.html")

    def test_member_sees_only_accessible_subjects_and_requested_server(self):
        self.make_server_event(channel=self.subject, title="Visible CS Quiz")
        self.make_server_event(channel=self.other_subject, title="Hidden Math Quiz")

        other_server = Server.objects.create(
            name="Other Class",
            slug="other-calendar-class",
            created_by=self.user,
        )
        other_channel = Channel.objects.create(
            server=other_server,
            name="Other Subject",
            slug="OTHER101",
            subject_code="OTHER101",
            channel_type=ChannelType.SUBJECT,
        )
        other_announcement = Announcement.objects.create(
            subject_channel=other_channel,
            author=self.user,
            title="Other Server Quiz",
            body="Other server details.",
            tag=AnnouncementTag.QUIZ,
            class_status="",
            event_date=date(2026, 12, 10),
            event_time=time(10, 30),
            location_or_link="Room 9",
        )
        CalendarEvent.objects.create(
            announcement=other_announcement,
            status=CalendarEvent.Status.SCHEDULED,
        )

        response = self.client.get(self.url)

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Visible CS Quiz")
        self.assertNotContains(response, "Hidden Math Quiz")
        self.assertNotContains(response, "Other Server Quiz")

    def test_member_without_server_access_receives_unauthorized_response(self):
        outsider = User.objects.create_user(
            email="calendar-outsider@example.com",
            password="StrongPass123",
            full_name="Calendar Outsider",
            is_email_verified=True,
        )
        self.client.force_login(outsider)

        response = self.client.get(self.url)

        self.assertEqual(response.status_code, 404)

    def test_unverified_and_inactive_users_cannot_view_calendar(self):
        unverified = User.objects.create_user(
            email="calendar-unverified@example.com",
            password="StrongPass123",
            full_name="Unverified User",
            is_email_verified=False,
        )
        self.client.force_login(unverified)

        self.assertEqual(self.client.get(self.url).status_code, 403)

        inactive = User.objects.create_user(
            email="calendar-inactive@example.com",
            password="StrongPass123",
            full_name="Inactive User",
            is_email_verified=True,
            is_active=False,
        )
        self.client.force_login(inactive)

        self.assertEqual(self.client.get(self.url).status_code, 302)

    def test_month_and_week_views_provide_period_navigation(self):
        month_response = self.client.get(
            self.url,
            {"view": "month", "date": "2026-12-10"},
        )
        self.assertEqual(month_response.status_code, 200)
        self.assertEqual(month_response.context["period_label"], "December 2026")
        self.assertEqual(
            month_response.context["previous_url"],
            "?view=month&date=2026-11-01",
        )
        self.assertEqual(
            month_response.context["next_url"],
            "?view=month&date=2027-01-01",
        )
        self.assertEqual(
            month_response.context["week_url"],
            "?view=week&date=2026-12-10",
        )

        week_response = self.client.get(
            self.url,
            {"view": "week", "date": "2026-12-10"},
        )
        self.assertEqual(week_response.status_code, 200)
        self.assertEqual(week_response.context["period_label"], "Dec 07 - Dec 13, 2026")
        self.assertEqual(
            week_response.context["previous_url"],
            "?view=week&date=2026-11-30",
        )
        self.assertEqual(
            week_response.context["next_url"],
            "?view=week&date=2026-12-14",
        )
        self.assertEqual(
            week_response.context["month_url"],
            "?view=month&date=2026-12-10",
        )

    def test_cancelled_event_is_distinct_and_calendar_rejects_writes(self):
        self.make_server_event(
            channel=self.subject,
            title="Cancelled Class",
            status=CalendarEvent.Status.CANCELLED,
        )

        response = self.client.get(self.url)

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Cancelled")
        self.assertContains(response, "calendar-event-cancelled")

        write_response = self.client.post(self.url, {"title": "Injected Event"})

        self.assertEqual(write_response.status_code, 405)
        self.assertEqual(CalendarEvent.objects.count(), 1)
