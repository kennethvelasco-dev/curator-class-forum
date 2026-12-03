"""Notification dispatch and recipient-scoped state changes."""

from hashlib import sha256

from django.db import DEFAULT_DB_ALIAS, transaction

from apps.notifications.models import Notification, NotificationKind
from apps.servers.models import Membership, MembershipStatus
from apps.servers.services.access import user_can_access_channel


def _active_recipients(
    channel,
    *,
    excluded_user_ids,
    included_user_ids=None,
):
    memberships = Membership.objects.filter(
        server_id=channel.server_id,
        server__is_active=True,
        status=MembershipStatus.ACTIVE,
        user__is_active=True,
        user__is_email_verified=True,
    ).exclude(user_id__in=excluded_user_ids)
    if included_user_ids is not None:
        memberships = memberships.filter(user_id__in=included_user_ids)
    memberships = (
        memberships.select_related("user").order_by("user_id")
    )
    seen_user_ids = set()
    for membership in memberships:
        if membership.user_id in seen_user_ids:
            continue
        seen_user_ids.add(membership.user_id)
        if user_can_access_channel(membership.user, channel):
            yield membership.user


def _dispatch(
    *,
    channel,
    excluded_user_ids,
    event_key,
    kind,
    message,
    announcement=None,
    reply=None,
    included_user_ids=None,
):
    target = {"announcement": announcement, "reply": reply}
    created_notifications = []
    with transaction.atomic():
        for recipient in _active_recipients(
            channel,
            excluded_user_ids=excluded_user_ids,
            included_user_ids=included_user_ids,
        ):
            notification, created = Notification.objects.get_or_create(
                user=recipient,
                event_key=event_key,
                defaults={
                    **target,
                    "kind": kind,
                    "message": message,
                },
            )
            if created:
                created_notifications.append(notification)
    return created_notifications


def notify_announcement_published(announcement):
    if announcement.pk is None:
        raise ValueError("A persisted announcement is required.")
    return _dispatch(
        channel=announcement.subject_channel,
        excluded_user_ids={announcement.author_id},
        event_key="announcement:{}:published".format(announcement.pk),
        kind=Notification.Kind.ANNOUNCEMENT_PUBLISHED,
        message="New announcement: {}".format(announcement.title),
        announcement=announcement,
    )


def notify_announcement_edited(announcement, *, version_token):
    if announcement.pk is None:
        raise ValueError("A persisted announcement is required.")
    if not version_token:
        raise ValueError("An edit version token is required.")
    token_digest = sha256(version_token.encode("utf-8")).hexdigest()
    return _dispatch(
        channel=announcement.subject_channel,
        excluded_user_ids={announcement.author_id},
        event_key="announcement:{}:edited:{}".format(
            announcement.pk,
            token_digest,
        ),
        kind=Notification.Kind.ANNOUNCEMENT_EDITED,
        message="Announcement updated: {}".format(announcement.title),
        announcement=announcement,
    )


def notify_reply_created(reply):
    if reply.pk is None:
        raise ValueError("A persisted reply is required.")
    thread = reply.thread
    participant_ids = set(
        thread.replies.exclude(pk=reply.pk).values_list(
            "author_id",
            flat=True,
        )
    )
    participant_ids.add(thread.author_id)
    participant_ids.discard(reply.author_id)
    if not participant_ids:
        return []
    return _dispatch(
        channel=thread.channel,
        excluded_user_ids={reply.author_id},
        included_user_ids=participant_ids,
        event_key="reply:{}".format(reply.pk),
        kind=Notification.Kind.THREAD_REPLY,
        message="New reply in: {}".format(thread.title),
        reply=reply,
    )


def notify_moderation_outcome(*, report, audit):
    """Notify only the owner of the content receiving a moderation decision."""
    if report.pk is None or audit.pk is None:
        raise ValueError("Persisted report and audit records are required.")
    if (
        audit.report_id != report.pk
        or report.outcome not in ("hidden", "removed")
        or audit.action != report.outcome
    ):
        raise ValueError("The audit record does not match the moderation outcome.")
    if report.thread_id is not None:
        recipient_id = report.thread.author_id
        target = {"thread": report.thread, "reply": None}
        target_name = "thread"
    elif report.reply_id is not None:
        recipient_id = report.reply.author_id
        target = {"thread": None, "reply": report.reply}
        target_name = "reply"
    else:
        raise ValueError("The moderation report must identify its content.")
    outcome = "removed" if report.outcome == "removed" else "hidden"
    db_alias = audit._state.db or DEFAULT_DB_ALIAS
    with transaction.atomic(using=db_alias):
        Notification.objects.using(db_alias).get_or_create(
            user_id=recipient_id,
            event_key=f"moderation-audit:{audit.pk}",
            defaults={
                **target,
                "kind": NotificationKind.MODERATION_OUTCOME,
                "message": (
                    f"Your {target_name} was {outcome} by a moderator. "
                    f"Reason: {report.outcome_reason}"
                ),
            },
        )


def notify_authorship_view(*, audit):
    """Notify the anonymous author without disclosing the viewer's identity."""
    if (
        audit.pk is None
        or audit.reply_id is None
        or audit.action != "authorship_viewed"
    ):
        raise ValueError("A persisted authorship-view audit record is required.")
    db_alias = audit._state.db or DEFAULT_DB_ALIAS
    with transaction.atomic(using=db_alias):
        Notification.objects.using(db_alias).get_or_create(
            user_id=audit.reply.author_id,
            event_key=f"moderation-audit:{audit.pk}",
            defaults={
                "kind": NotificationKind.AUTHORSHIP_VIEWED,
                "message": "Your identity was viewed for an anonymous reply.",
                "reply_id": audit.reply_id,
            },
        )


def mark_notification_as_read(*, user, notification_id):
    with transaction.atomic():
        notification = Notification.objects.select_for_update().get(
            pk=notification_id,
            user_id=user.pk,
        )
        if not notification.is_read:
            notification.is_read = True
            notification.save(update_fields=("is_read",))
    return notification
