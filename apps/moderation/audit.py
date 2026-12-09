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


def audit_log_queryset(*, server=None, action: str | None = None):
    """Return a filtered, ordered ModerationAuditLog queryset.

    ``server=None`` selects the global (all-servers + platform) feed.
    ``action`` must be a valid AuditAction value when provided; invalid values
    are ignored so callers can pass raw query strings safely.
    """
    qs = ModerationAuditLog.objects.select_related(
        "actor",
        "server",
        "thread",
        "reply",
        "reply__thread",
    ).order_by("-created_at", "-pk")

    if server is not None:
        qs = qs.filter(server_id=server.pk)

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
    if entry.server_id is None:
        return "Platform"
    if global_feed:
        server = entry.server
        if server is None:
            return "Server no longer available"
        name = (server.name or "").strip()
        return name or f"Server #{entry.server_id}"
    return ""


def _content_target_label(entry, *, include_titles: bool) -> str:
    if entry.thread_id is not None:
        if include_titles and entry.thread is not None:
            title = (entry.thread.title or "").strip()
            if title:
                return f"Thread: {title}"
        return f"Thread #{entry.thread_id}"
    if entry.reply_id is not None:
        if include_titles and entry.reply is not None:
            thread = entry.reply.thread
            if thread is not None:
                title = (thread.title or "").strip()
                if title:
                    return f"Reply in: {title}"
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
    if entry.server_id is None:
        return "Server target unavailable"
    server = entry.server
    if server is None:
        return "Server no longer available"
    name = (server.name or "").strip()
    return name or f"Server #{entry.server_id}"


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
        is_platform_event = entry.server_id is None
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
