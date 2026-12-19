"""Authorized, transactional moderation and authorship-view workflows."""

from django.core.exceptions import PermissionDenied, ValidationError
from django.contrib.auth import get_user_model
from django.db import IntegrityError, OperationalError, connections, transaction
from django.utils import timezone
from time import sleep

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


TARGET_REPORT_UNIQUE_CONSTRAINTS = frozenset(
    {
        "moderation_report_reporter_thread_unique",
        "moderation_report_reporter_reply_unique",
    }
)
SUBMISSION_KEY_UNIQUE_CONSTRAINT = "moderation_report_submission_unique"
SQLITE_LOCK_ERROR_NAMES = frozenset(
    {
        "SQLITE_BUSY",
        "SQLITE_BUSY_RECOVERY",
        "SQLITE_LOCKED",
        "SQLITE_LOCKED_SHAREDCACHE",
    }
)
SQLITE_LOCK_MESSAGE_PREFIXES = (
    "database is locked",
    "database schema is locked",
    "database table is locked",
)
SQLITE_LOCK_RETRY_ATTEMPTS = 3
SQLITE_LOCK_RETRY_DELAY = 0.01


def _integrity_error_constraint_name(error, *, db_alias):
    """Return the database constraint name without parsing error messages."""
    cause = error.__cause__
    vendor = connections[db_alias].vendor
    if vendor == "postgresql":
        return getattr(getattr(cause, "diag", None), "constraint_name", None)
    if vendor == "sqlite":
        error_name = getattr(cause, "sqlite_errorname", None)
        if error_name == "SQLITE_CONSTRAINT_UNIQUE":
            return "unique"
    return None


def _is_sqlite_lock_error(error, *, db_alias):
    if connections[db_alias].vendor != "sqlite":
        return False
    cause = error.__cause__
    error_code = getattr(cause, "sqlite_errorcode", None)
    if error_code is not None and error_code & 0xFF in {5, 6}:
        return True
    if (
        getattr(cause, "sqlite_errorname", None)
        in SQLITE_LOCK_ERROR_NAMES
    ):
        return True
    messages = (
        str(cause).strip().lower(),
        str(error).strip().lower(),
    )
    return any(
        message.startswith(prefix)
        for message in messages
        for prefix in SQLITE_LOCK_MESSAGE_PREFIXES
    )


def _resolve_existing_report(
    *,
    reports,
    reporter_id,
    submission_key,
    target_filter,
    report_matches,
    constraint_name,
):
    existing_for_target = reports.filter(
        reporter_id=reporter_id,
        is_archived=False,
        **target_filter,
    ).first()
    existing_for_key = reports.filter(
        reporter_id=reporter_id,
        submission_key=submission_key,
    ).first()

    if constraint_name in TARGET_REPORT_UNIQUE_CONSTRAINTS:
        if existing_for_target is None:
            return None
        if existing_for_target.submission_key == submission_key:
            if not report_matches(existing_for_target):
                raise ValidationError(
                    "This report submission key was already used."
                )
            return existing_for_target
        raise ValidationError("You have already reported this content.")

    if constraint_name == SUBMISSION_KEY_UNIQUE_CONSTRAINT:
        if existing_for_key is None:
            return None
        if not report_matches(existing_for_key):
            raise ValidationError(
                "This report submission key was already used."
            )
        return existing_for_key

    if constraint_name == "unique":
        if existing_for_key is not None:
            if (
                existing_for_target is not None
                and existing_for_key.pk != existing_for_target.pk
            ):
                return None
            if not report_matches(existing_for_key):
                raise ValidationError(
                    "This report submission key was already used."
                )
            return existing_for_key
        if existing_for_target is not None:
            if existing_for_target.submission_key == submission_key:
                if not report_matches(existing_for_target):
                    raise ValidationError(
                        "This report submission key was already used."
                    )
                return existing_for_target
            raise ValidationError(
                "You have already reported this content."
            )
        return None

    if constraint_name == "sqlite_lock":
        if existing_for_target is not None:
            if existing_for_target.submission_key == submission_key:
                if not report_matches(existing_for_target):
                    raise ValidationError(
                        "This report submission key was already used."
                    )
                return existing_for_target
            raise ValidationError(
                "You have already reported this content."
            )
        if existing_for_key is not None:
            if not report_matches(existing_for_key):
                raise ValidationError(
                    "This report submission key was already used."
                )
            return existing_for_key
        return None

    raise ValueError("Unrecognized report constraint.")


