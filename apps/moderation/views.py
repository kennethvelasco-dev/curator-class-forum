"""Views for content reports, moderation outcomes, and authorship views."""

from django.contrib import messages
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import connection, transaction
from django.core.paginator import Paginator
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods

from apps.accounts.decorators import admin_required, is_platform_admin, verified_required
from apps.moderation.audit import audit_log_queryset, build_audit_display_rows
from apps.discussions.models import Reply, Thread
from apps.moderation.forms import (
    AbuseOfAuthorityReportForm,
    AuthorityReportResolveForm,
    AuthorshipViewForm,
    ContentReportForm,
    ModerationDecisionForm,
)
from apps.moderation.models import (
    AbuseOfAuthorityReport,
    AuditAction,
    ContentReport,
    ModerationAuditLog,
)
from apps.moderation.services import (
    decide_content_report,
    record_authorship_view,
    resolve_abuse_of_authority_report,
    submit_abuse_of_authority_report,
    submit_content_report,
)
from apps.servers.models import Membership, MembershipRole, MembershipStatus, Server
from apps.servers.permissions import (
    can_view_server_member_list,
    is_active_president_of_server,
)
from apps.servers.services.access import user_can_access_channel


def _reportable_post(*, thread_id=None, reply_id=None):
    if thread_id is not None:
        return get_object_or_404(
            Thread.objects.select_related("channel", "channel__server"),
            pk=thread_id,
        )
    return get_object_or_404(
        Reply.objects.select_related(
            "thread",
            "thread__channel",
            "thread__channel__server",
        ),
        pk=reply_id,
    )


def _post_channel(post):
    return post.channel if isinstance(post, Thread) else post.thread.channel


def _content_report(request, *, thread_id=None, reply_id=None):
    post = _reportable_post(thread_id=thread_id, reply_id=reply_id)
    channel = _post_channel(post)
    if (
        not request.user.is_active
        or not channel.server.is_active
        or not user_can_access_channel(request.user, channel)
    ):
        raise PermissionDenied

    if request.method == "POST":
        form = ContentReportForm(request.POST)
        if form.is_valid():
            try:
                submit_content_report(
                    reporter=request.user,
                    reason=form.cleaned_data["reason"],
                    submission_key=form.cleaned_data["submission_key"],
                    description=form.cleaned_data["description"],
                    thread=post if isinstance(post, Thread) else None,
                    reply=post if isinstance(post, Reply) else None,
                )
            except ValidationError as exc:
                form.add_error(None, exc.messages)
            else:
                messages.success(request, "Your report was submitted.")
                if isinstance(post, Thread):
                    return redirect("discussions:thread_detail", thread_id=post.pk)
                return redirect(
                    "discussions:thread_detail",
                    thread_id=post.thread_id,
                )
    else:
        form = ContentReportForm()

    return render(
        request,
        "moderation/report_content.html",
        {
            "form": form,
            "server": channel.server,
        },
    )


@never_cache
@verified_required
@require_http_methods(["GET", "POST"])
def report_thread(request, thread_id):
    return _content_report(request, thread_id=thread_id)


@never_cache
@verified_required
@require_http_methods(["GET", "POST"])
def report_reply(request, reply_id):
    return _content_report(request, reply_id=reply_id)


