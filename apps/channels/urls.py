
"""URL patterns for class channels."""

from django.urls import path

from apps.channels import views
from apps.discussions import views as discussion_views

app_name = "channels"

urlpatterns = [
    path(
        "calendar/",
        views.calendar_index,
        name="calendar_index",
    ),
    path(
        "<int:server_id>/calendar/",
        views.calendar_view,
        name="calendar",
    ),
    path(
        "<int:server_id>/rules/",
        views.rules_channel,
        name="rules",
    ),
    path(
        "<int:server_id>/subjects/<int:channel_id>/",
        views.subject_channel,
        name="subject",
    ),
    path(
        "<int:server_id>/subjects/<int:channel_id>/edit/",
        views.edit_subject_channel,
        name="edit_subject",
    ),
    path(
        "<int:server_id>/subjects/create/",
        views.create_subject_channel,
        name="create_subject",
    ),
    path(
        "<int:server_id>/forums/",
        views.manage_forum_channels,
        name="manage_forums",
    ),
    path(
        "<int:server_id>/forums/create/",
        views.create_forum_channel,
        name="create_forum",
    ),
    path(
        "<int:server_id>/forums/<int:channel_id>/",
        views.forum_channel,
        name="forum",
    ),
    path(
        "<int:server_id>/forums/<int:channel_id>/edit/",
        views.edit_forum_channel,
        name="edit_forum",
    ),
    path(
        "<int:server_id>/forums/<int:channel_id>/delete/",
        views.delete_forum_channel,
        name="delete_forum",
    ),
    path(
        "<int:server_id>/subjects/<int:channel_id>/new-thread/",
        discussion_views.create_thread,
        name="create_thread",
    ),
    path(
        "<int:server_id>/forums/<int:channel_id>/new-thread/",
        discussion_views.create_thread,
        name="create_forum_thread",
    ),
]
