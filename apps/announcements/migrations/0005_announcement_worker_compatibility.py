import uuid
from importlib import import_module

from django.db import migrations, models
from django.db.migrations.exceptions import IrreversibleError


ANNOUNCEMENT_TABLE = "announcements_announcement"
CHANNEL_TABLE = "channels_channel"
SERVER_TABLE = "servers_server"
LEGACY_SERVER_INDEX = "announcements_legacy_server_id_compat_idx"
ANNOUNCEMENT_SYNC_TRIGGER = "announcements_sync_legacy_server"
ANNOUNCEMENT_SYNC_FUNCTION = "announcements_sync_legacy_server"
CHANNEL_SYNC_TRIGGER = "channels_sync_announcement_legacy_server"
CHANNEL_SYNC_FUNCTION = "channels_sync_announcement_legacy_server"


def _column_map(connection, table_name):
    with connection.cursor() as cursor:
        columns = connection.introspection.get_table_description(
            cursor,
            table_name,
        )
    return {column.name: column for column in columns}


def _subject_channel_trigger_migration():
    return import_module(
        "apps.announcements.migrations.0002_remove_announcement_server_and_more"
    )


def _drop_sync_triggers(schema_editor):
    connection = schema_editor.connection
    quote = connection.ops.quote_name
    if connection.vendor == "sqlite":
        for trigger_name in (
            f"{ANNOUNCEMENT_SYNC_TRIGGER}_insert",
            f"{ANNOUNCEMENT_SYNC_TRIGGER}_update",
            CHANNEL_SYNC_TRIGGER,
        ):
            schema_editor.execute(
                f"DROP TRIGGER IF EXISTS {quote(trigger_name)}"
            )
        return

    announcement_table = quote(ANNOUNCEMENT_TABLE)
    channel_table = quote(CHANNEL_TABLE)
    schema_editor.execute(
        f"DROP TRIGGER IF EXISTS {quote(ANNOUNCEMENT_SYNC_TRIGGER)} "
        f"ON {announcement_table}"
    )
    schema_editor.execute(
        f"DROP TRIGGER IF EXISTS {quote(CHANNEL_SYNC_TRIGGER)} "
        f"ON {channel_table}"
    )
    schema_editor.execute(
        f"DROP FUNCTION IF EXISTS {quote(ANNOUNCEMENT_SYNC_FUNCTION)}()"
    )
    schema_editor.execute(
        f"DROP FUNCTION IF EXISTS {quote(CHANNEL_SYNC_FUNCTION)}()"
    )


def _drop_all_announcement_triggers(apps, schema_editor):
    if schema_editor.connection.vendor not in {"sqlite", "postgresql"}:
        raise RuntimeError(
            "Announcement compatibility migration supports only SQLite "
            "and PostgreSQL."
        )
    _subject_channel_trigger_migration().remove_subject_channel_triggers(
        apps,
        schema_editor,
    )
    _drop_sync_triggers(schema_editor)


def _make_field_nullable(apps, schema_editor, field_name):
    Announcement = apps.get_model("announcements", "Announcement")
    connection = schema_editor.connection
    columns = _column_map(connection, Announcement._meta.db_table)
    column = columns.get(field_name)
    if column is None:
        raise RuntimeError(
            f"Announcement.{field_name} is missing during the compatibility "
            "migration."
        )
    if column.null_ok:
        return

    current_field = Announcement._meta.get_field(field_name)
    original_null = current_field.null
    current_field.null = False
    nullable_field = current_field.clone()
    nullable_field.null = True
    nullable_field.set_attributes_from_name(field_name)
    nullable_field.model = Announcement
    try:
        schema_editor.alter_field(
            Announcement,
            current_field,
            nullable_field,
            strict=True,
        )
    finally:
        current_field.null = original_null


def _ensure_legacy_server_column(apps, schema_editor):
    Announcement = apps.get_model("announcements", "Announcement")
    connection = schema_editor.connection
    quote = connection.ops.quote_name
    announcement_table = quote(Announcement._meta.db_table)
    columns = _column_map(connection, Announcement._meta.db_table)

    if "server_id" not in columns:
        schema_editor.execute(
            f"ALTER TABLE {announcement_table} "
            f"ADD COLUMN {quote('server_id')} bigint NULL "
            f"REFERENCES {quote(SERVER_TABLE)} ({quote('id')}) "
            "ON DELETE CASCADE"
        )

    schema_editor.execute(
        f"CREATE INDEX IF NOT EXISTS {quote(LEGACY_SERVER_INDEX)} "
        f"ON {announcement_table} ({quote('server_id')})"
    )


