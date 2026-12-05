"""Notification dispatch and recipient-scoped state changes."""

from hashlib import sha256

from django.core.exceptions import ObjectDoesNotExist
from django.db import DEFAULT_DB_ALIAS, transaction
from django.urls import reverse
from django.utils import timezone
from django.utils.formats import date_format

from apps.discussions.models import ModerationStatus
from apps.notifications.models import Notification, NotificationKind
from apps.servers.models import Membership, MembershipStatus
from apps.servers.services.access import user_can_access_channel


RECENT_NOTIFICATION_LIMIT = 8
UNAVAILABLE_NOTIFICATION_MESSAGE = (
    "This notification's target is no longer available."
)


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


def get_notification_target_url(*, notification, user):
    """Return a target URL only when the recipient can still access it."""
    if (
        user is None
        or not getattr(user, "is_authenticated", False)
        or not getattr(user, "is_active", False)
        or not getattr(user, "is_email_verified", False)
    ):
        return None

    try:
        if notification.announcement_id is not None:
            channel = notification.announcement.subject_channel

        elif notification.reply_id is not None:
            reply = notification.reply
            thread = reply.thread
            channel = thread.channel

            if (
                thread.moderation_status != ModerationStatus.VISIBLE
                and thread.author_id != user.pk
            ):
                return None

            if (
                reply.moderation_status != ModerationStatus.VISIBLE
                and reply.author_id != user.pk
            ):
                return None

        elif notification.thread_id is not None:
            thread = notification.thread
            channel = thread.channel

            if (
                thread.moderation_status != ModerationStatus.VISIBLE
                and thread.author_id != user.pk
            ):
                return None

        else:
            return None

    except ObjectDoesNotExist:
        return None

    if not user_can_access_channel(user, channel):
        return None

    return notification.target_url


def get_notification_display_item(*, notification, user):
    target_url = get_notification_target_url(
        notification=notification,
        user=user,
    )
    return {
        "notification": notification,
        "message": (
            notification.message
            if target_url is not None
            else UNAVAILABLE_NOTIFICATION_MESSAGE
        ),
        "target_url": target_url,
        "open_url": reverse(
            "notifications:open",
            kwargs={"notification_id": notification.pk},
        ),
        "mark_read_url": reverse(
            "notifications:mark_read",
            kwargs={"notification_id": notification.pk},
        ),
        "timestamp": date_format(
            timezone.localtime(notification.created_at),
            "M j, Y, g:i a",
        ),
        "timestamp_iso": timezone.localtime(
            notification.created_at,
        ).isoformat(),
    }


def get_notification_center_data(*, user):
    if (
        user is None
        or not getattr(user, "is_authenticated", False)
        or not getattr(user, "is_active", False)
        or not getattr(user, "is_email_verified", False)
    ):
        return {"unread_count": 0, "items": []}

    notifications = Notification.objects.filter(user_id=user.pk)
    unread_count = notifications.filter(is_read=False).count()
    recent_notifications = (
        notifications.select_related(
            "announcement__subject_channel__server",
            "reply__thread__channel__server",
            "thread__channel__server",
        )
        .order_by("-created_at", "-pk")[:RECENT_NOTIFICATION_LIMIT]
    )
    return {
        "unread_count": unread_count,
        "items": [
            get_notification_display_item(
                notification=notification,
                user=user,
            )
            for notification in recent_notifications
        ],
    }
