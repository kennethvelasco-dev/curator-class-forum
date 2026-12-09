"""Shared query and presentation helpers for moderation audit-log viewers.

Keeps ORM construction and display-row shaping out of templates. Account event
targets are recovered from the event_key formats produced by PR #98 account
services — no schema change is required.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from django.contrib.auth import get_user_model

from apps.moderation.models import AuditAction, ModerationAuditLog


# PR #98 account services:
#   event_key=f"account-deactivated:{user.pk}:{uuid.uuid4()}"
#   event_key=f"account-restored:{user.pk}:{uuid.uuid4()}"
_ACCOUNT_EVENT_KEY_RE = re.compile(
    r"^(?P<kind>account-deactivated|account-restored):(?P<user_id>\d+):"
    r"(?P<token>[0-9a-fA-F-]{36})$"
)

_SERVER_DELETED_EVENT_KEY_RE = re.compile(r"^server-deleted:(?P<server_id>\d+)$")

_ACCOUNT_ACTIONS = frozenset(
    {
        AuditAction.ACCOUNT_DEACTIVATED,
        AuditAction.ACCOUNT_RESTORED,
    }
)


@dataclass(frozen=True)
class AuditDisplayRow:
    """Presentation-ready audit entry for templates."""

    pk: int
    actor_label: str
    action_label: str
    action_code: str
    scope_label: str
    target_label: str
    reason: str
    recorded_at: object
    is_platform_event: bool


def parse_account_event_user_id(event_key: str, *, action: str | None = None) -> int | None:
    """Return the affected user pk encoded in a PR #98 account event_key.

    Returns None when the key is not a strictly valid account event key, or when
    ``action`` is provided and is not an account action.
    """
    if action is not None and action not in _ACCOUNT_ACTIONS:
        return None
    if not isinstance(event_key, str) or not event_key:
        return None
    match = _ACCOUNT_EVENT_KEY_RE.fullmatch(event_key.strip())
    if match is None:
        return None
    if action is not None:
        expected_kind = (
            "account-deactivated"
            if action == AuditAction.ACCOUNT_DEACTIVATED
            else "account-restored"
        )
        if match.group("kind") != expected_kind:
            return None
    try:
        return int(match.group("user_id"))
    except (TypeError, ValueError):
        return None


def parse_server_deleted_event_server_id(event_key: str) -> int | None:
    """Return the server pk encoded in a PR #98 server-deleted event_key."""
    if not isinstance(event_key, str) or not event_key:
        return None
    match = _SERVER_DELETED_EVENT_KEY_RE.fullmatch(event_key.strip())
    if match is None:
        return None
    try:
        return int(match.group("server_id"))
    except (TypeError, ValueError):
        return None


# Account lifecycle events are the only genuine platform-level audit rows.
# They are written with server=None by PR #98 account services. Server-deletion
# rows may also have server_id NULL after SET_NULL; those remain server-scoped
# and must be classified via the production event_key format.
_PLATFORM_ACTIONS = frozenset(
    {
        AuditAction.ACCOUNT_DEACTIVATED,
        AuditAction.ACCOUNT_RESTORED,
    }
)


def audit_log_queryset(
    *,
    server=None,
    action: str | None = None,
    admin_scoped: bool = False,
    reported_server_ids=None,
):
    """Return a filtered, ordered ModerationAuditLog queryset.

    ``server=None`` selects a multi-server feed. When ``admin_scoped`` is True:

    - Genuine platform events (account deactivate/restore with null server_id) are always included.
    - Rows whose live ``server_id`` is in ``reported_server_ids`` are included.
    - ``SERVER_DELETED`` rows with a null FK are included only when the
      production event_key ``server-deleted:<id>`` recovers an id in the
      reported set.
    - Any other null-server or unrecoverable identity fails closed (excluded).

    NULL ``server_id`` is never treated as "platform" by itself.
    """
    from django.db.models import Q

    qs = ModerationAuditLog.objects.select_related(
        "actor",
        "server",
        "thread",
        "reply",
        "reply__thread",
    ).order_by("-created_at", "-pk")

    if server is not None:
        qs = qs.filter(server_id=server.pk)
    elif admin_scoped:
        reported_ids = [int(x) for x in (reported_server_ids or []) if x is not None]
        # Platform classification requires both the account-lifecycle action and a
        # null server FK. A non-null server association is never treated as platform
        # solely because of the action value.
        platform_q = Q(action__in=_PLATFORM_ACTIONS, server_id__isnull=True)
        if reported_ids:
            live_reported_q = Q(server_id__in=reported_ids)
            deleted_reported_keys = [f"server-deleted:{sid}" for sid in reported_ids]
            deleted_reported_q = Q(
                action=AuditAction.SERVER_DELETED,
                server_id__isnull=True,
                event_key__in=deleted_reported_keys,
            )
            qs = qs.filter(platform_q | live_reported_q | deleted_reported_q)
        else:
            qs = qs.filter(platform_q)

    if action:
        valid = {choice for choice, _ in AuditAction.choices}
        if action in valid:
            qs = qs.filter(action=action)

    return qs


