"""In-app notification creation and event-dispatch service (Issue #42 / FR-038).

Nested replies are deferred. Reply notifications cover the thread author and
prior single-level reply authors on the same thread, excluding the actor.
"""

from django.contrib.auth import get_user_model
from django.core import signing
from django.db import IntegrityError

from apps.announcements.services import VERSION_TOKEN_SALT, make_announcement_version_token
from apps.discussions.models import Reply
from apps.notifications.models import Notification, NotificationKind
from core.sprint4_integrations import get_channel_member_ids


def create_notification(
    *,
    recipient,
    kind,
    message,
    actor=None,
    announcement=None,
    thread=None,
    reply=None,
    target_type="",
    target_id=None,
    idempotency_key="",
):
    """Create one recipient-owned record.

    Returns ``(notification, created)``. ``created`` is True only when a new
    row was inserted. Idempotent retries return the existing row with
    ``created=False``.
    """
    if recipient is None or not getattr(recipient, "is_active", False):
        return None, False
    if actor is not None and recipient.pk == actor.pk:
        return None, False

    if announcement is not None and not target_type:
        target_type = "announcement"
        target_id = getattr(announcement, "pk", target_id)

    defaults = {
        "actor": actor,
        "kind": kind,
        "notification_type": kind,
        "title": dict(NotificationKind.choices).get(kind, "Notification"),
        "message": message,
        "announcement": announcement,
        "thread": thread,
        "reply": reply,
        "target_type": target_type or "",
        "target_id": target_id,
    }

    if not idempotency_key:
        notification = Notification.objects.create(
            recipient=recipient,
            idempotency_key="",
            **defaults,
        )
        notification.link = notification.build_internal_link()
        notification.save(update_fields=("link",))
        return notification, True

    try:
        notification, created = Notification.objects.get_or_create(
            recipient=recipient,
            idempotency_key=idempotency_key,
            defaults=defaults,
        )
    except IntegrityError:
        notification = Notification.objects.filter(
            recipient=recipient,
            idempotency_key=idempotency_key,
        ).first()
        if notification is None:
            raise
        created = False
    if created and notification is not None and not notification.link:
        notification.link = notification.build_internal_link()
        notification.save(update_fields=("link",))
    return notification, created


def _announcement_event_key(announcement, *, edited):
    """Stable event identity for announcement notifications.

    Publish uses submission_id. Edit uses the post-save version-token digest so
    repeated successful edits produce distinct keys without relying on
    updated_at (which does not exist on Announcement).
    """
    if not edited:
        return f"published:{announcement.submission_id}"
    server_id = announcement.subject_channel.server_id
    token = make_announcement_version_token(announcement, server_id)
    payload = signing.loads(token, salt=VERSION_TOKEN_SALT)
    return f"edited:{payload['digest']}"


def notify_announcement(announcement, *, edited=False, actor=None, event_key=None):
    """Notify subject-channel members about a published or edited announcement.

    Returns the number of **newly created** notification rows only.
    """
    kind = (
        NotificationKind.ANNOUNCEMENT_EDITED
        if edited
        else NotificationKind.ANNOUNCEMENT_PUBLISHED
    )
    title = getattr(announcement, "title", "Announcement")
    message = (
        f"An announcement was edited: {title}"
        if edited
        else f"New announcement: {title}"
    )
    subject_channel = getattr(announcement, "subject_channel", None)
    recipients = (
        get_channel_member_ids(channel=subject_channel) if subject_channel else []
    )
    if event_key is None:
        event_key = _announcement_event_key(announcement, edited=edited)
    key_base = f"announcement:{announcement.pk}:{event_key}"

    created_count = 0
    user_model = get_user_model()
    for user_id in recipients:
        if actor is not None and user_id == actor.pk:
            continue
        user = user_model._default_manager.filter(pk=user_id, is_active=True).first()
        if user is None:
            continue
        notification, created = create_notification(
            recipient=user,
            actor=actor,
            kind=kind,
            message=message,
            announcement=announcement,
            target_type="announcement",
            target_id=announcement.pk,
            idempotency_key=f"{key_base}:user:{user_id}",
        )
        if created and notification is not None:
            created_count += 1
    return created_count


def notify_reply_created(reply):
    """Notify thread participants about a new single-level reply.

    Returns the number of newly created notification rows.
    """
    if reply is None:
        return 0
    thread = reply.thread
    recipient_ids = set()
    if thread.author_id and thread.author_id != reply.author_id:
        recipient_ids.add(thread.author_id)

    prior_author_ids = (
        Reply.objects.filter(thread_id=thread.pk)
        .exclude(pk=reply.pk)
        .exclude(author_id=reply.author_id)
        .values_list("author_id", flat=True)
        .distinct()
    )
    recipient_ids.update(prior_author_ids)

    created_count = 0
    user_model = get_user_model()
    for user_id in sorted(recipient_ids):
        user = user_model._default_manager.filter(pk=user_id, is_active=True).first()
        if user is None:
            continue
        notification, created = create_notification(
            recipient=user,
            actor=reply.author,
            kind=NotificationKind.REPLY,
            message=f"New reply in: {thread.title}",
            thread=thread,
            reply=reply,
            target_type="reply",
            target_id=reply.pk,
            idempotency_key=f"reply:{reply.pk}:user:{user_id}",
        )
        if created and notification is not None:
            created_count += 1
    return created_count


def notify_moderation_outcome(*, recipient, actor, target, message, outcome_key):
    """Notify after a moderation outcome. outcome_key is required for idempotency."""
    if not outcome_key:
        raise ValueError("outcome_key is required for moderation notification idempotency.")

    thread = target if hasattr(target, "replies") else getattr(target, "thread", None)
    reply = target if isinstance(target, Reply) else None
    target_type = (
        "reply" if reply is not None else "thread" if thread is not None else "moderation"
    )
    target_id = getattr(target, "pk", None)
    notification, created = create_notification(
        recipient=recipient,
        actor=actor,
        kind=NotificationKind.MODERATION,
        message=message,
        thread=thread,
        reply=reply,
        target_type=target_type,
        target_id=target_id,
        idempotency_key=(
            f"moderation:{outcome_key}:{target_type}:{target_id}:{recipient.pk}"
        ),
    )
    return notification, created


def notify_authorship_view(*, author, viewer, reply, event_key):
    """Notify true author after authorized authorship reveal (US-17)."""
    if not event_key:
        raise ValueError("event_key is required for authorship-view idempotency.")
    return create_notification(
        recipient=author,
        actor=viewer,
        kind=NotificationKind.AUTHORSHIP_VIEW,
        message="A privileged account viewed the authorship of one of your replies.",
        thread=reply.thread,
        reply=reply,
        target_type="reply",
        target_id=reply.pk,
        idempotency_key=f"authorship-view:{event_key}:reply:{reply.pk}:author:{author.pk}",
    )


def dispatch_domain_event(*, event_name, source_object, actor=None):
    """Canonical event boundary used by core.sprint4_integrations."""
    if event_name == "announcement.published":
        return notify_announcement(source_object, edited=False, actor=actor)
    if event_name == "announcement.edited":
        return notify_announcement(source_object, edited=True, actor=actor)
    if event_name == "reply.created":
        return notify_reply_created(source_object)
    raise ValueError(f"Unsupported Sprint 4 notification event: {event_name}")
