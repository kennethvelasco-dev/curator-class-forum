from datetime import date, time

from django.contrib.auth import get_user_model
from django.db import DatabaseError, connection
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
        self.server = Server.objects.create(
            name="Calendar Migration Server",
            slug="calendar-migration-server",
            created_by=user,
        )
        self.channel = Channel.objects.create(
            server=self.server,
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

    def initial_migration_targets(self):
        targets = [
            target
            for target in self.current_targets
            if target[0] not in ("announcements", "notifications")
        ]
        targets.append(("announcements", "0001_initial"))
        return targets

    def pre_compatibility_targets(self):
        targets = [
            target
            for target in self.current_targets
            if target[0] not in ("announcements", "notifications")
        ]
        targets.append(
            ("announcements", "0004_alter_announcement_event_date_and_more")
        )
        return targets

    def schema_nullability(self):
        with connection.cursor() as cursor:
            columns = connection.introspection.get_table_description(
                cursor,
                Announcement._meta.db_table,
            )
        return {column.name: column.null_ok for column in columns}

    def schema_server_id(self, announcement_id):
        table = connection.ops.quote_name(Announcement._meta.db_table)
        server_column = connection.ops.quote_name("server_id")
        id_column = connection.ops.quote_name("id")
        with connection.cursor() as cursor:
            cursor.execute(
                f"SELECT {server_column} FROM {table} "
                f"WHERE {id_column} = %s",
                [announcement_id],
            )
            row = cursor.fetchone()
        return row[0] if row else None

    def sqlite_trigger_definitions(self):
        if connection.vendor != "sqlite":
            self.skipTest("SQLite-specific trigger behavior.")
        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT name, sql FROM sqlite_master "
                "WHERE type = 'trigger' "
                "AND name IN ("
                "'announcements_subject_channel_insert', "
                "'announcements_subject_channel_update', "
                "'channels_prevent_announcement_type_change', "
                "'announcements_sync_legacy_server_insert', "
                "'announcements_sync_legacy_server_update'"
                ")"
            )
            return dict(cursor.fetchall())

    def assert_sqlite_trigger_set(self):
        triggers = self.sqlite_trigger_definitions()
        expected = {
            "announcements_subject_channel_insert",
            "announcements_subject_channel_update",
            "channels_prevent_announcement_type_change",
            "announcements_sync_legacy_server_insert",
            "announcements_sync_legacy_server_update",
        }
        self.assertEqual(set(triggers), expected)
        self.assertTrue(
            all(definition for definition in triggers.values())
        )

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
        self.assertTrue(self.schema_nullability()["event_date"])
        self.assertTrue(self.schema_nullability()["event_time"])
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

    def test_initial_migration_accepts_unscheduled_general_and_materials(self):
        targets = self.initial_migration_targets()
        executor = MigrationExecutor(connection)
        executor.migrate(targets)

        historical_apps = executor.loader.project_state(targets).apps
        HistoricalAnnouncement = historical_apps.get_model(
            "announcements",
            "Announcement",
        )
        general = HistoricalAnnouncement.objects.create(
            server_id=self.server.pk,
            subject_channel_id=self.channel.pk,
            author_id=self.user.pk,
            title="Unscheduled general announcement",
            body="This announcement has no event schedule.",
            tag=AnnouncementTag.GENERAL,
            class_status="",
            event_date=None,
            event_time=None,
        )
        learning_material = HistoricalAnnouncement.objects.create(
            server_id=self.server.pk,
            subject_channel_id=self.channel.pk,
            author_id=self.user.pk,
            title="Unscheduled learning material",
            body="This material has no event schedule.",
            tag=AnnouncementTag.LEARNING_MATERIAL,
            class_status="",
            event_date=None,
            event_time=None,
        )

        MigrationExecutor(connection).migrate(self.current_targets)

        migrated_general = Announcement.objects.get(pk=general.pk)
        migrated_material = Announcement.objects.get(pk=learning_material.pk)
        self.assertIsNone(migrated_general.event_date)
        self.assertIsNone(migrated_general.event_time)
        self.assertIsNone(migrated_material.event_date)
        self.assertIsNone(migrated_material.event_time)
        self.assertEqual(
            self.schema_server_id(migrated_general.pk),
            self.server.pk,
        )
        self.assertEqual(
            self.schema_server_id(migrated_material.pk),
            self.server.pk,
        )

    def test_sqlite_fresh_install_has_all_announcement_triggers(self):
        if connection.vendor != "sqlite":
            self.skipTest("SQLite-specific trigger behavior.")

        MigrationExecutor(connection).migrate(self.initial_migration_targets())
        MigrationExecutor(connection).migrate(self.current_targets)

        self.assert_sqlite_trigger_set()

    def test_sqlite_legacy_table_rebuild_restores_triggers_and_behavior(self):
        if connection.vendor != "sqlite":
            self.skipTest("SQLite-specific trigger behavior.")

        targets = self.pre_compatibility_targets()
        MigrationExecutor(connection).migrate(targets)
        executor = MigrationExecutor(connection)
        historical_apps = executor.loader.project_state(targets).apps
        HistoricalAnnouncement = historical_apps.get_model(
            "announcements",
            "Announcement",
        )
        self.assertTrue(self.schema_nullability()["submission_id"])
        self.assertIn("server_id", self.schema_nullability())
        self.assert_sqlite_trigger_set()

        submission_id = HistoricalAnnouncement._meta.get_field(
            "submission_id"
        )
        nullable_submission_id = submission_id.clone()
        nullable_submission_id.null = True
        nullable_submission_id.set_attributes_from_name("submission_id")
        nullable_submission_id.model = HistoricalAnnouncement

        with connection.schema_editor() as schema_editor:
            from importlib import import_module

            trigger_migration = import_module(
                "apps.announcements.migrations."
                "0002_remove_announcement_server_and_more"
            )
            trigger_migration.remove_subject_channel_triggers(
                historical_apps,
                schema_editor,
            )
            schema_editor.alter_field(
                HistoricalAnnouncement,
                nullable_submission_id,
                submission_id,
                strict=True,
            )
            trigger_migration.install_subject_channel_triggers(
                historical_apps,
                schema_editor,
            )

        self.assertFalse(self.schema_nullability()["submission_id"])
        self.assertNotIn("server_id", self.schema_nullability())
        MigrationExecutor(connection).migrate(self.current_targets)

        self.assertTrue(self.schema_nullability()["submission_id"])
        self.assertIn("server_id", self.schema_nullability())
        self.assert_sqlite_trigger_set()

        non_subject_channel = Channel.objects.create(
            server=self.server,
            name="Migration Announcements",
            slug="migration-announcements",
            channel_type=ChannelType.ANNOUNCEMENTS,
        )
        with self.assertRaises(DatabaseError):
            Announcement.objects.create(
                subject_channel=non_subject_channel,
                author=self.user,
                title="Invalid channel announcement",
                body="The database trigger must reject this.",
                tag=AnnouncementTag.GENERAL,
                class_status="",
                event_date=None,
                event_time=None,
            )

        other_server = Server.objects.create(
            name="Legacy Migration Server",
            slug="legacy-migration-server",
            created_by=self.user,
        )
        legacy_apps = MigrationExecutor(connection).loader.project_state(
            [("announcements", "0001_initial")]
        ).apps
        LegacyAnnouncement = legacy_apps.get_model(
            "announcements",
            "Announcement",
        )
        legacy = LegacyAnnouncement.objects.create(
            server_id=other_server.pk,
            subject_channel_id=self.channel.pk,
            author_id=self.user.pk,
            title="Legacy trigger synchronization",
            body="The trigger must use the subject channel's server.",
            tag=AnnouncementTag.GENERAL,
            class_status="",
            event_date=None,
            event_time=None,
        )
        self.assertEqual(
            self.schema_server_id(legacy.pk),
            self.server.pk,
        )

        with self.assertRaises(DatabaseError):
            Announcement.objects.filter(pk=legacy.pk).update(
                subject_channel_id=non_subject_channel.pk,
            )
        with self.assertRaises(DatabaseError):
            Channel.objects.filter(pk=self.channel.pk).update(
                channel_type=ChannelType.ANNOUNCEMENTS,
            )

    def test_old_worker_writes_remain_compatible_with_current_schema(self):
        targets = self.pre_compatibility_targets()
        MigrationExecutor(connection).migrate(targets)
        executor = MigrationExecutor(connection)
        historical_apps = executor.loader.project_state(
            [("announcements", "0001_initial")]
        ).apps
        LegacyAnnouncement = historical_apps.get_model(
            "announcements",
            "Announcement",
        )
        legacy = LegacyAnnouncement.objects.create(
            server_id=self.server.pk,
            subject_channel_id=self.channel.pk,
            author_id=self.user.pk,
            title="Legacy worker announcement",
            body="Created without a submission id.",
            tag=AnnouncementTag.GENERAL,
            class_status="",
            event_date=date(2026, 12, 10),
            event_time=time(9, 30),
        )

        current_legacy = Announcement.objects.get(pk=legacy.pk)
        self.assertEqual(self.schema_server_id(current_legacy.pk), self.server.pk)
        self.assertIsNone(current_legacy.submission_id)

        MigrationExecutor(connection).migrate(self.current_targets)
        current_legacy = Announcement.objects.get(pk=legacy.pk)
        self.assertEqual(self.schema_server_id(current_legacy.pk), self.server.pk)
        self.assertIsNone(current_legacy.submission_id)

        current = self.make_announcement(tag=AnnouncementTag.GENERAL)
        legacy_current = LegacyAnnouncement.objects.get(pk=current.pk)
        self.assertEqual(legacy_current.server_id, self.server.pk)
