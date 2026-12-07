from django.urls import path

from apps.accounts import views

app_name = "accounts"
urlpatterns = [
    path("register/", views.register, name="register"),
    path("login/", views.login_view, name="login"),
    path("logout/", views.logout_view, name="logout"),
    path("dashboard/", views.dashboard, name="dashboard"),
    path(
        "registration/complete/",
        views.registration_complete,
        name="registration_complete",
    ),
    path(
        "verify/<int:user_id>/",
        views.verify_email_form,
        name="verify_email_form",
    ),
    path(
        "verify/<int:user_id>/<str:token>/",
        views.verify_email,
        name="verify_email",
    ),
    path(
        "verify-registration/<int:registration_id>/",
        views.complete_registration_form,
        name="complete_registration_form",
    ),
    path(
        "verify-registration/<int:registration_id>/<str:token>/",
        views.complete_registration,
        name="complete_registration",
    ),
    path(
        "admin/accounts/",
        views.admin_account_management,
        name="admin_account_management",
    ),
]
