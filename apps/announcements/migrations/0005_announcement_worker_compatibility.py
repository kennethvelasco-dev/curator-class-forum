from django.db import migrations


ANNOUNCEMENT_TABLE = "announcements_announcement"
CHANNEL_TABLE = "channels_channel"
SERVER_TABLE = "servers_server"
LEGACY_SERVER_INDEX = "announcements_legacy_server_id_compat_idx"
LEGACY_SERVER_TRIGGER = "announcements_sync_legacy_server"
LEGACY_SERVER_FUNCTION = "announcements_sync_legacy_server"


def _column_map(connection, table_name):
    with connection.cursor() as cursor:
        columns = connection.introspection.get_table_description(
            cursor,
            table_name,
        )
    return {column.name: column for column in columns}


def _subject_channel_trigger_migration():
    from importlib import import_module

    return import_module(
        "apps.announcements.migrations.0002_remove_announcement_server_and_more"
    )


def _remove_sqlite_subject_channel_triggers(apps, schema_editor):
    _subject_channel_trigger_migration().remove_subject_channel_triggers(
        apps,
        schema_editor,
    )


def _install_sqlite_subject_channel_triggers(apps, schema_editor):
    _subject_channel_trigger_migration().install_subject_channel_triggers(
        apps,
        schema_editor,
    )


def allow_missing_submission_ids(apps, schema_editor):
    Announcement = apps.get_model("announcements", "Announcement")
    connection = schema_editor.connection
    columns = _column_map(connection, Announcement._meta.db_table)
    column = columns.get("submission_id")
    if column is None:
        raise RuntimeError(
            "Announcement.submission_id is missing during the compatibility "
            "migration."
        )
    if connection.vendor == "sqlite":
        _remove_sqlite_subject_channel_triggers(apps, schema_editor)
    if column.null_ok:
        return

    field = Announcement._meta.get_field("submission_id")
    nullable_field = field.clone()
    nullable_field.null = True
    nullable_field.set_attributes_from_name(field.name)
    nullable_field.model = Announcement
    schema_editor.alter_field(
        Announcement,
        field,
        nullable_field,
        strict=True,
    )


def _ensure_legacy_server_column(apps, schema_editor):
    connection = schema_editor.connection
    announcement_table = connection.ops.quote_name(ANNOUNCEMENT_TABLE)
    server_column = connection.ops.quote_name("server_id")
    server_table = connection.ops.quote_name(SERVER_TABLE)
    id_column = connection.ops.quote_name("id")

    legacy_column_missing = (
        "server_id" not in _column_map(connection, ANNOUNCEMENT_TABLE)
    )
    if legacy_column_missing:
        schema_editor.execute(
            f"ALTER TABLE {announcement_table} "
            f"ADD COLUMN {server_column} bigint NULL "
            f"REFERENCES {server_table} ({id_column}) ON DELETE CASCADE"
        )
        schema_editor.execute(
            f"CREATE INDEX IF NOT EXISTS "
            f"{connection.ops.quote_name(LEGACY_SERVER_INDEX)} "
            f"ON {announcement_table} ({server_column})"
        )

    channel_table = connection.ops.quote_name(CHANNEL_TABLE)
    channel_server = connection.ops.quote_name("server_id")
    subject_channel = connection.ops.quote_name("subject_channel_id")
    schema_editor.execute(
        f"UPDATE {announcement_table} "
        f"SET {server_column} = ("
        f"SELECT {channel_server} FROM {channel_table} "
        f"WHERE {channel_table}.{id_column} = "
        f"{announcement_table}.{subject_channel}"
        f") WHERE {announcement_table}.{server_column} IS NULL"
    )
    with connection.cursor() as cursor:
        cursor.execute(
            f"SELECT 1 FROM {announcement_table} "
            f"LEFT JOIN {channel_table} ON "
            f"{announcement_table}.{subject_channel} = "
            f"{channel_table}.{id_column} "
            f"WHERE {announcement_table}.{server_column} IS NULL "
            f"OR {announcement_table}.{server_column} <> "
            f"{channel_table}.{channel_server} "
            "LIMIT 1"
        )
        if cursor.fetchone() is not None:
            raise RuntimeError(
                "Could not synchronize legacy Announcement.server values "
                "with their subject channels."
            )


def _install_sqlite_sync_trigger(schema_editor):
    connection = schema_editor.connection
    announcement_table = connection.ops.quote_name(ANNOUNCEMENT_TABLE)
    channel_table = connection.ops.quote_name(CHANNEL_TABLE)
    schema_editor.execute(
        f"DROP TRIGGER IF EXISTS "
        f"{connection.ops.quote_name(LEGACY_SERVER_TRIGGER + '_insert')}"
    )
    schema_editor.execute(
        f"DROP TRIGGER IF EXISTS "
        f"{connection.ops.quote_name(LEGACY_SERVER_TRIGGER + '_update')}"
    )
    for suffix, event in (
        ("insert", "INSERT"),
        ("update", "UPDATE OF subject_channel_id, server_id"),
    ):
        trigger_name = connection.ops.quote_name(
            LEGACY_SERVER_TRIGGER + "_" + suffix
        )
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


def _install_postgresql_sync_trigger(schema_editor):
    connection = schema_editor.connection
    announcement_table = connection.ops.quote_name(ANNOUNCEMENT_TABLE)
    trigger_name = connection.ops.quote_name(LEGACY_SERVER_TRIGGER)
    function_name = connection.ops.quote_name(LEGACY_SERVER_FUNCTION)
    schema_editor.execute(
        f"DROP TRIGGER IF EXISTS {trigger_name} ON {announcement_table}"
    )
    schema_editor.execute(
        f"""
        CREATE OR REPLACE FUNCTION {function_name}()
        RETURNS trigger AS $$
        DECLARE
            resolved_server_id bigint;
        BEGIN
            SELECT server_id INTO resolved_server_id
            FROM {connection.ops.quote_name(CHANNEL_TABLE)}
            WHERE id = NEW.subject_channel_id;
            NEW.server_id := resolved_server_id;
            RETURN NEW;
        END;
        $$ LANGUAGE plpgsql
        """
    )
    schema_editor.execute(
        f"""
        CREATE TRIGGER {trigger_name}
        BEFORE INSERT OR UPDATE OF subject_channel_id, server_id
        ON {announcement_table}
        FOR EACH ROW EXECUTE FUNCTION {function_name}()
        """
    )


def install_legacy_server_sync(apps, schema_editor):
    _ensure_legacy_server_column(apps, schema_editor)
    vendor = schema_editor.connection.vendor
    if vendor == "sqlite":
        _install_sqlite_sync_trigger(schema_editor)
        _install_sqlite_subject_channel_triggers(apps, schema_editor)
    elif vendor == "postgresql":
        _install_postgresql_sync_trigger(schema_editor)
    else:
        raise RuntimeError(
            "Announcement compatibility migration supports only SQLite "
            "and PostgreSQL."
        )


class Migration(migrations.Migration):
    dependencies = [
        ("announcements", "0004_alter_announcement_event_date_and_more"),
    ]

    operations = [
        migrations.RunPython(
            allow_missing_submission_ids,
            migrations.RunPython.noop,
        ),
        migrations.RunPython(
            install_legacy_server_sync,
            migrations.RunPython.noop,
        ),
    ]
