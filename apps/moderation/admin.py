"""Admin registration for moderation models.

Authorship-view audit records are application-immutable: ordinary users and
officers have no edit/delete views. Django admin remains available only to
platform staff for inspection; records are registered as read-only here.
"""

from django.contrib import admin

from apps.accounts.decorators import is_platform_admin
from apps.moderation.models import (
    AbuseOfAuthorityReport,
    ContentReport,
    ModerationAuditLog,
)


def _is_authorized_admin(request):
    """Check if user is an authorized platform administrator."""
    return bool(
        request.user
        and request.user.is_active
        and request.user.is_staff
        and is_platform_admin(request.user)
    )


@admin.register(ContentReport)
class ContentReportAdmin(admin.ModelAdmin):
    list_display = (
        "pk",
        "server",
        "reason",
        "is_archived",
        "outcome",
        "created_at",
    )
    list_filter = ("reason", "outcome")
    search_fields = ("submission_key",)
    readonly_fields = (
        "server",
        "reporter",
        "thread",
        "reply",
        "reason",
        "description",
        "is_archived",
        "submission_key",
        "outcome",
        "outcome_reason",
        "decided_by",
        "decided_at",
        "created_at",
    )

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False

    def has_view_permission(self, request, obj=None):
        return _is_authorized_admin(request)


@admin.register(AbuseOfAuthorityReport)
class AbuseOfAuthorityReportAdmin(admin.ModelAdmin):
    list_display = ("pk", "server", "reporter", "created_at")
    readonly_fields = (
        "server",
        "reporter",
        "description",
        "submission_key",
        "created_at",
    )

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False

    def has_view_permission(self, request, obj=None):
        return _is_authorized_admin(request)


@admin.register(ModerationAuditLog)
class ModerationAuditLogAdmin(admin.ModelAdmin):
    """Read-only inspection of retained moderation and authorship-view audits."""

    list_display = ("pk", "action", "server", "actor", "created_at")
    list_filter = ("action",)
    search_fields = ("event_key", "reason")
    readonly_fields = (
        "server",
        "actor",
        "thread",
        "reply",
        "report",
        "authority_report",
        "action",
        "reason",
        "event_key",
        "created_at",
    )

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False

    def has_view_permission(self, request, obj=None):
        return _is_authorized_admin(request)
