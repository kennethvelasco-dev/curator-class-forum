from django.db import migrations, models
from django.db.models import Count


def reconcile_duplicate_reports(apps, schema_editor):
    """Archive duplicates created between the expand and constraint phases."""
    ContentReport = apps.get_model("moderation", "ContentReport")
    db_alias = schema_editor.connection.alias
    reports = ContentReport.objects.using(db_alias)

    for target_field in ("thread", "reply"):
        target_id_field = f"{target_field}_id"
        duplicate_groups = (
            reports.filter(**{f"{target_field}__isnull": False})
            .values("reporter_id", target_id_field)
            .annotate(report_count=Count("pk"))
            .filter(report_count__gt=1)
        )
        for group in duplicate_groups.iterator():
            duplicate_ids = list(
                reports.filter(
                    reporter_id=group["reporter_id"],
                    **{target_id_field: group[target_id_field]},
                )
                .order_by("created_at", "pk")
                .values_list("pk", flat=True)[1:]
            )
            reports.filter(pk__in=duplicate_ids).update(is_archived=True)


def reverse_reconcile_duplicate_reports(apps, schema_editor):
    """Restore active state when reversing the constraint phase."""
    ContentReport = apps.get_model("moderation", "ContentReport")
    db_alias = schema_editor.connection.alias
    ContentReport.objects.using(db_alias).update(is_archived=False)


class Migration(migrations.Migration):

    dependencies = [
        ("moderation", "0004_contentreport_description_and_more"),
    ]

    operations = [
        migrations.RunPython(
            reconcile_duplicate_reports,
            reverse_reconcile_duplicate_reports,
        ),
        migrations.AddConstraint(
            model_name="contentreport",
            constraint=models.UniqueConstraint(
                condition=models.Q(
                    ("is_archived", False),
                    ("thread__isnull", False),
                ),
                fields=("reporter", "thread"),
                name="moderation_report_reporter_thread_unique",
            ),
        ),
        migrations.AddConstraint(
            model_name="contentreport",
            constraint=models.UniqueConstraint(
                condition=models.Q(
                    ("is_archived", False),
                    ("reply__isnull", False),
                ),
                fields=("reporter", "reply"),
                name="moderation_report_reporter_reply_unique",
            ),
        ),
    ]
