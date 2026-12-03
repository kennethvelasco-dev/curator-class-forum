from datetime import date, time

from django.contrib.auth import get_user_model
from django.db import connection
from django.db.migrations.exceptions import IrreversibleError
from django.db.migrations.executor import MigrationExecutor
from django.db.migrations.recorder import MigrationRecorder
from django.test import TransactionTestCase

from apps.announcements.models import Announcement, AnnouncementTag
from apps.channels.models import Channel, ChannelType
from apps.servers.models import Server


class AnnouncementScheduleDowngradeTests(TransactionTestCase):
    migrate_from = (
        "announcements",
        "0003_calendarevent_announcement_ann_subj_date_time_idx_and_more",
    )
    migrate_to = (
        "announcements",
        "0004_alter_announcement_event_date_and_more",
    )

    def setUp(self):
        super().setUp()
        executor = MigrationExecutor(connection)
        self.current_targets = list(executor.loader.graph.leaf_nodes())
        unapplied = [
            target
            for target in self.current_targets
            if target not in executor.loader.applied_migrations
        ]
        if unapplied:
            executor.migrate(self.current_targets)

        user = get_user_model().objects.create_user(
            email="calendar-migration@example.com",
            password="StrongPass123",
            full_name="Calendar Migration User",
            is_email_verified=True,
        )
        server = Server.objects.create(
            name="Calendar Migration Server",
            slug="calendar-migration-server",
            created_by=user,
        )
        self.channel = Channel.objects.create(
            server=server,
            name="Migration Subject",
            slug="migration-subject",
            subject_code="MIG101",
            channel_type=ChannelType.SUBJECT,
        )
        self.user = user

    def tearDown(self):
        try:
            MigrationExecutor(connection).migrate(self.current_targets)
        finally:
            super().tearDown()

    def make_announcement(self, *, tag, event_date=None, event_time=None):
        return Announcement.objects.create(
            subject_channel=self.channel,
            author=self.user,
            title="Schedule migration test",
            body="Migration test announcement.",
            tag=tag,
            class_status="",
            event_date=event_date,
            event_time=event_time,
        )

    def downgrade_targets(self):
        targets = [
            target
            for target in self.current_targets
            if target[0] not in ("announcements", "notifications")
        ]
        targets.append(self.migrate_from)
        return targets

    def schema_nullability(self):
        with connection.cursor() as cursor:
            columns = connection.introspection.get_table_description(
                cursor,
                Announcement._meta.db_table,
            )
        return {column.name: column.null_ok for column in columns}

    def test_downgrade_blocks_null_schedules_without_changing_schema_or_data(
        self,
    ):
        general = self.make_announcement(tag=AnnouncementTag.GENERAL)
        learning_material = self.make_announcement(
            tag=AnnouncementTag.LEARNING_MATERIAL,
        )

        with self.assertRaisesRegex(
            IrreversibleError,
            "Cannot downgrade announcements to migration 0003",
        ) as raised:
            MigrationExecutor(connection).migrate(self.downgrade_targets())

        self.assertIn("2 announcement(s)", str(raised.exception))
        self.assertIn(
            "no schedule values will be invented",
            str(raised.exception),
        )
        self.assertTrue(
            MigrationRecorder(connection)
            .migration_qs.filter(
                app="announcements",
                name=self.migrate_to[1],
            )
            .exists()
        )
        self.assertEqual(
            self.schema_nullability()["event_date"],
            True,
        )
        self.assertEqual(
            self.schema_nullability()["event_time"],
            True,
        )
        self.assertEqual(
            list(
                Announcement.objects.order_by("pk").values_list(
                    "pk",
                    "tag",
                    "event_date",
                    "event_time",
                )
            ),
            [
                (general.pk, AnnouncementTag.GENERAL, None, None),
                (
                    learning_material.pk,
                    AnnouncementTag.LEARNING_MATERIAL,
                    None,
                    None,
                ),
            ],
        )

    def test_downgrade_succeeds_when_all_schedule_values_are_present(self):
        announcement = self.make_announcement(
            tag=AnnouncementTag.GENERAL,
            event_date=date(2026, 12, 10),
            event_time=time(9, 30),
        )
        targets = self.downgrade_targets()

        MigrationExecutor(connection).migrate(targets)

        migrated_apps = MigrationExecutor(connection).loader.project_state(
            targets
        ).apps
        HistoricalAnnouncement = migrated_apps.get_model(
            "announcements",
            "Announcement",
        )
        migrated = HistoricalAnnouncement.objects.get(pk=announcement.pk)
        self.assertEqual(migrated.event_date, date(2026, 12, 10))
        self.assertEqual(migrated.event_time, time(9, 30))
        self.assertFalse(self.schema_nullability()["event_date"])
        self.assertFalse(self.schema_nullability()["event_time"])
        self.assertFalse(
            MigrationRecorder(connection).migration_qs.filter(
                app="announcements",
                name=self.migrate_to[1],
            ).exists()
        )

    def test_forward_migration_preserves_existing_announcement_data(self):
        targets = self.downgrade_targets()
        executor = MigrationExecutor(connection)
        executor.migrate(targets)

        historical_apps = executor.loader.project_state(targets).apps
        HistoricalAnnouncement = historical_apps.get_model(
            "announcements",
            "Announcement",
        )
        existing = HistoricalAnnouncement.objects.create(
            subject_channel_id=self.channel.pk,
            author_id=self.user.pk,
            title="Existing scheduled announcement",
            body="Preserve this content during migration.",
            tag=AnnouncementTag.GENERAL,
            class_status="",
            event_date=date(2026, 12, 10),
            event_time=time(9, 30),
            location_or_link="Room 201",
        )
        existing_id = existing.pk

        MigrationExecutor(connection).migrate(self.current_targets)

        migrated = Announcement.objects.get(pk=existing_id)
        self.assertEqual(migrated.subject_channel_id, self.channel.pk)
        self.assertEqual(migrated.author_id, self.user.pk)
        self.assertEqual(migrated.title, "Existing scheduled announcement")
        self.assertEqual(migrated.body, "Preserve this content during migration.")
        self.assertEqual(migrated.tag, AnnouncementTag.GENERAL)
        self.assertEqual(migrated.event_date, date(2026, 12, 10))
        self.assertEqual(migrated.event_time, time(9, 30))
        self.assertEqual(migrated.location_or_link, "Room 201")