def _install_sqlite_sync_triggers(schema_editor):
    connection = schema_editor.connection
    quote = connection.ops.quote_name
    announcement_table = quote(ANNOUNCEMENT_TABLE)
    channel_table = quote(CHANNEL_TABLE)

    for suffix, event in (
        ("insert", "INSERT"),
        ("update", "UPDATE OF subject_channel_id, server_id"),
    ):
        trigger_name = quote(f"{ANNOUNCEMENT_SYNC_TRIGGER}_{suffix}")
        schema_editor.execute(
            f"CREATE TRIGGER {trigger_name} "
            f"AFTER {event} ON {announcement_table} "
            "FOR EACH ROW "
            "WHEN NEW.server_id IS NOT ("
            f"SELECT server_id FROM {channel_table} "
            "WHERE id = NEW.subject_channel_id"
            ") BEGIN "
            f"UPDATE {announcement_table} "
            "SET server_id = ("
            f"SELECT server_id FROM {channel_table} "
            "WHERE id = NEW.subject_channel_id"
            ") WHERE id = NEW.id; "
            "END"
        )

    schema_editor.execute(
        f"CREATE TRIGGER {quote(CHANNEL_SYNC_TRIGGER)} "
        f"AFTER UPDATE OF server_id ON {channel_table} "
        "FOR EACH ROW "
        "WHEN OLD.server_id IS NOT NEW.server_id "
        "BEGIN "
        f"UPDATE {announcement_table} "
        "SET server_id = NEW.server_id "
        "WHERE subject_channel_id = NEW.id; "
        "END"
    )


def _install_postgresql_sync_triggers(schema_editor):
    connection = schema_editor.connection
    quote = connection.ops.quote_name
    announcement_table = quote(ANNOUNCEMENT_TABLE)
    channel_table = quote(CHANNEL_TABLE)
    announcement_trigger = quote(ANNOUNCEMENT_SYNC_TRIGGER)
    announcement_function = quote(ANNOUNCEMENT_SYNC_FUNCTION)
    channel_trigger = quote(CHANNEL_SYNC_TRIGGER)
    channel_function = quote(CHANNEL_SYNC_FUNCTION)

    schema_editor.execute(
        f"""
        CREATE FUNCTION {announcement_function}()
        RETURNS trigger AS $$
        DECLARE
            resolved_server_id bigint;
        BEGIN
            SELECT server_id INTO resolved_server_id
            FROM {channel_table}
            WHERE id = NEW.subject_channel_id
            FOR SHARE;
            IF NOT FOUND THEN
                RAISE EXCEPTION
                    'Announcement subject channel does not exist.';
            END IF;
            NEW.server_id := resolved_server_id;
            RETURN NEW;
        END;
        $$ LANGUAGE plpgsql
        """
    )
    schema_editor.execute(
        f"""
        CREATE TRIGGER {announcement_trigger}
        BEFORE INSERT OR UPDATE OF subject_channel_id, server_id
        ON {announcement_table}
        FOR EACH ROW EXECUTE FUNCTION {announcement_function}()
        """
    )
    schema_editor.execute(
        f"""
        CREATE FUNCTION {channel_function}()
        RETURNS trigger AS $$
        BEGIN
            UPDATE {announcement_table}
            SET server_id = NEW.server_id
            WHERE subject_channel_id = NEW.id;
            RETURN NEW;
        END;
        $$ LANGUAGE plpgsql
        """
    )
    schema_editor.execute(
        f"""
        CREATE TRIGGER {channel_trigger}
        AFTER UPDATE OF server_id ON {channel_table}
        FOR EACH ROW EXECUTE FUNCTION {channel_function}()
        """
    )


def _backfill_legacy_server_ids(schema_editor):
    connection = schema_editor.connection
    quote = connection.ops.quote_name
    announcement_table = quote(ANNOUNCEMENT_TABLE)
    channel_table = quote(CHANNEL_TABLE)
    if connection.vendor == "sqlite":
        schema_editor.execute(
            f"UPDATE {announcement_table} "
            f"SET {quote('server_id')} = ("
            f"SELECT {quote('server_id')} FROM {channel_table} "
            f"WHERE {channel_table}.{quote('id')} = "
            f"{announcement_table}.{quote('subject_channel_id')}"
            f") WHERE {quote('server_id')} IS NOT ("
            f"SELECT {quote('server_id')} FROM {channel_table} "
            f"WHERE {channel_table}.{quote('id')} = "
            f"{announcement_table}.{quote('subject_channel_id')}"
            ")"
        )
        return

    schema_editor.execute(
        f"UPDATE {announcement_table} AS {quote('announcement')} "
        f"SET {quote('server_id')} = {quote('channel')}.{quote('server_id')} "
        f"FROM {channel_table} AS {quote('channel')} "
        f"WHERE {quote('channel')}.{quote('id')} = "
        f"{quote('announcement')}.{quote('subject_channel_id')} "
        f"AND {quote('announcement')}.{quote('server_id')} "
        f"IS DISTINCT FROM {quote('channel')}.{quote('server_id')}"
    )


