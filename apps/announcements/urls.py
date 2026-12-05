
"""URL routes for announcements."""

from django.urls import path

from apps.announcements import views

app_name = "announcements"

urlpatterns = [
    path(
        "<int:server_id>/",
        views.announcement_feed,
        name="feed",
    ),
    path(
        "<int:server_id>/subjects/<int:channel_id>/",
        views.channel_announcements,
        name="channel",
    ),
    path(
        "<int:server_id>/announcements/<int:announcement_id>/edit/",
        views.edit_announcement,
        name="edit",
    ),
    path(
        "<int:server_id>/create/",
        views.create_announcement,
        name="create",
    ),
]
