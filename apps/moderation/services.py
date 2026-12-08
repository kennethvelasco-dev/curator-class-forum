"""Authorized, transactional moderation and authorship-view workflows."""

from django.core.exceptions import PermissionDenied, ValidationError
from django.contrib.auth import get_user_model
from django.db import transaction
from django.utils import timezone

from apps.discussions.models import Reply, Thread
from apps.moderation.models import (
    AbuseOfAuthorityReport,
    AuditAction,
    ContentReport,
    ModerationAuditLog,
    ModerationOutcome,
    ReportReason,
)
from apps.servers.models import (
    Membership,
    MembershipRole,
    MembershipStatus,
    Server,
)
from apps.servers.services.access import user_can_access_channel


def _require_verified_user(user, *, db_alias):
    if not get_user_model().objects.using(db_alias).filter(
        pk=user.pk,
        is_active=True,
        is_email_verified=True,
    ).exists():
        raise PermissionDenied


def _require_verified_active_member(user, server, *, db_alias):
    _require_verified_user(user, db_alias=db_alias)
    if (
        not server.is_active
        or not Membership.objects.using(db_alias).filter(
            user_id=user.pk,
            server_id=server.pk,
            status=MembershipStatus.ACTIVE,
        ).exists()
    ):
        raise PermissionDenied


def submit_content_report(
    *,
    reporter,
    reason,
    submission_key,
    thread=None,
    reply=None,
):
    if (thread is None) == (reply is None):
        raise ValidationError("Report exactly one thread or reply.")
    post = thread if thread is not None else reply
    if post.pk is None:
        raise ValueError("Persisted content is required.")
    channel = post.channel if isinstance(post, Thread) else post.thread.channel
    server = channel.server
    db_alias = post._state.db
    if reason not in ReportReason.values:
        raise ValidationError("Select a valid report reason.")
    _require_verified_user(reporter, db_alias=db_alias)
    if not user_can_access_channel(reporter, channel):
        raise PermissionDenied

    with transaction.atomic(using=db_alias):
        report, created = ContentReport.objects.using(db_alias).get_or_create(
            reporter_id=reporter.pk,
            submission_key=submission_key,
            defaults={
                "server_id": server.pk,
                "thread_id": thread.pk if thread is not None else None,
                "reply_id": reply.pk if reply is not None else None,
                "reason": reason,
            },
        )
        if not created and (
            report.server_id != server.pk
            or report.thread_id != (thread.pk if thread is not None else None)
            or report.reply_id != (reply.pk if reply is not None else None)
            or report.reason != reason
        ):
            raise ValidationError("This report submission key was already used.")
    return report


def submit_abuse_of_authority_report(
    *,
    reporter,
    server,
    description,
    submission_key,
):
    db_alias = server._state.db
    _require_verified_active_member(reporter, server, db_alias=db_alias)
    description = description.strip()
    if not description or len(description) > 4000:
        raise ValidationError("A valid abuse-of-authority description is required.")
    with transaction.atomic(using=db_alias):
        report, created = AbuseOfAuthorityReport.objects.using(
            db_alias
        ).get_or_create(
            reporter_id=reporter.pk,
            submission_key=submission_key,
            defaults={
                "server_id": server.pk,
                "description": description,
            },
        )
        if not created and (
            report.server_id != server.pk
            or report.description != description
        ):
            raise ValidationError("This report submission key was already used.")
    return report


def decide_content_report(*, report_id, actor, outcome, reason):
    report_record = ContentReport.objects.get(pk=report_id)
    db_alias = report_record._state.db
    with transaction.atomic(using=db_alias):
        server = (
            Server.objects.using(db_alias)
            .select_for_update()
            .get(pk=report_record.server_id)
        )
        report = (
            ContentReport.objects.using(db_alias)
            .select_for_update(of=("self",))
            .get(pk=report_id)
        )
        if report.server_id != server.pk:
            raise ValidationError(
                "The report no longer belongs to the selected server."
            )
        _require_verified_active_member(actor, server, db_alias=db_alias)
        if not Membership.objects.using(db_alias).filter(
            user_id=actor.pk,
            server_id=report.server_id,
            role__in=(MembershipRole.PRESIDENT, MembershipRole.OFFICER),
            status=MembershipStatus.ACTIVE,
        ).exists():
            raise PermissionDenied

        if report.outcome:
            if report.outcome == outcome and report.outcome_reason == reason:
                return report
            raise ValidationError("This report already has a moderation outcome.")

        if report.thread_id is not None:
            post = (
                Thread.objects.using(db_alias)
                .select_for_update()
                .select_related("channel")
                .get(pk=report.thread_id)
            )
            post_server_id = post.channel.server_id
        else:
            post = (
                Reply.objects.using(db_alias)
                .select_for_update()
                .select_related("thread__channel")
                .get(pk=report.reply_id)
            )
            post_server_id = post.thread.channel.server_id
        if post_server_id != report.server_id:
            raise ValidationError("The reported content no longer belongs to this server.")
        if not isinstance(reason, str):
            raise ValidationError("A valid moderation outcome and reason are required.")
        reason = reason.strip()
        if (
            outcome not in ModerationOutcome.values
            or not reason
            or len(reason) > 2000
        ):
            raise ValidationError("A valid moderation outcome and reason are required.")

        post.moderation_status = outcome
        post.moderation_reason = reason
        post.updated_at = timezone.now()
        type(post).objects.using(db_alias).filter(pk=post.pk).update(
            moderation_status=outcome,
            moderation_reason=reason,
            updated_at=post.updated_at,
        )
        report.outcome = outcome
        report.outcome_reason = reason
        report.decided_by_id = actor.pk
        report.decided_at = timezone.now()
        report.save(
            using=db_alias,
            update_fields=(
                "outcome",
                "outcome_reason",
                "decided_by",
                "decided_at",
            ),
        )
        action = (
            AuditAction.HIDDEN
            if outcome == ModerationOutcome.HIDDEN
            else AuditAction.REMOVED
        )
        audit, _ = ModerationAuditLog.objects.using(db_alias).get_or_create(
            event_key=f"moderation-report:{report.pk}:outcome",
            defaults={
                "server_id": report.server_id,
                "actor_id": actor.pk,
                "thread_id": report.thread_id,
                "reply_id": report.reply_id,
                "report": report,
                "action": action,
                "reason": reason,
            },
        )
        if (
            audit.report_id != report.pk
            or audit.action != action
            or audit.reason != reason
        ):
            raise ValidationError("The report outcome audit record is inconsistent.")
        from apps.notifications.services import notify_moderation_outcome

        notify_moderation_outcome(report=report, audit=audit)
    return report


