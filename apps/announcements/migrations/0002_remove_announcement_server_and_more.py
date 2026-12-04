
import uuid

from django.conf import settings
from django.db.models import F
from django.db import migrations, models


def populate_submission_ids(apps, schema_editor):
    Announcement = apps.get_model("announcements", "Announcement")

    for announcement in Announcement.objects.filter(
        submission_id__isnull=True
    ).iterator():
        announcement.submission_id = uuid.uuid4()
        announcement.save(update_fields=["submission_id"])


def ensure_subject_channels_are_valid(apps, schema_editor):
    Announcement = apps.get_model("announcements", "Announcement")

    has_invalid_channels = Announcement.objects.exclude(
        subject_channel__channel_type="subject"
    ).exists()

    if has_invalid_channels:
        raise RuntimeError(
            "Cannot enforce subject-channel announcements: "
            "existing announcements reference non-subject channels. "
            "Reassign or remove those announcements before applying "
            "this migration."
        )

def install_subject_channel_triggers(apps, schema_editor):
    vendor = schema_editor.connection.vendor

    if vendor == "sqlite":
        schema_editor.execute("""
            CREATE TRIGGER announcements_subject_channel_insert
            BEFORE INSERT ON announcements_announcement
            WHEN NOT EXISTS (
                SELECT 1
                FROM channels_channel
                WHERE id = NEW.subject_channel_id
                  AND channel_type = 'subject'
            )
            BEGIN
                SELECT RAISE(
                    ABORT,
                    'Announcements must reference a subject channel.'
                );
            END;
        """)

        schema_editor.execute("""
            CREATE TRIGGER announcements_subject_channel_update
            BEFORE UPDATE OF subject_channel_id
            ON announcements_announcement
            WHEN NOT EXISTS (
                SELECT 1
                FROM channels_channel
                WHERE id = NEW.subject_channel_id
                  AND channel_type = 'subject'
            )
            BEGIN
                SELECT RAISE(
                    ABORT,
                    'Announcements must reference a subject channel.'
                );
            END;
        """)

        schema_editor.execute("""
            CREATE TRIGGER channels_prevent_announcement_type_change
            BEFORE UPDATE OF channel_type ON channels_channel
            WHEN OLD.channel_type = 'subject'
              AND NEW.channel_type != 'subject'
              AND EXISTS (
                  SELECT 1
                  FROM announcements_announcement
                  WHERE subject_channel_id = OLD.id
              )
            BEGIN
                SELECT RAISE(
                    ABORT,
                    'A subject channel with announcements cannot change type.'
                );
            END;
        """)

    elif vendor == "postgresql":
        schema_editor.execute("""
            CREATE FUNCTION announcements_validate_subject_channel()
            RETURNS trigger
            LANGUAGE plpgsql
            AS $$
            BEGIN
                PERFORM 1
                FROM channels_channel
                WHERE id = NEW.subject_channel_id
                  AND channel_type = 'subject'
                FOR SHARE;

                IF NOT FOUND THEN
                    RAISE EXCEPTION
                        'Announcements must reference a subject channel.';
                END IF;

                RETURN NEW;
            END;
            $$;
        """)

        schema_editor.execute("""
            CREATE TRIGGER announcements_subject_channel_insert
            BEFORE INSERT OR UPDATE
            ON announcements_announcement
            FOR EACH ROW
            EXECUTE FUNCTION announcements_validate_subject_channel();
        """)

        schema_editor.execute("""
            CREATE FUNCTION channels_prevent_announcement_type_change()
            RETURNS trigger
            LANGUAGE plpgsql
            AS $$
            BEGIN
                IF OLD.channel_type = 'subject'
                   AND NEW.channel_type != 'subject'
                   AND EXISTS (
                       SELECT 1
                       FROM announcements_announcement
                       WHERE subject_channel_id = OLD.id
                   )
                THEN
                    RAISE EXCEPTION
                        'A subject channel with announcements cannot change type.';
                END IF;

                RETURN NEW;
            END;
            $$;
        """)

        schema_editor.execute("""
            CREATE TRIGGER channels_prevent_announcement_type_change
            BEFORE UPDATE OF channel_type
            ON channels_channel
            FOR EACH ROW
            EXECUTE FUNCTION channels_prevent_announcement_type_change();
        """)

    else:
        raise RuntimeError(
            f"Unsupported database backend for announcement triggers: {vendor}"
        )