@never_cache
@verified_required
@require_http_methods(["GET"])
def report_queue(request, server_id):
    with transaction.atomic():
        server = get_object_or_404(
            Server.objects.select_for_update(), pk=server_id, is_active=True
        )
        is_platform_admin_user = is_platform_admin(request.user)
        # D5: Admin investigation requires at least one open authority report.
        has_open_authority_report = False
        if is_platform_admin_user:
            has_open_authority_report = AbuseOfAuthorityReport.objects.filter(
                server=server, status="open"
            ).exists()
        # Platform admin without an open authority report may not access the queue.
        is_admin = is_platform_admin_user and has_open_authority_report
        can_decide = can_view_server_member_list(request.user, server)
        if not request.user.is_active or not (
            can_view_server_member_list(request.user, server) or is_admin
        ):
            raise PermissionDenied
        reports = (
            ContentReport.objects.filter(server=server, is_archived=False)
            .select_related("thread", "reply__thread")
            .order_by("created_at", "pk")
        )
        report_items = []
        for report in reports:
            target_title = (
                report.thread.title
                if report.thread_id is not None
                else report.reply.thread.title
            )
            report_items.append(
                {
                    "id": report.pk,
                    "reason": report.get_reason_display(),
                    "description": report.description,
                    "target_label": (
                        "Thread" if report.thread_id is not None else "Reply on"
                    ),
                    "target_title": target_title,
                    "created_at": report.created_at,
                    "outcome": report.get_outcome_display() if report.outcome else "",
                    "outcome_reason": report.outcome_reason if can_decide else "",
                    "is_pending": not report.outcome,
                    "is_anonymous_reply": (
                        report.reply_id is not None and report.reply.is_anonymous
                    ),
                }
            )
        admin_authority_reports = None
        if is_platform_admin_user and has_open_authority_report:
            admin_authority_reports = list(
                AbuseOfAuthorityReport.objects.filter(server=server, status="open")
                .order_by("created_at", "pk")
                .values("id", "description")
            )
        # Authorship reveal visibility:
        # - Platform admin: only when authority report exists for that server
        # - Active President (non-platform-admin): always allowed
        is_active_president = Membership.objects.filter(
            user=request.user,
            server=server,
            role=MembershipRole.PRESIDENT,
            status=MembershipStatus.ACTIVE,
        ).exists()
        is_president_non_admin = is_active_president and not is_platform_admin_user
        can_view_authorship = (is_platform_admin_user and has_open_authority_report) or is_president_non_admin
        # Audit log visibility must match audit_log endpoint:
        # - Platform admin: only when authority report exists for that server
        # - Non-admin active President: always allowed
        can_view_audit_log = (is_platform_admin_user and has_open_authority_report) or is_president_non_admin
    return render(
        request,
        "moderation/report_queue.html",
        {
            "server": server,
            "reports": report_items,
            "can_decide": can_decide,
            "can_view_authorship": can_view_authorship,
            "can_view_audit_log": can_view_audit_log,
            "admin_authority_reports": admin_authority_reports,
        },
    )


@never_cache
@verified_required
@require_http_methods(["GET"])
def audit_log(request, server_id):
    """Server-scoped audit log for the active President (or scoped Platform Admin).

    President authorization is revalidated under Server → Membership locks
    matching transfer_presidency / change_member_role. SQLite does not provide
    multi-connection row-lock isolation for select_for_update.
    """
    if not request.user.is_active:
        raise PermissionDenied

    action = (request.GET.get("action") or "").strip()
    admin = is_platform_admin(request.user)

    with transaction.atomic():
        server = Server.objects.select_for_update().filter(pk=server_id).first()
        if server is None:
            raise PermissionDenied

        if admin:
            if not AbuseOfAuthorityReport.objects.filter(server=server, status="open").exists():
                raise PermissionDenied
        else:
            membership_qs = Membership.objects
            if getattr(connection.features, "has_select_for_update_of", False):
                membership_qs = membership_qs.select_for_update(of=("self",))
            else:
                membership_qs = membership_qs.select_for_update()
            if not membership_qs.filter(
                user_id=request.user.pk,
                server_id=server.pk,
                role=MembershipRole.PRESIDENT,
                status=MembershipStatus.ACTIVE,
            ).exists():
                raise PermissionDenied

        queryset = audit_log_queryset(server=server, action=action or None)
        audit_page = Paginator(queryset, 50).get_page(request.GET.get("page"))
        object_list = list(audit_page.object_list)

    entries = build_audit_display_rows(
        object_list,
        global_feed=False,
        include_titles=True,
    )
    return render(
        request,
        "moderation/audit_log.html",
        {
            "server": server,
            "audit_page": audit_page,
            "entries": entries,
            "action_filter": action if action in AuditAction.values else "",
            "action_choices": AuditAction.choices,
            "is_global_feed": False,
        },
    )


@never_cache
@admin_required
@require_http_methods(["GET"])
def admin_audit_log(request):
    """Platform Admin audit feed (metadata only).

    Platform events always; server events only for abuse-reported servers
    (FR-026 / UC-07 alignment).
    """
    action = (request.GET.get("action") or "").strip()
    with transaction.atomic():
        initial_server_ids = list(
            AbuseOfAuthorityReport.objects.filter(status="open")
            .values_list("server_id", flat=True)
            .distinct()
        )
        # Lock those Server rows in PK order so a concurrent resolution
        # cannot commit between the eligibility snapshot and the
        # re-read below. Materialize the locked IDs.
        if initial_server_ids:
            locked_server_ids = list(
                Server.objects.select_for_update()
                .filter(pk__in=initial_server_ids)
                .order_by("pk")
                .values_list("pk", flat=True)
            )
        else:
            locked_server_ids = []
        # Re-read open reports restricted to the locked server IDs.
        reported_server_ids = list(
            AbuseOfAuthorityReport.objects.filter(
                status="open", server_id__in=locked_server_ids
            )
            .values_list("server_id", flat=True)
            .distinct()
        )
        queryset = audit_log_queryset(
            server=None,
            action=action or None,
            admin_scoped=True,
            reported_server_ids=reported_server_ids,
        )
        audit_page = Paginator(queryset, 50).get_page(request.GET.get("page"))
        audit_page.object_list = list(audit_page.object_list)
    entries = build_audit_display_rows(
        audit_page.object_list,
        global_feed=True,
        include_titles=False,
    )
    return render(
        request,
        "moderation/admin_audit_log.html",
        {
            "audit_page": audit_page,
            "entries": entries,
            "action_filter": action if action in AuditAction.values else "",
            "action_choices": AuditAction.choices,
            "is_global_feed": True,
        },
    )


