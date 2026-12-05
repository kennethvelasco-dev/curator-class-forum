"""Forward and reverse migration preservation for existing notifications."""

from django.contrib.auth import get_user_model
from django.db import IntegrityError, connection, transaction
from django.db.migrations.exceptions import IrreversibleError
from django.db.migrations.executor import MigrationExecutor
from django.db.migrations.recorder import MigrationRecorder
from django.test import TransactionTestCase

from apps.announcements.models import Announcement, AnnouncementTag
from apps.channels.models import Channel, ChannelType
from apps.discussions.models import Reply, Thread
from apps.notifications.models import Notification, NotificationKind
from apps.servers.models import Membership, MembershipRole, Server


class NotificationTargetMigrationTests(TransactionTestCase):
    migrate_from = ("notifications", "0001_initial")

    def setUp(self):
        super().setUp()
        executor = MigrationExecutor(connection)
        self.current_targets = list(executor.loader.graph.leaf_nodes())
        executor.migrate(self.current_targets)
        user = get_user_model().objects.create_user(
            email="notification-migration@example.com",
            password="SecurePassword123!",
            full_name="Notification Migration User",
            is_email_verified=True,
        )
        server = Server.objects.create(
            name="Notification Migration Server",
            slug="notification-migration-server",
            created_by=user,
        )
        Membership.objects.create(
            user=user,
            server=server,
            role=MembershipRole.PRESIDENT,
        )
        channel = Channel.objects.create(
            server=server,
            name="Migration Subject",
            slug="migration-subject",
            subject_code="MIG101",
            channel_type=ChannelType.SUBJECT,
        )
        self.announcement = Announcement.objects.create(
            subject_channel=channel,
            author=user,
            title="Existing announcement",
            body="Preserve this notification target.",
            tag=AnnouncementTag.GENERAL,
            class_status="",
        )
        self.thread = Thread.objects.create(
            channel=channel,
            author=user,
            title="Existing thread",
            body="Preserve this reply notification target.",
        )
        self.reply = Reply.objects.create(
            thread=self.thread,
            author=user,
            body="Existing reply",
        )
        self.user = user

    def tearDown(self):
        try:
            MigrationExecutor(connection).migrate(self.current_targets)
        finally:
            super().tearDown()

    def notification_targets(self, notification_migration):
        return [
            target
            for target in self.current_targets
            if target[0] != "notifications"
        ] + [("notifications", notification_migration)]

    def test_forward_and_reverse_preserve_existing_notification_rows(self):
        old_targets = self.notification_targets(self.migrate_from[1])
        executor = MigrationExecutor(connection)
        executor.migrate(old_targets)
        historical_apps = executor.loader.project_state(old_targets).apps
        HistoricalNotification = historical_apps.get_model(
            "notifications",
            "Notification",
        )
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                HistoricalNotification.objects.create(
                    user_id=self.user.pk,
                    kind="announcement_published",
                    message="Mismatched legacy targets must be rejected",
                    event_key="migration:invalid-target",
                    announcement_id=self.announcement.pk,
                    reply_id=self.reply.pk,
                )
        announcement_notice = HistoricalNotification.objects.create(
            user_id=self.user.pk,
            kind="announcement_published",
            message="Existing announcement notification",
            event_key="migration:announcement",
            announcement_id=self.announcement.pk,
        )
        edited_notice = HistoricalNotification.objects.create(
            user_id=self.user.pk,
            kind="announcement_edited",
            message="Existing edited-announcement notification",
            event_key="migration:announcement-edited",
            announcement_id=self.announcement.pk,
        )
        reply_notice = HistoricalNotification.objects.create(
            user_id=self.user.pk,
            kind="thread_reply",
            message="Existing reply notification",
            event_key="migration:reply",
            reply_id=self.reply.pk,
        )
        announcement_notice_id = announcement_notice.pk
        edited_notice_id = edited_notice.pk
        reply_notice_id = reply_notice.pk

        MigrationExecutor(connection).migrate(self.current_targets)

        from apps.notifications.models import Notification

        migrated_announcement_notice = Notification.objects.get(
            pk=announcement_notice_id,
        )
        migrated_reply_notice = Notification.objects.get(pk=reply_notice_id)
        self.assertEqual(
            migrated_announcement_notice.message,
            "Existing announcement notification",
        )
        self.assertEqual(
            migrated_announcement_notice.announcement_id,
            self.announcement.pk,
        )
        self.assertIsNone(migrated_announcement_notice.thread_id)
        migrated_edited_notice = Notification.objects.get(pk=edited_notice_id)
        self.assertEqual(
            migrated_edited_notice.message,
            "Existing edited-announcement notification",
        )
        self.assertEqual(
            migrated_edited_notice.announcement_id,
            self.announcement.pk,
        )
        self.assertIsNone(migrated_edited_notice.thread_id)
        self.assertEqual(
            migrated_reply_notice.message,
            "Existing reply notification",
        )
        self.assertEqual(migrated_reply_notice.reply_id, self.reply.pk)
        self.assertIsNone(migrated_reply_notice.thread_id)

        MigrationExecutor(connection).migrate(old_targets)
        historical_apps = MigrationExecutor(connection).loader.project_state(
            old_targets
        ).apps
        HistoricalNotification = historical_apps.get_model(
            "notifications",
            "Notification",
        )
        self.assertEqual(
            HistoricalNotification.objects.get(pk=announcement_notice_id).message,
            "Existing announcement notification",
        )
        self.assertEqual(
            HistoricalNotification.objects.get(pk=edited_notice_id).message,
            "Existing edited-announcement notification",
        )
        self.assertEqual(
            HistoricalNotification.objects.get(pk=edited_notice_id).announcement_id,
            self.announcement.pk,
        )
        self.assertEqual(
            HistoricalNotification.objects.get(pk=reply_notice_id).reply_id,
            self.reply.pk,
        )

    def test_reverse_is_blocked_while_new_notification_kinds_exist(self):
        moderation_notice = Notification.objects.create(
            user=self.user,
            kind=NotificationKind.MODERATION_OUTCOME,
            message="A moderation outcome was recorded.",
            event_key="migration:moderation-outcome",
            thread=self.thread,
        )
        authorship_notice = Notification.objects.create(
            user=self.user,
            kind=NotificationKind.AUTHORSHIP_VIEWED,
            message="Your anonymous identity was viewed.",
            event_key="migration:authorship-view",
            reply=self.reply,
        )
        old_targets = self.notification_targets(self.migrate_from[1])

        with self.assertRaisesRegex(
            IrreversibleError,
            "Cannot downgrade notifications to 0001",
        ):
            MigrationExecutor(connection).migrate(old_targets)

        applied = MigrationRecorder(connection).applied_migrations()
        self.assertIn(
            (
                "notifications",
                "0002_remove_notification_notification_kind_target_matches_and_more",
            ),
            applied,
        )
        self.assertNotIn(
            ("notifications", "0003_alter_notification_message"),
            applied,
        )
        moderation_notice.refresh_from_db()
        authorship_notice.refresh_from_db()
        self.assertEqual(moderation_notice.thread_id, self.thread.pk)
        self.assertEqual(authorship_notice.reply_id, self.reply.pk)
        self.assertEqual(Notification.objects.count(), 2)

    def test_reverse_is_blocked_before_truncating_long_notification_messages(self):
        long_message = "R" * 513
        notice = Notification.objects.create(
            user=self.user,
            kind=NotificationKind.AUTHORSHIP_VIEWED,
            message=long_message,
            event_key="migration:long-authorship-message",
            reply=self.reply,
        )
        old_targets = self.notification_targets(self.migrate_from[1])

        with self.assertRaisesRegex(
            IrreversibleError,
            "Cannot downgrade notification messages to 512 characters",
        ):
            MigrationExecutor(connection).migrate(old_targets)

        applied = MigrationRecorder(connection).applied_migrations()
        self.assertIn(
            ("notifications", "0003_alter_notification_message"),
            applied,
        )
        notice.refresh_from_db()
        self.assertEqual(notice.message, long_message)
