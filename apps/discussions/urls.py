from django.urls import path

from apps.discussions import views

app_name = "discussions"
urlpatterns = [
    path("<int:thread_id>/edit/", views.edit_thread, name="edit_thread"),
    path("replies/<int:reply_id>/edit/", views.edit_reply, name="edit_reply"),
    path("<int:thread_id>/", views.thread_detail, name="thread_detail"),
]
