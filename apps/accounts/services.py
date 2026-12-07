"""Account management services for platform administration."""

import logging
import uuid

from django.contrib.auth import get_user_model
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.db.models import F

from apps.moderation.models import AuditAction, ModerationAuditLog


logger = logging.getLogger(__name__)


def _invalidate_db_sessions_for_user(user_id):
    """Best-effort termination of database-backed sessions for a user.

    Physical session deletion is secondary to the durable session_auth_version
    rotation. Failures here must not reverse a committed deactivation.
    """
    try:
        from django.contrib.sessions.models import Session
    except ImportError:
        return

    try:
        for session in Session.objects.iterator():
            session_data = session.get_decoded()
            if str(session_data.get("_auth_user_id")) == str(user_id):
                session.delete()
    except Exception:
        logger.warning(
            "Best-effort session sweep failed for user_id=%s; durable "
            "session_auth_version invalidation remains in effect.",
            user_id,
            exc_info=True,
        )


def _require_platform_admin(user, *, db_alias, lock=False):
    """Authorize a platform administrator.

    When ``lock`` is True the actor row is locked for update so concurrent
    staff-status changes cannot race past the check.
    """
    User = get_user_model()
    qs = User.objects.using(db_alias).filter(
        pk=user.pk,
        is_active=True,
        is_staff=True,
    )
    if lock:
        qs = qs.select_for_update()
    if not qs.exists():
        raise PermissionDenied


def deactivate_account(*, user_id, actor, reason):
    """Deactivate a user account by setting ``is_active=False``.

    Records an audit entry and rotates ``session_auth_version`` so sessions
    issued before this deactivation remain invalid even after a later restore.
    Physical session deletion is best-effort and cannot fail the operation after
    the account state change has committed.

    Refuses to deactivate the acting admin or the last active platform admin.
    """
    User = get_user_model()
    db_alias = actor._state.db

    reason = (reason or "").strip()
    if not reason:
        raise ValidationError("A reason is required.")

    with transaction.atomic(using=db_alias):
        # Revalidate actor authorization inside the transaction with a row lock.
        _require_platform_admin(actor, db_alias=db_alias, lock=True)

        # Lock order: lock lower pk first to avoid deadlocks when two admins
        # deactivate each other concurrently.
        ids = sorted({actor.pk, user_id})
        locked = {
            u.pk: u
            for u in User.objects.using(db_alias)
            .select_for_update()
            .filter(pk__in=ids)
        }
        if user_id not in locked:
            # Preserve ORM semantics so the admin view can return 404.
            raise User.DoesNotExist(
                f"User matching query does not exist: pk={user_id}"
            )
        user = locked[user_id]

        if not user.is_active:
            raise ValidationError("This account is already deactivated.")

        if user.pk == actor.pk:
            raise ValidationError("You cannot deactivate your own account.")

        # Re-check actor still holds staff after both rows are locked.
        actor_row = locked.get(actor.pk)
        if actor_row is None or not actor_row.is_active or not actor_row.is_staff:
            raise PermissionDenied

        # Prevent removal of the last active platform administrator.
        if user.is_staff:
            other_active_admins = (
                User.objects.using(db_alias)
                .select_for_update()
                .filter(is_active=True, is_staff=True)
                .exclude(pk=user.pk)
                .count()
            )
            if other_active_admins < 1:
                raise ValidationError(
                    "Cannot deactivate the last active platform administrator."
                )

        user.is_active = False
        user.session_auth_version = F("session_auth_version") + 1
        user.save(
            using=db_alias,
            update_fields=["is_active", "session_auth_version"],
        )
        user.refresh_from_db(using=db_alias, fields=["session_auth_version"])

        ModerationAuditLog.objects.using(db_alias).create(
            server_id=None,
            actor_id=actor.pk,
            action=AuditAction.ACCOUNT_DEACTIVATED,
            reason=reason,
            event_key=f"account-deactivated:{user.pk}:{uuid.uuid4()}",
        )

    # Best-effort physical cleanup; durable invalidation already committed.
    try:
        _invalidate_db_sessions_for_user(user.pk)
    except Exception:
        logger.warning(
            "Session sweep raised after committed deactivation for user_id=%s; "
            "session_auth_version invalidation remains in effect.",
            user.pk,
            exp_info=True,
        )
    return user


def restore_account(*, user_id, actor, reason):
    """Restore a deactivated account to ``is_active=True``.

    Records an audit entry. Does not roll back ``session_auth_version``, so
    sessions created before the prior deactivation remain invalid.
    """
    User = get_user_model()
    db_alias = actor._state.db

    reason = (reason or "").strip()
    if not reason:
        raise ValidationError("A reason is required.")

    with transaction.atomic(using=db_alias):
        _require_platform_admin(actor, db_alias=db_alias, lock=True)

        user = (
            User.objects.using(db_alias)
            .select_for_update()
            .get(pk=user_id)
        )

        if user.is_active:
            raise ValidationError("This account is already active.")

        if user.pk == actor.pk:
            raise ValidationError("You cannot restore your own account.")

        user.is_active = True
        user.save(using=db_alias, update_fields=["is_active"])

        ModerationAuditLog.objects.using(db_alias).create(
            server_id=None,
            actor_id=actor.pk,
            action=AuditAction.ACCOUNT_RESTORED,
            reason=reason,
            event_key=f"account-restored:{user.pk}:{uuid.uuid4()}",
        )

    return user