def _actor_label(entry) -> str:
    actor = entry.actor
    if actor is None:
        return "Unknown actor"
    name = (getattr(actor, "full_name", None) or "").strip()
    if name:
        return name
    email = (getattr(actor, "email", None) or "").strip()
    return email or "Unknown actor"


def _scope_label(entry, *, global_feed: bool) -> str:
    if entry.action in _PLATFORM_ACTIONS and entry.server_id is None:
        return "Platform"
    if not global_feed:
        return ""
    server = entry.server
    if server is not None:
        name = (server.name or "").strip()
        return name or f"Server #{server.pk}"
    recovered = parse_server_deleted_event_server_id(entry.event_key)
    if recovered is not None:
        return f"Server #{recovered} (deleted)"
    if entry.server_id is not None:
        return f"Server #{entry.server_id}"
    return "Server identity unavailable"


def _content_target_label(entry, *, include_titles: bool) -> str:
    """Build a target label that always retains the content primary key."""
    if entry.thread_id is not None:
        if include_titles and entry.thread is not None:
            title = (entry.thread.title or "").strip()
            if title:
                return f"Thread #{entry.thread_id}: {title}"
        return f"Thread #{entry.thread_id}"
    if entry.reply_id is not None:
        if include_titles and entry.reply is not None:
            thread = entry.reply.thread
            if thread is not None:
                title = (thread.title or "").strip()
                if title:
                    return f"Reply #{entry.reply_id} in: {title}"
        return f"Reply #{entry.reply_id}"
    return ""


def _account_target_label(entry, users_by_id: dict) -> str:
    user_id = parse_account_event_user_id(entry.event_key, action=entry.action)
    if user_id is None:
        return "Account target unavailable"
    user = users_by_id.get(user_id)
    if user is None:
        return "Account no longer available"
    name = (getattr(user, "full_name", None) or "").strip()
    email = (getattr(user, "email", None) or "").strip()
    if name and email:
        return f"{name} ({email})"
    return name or email or f"Account #{user_id}"


def _server_deletion_target_label(entry) -> str:
    """Label server-deletion rows; recover id from event_key after SET_NULL."""
    server = entry.server
    if server is not None:
        name = (server.name or "").strip()
        return name or f"Server #{server.pk}"
    recovered_id = parse_server_deleted_event_server_id(entry.event_key)
    if recovered_id is not None:
        return f"Server #{recovered_id} (deleted)"
    if entry.server_id is not None:
        return f"Server #{entry.server_id} (deleted)"
    return "Server target unavailable"


def build_audit_display_rows(entries, *, global_feed: bool = False, include_titles: bool = True):
    """Convert model instances into AuditDisplayRow values.

    Account targets are resolved in bulk for the provided page of entries.
    """
    entries = list(entries)
    account_ids = []
    for entry in entries:
        user_id = parse_account_event_user_id(entry.event_key, action=entry.action)
        if user_id is not None:
            account_ids.append(user_id)

    users_by_id = {}
    if account_ids:
        User = get_user_model()
        users_by_id = User.objects.in_bulk(set(account_ids))

    rows = []
    for entry in entries:
        is_platform_event = entry.action in _PLATFORM_ACTIONS and entry.server_id is None
        if entry.action in _ACCOUNT_ACTIONS:
            target_label = _account_target_label(entry, users_by_id)
        elif entry.action == AuditAction.SERVER_DELETED:
            target_label = _server_deletion_target_label(entry)
        else:
            target_label = _content_target_label(
                entry,
                include_titles=include_titles and not global_feed,
            )
            if not target_label and is_platform_event:
                target_label = "Platform event"
            elif not target_label:
                target_label = "No content target"

        rows.append(
            AuditDisplayRow(
                pk=entry.pk,
                actor_label=_actor_label(entry),
                action_label=entry.get_action_display(),
                action_code=entry.action,
                scope_label=_scope_label(entry, global_feed=global_feed),
                target_label=target_label,
                reason=entry.reason or "",
                recorded_at=entry.created_at,
                is_platform_event=is_platform_event,
            )
        )
    return rows