def remove_subject_channel_triggers(apps, schema_editor):
    vendor = schema_editor.connection.vendor

    if vendor == "sqlite":
        schema_editor.execute(
            "DROP TRIGGER IF EXISTS announcements_subject_channel_insert;"
        )
        schema_editor.execute(
            "DROP TRIGGER IF EXISTS announcements_subject_channel_update;"
        )
        schema_editor.execute(
            "DROP TRIGGER IF EXISTS channels_prevent_announcement_type_change;"
        )

    elif vendor == "postgresql":
        schema_editor.execute("""
            DROP TRIGGER IF EXISTS announcements_subject_channel_insert
            ON announcements_announcement;
        """)
        schema_editor.execute("""
            DROP TRIGGER IF EXISTS channels_prevent_announcement_type_change
            ON channels_channel;
        """)
        schema_editor.execute("""
            DROP FUNCTION IF EXISTS announcements_validate_subject_channel();
        """)
        schema_editor.execute("""
            DROP FUNCTION IF EXISTS channels_prevent_announcement_type_change();
        """)


def ensure_announcement_servers_match_subject_channels(apps, schema_editor):
    """Reject announcements whose subject channel belongs to another server."""
    Announcement = apps.get_model("announcements", "Announcement")
    database = schema_editor.connection.alias

    has_mismatched_servers = (
        Announcement.objects.using(database)
        .exclude(server_id=F("subject_channel__server_id"))
        .exists()
    )

    if has_mismatched_servers:
        raise RuntimeError(
            "Announcement.server values must match their subject channels "
            "before the compatibility migration."
        )

class Migration(migrations.Migration):

    dependencies = [
        ("announcements", "0001_initial"),
        ("channels", "0005_merge_20261122_1314"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.RunPython(
            ensure_announcement_servers_match_subject_channels,
            migrations.RunPython.noop,
        ),
        migrations.SeparateDatabaseAndState(
            database_operations=[
                migrations.AlterField(
                    model_name="announcement",
                    name="server",
                    field=models.ForeignKey(
                        blank=True,
                        null=True,
                        on_delete=models.deletion.CASCADE,
                        related_name="announcements",
                        to="servers.server",
                    ),
                ),
            ],
            state_operations=[
                migrations.RemoveField(
                    model_name="announcement",
                    name="server",
                ),
            ],
        ),
        migrations.AddField(
            model_name="announcement",
            name="submission_id",
            field=models.UUIDField(
                editable=False,
                null=True,
            ),
        ),
        migrations.RunPython(
            populate_submission_ids,
            migrations.RunPython.noop,
        ),
        migrations.SeparateDatabaseAndState(
            database_operations=[
                migrations.AlterField(
                    model_name="announcement",
                    name="submission_id",
                    field=models.UUIDField(
                        default=uuid.uuid4,
                        editable=False,
                        null=True,
                        unique=True,
                    ),
                ),
            ],
            state_operations=[
                migrations.AlterField(
                    model_name="announcement",
                    name="submission_id",
                    field=models.UUIDField(
                        default=uuid.uuid4,
                        editable=False,
                        unique=True,
                    ),
                ),
            ],
        ),
        migrations.AddConstraint(
            model_name="announcement",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    tag__in=[
                        "class_status",
                        "assignment",
                        "quiz",
                        "exam",
                        "activity",
                        "deadline",
                        "event",
                        "learning_material",
                        "general",
                    ]
                ),
                name="announcements_tag_valid",
            ),
        ),
        migrations.AddConstraint(
            model_name="announcement",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    class_status__in=("", "held", "not_held", "rescheduled")
                ),
                name="announcements_class_status_valid",
            ),
        ),
        migrations.AddConstraint(
            model_name="announcement",
            constraint=models.CheckConstraint(
                condition=(
                    models.Q(
                        tag="class_status",
                        class_status__in=("held", "not_held", "rescheduled"),
                    )
                    | (
                        ~models.Q(tag="class_status")
                        & models.Q(class_status="")
                    )
                ),
                name="announcements_class_status_matches_tag",
            ),
        ),
        migrations.RunPython(
            ensure_subject_channels_are_valid,
            migrations.RunPython.noop,
        ),
        migrations.RunPython(
            install_subject_channel_triggers,
            remove_subject_channel_triggers,
        ),
    ]