@never_cache
@verified_required
@require_http_methods(["GET", "POST"])
def decide_report(request, report_id):
    report = get_object_or_404(
        ContentReport.objects.select_related(
            "server",
            "thread",
            "reply",
            "reply__thread",
        ),
        pk=report_id,
        is_archived=False,
    )
    if (
        not request.user.is_active
        or not report.server.is_active
        or not can_view_server_member_list(request.user, report.server)
    ):
        raise PermissionDenied

    if request.method == "POST":
        form = ModerationDecisionForm(request.POST)
        if form.is_valid():
            try:
                decide_content_report(
                    report_id=report.pk,
                    actor=request.user,
                    outcome=form.cleaned_data["outcome"],
                    reason=form.cleaned_data["reason"],
                )
            except ValidationError as exc:
                form.add_error(None, exc.messages)
            else:
                messages.success(request, "The moderation outcome was recorded.")
                return redirect(
                    "moderation:report_queue",
                    server_id=report.server_id,
                )
    else:
        form = ModerationDecisionForm()

    target_title = (
        report.thread.title
        if report.thread_id is not None
        else report.reply.thread.title
    )
    target_body = (
        report.thread.body
        if report.thread_id is not None
        else report.reply.body
    )
    return render(
        request,
        "moderation/decide_report.html",
        {
            "server_name": report.server.name,
            "report_reason": report.get_reason_display(),
            "report_description": report.description or "",
            "target_label": (
                "Thread" if report.thread_id is not None else "Reply on"
            ),
            "target_title": target_title,
            "target_body": target_body,
            "form": form,
        },
    )


@never_cache
@verified_required
@require_http_methods(["GET", "POST"])
def report_abuse_of_authority(request, server_id):
    server = get_object_or_404(Server, pk=server_id, is_active=True)
    if (
        not request.user.is_active
        or not Membership.objects.filter(
            user=request.user,
            server=server,
            status=MembershipStatus.ACTIVE,
        ).exists()
    ):
        raise PermissionDenied

    if request.method == "POST":
        form = AbuseOfAuthorityReportForm(request.POST)
        if form.is_valid():
            try:
                submit_abuse_of_authority_report(
                    reporter=request.user,
                    server=server,
                    description=form.cleaned_data["description"],
                    submission_key=form.cleaned_data["submission_key"],
                )
            except ValidationError as exc:
                form.add_error(None, exc.messages)
            else:
                messages.success(
                    request,
                    "Your abuse-of-authority report was submitted.",
                )
                return redirect("channels:rules", server_id=server.pk)
    else:
        form = AbuseOfAuthorityReportForm()

    return render(
        request,
        "moderation/report_abuse_of_authority.html",
        {"server": server, "form": form},
    )


@never_cache
@verified_required
@require_http_methods(["GET", "POST"])
def view_authorship(request, report_id):
    report = get_object_or_404(
        ContentReport.objects.select_related(
            "server",
            "reply",
            "reply__thread",
            "reply__thread__channel",
        ),
        pk=report_id,
        reply__isnull=False,
    )
    server = report.reply.thread.channel.server
    if (
        not request.user.is_active
        or not server.is_active
        or not report.reply.is_anonymous
    ):
        raise PermissionDenied

    admin = is_platform_admin(request.user)
    president = Membership.objects.filter(
        user=request.user,
        server=server,
        role=MembershipRole.PRESIDENT,
        status=MembershipStatus.ACTIVE,
    ).exists()
    if admin:
        authority_reports = AbuseOfAuthorityReport.objects.filter(server=server, status="open")
        if not authority_reports.exists():
            raise PermissionDenied
    elif not president:
        raise PermissionDenied

    if request.method == "POST":
        form = AuthorshipViewForm(
            request.POST,
            server=server,
            is_platform_admin=admin,
        )
        if form.is_valid():
            authority_report = form.cleaned_data.get("authority_report")
            try:
                _, identity = record_authorship_view(
                    report_id=report.pk,
                    viewer=request.user,
                    reason=form.cleaned_data["reason"],
                    submission_key=form.cleaned_data["submission_key"],
                    authority_report_id=(
                        authority_report.pk if authority_report else None
                    ),
                )
            except ValidationError as exc:
                form.add_error(None, exc.messages)
            else:
                return render(
                    request,
                    "moderation/view_authorship.html",
                    {
                        "server": server,
                        "identity": identity,
                        "view_recorded": True,
                    },
                )
    else:
        form = AuthorshipViewForm(
            server=server,
            is_platform_admin=admin,
        )

    return render(
        request,
        "moderation/view_authorship.html",
        {
            "server": server,
            "form": form,
            "view_recorded": False,
        },
    )
