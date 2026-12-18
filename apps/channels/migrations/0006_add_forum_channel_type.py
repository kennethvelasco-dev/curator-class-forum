from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("channels", "0005_merge_20261122_1314"),
    ]

    operations = [
        migrations.RemoveConstraint(
            model_name="channel",
            name="channels_channel_type_valid",
        ),
        migrations.AlterField(
            model_name="channel",
            name="channel_type",
            field=models.CharField(
                choices=[
                    ("announcements", "Announcements"),
                    ("calendar", "Calendar"),
                    ("forum", "Forum"),
                    ("rules", "Rules"),
                    ("subject", "Subject"),
                ],
                max_length=20,
            ),
        ),
        migrations.AddConstraint(
            model_name="channel",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    channel_type__in=[
                        "announcements",
                        "calendar",
                        "forum",
                        "rules",
                        "subject",
                    ]
                ),
                name="channels_channel_type_valid",
            ),
        ),
    ]
