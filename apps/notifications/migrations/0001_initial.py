# Generated for Sprint 4 issue #42 against baseline 95015ed.

import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):
    initial = True

    dependencies = [
        ("announcements", "0002_remove_announcement_server_and_more"),
        ("discussions", "0003_reply_submission_key_and_more"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name="Notification",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("kind", models.CharField(choices=[
                    ("announcement_published", "New announcement"),
                    ("announcement_edited", "Edited announcement"),
                    ("reply", "New reply"),
                    ("moderation", "Moderation outcome"),
                    ("authorship_view", "Authorship view"),
                ], max_length=32)),
                ("notification_type", models.CharField(blank=True, choices=[
                    ("announcement_published", "New announcement"),
                    ("announcement_edited", "Edited announcement"),
                    ("reply", "New reply"),
                    ("moderation", "Moderation outcome"),
                    ("authorship_view", "Authorship view"),
                ], default="", max_length=32)),
                ("title", models.CharField(blank=True, default="", max_length=120)),
                ("message", models.CharField(max_length=240)),
                ("link", models.CharField(blank=True, default="", max_length=500)),
                ("target_type", models.CharField(blank=True, default="", max_length=24)),
                ("target_id", models.PositiveBigIntegerField(blank=True, null=True)),
                ("idempotency_key", models.CharField(blank=True, default="", max_length=160)),
                ("is_read", models.BooleanField(default=False)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("read_at", models.DateTimeField(blank=True, null=True)),
                ("actor", models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name="notifications_triggered", to=settings.AUTH_USER_MODEL)),
                ("announcement", models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.CASCADE, related_name="notifications", to="announcements.announcement")),
                ("recipient", models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name="notifications", to=settings.AUTH_USER_MODEL)),
                ("reply", models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.CASCADE, related_name="notifications", to="discussions.reply")),
                ("thread", models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.CASCADE, related_name="notifications", to="discussions.thread")),
            ],
            options={"ordering": ("-created_at", "-pk")},
        ),
        migrations.AddIndex(
            model_name="notification",
            index=models.Index(fields=["recipient", "is_read", "-created_at"], name="notif_user_unread_idx"),
        ),
        migrations.AddConstraint(
            model_name="notification",
            constraint=models.CheckConstraint(
                condition=models.Q(kind__in=["announcement_published", "announcement_edited", "reply", "moderation", "authorship_view"]),
                name="notifications_kind_valid",
            ),
        ),
        migrations.AddConstraint(
            model_name="notification",
            constraint=models.CheckConstraint(
                condition=models.Q(notification_type="") | models.Q(notification_type__in=["announcement_published", "announcement_edited", "reply", "moderation", "authorship_view"]),
                name="notifications_type_valid",
            ),
        ),
        migrations.AddConstraint(
            model_name="notification",
            constraint=models.UniqueConstraint(
                condition=~models.Q(("idempotency_key", "")),
                fields=("recipient", "idempotency_key"),
                name="notifications_recipient_idempotency_uniq",
            ),
        ),
    ]
