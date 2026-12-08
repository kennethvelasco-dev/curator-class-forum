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

    for session in Session.objects.iterator():
        session_data = session.get_decoded()
        if str(session_data.get("_auth_user_id")) == str(user_id):
            session.delete()


def _lock_active_platform_admins(*, db_alias):
    """Lock the active admin roster in a consistent order."""
    User = get_user_model()
    return {
        admin.pk: admin
        for admin in (
            User.objects.using(db_alias)
            .select_for_update()
            .filter(
                is_active=True,
                is_staff=True,
            )
            .order_by("pk")
        )
    }


def _require_platform_admin(user, *, active_admins):
    if user.pk not in active_admins:
        raise PermissionDenied


def _lock_account(*, user_id, actor_id, db_alias):
    User = get_user_model()
    locked = {
        user.pk: user
        for user in (
            User.objects.using(db_alias)
            .select_for_update()
            .filter(pk__in=sorted({actor_id, user_id}))
            .order_by("pk")
        )
    }
    if user_id not in locked:
        raise User.DoesNotExist(
            f"User matching query does not exist: pk={user_id}"
        )
    actor_row = locked.get(actor_id)
    if actor_row is None or not actor_row.is_active or not actor_row.is_staff:
        raise PermissionDenied
    return locked[user_id]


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
        # Serialize account administration and last-admin checks on one
        # consistently ordered set of active admin rows.
        active_admins = _lock_active_platform_admins(db_alias=db_alias)
        _require_platform_admin(actor, active_admins=active_admins)
        user = _lock_account(
            user_id=user_id,
            actor_id=actor.pk,
            db_alias=db_alias,
        )

        if not user.is_active:
            raise ValidationError("This account is already deactivated.")

        if user.pk == actor.pk:
            raise ValidationError("You cannot deactivate your own account.")

        # Prevent removal of the last active platform administrator.
        if user.pk in active_admins and len(active_admins) <= 1:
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
            exc_info=True,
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
        active_admins = _lock_active_platform_admins(db_alias=db_alias)
        _require_platform_admin(actor, active_admins=active_admins)
        user = _lock_account(
            user_id=user_id,
            actor_id=actor.pk,
            db_alias=db_alias,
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
