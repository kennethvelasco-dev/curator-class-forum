"""Views for class announcements."""

from django.contrib import messages
from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.db import transaction
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_http_methods

from apps.accounts.decorators import verified_required
from apps.announcements.forms import AnnouncementForm
from apps.announcements.models import Announcement
from apps.channels.models import Channel, ChannelType
from apps.servers.models import (
    Membership,
    MembershipRole,
    MembershipStatus,
    Server,
)
from apps.servers.permissions import can_view_server_member_list
from apps.servers.services.access import user_can_access_channel


def _lock_announcement_publishing_access(user, server_id):
    server = (
        Server.objects.select_for_update()
        .filter(pk=server_id, is_active=True)
        .first()
    )
    if server is None:
        raise Http404

    user_state = (
        get_user_model()._default_manager.select_for_update()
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
        Membership.objects.select_for_update()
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


@never_cache
@verified_required
@require_http_methods(["GET", "POST"])
def create_announcement(request, server_id):
    """Allow active Presidents and Officers to publish announcements."""

    server = get_object_or_404(
        Server,
        pk=server_id,
        is_active=True,
    )

    if request.method == "GET":
        if (
            not request.user.is_active
            or not can_view_server_member_list(request.user, server)
        ):
            raise Http404

        form = AnnouncementForm(server=server)

    else:
        form = AnnouncementForm(request.POST, server=server)

        if form.is_valid():
            try:
                with transaction.atomic():
                    server = _lock_announcement_publishing_access(
                        request.user,
                        server_id,
                    )

                    channel = (
                        Channel.objects.select_for_update()
                        .filter(
                            pk=form.cleaned_data["subject_channel"].pk,
                            server=server,
                            channel_type=ChannelType.SUBJECT,
                        )
                        .first()
                    )
                    if channel is None:
                        raise Http404

                    submission_id = form.cleaned_data["submission_id"]

                    existing = Announcement.objects.filter(
                        submission_id=submission_id,
                    ).first()

                    if existing is not None:
                        if (
                            existing.author_id != request.user.pk
                            or existing.subject_channel_id != channel.pk
                        ):
                            form.add_error(
                                None,
                                "This submission could not be processed. "
                                "Please reload the form and try again.",
                            )
                    else:
                        announcement = form.save(commit=False)
                        announcement.subject_channel = channel
                        announcement.author = request.user
                        announcement.submission_id = submission_id
                        announcement.full_clean()

                        announcement, created = (
                            Announcement.objects.get_or_create(
                                submission_id=submission_id,
                                defaults={
                                    "subject_channel": channel,
                                    "author": request.user,
                                    "title": announcement.title,
                                    "body": announcement.body,
                                    "tag": announcement.tag,
                                    "class_status": announcement.class_status,
                                    "event_date": announcement.event_date,
                                    "event_time": announcement.event_time,
                                    "location_or_link": (
                                        announcement.location_or_link
                                    ),
                                },
                            )
                        )

                        if (
                            announcement.author_id != request.user.pk
                            or announcement.subject_channel_id != channel.pk
                        ):
                            form.add_error(
                                None,
                                "This submission could not be processed. "
                                "Please reload the form and try again.",
                            )

            except ValidationError as exc:
                for field, errors in exc.message_dict.items():
                    if field in form.fields:
                        for error in errors:
                            form.add_error(field, error)
                    else:
                        for error in errors:
                            form.add_error(None, error)
            else:
                if not form.errors:
                    messages.success(
                        request,
                        "Announcement published successfully.",
                    )
                    return redirect(
                        "announcements:channel",
                        server_id=server.pk,
                        channel_id=channel.pk,
                    )

    return render(
        request,
        "announcements/create.html",
        {
            "server": server,
            "form": form,
        },
    )


@never_cache
@verified_required
@require_GET
def channel_announcements(request, server_id, channel_id):
    """Display announcements in a subject channel the user can access."""

    server = get_object_or_404(
        Server,
        pk=server_id,
        is_active=True,
    )
    channel = get_object_or_404(
        Channel,
        pk=channel_id,
        server=server,
        channel_type=ChannelType.SUBJECT,
    )

    if not user_can_access_channel(request.user, channel):
        raise Http404

    announcements = (
        Announcement.objects.filter(subject_channel=channel)
        .select_related("author")
    )

    return render(
        request,
        "announcements/channel.html",
        {
            "server": server,
            "channel": channel,
            "announcements": announcements,
        },
    )