@never_cache
@admin_required
@require_http_methods(["GET"])
def authority_report_dashboard(request):
    reports = AbuseOfAuthorityReport.objects.select_related("server").order_by("-created_at", "-pk")
    page = Paginator(reports, 20).get_page(request.GET.get("page"))
    return render(request, "moderation/authority_report_dashboard.html", {"page": page})


@never_cache
@admin_required
@require_http_methods(["GET", "POST"])
def authority_report_detail(request, report_id):
    report = get_object_or_404(AbuseOfAuthorityReport.objects.select_related("server"), pk=report_id)
    from apps.moderation.permissions import admin_may_inspect_server

    # The "Inspect server" link reflects current server-level eligibility.
    # Another open report for this server may still grant access even when
    # this report is resolved, so eligibility is computed here, not from the
    # current report's status alone.
    can_inspect = admin_may_inspect_server(request.user, report.server)

    if request.method == "POST":
        if report.status == "resolved":
            messages.error(request, "Already resolved.")
            return redirect("moderation:authority_report_detail", report_id=report.pk)
        form = AuthorityReportResolveForm(request.POST)
        if form.is_valid():
            try:
                resolve_abuse_of_authority_report(report_id=report.pk, admin=request.user, note=form.cleaned_data["resolution_note"])
            except ValidationError as exc:
                form.add_error(None, exc.messages)
            else:
                messages.success(request, "Resolved.")
                return redirect("moderation:authority_report_detail", report_id=report.pk)
    else:
        form = AuthorityReportResolveForm()
    return render(
        request,
        "moderation/authority_report_detail.html",
        {"report": report, "form": form, "can_inspect": can_inspect},
    )


@never_cache
@admin_required
@require_http_methods(["GET"])
def admin_server_channels(request, server_id):
    from apps.moderation.permissions import admin_may_inspect_server

    with transaction.atomic():
        server = get_object_or_404(
            Server.objects.select_for_update(), pk=server_id, is_active=True
        )
        if not admin_may_inspect_server(request.user, server):
            raise PermissionDenied
        from apps.channels.models import Channel

        channels = Channel.objects.filter(server=server).order_by("pk")
        page = Paginator(channels, 20).get_page(request.GET.get("page"))
        page.object_list = list(page.object_list)
    return render(request, "moderation/admin_server_channels.html", {"server": server, "page": page})


@never_cache
@admin_required
@require_http_methods(["GET"])
def admin_channel_threads(request, server_id, channel_id):
    from apps.moderation.permissions import admin_may_inspect_server

    with transaction.atomic():
        server = get_object_or_404(
            Server.objects.select_for_update(), pk=server_id, is_active=True
        )
        if not admin_may_inspect_server(request.user, server):
            raise PermissionDenied
        from apps.channels.models import Channel

        channel = get_object_or_404(Channel, pk=channel_id, server=server)
        from apps.discussions.models import Thread

        threads = Thread.objects.filter(channel=channel).order_by("-created_at", "-pk")
        page = Paginator(threads, 20).get_page(request.GET.get("page"))
        page.object_list = list(page.object_list)
    return render(request, "moderation/admin_channel_threads.html", {"server": server, "channel": channel, "page": page})


@never_cache
@admin_required
@require_http_methods(["GET"])
def admin_thread_detail(request, thread_id):
    from apps.moderation.permissions import admin_may_inspect_server
    from apps.discussions.anonymity.service import resolve_identities

    thread_ref = get_object_or_404(
        Thread.objects.values("channel__server_id"), pk=thread_id
    )
    with transaction.atomic():
        server = get_object_or_404(
            Server.objects.select_for_update(), pk=thread_ref["channel__server_id"]
        )
        thread = get_object_or_404(
            Thread.objects.select_related("channel__server"), pk=thread_id
        )
        if thread.channel.server_id != server.pk:
            raise PermissionDenied
        if not server.is_active:
            raise PermissionDenied
        if not admin_may_inspect_server(request.user, server):
            raise PermissionDenied
        from apps.discussions.models import Reply

        replies = list(Reply.objects.filter(thread=thread).order_by("created_at", "pk"))
        identities = resolve_identities(thread, [thread, *replies])
    return render(
        request,
        "moderation/admin_thread_detail.html",
        {
            "thread": thread,
            "replies": replies,
            "thread_identity": identities[0],
            "reply_items": list(zip(replies, identities[1:])),
        },
    )
