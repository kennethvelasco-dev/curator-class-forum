from importlib import import_module

from django.db import migrations


def repair_compatibility(apps, schema_editor):
    migration = import_module(
        "apps.announcements.migrations."
        "0005_announcement_worker_compatibility"
    )
    migration.repair_announcement_compatibility(apps, schema_editor)


class Migration(migrations.Migration):
    dependencies = [
        ("announcements", "0005_announcement_worker_compatibility"),
    ]

    operations = [
        migrations.RunPython(
            repair_compatibility,
            migrations.RunPython.noop,
        ),
    ]
