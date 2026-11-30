
"""URL routes for announcements."""

from django.urls import path

from apps.announcements import views

app_name = "announcements"

urlpatterns = [
    path(
        "<int:server_id>/create/",
        views.create_announcement,
        name="create",
    ),
]
