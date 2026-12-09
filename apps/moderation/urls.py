from django.urls import path

from apps.moderation import views

app_name = "moderation"
urlpatterns = [
    path(
        "threads/<int:thread_id>/report/",
        views.report_thread,
        name="report_thread",
    ),
    path(
        "replies/<int:reply_id>/report/",
        views.report_reply,
        name="report_reply",
    ),
    path(
        "servers/<int:server_id>/reports/",
        views.report_queue,
        name="report_queue",
    ),
    path(
        "servers/<int:server_id>/audit-log/",
        views.audit_log,
        name="audit_log",
    ),
    path(
        "audit-log/",
        views.admin_audit_log,
        name="admin_audit_log",
    ),
    path(
        "reports/<int:report_id>/decide/",
        views.decide_report,
        name="decide_report",
    ),
    path(
        "servers/<int:server_id>/abuse-of-authority/",
        views.report_abuse_of_authority,
        name="report_abuse_of_authority",
    ),
    path(
        "reports/<int:report_id>/view-authorship/",
        views.view_authorship,
        name="view_authorship",
    ),
]
