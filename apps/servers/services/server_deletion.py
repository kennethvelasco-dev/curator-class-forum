"""Logical server deletion service for platform administration."""

import logging

from django.contrib.auth import get_user_model
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import DatabaseError, transaction
from django.utils import timezone

from apps.moderation.models import AuditAction, ModerationAuditLog
from apps.servers.models import (
    JoinRequest,
    Membership,
    MembershipStatus,
    RequestStatus,
    Server,
    ServerRequest,
)
from apps.servers.services.cor_cleanup import attempt_cor_cleanup


logger = logging.getLogger(__name__)


def _require_platform_admin(user, *, db_alias):
    if not get_user_model().objects.using(db_alias).filter(
        pk=user.pk,
        is_active=True,
        is_staff=True,
    ).exists():
        raise PermissionDenied


def delete_server(*, server_id, actor, reason):
    """Logically delete a server while retaining historical records."""
    db_alias = actor._state.db

    _require_platform_admin(actor, db_alias=db_alias)

    reason = (reason or "").strip()
    if not reason:
        raise ValidationError("A reason is required.")

    cor_request_ids = []

    with transaction.atomic(using=db_alias):
        server = (
            Server.objects.using(db_alias)
            .select_for_update()
            .get(pk=server_id)
        )

        if not server.is_active:
            raise ValidationError("This server is already deleted.")

        ModerationAuditLog.objects.using(db_alias).create(
            server_id=server.pk,
            actor_id=actor.pk,
            action=AuditAction.SERVER_DELETED,
            reason=reason,
            event_key=f"server-deleted:{server.pk}",
        )

        now = timezone.now()
        server.is_active = False
        server.save(using=db_alias, update_fields=["is_active"])

        Membership.objects.using(db_alias).filter(
            server_id=server.pk,
            status=MembershipStatus.ACTIVE,
        ).update(
            status=MembershipStatus.REMOVED,
            left_at=now,
            updated_at=now,
        )

        JoinRequest.objects.using(db_alias).filter(
            server_id=server.pk,
            status=RequestStatus.PENDING,
        ).update(
            status=RequestStatus.REJECTED,
            decision_reason=f"Server deleted: {reason}",
            reviewed_by_id=actor.pk,
            reviewed_at=now,
            updated_at=now,
        )

        join_request_ids = list(
            JoinRequest.objects.using(db_alias).filter(
                server_id=server.pk,
            ).exclude(cor_file__isnull=True).exclude(cor_file="").values_list(
                "pk",
                flat=True,
            )
        )
        cor_request_ids.extend(("join", pk) for pk in join_request_ids)

        server_request_ids = list(
            ServerRequest.objects.using(db_alias).filter(
                created_server_id=server.pk,
            ).exclude(cor_file__isnull=True).exclude(cor_file="").values_list(
                "pk",
                flat=True,
            )
        )
        cor_request_ids.extend(("server", pk) for pk in server_request_ids)

        server_name = server.name

    for request_type, request_pk in cor_request_ids:
        model = JoinRequest if request_type == "join" else ServerRequest
        try:
            request_obj = model.objects.using(db_alias).get(pk=request_pk)
            outcome = attempt_cor_cleanup(request_obj)
            if outcome.value not in (
                "deleted",
                "already_absent",
                "finalized_no_reference",
                "already_complete",
            ):
                logger.warning(
                    "CoR cleanup remains retryable after server deletion "
                    "(request type %s, request id %s, outcome %s).",
                    model.__name__,
                    request_pk,
                    outcome.value,
                )
        except model.DoesNotExist:
            continue
        except DatabaseError:
            logger.warning(
                "CoR cleanup could not be attempted after server deletion "
                "(request type %s, request id %s).",
                model.__name__,
                request_pk,
            )

    return server_name