"""Shared authorization helpers for abuse-of-authority investigation access."""

from django.db.models import Exists, OuterRef

from apps.moderation.models import AbuseOfAuthorityReport


def open_authority_reports(server=None):
    qs = AbuseOfAuthorityReport.objects.filter(status="open")
    if server is not None:
        qs = qs.filter(server=server)
    return qs


def server_has_open_authority_report(server):
    return open_authority_reports(server=server).exists()


def admin_may_inspect_server(user, server):
    if not getattr(user, "is_active", False):
        return False
    # Logically deleted servers (is_active=False, see server_deletion service)
    # are never inspectable, even with an open authority report.
    if not getattr(server, "is_active", False):
        return False
    from apps.accounts.decorators import is_platform_admin

    if not is_platform_admin(user):
        return False
    return server_has_open_authority_report(server)
