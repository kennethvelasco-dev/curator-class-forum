from django.urls import path

from apps.notifications import views


app_name = "notifications"

urlpatterns = [
    path("", views.history, name="history"),
    path("<int:notification_id>/read/", views.mark_read, name="mark_read"),
]