def _resolve_student_number(*, user_id, server_id, db_alias):
    """Return the latest approved join-request student number for this server.

    Student numbers are collected during join verification and are not stored on
    Membership. If none is available, return an empty string rather than inventing
    a value or leaking unrelated server data.
    """
    from apps.servers.models import JoinRequest, RequestStatus

    value = (
        JoinRequest.objects.using(db_alias)
        .filter(
            user_id=user_id,
            server_id=server_id,
            status=RequestStatus.APPROVED,
        )
        .order_by("-reviewed_at", "-pk")
        .values_list("student_number", flat=True)
        .first()
    )
    if not value:
        return ""
    return str(value).strip()


def record_authorship_view(
    *,
    report_id,
    viewer,
    reason,
    submission_key,
    authority_report_id=None,
):
    report_record = ContentReport.objects.only("pk", "server_id").get(pk=report_id)
    db_alias = report_record._state.db

    with transaction.atomic(using=db_alias):
        server = (
            Server.objects.using(db_alias)
            .select_for_update()
            .get(pk=report_record.server_id)
        )
        report = (
            ContentReport.objects.using(db_alias)
            .select_for_update(of=("self",))
            .get(pk=report_id)
        )
        if report.reply_id is None:
            raise ValidationError(
                "Authorship can only be viewed for a reported reply."
            )
        reply = (
            Reply.objects.using(db_alias)
            .select_for_update()
            .select_related("thread__channel")
            .get(pk=report.reply_id)
        )
        if (
            report.server_id != server.pk
            or reply.thread.channel.server_id != server.pk
            or not server.is_active
            or not reply.is_anonymous
            or not isinstance(reason, str)
            or not reason.strip()
            or len(reason) > 2000
        ):
            raise ValidationError("The authorship-view request is invalid.")
        _require_verified_user(viewer, db_alias=db_alias)

        authority_report = None
        viewer_is_admin = get_user_model().objects.using(db_alias).filter(
            pk=viewer.pk,
            is_active=True,
            is_email_verified=True,
            is_staff=True,
        ).exists()
        if viewer_is_admin:
            if authority_report_id is None:
                raise PermissionDenied
            authority_report = AbuseOfAuthorityReport.objects.using(
                db_alias
            ).filter(
                pk=authority_report_id,
                server_id=server.pk,
            ).first()
            if authority_report is None:
                raise PermissionDenied
        elif not Membership.objects.using(db_alias).filter(
            server__is_active=True,
            user_id=viewer.pk,
            server_id=server.pk,
            role=MembershipRole.PRESIDENT,
            status=MembershipStatus.ACTIVE,
        ).exists():
            raise PermissionDenied

        event_key = f"authorship-view:{submission_key}"
        audit, created = ModerationAuditLog.objects.using(db_alias).get_or_create(
            event_key=event_key,
            defaults={
                "server_id": server.pk,
                "actor_id": viewer.pk,
                "reply_id": reply.pk,
                "report": report,
                "authority_report": authority_report,
                "action": AuditAction.AUTHORSHIP_VIEWED,
                "reason": reason,
            },
        )
        if not created:
            if (
                audit.actor_id != viewer.pk
                or audit.reply_id != reply.pk
                or audit.report_id != report.pk
                or audit.reason != reason
                or audit.authority_report_id
                != (authority_report.pk if authority_report is not None else None)
            ):
                raise ValidationError("This authorship-view key was already used.")
        from apps.notifications.services import notify_authorship_view

        notify_authorship_view(audit=audit)
        identity = {
            "name": reply.author.full_name,
            "student_number": _resolve_student_number(
                user_id=reply.author_id,
                server_id=server.pk,
                db_alias=db_alias,
            ),
            "section": server.section,
        }
    return audit, identity
