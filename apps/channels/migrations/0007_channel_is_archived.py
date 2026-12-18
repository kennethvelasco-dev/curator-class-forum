from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("channels", "0006_add_forum_channel_type"),
    ]

    operations = [
        migrations.AddField(
            model_name="channel",
            name="is_archived",
            field=models.BooleanField(db_default=False, default=False),
        ),
    ]