def _retry_existing_report_after_sqlite_lock(
    *,
    reports,
    reporter_id,
    submission_key,
    target_filter,
    report_matches,
    db_alias,
):
    for attempt in range(SQLITE_LOCK_RETRY_ATTEMPTS):
        try:
            return _resolve_existing_report(
                reports=reports,
                reporter_id=reporter_id,
                submission_key=submission_key,
                target_filter=target_filter,
                report_matches=report_matches,
                constraint_name="sqlite_lock",
            )
        except OperationalError as error:
            if (
                not _is_sqlite_lock_error(error, db_alias=db_alias)
                or attempt == SQLITE_LOCK_RETRY_ATTEMPTS - 1
            ):
                raise
            connections[db_alias].close()
            sleep(SQLITE_LOCK_RETRY_DELAY)
    raise AssertionError("SQLite lock retry exhausted.")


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
    description="",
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
    if description is None:
        description = ""
    if not isinstance(description, str):
        raise ValidationError("A valid report description is required.")
    if "\x00" in description:
        raise ValidationError(
            "The report description cannot contain null characters."
        )
    description = description.strip()
    if len(description) > 4000:
        raise ValidationError("The report description cannot exceed 4,000 characters.")
    _require_verified_user(reporter, db_alias=db_alias)
    if not user_can_access_channel(reporter, channel):
        raise PermissionDenied

    target_filter = (
        {"thread_id": thread.pk}
        if thread is not None
        else {"reply_id": reply.pk}
    )

    def report_matches(report):
        return (
            report.submission_key == submission_key
            and report.server_id == server.pk
            and report.thread_id == (thread.pk if thread is not None else None)
            and report.reply_id == (reply.pk if reply is not None else None)
            and report.reason == reason
            and (report.description or "") == description
        )

    try:
        with transaction.atomic(using=db_alias):
            reports = ContentReport.objects.using(db_alias)
            existing_for_target = reports.filter(
                reporter_id=reporter.pk,
                is_archived=False,
                **target_filter,
            ).first()
            if existing_for_target is not None:
                if existing_for_target.submission_key == submission_key:
                    if not report_matches(existing_for_target):
                        raise ValidationError(
                            "This report submission key was already used."
                        )
                    return existing_for_target
                raise ValidationError(
                    "You have already reported this content."
                )

            try:
                with transaction.atomic(using=db_alias):
                    report, created = reports.get_or_create(
                        reporter_id=reporter.pk,
                        submission_key=submission_key,
                        defaults={
                            "server_id": server.pk,
                            "thread_id": (
                                thread.pk if thread is not None else None
                            ),
                            "reply_id": (
                                reply.pk if reply is not None else None
                            ),
                            "reason": reason,
                            "description": description,
                            "is_archived": False,
                        },
                    )
            except IntegrityError as error:
                constraint_name = _integrity_error_constraint_name(
                    error,
                    db_alias=db_alias,
                )
                recognized_constraints = (
                    *TARGET_REPORT_UNIQUE_CONSTRAINTS,
                    SUBMISSION_KEY_UNIQUE_CONSTRAINT,
                    "unique",
                )
                if constraint_name not in recognized_constraints:
                    raise

                existing_report = _resolve_existing_report(
                    reports=reports,
                    reporter_id=reporter.pk,
                    submission_key=submission_key,
                    target_filter=target_filter,
                    report_matches=report_matches,
                    constraint_name=constraint_name,
                )
                if existing_report is None:
                    raise
                return existing_report

            if not created and not report_matches(report):
                raise ValidationError(
                    "This report submission key was already used."
                )
        return report
    except OperationalError as error:
        if not _is_sqlite_lock_error(error, db_alias=db_alias):
            raise

        reports = ContentReport.objects.using(db_alias)
        existing_report = _retry_existing_report_after_sqlite_lock(
            reports=reports,
            reporter_id=reporter.pk,
            submission_key=submission_key,
            target_filter=target_filter,
            report_matches=report_matches,
            db_alias=db_alias,
        )
        if existing_report is None:
            raise
        return existing_report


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

        if not isinstance(reason, str):
            raise ValidationError("A valid moderation outcome and reason are required.")
        reason = reason.strip()
        if not reason or len(reason) > 2000:
            raise ValidationError("A valid moderation outcome and reason are required.")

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
        if (
            outcome not in ModerationOutcome.values
            or not reason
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


def resolve_abuse_of_authority_report(*, report_id, admin, note):
    report_record = AbuseOfAuthorityReport.objects.only("pk", "server_id").get(pk=report_id)
    db_alias = report_record._state.db
    note = (note or "").strip()
    if not note or len(note) > 2000:
        raise ValidationError("A valid resolution note is required.")
    from apps.accounts.models import User

    # Base authorization on fresh persisted platform-admin state, not a stale
    # in-memory `admin` object. The database result controls the decision.
    is_admin = User.objects.using(db_alias).filter(
        pk=admin.pk, is_active=True, is_staff=True
    ).exists()
    if not is_admin:
        raise PermissionDenied

    with transaction.atomic(using=db_alias):
        # Lock the Server row before the authority-report row, matching the
        # lock ordering in record_authorship_view. Investigation views hold
        # the Server lock while checking open-report eligibility and fetching
        # protected content, so resolution cannot commit in between.
        Server.objects.using(db_alias).select_for_update().get(
            pk=report_record.server_id
        )
        report = (
            AbuseOfAuthorityReport.objects.using(db_alias)
            .select_for_update()
            .get(pk=report_id)
        )
        if report.status == "resolved":
            if report.resolution_note == note:
                return report
            raise ValidationError("This report has already been resolved.")
        report.status = "resolved"
        report.resolved_by_id = admin.pk
        report.resolved_at = timezone.now()
        report.resolution_note = note
        report.save(
            using=db_alias,
            update_fields=("status", "resolved_by", "resolved_at", "resolution_note"),
        )
    return report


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
            ).select_for_update().filter(
                pk=authority_report_id,
                server_id=server.pk,
                status="open",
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
            "section": server.section or "",
        }
    return audit, identity
