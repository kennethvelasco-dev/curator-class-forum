"""Notification dispatch and recipient-scoped state changes."""

from hashlib import sha256

from django.db import transaction

from apps.notifications.models import Notification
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
