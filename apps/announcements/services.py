"""Business rules for announcement publishing access and editing."""

import hashlib
import json
import sqlite3

from django.contrib.auth import get_user_model
from django.core import signing
from django.core.signing import BadSignature
from django.db import OperationalError, connections, router, transaction
from django.http import Http404

from apps.announcements.models import Announcement
from apps.announcements.signals import announcement_calendar_sync_requested
from apps.notifications.services import notify_announcement_edited
from apps.channels.models import Channel, ChannelType
from apps.servers.models import (
    Membership,
    MembershipRole,
    MembershipStatus,
    Server,
)


VERSION_TOKEN_SALT = "announcements.edit-version"


class StaleAnnouncementEdit(Exception):
    """The announcement changed after the edit form was rendered."""


def lock_announcement_publishing_access(user, server_id, *, using="default"):
    server = (
        Server.objects.using(using)
        .select_for_update()
        .filter(pk=server_id, is_active=True)
        .first()
    )
    if server is None:
        raise Http404

    user_state = (
        get_user_model()
        ._default_manager.using(using)
        .select_for_update()
        .filter(pk=user.pk)
        .first()
    )
    if (
        user_state is None
        or not user_state.is_active
        or not user_state.is_email_verified
    ):
        raise Http404

    membership = (
        Membership.objects.using(using)
        .select_for_update()
        .filter(
            user_id=user.pk,
            server=server,
            status=MembershipStatus.ACTIVE,
            role__in=(MembershipRole.PRESIDENT, MembershipRole.OFFICER),
        )
        .first()
    )
    if membership is None:
        raise Http404

    return server


def get_announcement_for_edit(*, user, server_id, announcement_id):
    using = router.db_for_write(Announcement)
    with transaction.atomic(using=using):
        server = lock_announcement_publishing_access(
            user,
            server_id,
            using=using,
        )
        announcement = (
            Announcement.objects.using(using)
            .select_for_update()
            .filter(
                pk=announcement_id,
                subject_channel__server=server,
                subject_channel__channel_type=ChannelType.SUBJECT,
            )
            .first()
        )
        if announcement is None:
            raise Http404

        channel = (
            Channel.objects.using(using)
            .select_for_update()
            .filter(
                pk=announcement.subject_channel_id,
                server=server,
                channel_type=ChannelType.SUBJECT,
            )
            .first()
        )
        if channel is None:
            raise Http404
        announcement.subject_channel = channel

    return server, announcement


def _snapshot_values(announcement):
    return {
        "subject_channel_id": announcement.subject_channel_id,
        "author_id": announcement.author_id,
        "title": announcement.title,
        "body": announcement.body,
        "tag": announcement.tag,
        "class_status": announcement.class_status,
        "event_date": announcement.event_date,
        "event_time": announcement.event_time,
        "location_or_link": announcement.location_or_link,
        "is_edited": announcement.is_edited,
        "created_at": announcement.created_at,
        "submission_id": announcement.submission_id,
    }


def make_announcement_version_token(announcement, server_id):
    snapshot = {
        key: value.isoformat() if hasattr(value, "isoformat") else value
        for key, value in _snapshot_values(announcement).items()
    }
    snapshot.update(
        announcement_id=announcement.pk,
        server_id=server_id,
    )
    serialized_snapshot = json.dumps(
        snapshot,
        sort_keys=True,
        separators=(",", ":"),
        default=str,
    ).encode("utf-8")
    payload = {
        "announcement_id": announcement.pk,
        "server_id": server_id,
        "digest": hashlib.sha256(serialized_snapshot).hexdigest(),
    }
    return signing.dumps(payload, salt=VERSION_TOKEN_SALT)


def is_current_announcement_version(token, announcement, server_id):
    try:
        submitted_version = signing.loads(token, salt=VERSION_TOKEN_SALT)
        current_version = signing.loads(
            make_announcement_version_token(announcement, server_id),
            salt=VERSION_TOKEN_SALT,
        )
    except BadSignature:
        return False
    return submitted_version == current_version


def _is_sqlite_busy_or_locked(error, *, using):
    if connections[using].vendor != "sqlite":
        return False

    current = error
    while current is not None:
        error_code = getattr(current, "sqlite_errorcode", None)
        if error_code is not None:
            primary_code = error_code & 0xFF
            return primary_code in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED)
        current = current.__cause__ or current.__context__
    return False


def _compare_and_swap_announcement(
    announcement,
    server_id,
    changes,
    *,
    using,
):
    return (
        Announcement.objects.using(using)
        .filter(
            pk=announcement.pk,
            subject_channel__server_id=server_id,
            subject_channel__channel_type=ChannelType.SUBJECT,
            **_snapshot_values(announcement),
        )
        .update(**changes)
    )


def edit_announcement(
    *,
    user,
    server_id,
    announcement_id,
    version_token,
    cleaned_data,
):
    using = router.db_for_write(Announcement)
    try:
        with transaction.atomic(using=using):
            server = lock_announcement_publishing_access(
                user,
                server_id,
                using=using,
            )
            announcement = (
                Announcement.objects.using(using)
                .select_for_update()
                .filter(
                    pk=announcement_id,
                    subject_channel__server=server,
                    subject_channel__channel_type=ChannelType.SUBJECT,
                )
                .first()
            )
            if announcement is None:
                raise Http404

            if not is_current_announcement_version(
                version_token,
                announcement,
                server.pk,
            ):
                raise StaleAnnouncementEdit

            channel = (
                Channel.objects.using(using)
                .select_for_update()
                .filter(
                    pk=cleaned_data["subject_channel"].pk,
                    server=server,
                    channel_type=ChannelType.SUBJECT,
                )
                .first()
            )
            if channel is None:
                raise Http404

            changes = {
                "subject_channel_id": channel.pk,
                "title": cleaned_data["title"],
                "body": cleaned_data["body"],
                "tag": cleaned_data["tag"],
                "class_status": cleaned_data["class_status"],
                "event_date": cleaned_data["event_date"],
                "event_time": cleaned_data["event_time"],
                "location_or_link": cleaned_data["location_or_link"],
            }
            if (
                all(
                    getattr(announcement, field) == value
                    for field, value in changes.items()
                    if field != "subject_channel_id"
                )
                and announcement.subject_channel_id
                == changes["subject_channel_id"]
            ):
                if not _compare_and_swap_announcement(
                    announcement,
                    server.pk,
                    {"is_edited": announcement.is_edited},
                    using=using,
                ):
                    raise StaleAnnouncementEdit
                return channel, False

            changes["is_edited"] = True
            if not _compare_and_swap_announcement(
                announcement,
                server.pk,
                changes,
                using=using,
            ):
                raise StaleAnnouncementEdit

            announcement.refresh_from_db(using=using)
            announcement_calendar_sync_requested.send(
                sender=Announcement,
                announcement=announcement,
                using=using,
            )
            notify_announcement_edited(
                announcement,
                version_token=version_token,
            )

            return channel, True
    except OperationalError as exc:
        if _is_sqlite_busy_or_locked(exc, using=using):
            raise StaleAnnouncementEdit from exc
        raise
