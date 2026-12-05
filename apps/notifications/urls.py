from django.urls import path

from apps.notifications import views

app_name = "notifications"
urlpatterns = [
    path("", views.inbox, name="inbox"),
    path("summary/", views.summary, name="summary"),
    path(
        "<int:notification_id>/open/",
        views.open_notification,
        name="open",
    ),
    path(
        "<int:notification_id>/read/",
        views.mark_read,
        name="mark_read",
    ),
]