def _assert_legacy_server_ids_match_channels(schema_editor):
    connection = schema_editor.connection
    quote = connection.ops.quote_name
    comparison = (
        "IS NOT" if connection.vendor == "sqlite" else "IS DISTINCT FROM"
    )
    with connection.cursor() as cursor:
        cursor.execute(
            f"SELECT 1 FROM {quote(ANNOUNCEMENT_TABLE)} "
            f"AS {quote('announcement')} "
            f"LEFT JOIN {quote(CHANNEL_TABLE)} AS {quote('channel')} "
            f"ON {quote('channel')}.{quote('id')} = "
            f"{quote('announcement')}.{quote('subject_channel_id')} "
            f"WHERE {quote('channel')}.{quote('id')} IS NULL "
            f"OR {quote('announcement')}.{quote('server_id')} "
            f"{comparison} {quote('channel')}.{quote('server_id')} "
            "LIMIT 1"
        )
        if cursor.fetchone() is not None:
            raise RuntimeError(
                "Could not synchronize legacy Announcement.server values "
                "with their subject channels."
            )


def repair_announcement_compatibility(apps, schema_editor):
    """Repair physical compatibility columns before restoring traffic."""
    vendor = schema_editor.connection.vendor
    if vendor not in {"sqlite", "postgresql"}:
        raise RuntimeError(
            "Announcement compatibility migration supports only SQLite "
            "and PostgreSQL."
        )

    _drop_all_announcement_triggers(apps, schema_editor)
    for field_name in ("event_date", "event_time", "submission_id"):
        _make_field_nullable(apps, schema_editor, field_name)

    _ensure_legacy_server_column(apps, schema_editor)
    trigger_migration = _subject_channel_trigger_migration()
    trigger_migration.install_subject_channel_triggers(apps, schema_editor)
    if vendor == "sqlite":
        _install_sqlite_sync_triggers(schema_editor)
    else:
        _install_postgresql_sync_triggers(schema_editor)

    _backfill_legacy_server_ids(schema_editor)
    _assert_legacy_server_ids_match_channels(schema_editor)


def reverse_announcement_compatibility(apps, schema_editor):
    Announcement = apps.get_model("announcements", "Announcement")
    if (
        Announcement.objects.using(schema_editor.connection.alias)
        .filter(submission_id__isnull=True)
        .exists()
    ):
        raise IrreversibleError(
            "Cannot reverse announcement compatibility while null "
            "submission IDs exist; no replacement IDs will be invented."
        )

    _drop_all_announcement_triggers(apps, schema_editor)
    connection = schema_editor.connection
    quote = connection.ops.quote_name
    if "submission_id" in _column_map(connection, ANNOUNCEMENT_TABLE):
        field = Announcement._meta.get_field("submission_id")
        if _column_map(connection, ANNOUNCEMENT_TABLE)[
            "submission_id"
        ].null_ok:
            original_null = field.null
            field.null = True
            non_nullable_field = field.clone()
            non_nullable_field.null = False
            non_nullable_field.set_attributes_from_name("submission_id")
            non_nullable_field.model = Announcement
            try:
                schema_editor.alter_field(
                    Announcement,
                    field,
                    non_nullable_field,
                    strict=True,
                )
            finally:
                field.null = original_null

    if "server_id" in _column_map(connection, ANNOUNCEMENT_TABLE):
        schema_editor.execute(
            f"DROP INDEX IF EXISTS {quote(LEGACY_SERVER_INDEX)}"
        )
        schema_editor.execute(
            f"ALTER TABLE {quote(ANNOUNCEMENT_TABLE)} "
            f"DROP COLUMN {quote('server_id')}"
        )

    _subject_channel_trigger_migration().install_subject_channel_triggers(
        apps,
        schema_editor,
    )


class Migration(migrations.Migration):
    dependencies = [
        ("announcements", "0004_alter_announcement_event_date_and_more"),
    ]

    operations = [
        migrations.RunPython(
            repair_announcement_compatibility,
            reverse_announcement_compatibility,
        ),
        migrations.SeparateDatabaseAndState(
            database_operations=[],
            state_operations=[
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
        ),
    ]
