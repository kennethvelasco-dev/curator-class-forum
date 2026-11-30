from django.urls import path

from apps.discussions import views

app_name = "discussions"
urlpatterns = [
    path("<int:thread_id>/", views.thread_detail, name="thread_detail"),
]
