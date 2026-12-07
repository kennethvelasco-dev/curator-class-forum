"""Account management services for platform administration."""

import uuid

from django.contrib.auth import get_user_model
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction

from apps.moderation.models import AuditAction, ModerationAuditLog


def _invalidate_db_sessions_for_user(user_id):
    """Terminate database-backed sessions for a deactivated account."""
    try:
        from django.contrib.sessions.models import Session
    except ImportError:
        return

    for session in Session.objects.iterator():
        session_data = session.get_decoded()
        if str(session_data.get("_auth_user_id")) == str(user_id):
            session.delete()


def _require_platform_admin(user, *, db_alias):
    if not get_user_model().objects.using(db_alias).filter(
        pk=user.pk,
        is_active=True,
        is_staff=True,
    ).exists():
        raise PermissionDenied


def deactivate_account(*, user_id, actor, reason):
    """Deactivate a user account by setting ``is_active=False``.

    Records an audit entry. Does not delete the user or any related records.
    The acting admin cannot deactivate their own account.
    """
    User = get_user_model()
    db_alias = actor._state.db

    _require_platform_admin(actor, db_alias=db_alias)

    reason = (reason or "").strip()
    if not reason:
        raise ValidationError("A reason is required.")

    with transaction.atomic(using=db_alias):
        user = (
            User.objects.using(db_alias)
            .select_for_update()
            .get(pk=user_id)
        )

        if not user.is_active:
            raise ValidationError("This account is already deactivated.")

        if user.pk == actor.pk:
            raise ValidationError("You cannot deactivate your own account.")

        user.is_active = False
        user.save(using=db_alias, update_fields=["is_active"])

        ModerationAuditLog.objects.using(db_alias).create(
            server_id=None,
            actor_id=actor.pk,
            action=AuditAction.ACCOUNT_DEACTIVATED,
            reason=reason,
            event_key=f"account-deactivated:{user.pk}:{uuid.uuid4()}",
        )

    _invalidate_db_sessions_for_user(user.pk)
    return user


def restore_account(*, user_id, actor, reason):
    """Restore a deactivated account to ``is_active=True``.

    Records an audit entry. The acting admin cannot restore their own account
    (an admin should never be deactivated in the first place).
    """
    User = get_user_model()
    db_alias = actor._state.db

    _require_platform_admin(actor, db_alias=db_alias)

    reason = (reason or "").strip()
    if not reason:
        raise ValidationError("A reason is required.")

    with transaction.atomic(using=db_alias):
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