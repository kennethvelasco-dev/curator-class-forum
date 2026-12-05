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
from apps.announcements.signals import announcement_calendar_sync_requested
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
    def test_unrelated_announcement_save_does_not_dispatch_sync_signal(self):
        announcement = self.make_announcement()

        with patch.object(
            announcement_calendar_sync_requested,
            "send",
            wraps=announcement_calendar_sync_requested.send,
        ) as signal_send:
            announcement.title = "An unrelated model save"
            announcement.save(update_fields=("title",))

        signal_send.assert_not_called()
        self.assertFalse(
            CalendarEvent.objects.filter(announcement=announcement).exists()
        )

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
            "apps.announcements.handlers.sync_calendar_event",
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

class CalendarEditWorkflowTests(CalendarFixtureMixin, TestCase):
    def setUp(self):
        super().setUp()
        self.client.force_login(self.user)
        self.calendar_url = reverse(
            "channels:calendar",
            kwargs={"server_id": self.server.pk},
        )

    def edit_url(self, announcement):
        return reverse(
            "announcements:edit",
            kwargs={
                "server_id": self.server.pk,
                "announcement_id": announcement.pk,
            },
        )

    def edit_data(self, announcement, version_token, **overrides):
        values = {
            "submission_id": str(uuid.uuid4()),
            "version_token": version_token,
            "subject_channel": announcement.subject_channel_id,
            "title": announcement.title,
            "body": announcement.body,
            "tag": announcement.tag,
            "class_status": announcement.class_status,
            "event_date": announcement.event_date.isoformat(),
            "event_time": announcement.event_time.strftime("%H:%M"),
            "location_or_link": announcement.location_or_link,
        }
        values.update(overrides)
        return values

    def edit_form_version_token(self, announcement):
        response = self.client.get(self.edit_url(announcement))
        self.assertEqual(response.status_code, 200)
        return response.context["version_token"]

    def submit_edit(self, announcement, **overrides):
        version_token = self.edit_form_version_token(announcement)
        return self.client.post(
            self.edit_url(announcement),
            self.edit_data(announcement, version_token, **overrides),
        )

    def test_invalid_edit_does_not_dispatch_calendar_synchronization(self):
        announcement = self.make_announcement()
        event = sync_calendar_event(announcement=announcement)
        version_token = self.edit_form_version_token(announcement)

        with patch.object(
            announcement_calendar_sync_requested,
            "send",
            wraps=announcement_calendar_sync_requested.send,
        ) as signal_send:
            response = self.client.post(
                self.edit_url(announcement),
                self.edit_data(
                    announcement,
                    version_token,
                    title="Invalid schedule edit",
                    event_date="not-a-date",
                ),
            )

        self.assertEqual(response.status_code, 200)
        signal_send.assert_not_called()
        announcement.refresh_from_db()
        event.refresh_from_db()
        self.assertEqual(announcement.title, "Upcoming Quiz")
        self.assertEqual(announcement.event_date, date(2026, 12, 10))
        self.assertEqual(event.pk, CalendarEvent.objects.get().pk)

    def calendar_day_events(self, response, event_date):
        day = next(
            day for day in response.context["days"]
            if day["date"] == event_date
        )
        return day["events"]

    def test_calendar_displays_edited_announcement_on_its_new_date(self):
        announcement = self.make_announcement()
        event = sync_calendar_event(announcement=announcement)

        with patch.object(
            announcement_calendar_sync_requested,
            "send",
            wraps=announcement_calendar_sync_requested.send,
        ) as signal_send:
            edit_response = self.submit_edit(
                announcement,
                title="Updated Quiz",
                event_date="2026-12-17",
                event_time="11:15",
                location_or_link="Room 402",
            )

        self.assertEqual(edit_response.status_code, 302)
        signal_send.assert_called_once()
        self.assertIs(
            signal_send.call_args.kwargs["sender"],
            Announcement,
        )
        self.assertEqual(
            signal_send.call_args.kwargs["announcement"].pk,
            announcement.pk,
        )
        self.assertEqual(signal_send.call_args.kwargs["using"], "default")
        announcement.refresh_from_db()
        event.refresh_from_db()
        self.assertEqual(event.announcement_id, announcement.pk)
        self.assertEqual(announcement.title, "Updated Quiz")
        self.assertEqual(announcement.event_date, date(2026, 12, 17))
        self.assertEqual(announcement.event_time, time(11, 15))
        self.assertEqual(announcement.location_or_link, "Room 402")

        calendar_response = self.client.get(
            self.calendar_url,
            {"view": "month", "date": "2026-12-01"},
        )

        self.assertEqual(calendar_response.status_code, 200)
        self.assertEqual(
            [item.pk for item in self.calendar_day_events(
                calendar_response,
                date(2026, 12, 10),
            )],
            [],
        )
        self.assertEqual(
            [item.pk for item in self.calendar_day_events(
                calendar_response,
                date(2026, 12, 17),
            )],
            [event.pk],
        )
        self.assertContains(calendar_response, "Updated Quiz")
        self.assertContains(calendar_response, "11:15 AM")
        self.assertContains(calendar_response, "Room 402")
        self.assertNotContains(calendar_response, "Upcoming Quiz")
        self.assertNotContains(calendar_response, "Room 201")

    def test_editing_not_held_to_held_restores_same_calendar_event(self):
        announcement = self.make_announcement(
            tag=AnnouncementTag.CLASS_STATUS,
            class_status=ClassStatus.NOT_HELD,
        )
        event = sync_calendar_event(announcement=announcement)
        event_id = event.pk
        self.assertEqual(event.status, CalendarEvent.Status.CANCELLED)
        self.assertIsNotNone(event.cancelled_at)

        response = self.submit_edit(
            announcement,
            class_status=ClassStatus.HELD,
        )

        self.assertEqual(response.status_code, 302)
        announcement.refresh_from_db()
        event.refresh_from_db()
        self.assertEqual(announcement.class_status, ClassStatus.HELD)
        self.assertEqual(event.pk, event_id)
        self.assertEqual(event.status, CalendarEvent.Status.SCHEDULED)
        self.assertIsNone(event.cancelled_at)

    def test_editing_not_held_to_rescheduled_restores_same_calendar_event(self):
        announcement = self.make_announcement(
            tag=AnnouncementTag.CLASS_STATUS,
            class_status=ClassStatus.NOT_HELD,
        )
        event = sync_calendar_event(announcement=announcement)
        event_id = event.pk
        self.assertEqual(event.status, CalendarEvent.Status.CANCELLED)
        self.assertIsNotNone(event.cancelled_at)

        response = self.submit_edit(
            announcement,
            class_status=ClassStatus.RESCHEDULED,
            event_date="2026-12-17",
            event_time="11:15",
        )

        self.assertEqual(response.status_code, 302)
        announcement.refresh_from_db()
        event.refresh_from_db()
        self.assertEqual(announcement.class_status, ClassStatus.RESCHEDULED)
        self.assertEqual(announcement.event_date, date(2026, 12, 17))
        self.assertEqual(announcement.event_time, time(11, 15))
        self.assertEqual(event.pk, event_id)
        self.assertEqual(event.status, CalendarEvent.Status.SCHEDULED)
        self.assertIsNone(event.cancelled_at)

    def test_editing_scheduled_event_to_not_held_cancels_same_calendar_event(self):
        announcement = self.make_announcement(
            tag=AnnouncementTag.CLASS_STATUS,
            class_status=ClassStatus.HELD,
        )
        event = sync_calendar_event(announcement=announcement)
        event_id = event.pk
        self.assertEqual(event.status, CalendarEvent.Status.SCHEDULED)
        self.assertIsNone(event.cancelled_at)

        response = self.submit_edit(
            announcement,
            class_status=ClassStatus.NOT_HELD,
        )

        self.assertEqual(response.status_code, 302)
        announcement.refresh_from_db()
        event.refresh_from_db()
        self.assertEqual(announcement.class_status, ClassStatus.NOT_HELD)
        self.assertEqual(event.pk, event_id)
        self.assertEqual(event.status, CalendarEvent.Status.CANCELLED)
        self.assertIsNotNone(event.cancelled_at)

    def test_stale_edit_leaves_announcement_and_calendar_unchanged(self):
        announcement = self.make_announcement()
        event = sync_calendar_event(announcement=announcement)
        stale_token = self.edit_form_version_token(announcement)

        with patch.object(
            announcement_calendar_sync_requested,
            "send",
            wraps=announcement_calendar_sync_requested.send,
        ) as signal_send:
            winning_response = self.client.post(
                self.edit_url(announcement),
                self.edit_data(
                    announcement,
                    stale_token,
                    title="Winning edit",
                    event_date="2026-12-17",
                    event_time="11:15",
                    location_or_link="Room 402",
                ),
            )
            self.assertEqual(winning_response.status_code, 302)

            announcement.refresh_from_db()
            event.refresh_from_db()
            announcement_before_stale = (
                announcement.title,
                announcement.event_date,
                announcement.event_time,
                announcement.location_or_link,
                announcement.subject_channel_id,
                announcement.class_status,
            )
            event_before_stale = (
                event.pk,
                event.announcement_id,
                event.status,
                event.cancelled_at,
            )

            stale_response = self.client.post(
                self.edit_url(announcement),
                self.edit_data(
                    announcement,
                    stale_token,
                    title="Rejected stale edit",
                    event_date="2026-12-24",
                    event_time="14:00",
                    location_or_link="Room 999",
                ),
            )

        self.assertEqual(stale_response.status_code, 200)
        self.assertContains(stale_response, "changed after you opened it")
        signal_send.assert_called_once()

        announcement.refresh_from_db()
        event.refresh_from_db()
        self.assertEqual(
            (
                announcement.title,
                announcement.event_date,
                announcement.event_time,
                announcement.location_or_link,
                announcement.subject_channel_id,
                announcement.class_status,
            ),
            announcement_before_stale,
        )
        self.assertEqual(
            (
                event.pk,
                event.announcement_id,
                event.status,
                event.cancelled_at,
            ),
            event_before_stale,
        )
        self.assertEqual(CalendarEvent.objects.count(), 1)

    def test_sync_failure_after_event_mutation_rolls_back_edit_and_event(self):
        announcement = self.make_announcement(
            tag=AnnouncementTag.CLASS_STATUS,
            class_status=ClassStatus.HELD,
        )
        event = sync_calendar_event(announcement=announcement)
        event_id = event.pk
        version_token = self.edit_form_version_token(announcement)
        original_sync = sync_calendar_event

        def sync_then_raise(*, announcement, using=None):
            mutated_event = original_sync(
                announcement=announcement,
                using=using,
            )
            self.assertEqual(
                mutated_event.status,
                CalendarEvent.Status.CANCELLED,
            )
            self.assertIsNotNone(mutated_event.cancelled_at)
            raise RuntimeError("Simulated failure after calendar mutation.")

        with patch(
            "apps.announcements.handlers.sync_calendar_event",
            side_effect=sync_then_raise,
        ):
            with self.assertRaisesRegex(RuntimeError, "after calendar mutation"):
                self.client.post(
                    self.edit_url(announcement),
                    self.edit_data(
                        announcement,
                        version_token,
                        title="Uncommitted cancellation",
                        class_status=ClassStatus.NOT_HELD,
                    ),
                )

        announcement.refresh_from_db()
        event.refresh_from_db()
        self.assertEqual(announcement.title, "Upcoming Quiz")
        self.assertEqual(announcement.class_status, ClassStatus.HELD)
        self.assertEqual(event.pk, event_id)
        self.assertEqual(event.status, CalendarEvent.Status.SCHEDULED)
        self.assertIsNone(event.cancelled_at)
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
        with patch.object(
            announcement_calendar_sync_requested,
            "send",
            wraps=announcement_calendar_sync_requested.send,
        ) as signal_send:
            response = self.client.post(
                self.create_url,
                self.announcement_data(),
            )

        self.assertEqual(response.status_code, 302)
        signal_send.assert_called_once()
        self.assertIs(
            signal_send.call_args.kwargs["sender"],
            Announcement,
        )
        self.assertEqual(signal_send.call_args.kwargs["using"], "default")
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

        with patch.object(
            announcement_calendar_sync_requested,
            "send",
            wraps=announcement_calendar_sync_requested.send,
        ) as signal_send:
            first = self.client.post(self.create_url, data)
            second = self.client.post(self.create_url, data)

        self.assertEqual(first.status_code, 302)
        self.assertEqual(second.status_code, 302)
        self.assertEqual(signal_send.call_count, 2)
        self.assertEqual(Announcement.objects.count(), 1)
        self.assertEqual(CalendarEvent.objects.count(), 1)

    def test_sync_failure_after_event_creation_rolls_back_publication(self):
        original_sync = sync_calendar_event

        def sync_then_raise(*, announcement, using=None):
            event = original_sync(
                announcement=announcement,
                using=using,
            )
            self.assertIsNotNone(event)
            self.assertTrue(
                CalendarEvent.objects.filter(pk=event.pk).exists()
            )
            raise RuntimeError("Simulated failure after event creation.")

        with patch(
            "apps.announcements.handlers.sync_calendar_event",
            side_effect=sync_then_raise,
        ):
            with self.assertRaisesRegex(RuntimeError, "after event creation"):
                self.client.post(self.create_url, self.announcement_data())

        self.assertEqual(Announcement.objects.count(), 0)
        self.assertEqual(CalendarEvent.objects.count(), 0)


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
        self.calendar_index_url = reverse("channels:calendar_index")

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

        self.assertEqual(
            self.url,
            "/channels/{}/calendar/".format(self.server.pk),
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Accessible Quiz")
        self.assertTemplateUsed(response, "channels/calendar.html")

    def test_calendar_index_redirects_single_server_and_preserves_period(self):
        response = self.client.get(
            "/channels/calendar/",
            {"view": "week", "date": "2026-12-10"},
        )

        self.assertEqual(response.status_code, 302)
        self.assertEqual(
            response["Location"],
            "{}?view=week&date=2026-12-10".format(self.url),
        )
        calendar_response = self.client.get(response["Location"])
        self.assertEqual(calendar_response.status_code, 200)
        self.assertEqual(calendar_response.context["view_type"], "week")
        self.assertEqual(
            calendar_response.context["selected_date"],
            date(2026, 12, 10),
        )

    def test_calendar_index_offers_selection_for_multiple_servers(self):
        second_server = Server.objects.create(
            name="Second Calendar Class",
            slug="second-calendar-class",
            created_by=self.user,
        )
        Membership.objects.create(
            user=self.student,
            server=second_server,
            role=MembershipRole.STUDENT,
        )
        Channel.objects.create(
            server=second_server,
            name="Calendar",
            slug="calendar",
            channel_type=ChannelType.CALENDAR,
        )

        response = self.client.get(self.calendar_index_url)

        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(
            response,
            "channels/calendar_server_select.html",
        )
        self.assertContains(response, self.server.name)
        self.assertContains(response, second_server.name)
        self.assertContains(
            response,
            'href="{}?server_id={}"'.format(
                self.calendar_index_url,
                second_server.pk,
            ),
        )

    def test_calendar_index_selection_opens_only_the_selected_server(self):
        self.make_server_event(
            channel=self.subject,
            title="First Server Quiz",
        )
        second_server = Server.objects.create(
            name="Second Calendar Class",
            slug="second-calendar-class",
            created_by=self.user,
        )
        second_membership = Membership.objects.create(
            user=self.student,
            server=second_server,
            role=MembershipRole.STUDENT,
        )
        MembershipSubject.objects.create(
            membership=second_membership,
            subject_code="OTHER101",
        )
        second_subject = Channel.objects.create(
            server=second_server,
            name="Other Subject",
            slug="OTHER101",
            subject_code="OTHER101",
            channel_type=ChannelType.SUBJECT,
        )
        Channel.objects.create(
            server=second_server,
            name="Calendar",
            slug="calendar",
            channel_type=ChannelType.CALENDAR,
        )
        self.make_announcement(
            subject_channel=second_subject,
            title="Second Server Quiz",
        )
        second_announcement = Announcement.objects.get(
            title="Second Server Quiz",
        )
        CalendarEvent.objects.create(
            announcement=second_announcement,
            status=CalendarEvent.Status.SCHEDULED,
        )

        selection_response = self.client.get(
            "/channels/calendar/",
            {
                "server_id": second_server.pk,
                "view": "week",
                "date": "2026-12-10",
            },
        )

        self.assertEqual(selection_response.status_code, 302)
        self.assertEqual(
            selection_response["Location"],
            "{}?view=week&date=2026-12-10".format(
                reverse(
                    "channels:calendar",
                    kwargs={"server_id": second_server.pk},
                )
            ),
        )
        calendar_response = self.client.get(selection_response["Location"])
        self.assertEqual(calendar_response.status_code, 200)
        self.assertEqual(
            calendar_response.context["server"].pk,
            second_server.pk,
        )
        self.assertContains(calendar_response, "Second Server Quiz")
        self.assertNotContains(calendar_response, "First Server Quiz")

    def test_calendar_index_rejects_an_inaccessible_server_selection(self):
        inaccessible_server = Server.objects.create(
            name="Inaccessible Class",
            slug="inaccessible-class",
            created_by=self.user,
        )

        response = self.client.get(
            self.calendar_index_url,
            {"server_id": inaccessible_server.pk},
        )

        self.assertEqual(response.status_code, 404)

    def test_calendar_index_rejects_post_requests(self):
        response = self.client.post(
            self.calendar_index_url,
            {"server_id": self.server.pk},
        )

        self.assertEqual(response.status_code, 405)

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
