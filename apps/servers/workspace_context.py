from apps.channels.forms import SubjectChannelForm
from apps.channels.models import ChannelType
from apps.servers.models import Membership, MembershipRole, MembershipStatus
from apps.servers.services.access import get_accessible_channels_for_user


def server_workspace(request):
    """Expose the current server-scoped workspace to templates."""
    if not getattr(request.user, "is_authenticated", False):
        return {}

    resolver_match = getattr(request, "resolver_match", None)
    server_id = (
        (resolver_match.kwargs or {}).get("server_id")
        if resolver_match is not None
        else None
    )
    if server_id is None:
        return {}

    membership = (
        Membership.objects.select_related("server")
        .filter(
            user=request.user,
            server_id=server_id,
            status=MembershipStatus.ACTIVE,
            server__is_active=True,
        )
        .first()
    )
    if membership is None:
        return {}

    channels = get_accessible_channels_for_user(request.user, membership.server)
    can_manage = membership.role in (
        MembershipRole.PRESIDENT,
        MembershipRole.OFFICER,
    )
    return {
        "workspace_server": membership.server,
        "workspace_membership": membership,
        "workspace_channels": channels,
        "workspace_subject_channels": channels.filter(
            channel_type=ChannelType.SUBJECT
        ).order_by("name"),
        "workspace_can_manage": can_manage,
        "workspace_create_channel_form": SubjectChannelForm(),
    }
