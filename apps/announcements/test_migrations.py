from datetime import date, time
from importlib import import_module

from django.contrib.auth import get_user_model
from django.db import DatabaseError, connection
from django.db.migrations.executor import MigrationExecutor
from django.db.migrations.recorder import MigrationRecorder
from django.test import TransactionTestCase

from apps.announcements.models import Announcement, AnnouncementTag
from apps.channels.models import Channel, ChannelType
from apps.servers.models import Server


ORIGINAL_0003 = (
    "0003_calendarevent_announcement_ann_subj_date_time_idx_and_more"
)
PRE_COMPATIBILITY = "0004_alter_announcement_event_date_and_more"
COMPATIBILITY = "0005_announcement_worker_compatibility"


class AnnouncementCompatibilityMigrationTests(TransactionTestCase):
    reset_sequences = True

    def setUp(self):
        super().setUp()
        executor = MigrationExecutor(connection)
        self.current_targets = list(executor.loader.graph.leaf_nodes())
        executor.migrate(self.current_targets)

        self.user = get_user_model().objects.create_user(
            email="migration-test@example.com",
            password="StrongPass123",
            full_name="Migration Test User",
            is_email_verified=True,
        )
        self.server = self.create_server("migration-test-server")
        self.channel = self.create_channel(
            self.server,
            "migration-subject",
            ChannelType.SUBJECT,
        )

    def tearDown(self):
        try:
            MigrationExecutor(connection).migrate(self.current_targets)
        finally:
            super().tearDown()

    def create_server(self, slug):
        return Server.objects.create(
            name=slug.replace("-", " ").title(),
            slug=slug,
            created_by=self.user,
        )

    def create_channel(
        self,
        server,
        slug,
        channel_type,
        *,
        subject_code=None,
    ):
        if subject_code is None:
            subject_code = (
                "MIG101" if channel_type == ChannelType.SUBJECT else None
            )
        return Channel.objects.create(
            server=server,
            name=slug.replace("-", " ").title(),
            slug=slug,
            subject_code=subject_code,
            channel_type=channel_type,
        )

    def announcement_targets(self, migration_name):
        targets = [
            target
            for target in self.current_targets
            if target[0] not in {"announcements", "notifications"}
        ]
        targets.append(("announcements", migration_name))
        return targets

    def historical_model(self, migration_name):
        executor = MigrationExecutor(connection)
        state = executor.loader.project_state(
            self.announcement_targets(migration_name)
        )
        return state.apps.get_model("announcements", "Announcement")

    def create_legacy_announcement(
        self,
        migration_name,
        *,
        server_id=None,
        subject_channel_id=None,
        event_date=date(2026, 12, 10),
        event_time=time(9, 30),
    ):
        LegacyAnnouncement = self.historical_model(migration_name)
        values = {
            "subject_channel_id": subject_channel_id or self.channel.pk,
            "author_id": self.user.pk,
            "title": "Historical announcement",
            "body": "Created using the migration-state model.",
            "tag": AnnouncementTag.GENERAL,
            "class_status": "",
            "event_date": event_date,
            "event_time": event_time,
        }
        if server_id is not None:
            values["server_id"] = server_id
        return LegacyAnnouncement.objects.create(**values)

    def physical_columns(self):
        with connection.cursor() as cursor:
            description = connection.introspection.get_table_description(
                cursor,
                Announcement._meta.db_table,
            )
        return {column.name: column for column in description}

    def physical_server_id(self, announcement_id):
        quote = connection.ops.quote_name
        with connection.cursor() as cursor:
            cursor.execute(
                f"SELECT {quote('server_id')} "
                f"FROM {quote(Announcement._meta.db_table)} "
                f"WHERE {quote('id')} = %s",
                [announcement_id],
            )
            result = cursor.fetchone()
        return result[0] if result else None

    def trigger_names(self):
        if connection.vendor == "sqlite":
            with connection.cursor() as cursor:
                cursor.execute(
                    "SELECT name FROM sqlite_master "
                    "WHERE type = 'trigger' AND tbl_name IN "
                    "('announcements_announcement', 'channels_channel')"
                )
                return {row[0] for row in cursor.fetchall()}
        if connection.vendor == "postgresql":
            with connection.cursor() as cursor:
                cursor.execute(
                    "SELECT tgname FROM pg_trigger "
                    "WHERE NOT tgisinternal "
                    "AND tgrelid IN ("
                    "to_regclass('announcements_announcement'), "
                    "to_regclass('channels_channel'))"
                )
                return {row[0] for row in cursor.fetchall()}
        self.skipTest("Trigger behavior is tested only on SQLite/PostgreSQL.")

    def assert_compatibility_triggers(self):
        expected = {
            "announcements_subject_channel_insert",
            "channels_prevent_announcement_type_change",
        }
        if connection.vendor == "postgresql":
            expected.update(
                {
                    "announcements_sync_legacy_server",
                    "channels_sync_announcement_legacy_server",
                }
            )
        else:
            expected.update(
                {
                    "announcements_subject_channel_update",
                    "announcements_sync_legacy_server_insert",
                    "announcements_sync_legacy_server_update",
                    "channels_sync_announcement_legacy_server",
                }
            )
        self.assertTrue(expected.issubset(self.trigger_names()))

    def test_fresh_install_migrates_to_nullable_compatibility_schema(self):
        MigrationExecutor(connection).migrate(
            self.announcement_targets("0001_initial")
        )
        MigrationExecutor(connection).migrate(self.current_targets)

        columns = self.physical_columns()
        self.assertTrue(columns["event_date"].null_ok)
        self.assertTrue(columns["event_time"].null_ok)
        self.assertTrue(columns["submission_id"].null_ok)
        self.assertIn("server_id", columns)
        self.assert_compatibility_triggers()

    def test_upgrade_from_original_0003_backfills_legacy_server_id(self):
        MigrationExecutor(connection).migrate(
            self.announcement_targets(ORIGINAL_0003)
        )
        historical = self.create_legacy_announcement(
            ORIGINAL_0003,
        )

        MigrationExecutor(connection).migrate(self.current_targets)

        migrated = Announcement.objects.get(pk=historical.pk)
        self.assertEqual(migrated.event_date, date(2026, 12, 10))
        self.assertEqual(migrated.event_time, time(9, 30))
        self.assertEqual(
            self.physical_server_id(migrated.pk),
            self.server.pk,
        )
        self.assert_compatibility_triggers()

    def test_unscheduled_general_and_learning_material_are_valid_after_upgrade(
        self,
    ):
        MigrationExecutor(connection).migrate(
            self.announcement_targets(ORIGINAL_0003)
        )
        MigrationExecutor(connection).migrate(self.current_targets)

        for tag in (
            AnnouncementTag.GENERAL,
            AnnouncementTag.LEARNING_MATERIAL,
        ):
            with self.subTest(tag=tag):
                announcement = Announcement.objects.create(
                    subject_channel=self.channel,
                    author=self.user,
                    title=f"Unscheduled {tag}",
                    body="No schedule is required for this announcement.",
                    tag=tag,
                    class_status="",
                    event_date=None,
                    event_time=None,
                )
                self.assertIsNone(announcement.event_date)
                self.assertIsNone(announcement.event_time)

    def test_old_worker_writes_without_submission_id_remain_compatible(self):
        MigrationExecutor(connection).migrate(self.current_targets)
        LegacyAnnouncement = self.historical_model("0001_initial")
        legacy = LegacyAnnouncement.objects.create(
            server_id=self.server.pk,
            subject_channel_id=self.channel.pk,
            author_id=self.user.pk,
            title="Legacy worker write",
            body="The old worker does not send submission_id.",
            tag=AnnouncementTag.GENERAL,
            class_status="",
            event_date=date(2026, 12, 10),
            event_time=time(9, 30),
        )

        current = Announcement.objects.get(pk=legacy.pk)
        self.assertIsNone(current.submission_id)
        self.assertEqual(
            self.physical_server_id(current.pk),
            self.server.pk,
        )

    def test_server_sync_triggers_cover_insert_update_and_channel_reassignment(
        self,
    ):
        other_server = self.create_server("other-migration-server")
        other_channel = self.create_channel(
            other_server,
            "other-migration-subject",
            ChannelType.SUBJECT,
            subject_code="MIG202",
        )
        legacy = self.create_legacy_announcement(
            "0001_initial",
            server_id=other_server.pk,
        )
        self.assertEqual(
            self.physical_server_id(legacy.pk),
            self.server.pk,
        )

        quote = connection.ops.quote_name
        with connection.cursor() as cursor:
            cursor.execute(
                f"UPDATE {quote(Announcement._meta.db_table)} "
                f"SET {quote('server_id')} = %s WHERE {quote('id')} = %s",
                [other_server.pk, legacy.pk],
            )
        self.assertEqual(
            self.physical_server_id(legacy.pk),
            self.server.pk,
        )

        with connection.cursor() as cursor:
            cursor.execute(
                f"UPDATE {quote(Announcement._meta.db_table)} "
                f"SET {quote('subject_channel_id')} = %s "
                f"WHERE {quote('id')} = %s",
                [other_channel.pk, legacy.pk],
            )
        self.assertEqual(
            self.physical_server_id(legacy.pk),
            other_server.pk,
        )

        Channel.objects.filter(pk=other_channel.pk).update(
            server_id=self.server.pk,
        )
        self.assertEqual(
            self.physical_server_id(legacy.pk),
            self.server.pk,
        )
        self.assert_compatibility_triggers()

    def test_repair_migration_reinstalls_triggers_and_backfills_old_schema(
        self,
    ):
        if connection.vendor != "sqlite":
            self.skipTest("This test simulates the prior SQLite migration shape.")

        MigrationExecutor(connection).migrate(
            self.announcement_targets(COMPATIBILITY)
        )
        legacy = Announcement.objects.create(
            subject_channel=self.channel,
            author=self.user,
            title="Existing compatibility row",
            body="The repair migration must reconcile this value.",
            tag=AnnouncementTag.GENERAL,
            class_status="",
            event_date=None,
            event_time=None,
        )
        quote = connection.ops.quote_name
        with connection.cursor() as cursor:
            cursor.execute(
                "DROP TRIGGER IF EXISTS "
                "channels_sync_announcement_legacy_server"
            )
            cursor.execute(
                "DROP TRIGGER IF EXISTS "
                "announcements_sync_legacy_server_insert"
            )
            cursor.execute(
                "DROP TRIGGER IF EXISTS "
                "announcements_sync_legacy_server_update"
            )
            cursor.execute(
                f"UPDATE {quote(Announcement._meta.db_table)} "
                f"SET {quote('server_id')} = %s WHERE {quote('id')} = %s",
                [self.create_server("stale-server").pk, legacy.pk],
            )

        MigrationExecutor(connection).migrate(self.current_targets)

        self.assertEqual(
            self.physical_server_id(legacy.pk),
            self.server.pk,
        )
        self.assert_compatibility_triggers()

        replacement_server = self.create_server("reassigned-server")
        Channel.objects.filter(pk=self.channel.pk).update(
            server_id=replacement_server.pk,
        )
        self.assertEqual(
            self.physical_server_id(legacy.pk),
            replacement_server.pk,
        )

    def test_sqlite_repair_restores_triggers_after_legacy_schema_rebuild(self):
        if connection.vendor != "sqlite":
            self.skipTest("SQLite-specific historical schema simulation.")

        MigrationExecutor(connection).migrate(
            self.announcement_targets(ORIGINAL_0003)
        )
        historical = self.create_legacy_announcement(
            ORIGINAL_0003,
        )
        old_columns = self.physical_columns()
        self.assertFalse(old_columns["event_date"].null_ok)
        self.assertFalse(old_columns["event_time"].null_ok)
        self.assertFalse(old_columns["submission_id"].null_ok)
        self.assertNotIn("server_id", old_columns)

        recorder = MigrationRecorder(connection)
        recorder.record_applied("announcements", PRE_COMPATIBILITY)
        recorder.record_applied("announcements", COMPATIBILITY)
        MigrationExecutor(connection).migrate(self.current_targets)

        columns = self.physical_columns()
        self.assertTrue(columns["event_date"].null_ok)
        self.assertTrue(columns["event_time"].null_ok)
        self.assertTrue(columns["submission_id"].null_ok)
        self.assertIn("server_id", columns)
        self.assertEqual(
            Announcement.objects.get(pk=historical.pk).event_date,
            date(2026, 12, 10),
        )
        self.assert_compatibility_triggers()

        non_subject = self.create_channel(
            self.server,
            "migration-announcements",
            ChannelType.ANNOUNCEMENTS,
        )
        with self.assertRaises(DatabaseError):
            Announcement.objects.create(
                subject_channel=non_subject,
                author=self.user,
                title="Invalid channel",
                body="The restored trigger must reject this row.",
                tag=AnnouncementTag.GENERAL,
                class_status="",
                event_date=None,
                event_time=None,
            )

    def test_postgresql_trigger_behavior_when_running_on_postgresql(self):
        if connection.vendor != "postgresql":
            self.skipTest("PostgreSQL-specific trigger verification.")
        self.assert_compatibility_triggers()

        replacement_server = self.create_server("postgres-reassigned-server")
        legacy = self.create_legacy_announcement(
            "0001_initial",
            server_id=self.server.pk,
        )
        Channel.objects.filter(pk=self.channel.pk).update(
            server_id=replacement_server.pk,
        )
        self.assertEqual(
            self.physical_server_id(legacy.pk),
            replacement_server.pk,
        )
