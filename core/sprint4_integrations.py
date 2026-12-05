"""Single integration point for Sprint 4 cross-app dependencies.

Keep role checks, channel resolution, recipient scoping, and feature-event
dispatch here. Feature apps should call these adapters instead of duplicating
cross-app policy.
"""

from django.core.exceptions import PermissionDenied, ValidationError

from apps.channels.models import Channel, ChannelType
from apps.servers.models import (
    Membership,
    MembershipRole,
    MembershipStatus,
)
from apps.servers.subject_codes import SubjectCodeError, canonicalize_subject_code


DEFAULT_CHANNEL_TYPES = (
    ChannelType.ANNOUNCEMENTS,
    ChannelType.CALENDAR,
    ChannelType.RULES,
)


def get_active_membership(*, user, server):
    """Return the active membership for a verified account, otherwise None."""
    if (
        user is None
        or not getattr(user, "is_authenticated", False)
        or not getattr(user, "is_active", False)
        or not getattr(user, "is_email_verified", False)
        or server is None
        or not getattr(server, "is_active", False)
    ):
        return None
    return (
        Membership.objects.filter(
            user=user,
            server=server,
            status=MembershipStatus.ACTIVE,
            server__is_active=True,
        )
        .first()
    )


def can_manage_announcements_in_server(*, user, server):
    """Return whether the user is an active President or Officer in the server."""
    membership = get_active_membership(user=user, server=server)
    return membership is not None and membership.role in (
        MembershipRole.PRESIDENT,
        MembershipRole.OFFICER,
    )


def can_manage_announcement(*, user, subject_channel):
    """Allow an active server President or Officer with channel access."""
    if subject_channel is None or subject_channel.channel_type != ChannelType.SUBJECT:
        return False
    return (
        can_manage_announcements_in_server(
            user=user,
            server=subject_channel.server,
        )
        and _membership_can_access_channel(
            get_active_membership(user=user, server=subject_channel.server),
            subject_channel,
        )
    )


def require_announcement_manager(*, user, subject_channel):
    if not can_manage_announcement(user=user, subject_channel=subject_channel):
        raise PermissionDenied("You cannot manage announcements for this subject.")


def get_announcement_channel(*, server):
    """Resolve the one existing Announcements channel; never create it here."""
    if server is None or not server.is_active:
        raise ValidationError("An active server is required.")
    try:
        return Channel.objects.get(
            server=server,
            channel_type=ChannelType.ANNOUNCEMENTS,
        )
    except Channel.DoesNotExist as exc:
        raise ValidationError("This server has no Announcements channel.") from exc
    except Channel.MultipleObjectsReturned as exc:
        raise ValidationError(
            "This server has duplicate Announcements channels."
        ) from exc


def get_calendar_channel(*, server):
    """Resolve the one existing Calendar channel; never create it here."""
    if server is None or not server.is_active:
        raise ValidationError("An active server is required.")
    try:
        return Channel.objects.get(
            server=server,
            channel_type=ChannelType.CALENDAR,
        )
    except Channel.DoesNotExist as exc:
        raise ValidationError("This server has no Calendar channel.") from exc
    except Channel.MultipleObjectsReturned as exc:
        raise ValidationError("This server has duplicate Calendar channels.") from exc


def get_subject_channel(*, server, channel_id=None, subject_code=None):
    """Resolve a subject channel inside one server and reject ambiguous input."""
    if server is None or not server.is_active:
        raise ValidationError("An active server is required.")
    queryset = Channel.objects.filter(
        server=server,
        channel_type=ChannelType.SUBJECT,
    )
    if channel_id is not None:
        queryset = queryset.filter(pk=channel_id)
    elif subject_code:
        try:
            normalized = canonicalize_subject_code(subject_code).casefold()
        except SubjectCodeError as exc:
            raise ValidationError("A valid subject code is required.") from exc
        queryset = queryset.filter(subject_code_normalized=normalized)
    else:
        raise ValidationError("A subject channel is required.")
    try:
        return queryset.get()
    except Channel.DoesNotExist as exc:
        raise ValidationError("The selected subject channel was not found.") from exc
    except Channel.MultipleObjectsReturned as exc:
        raise ValidationError("The selected subject channel is ambiguous.") from exc


def _membership_can_access_channel(membership, channel):
    """Evaluate channel access from an already-loaded membership (no extra queries)."""
    if membership is None or channel is None:
        return False
    if membership.role in (MembershipRole.PRESIDENT, MembershipRole.OFFICER):
        return True
    if channel.channel_type in DEFAULT_CHANNEL_TYPES:
        return True
    if channel.channel_type != ChannelType.SUBJECT:
        return False
    normalized = channel.subject_code_normalized
    if not normalized:
        return False
    return any(
        subject.subject_code_normalized == normalized
        for subject in membership.subjects.all()
    )


def get_channel_member_ids(*, channel):
    """Return active member IDs that pass the canonical channel access policy.

    Uses one membership query with subjects prefetched so access decisions do
    not N+1 on MembershipSubject rows.
    """
    if channel is None or not getattr(channel, "server", None) or not channel.server.is_active:
        return []

    memberships = (
        Membership.objects.filter(
            server=channel.server,
            status=MembershipStatus.ACTIVE,
            user__is_active=True,
            user__is_email_verified=True,
        )
        .select_related("user")
        .prefetch_related("subjects")
        .order_by("user_id")
    )
    return [
        membership.user_id
        for membership in memberships
        if _membership_can_access_channel(membership, channel)
    ]


def dispatch_in_app_event(*, event_name, source_object, actor=None):
    """Dispatch a feature event through the notification service boundary.

    Lazy import keeps core importable before notifications is installed.
    """
    from apps.notifications.services import dispatch_domain_event

    return dispatch_domain_event(
        event_name=event_name,
        source_object=source_object,
        actor=actor,
    )
