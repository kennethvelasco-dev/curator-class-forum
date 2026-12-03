"""Views for class announcements."""

from django.contrib import messages
from django.core.exceptions import ValidationError
from django.db import transaction
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_http_methods

from apps.accounts.decorators import verified_required
from apps.announcements.calendar import sync_calendar_event
from apps.announcements.forms import AnnouncementForm
from apps.announcements.models import Announcement
from apps.announcements.pagination import paginate_announcement_feed
from apps.announcements.services import (
    StaleAnnouncementEdit,
    edit_announcement as edit_announcement_service,
    get_announcement_for_edit,
    lock_announcement_publishing_access,
    make_announcement_version_token,
)
from apps.channels.models import Channel, ChannelType
from apps.servers.models import Server
from apps.servers.permissions import can_view_server_member_list
from apps.servers.services.access import (
    get_accessible_channels_for_user,
    user_can_access_channel,
)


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
                    server = lock_announcement_publishing_access(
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
                    created = False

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
                            sync_calendar_event(announcement=existing)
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
                        else:
                            sync_calendar_event(announcement=announcement)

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
                    if created:
                        published = announcement

                        def _notify_published():
                            from core.sprint4_integrations import (
                                dispatch_in_app_event,
                            )

                            dispatch_in_app_event(
                                event_name="announcement.published",
                                source_object=published,
                                actor=request.user,
                            )

                        transaction.on_commit(_notify_published, robust=True)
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
@require_http_methods(["GET", "POST"])
def edit_announcement(request, server_id, announcement_id):
    """Allow active Presidents and Officers to edit server announcements."""

    if request.method == "GET":
        server, announcement = get_announcement_for_edit(
            user=request.user,
            server_id=server_id,
            announcement_id=announcement_id,
        )
        return _render_announcement_edit_form(
            request,
            server,
            announcement,
            AnnouncementForm(server=server, instance=announcement),
            version_token=make_announcement_version_token(
                announcement,
                server.pk,
            ),
        )

    server, announcement = get_announcement_for_edit(
        user=request.user,
        server_id=server_id,
        announcement_id=announcement_id,
    )
    original_channel_id = announcement.subject_channel_id
    version_token = request.POST.get("version_token", "")
    form = AnnouncementForm(
        request.POST,
        instance=announcement,
        server=server,
    )

    if not form.is_valid():
        return _render_announcement_edit_form(
            request,
            server,
            announcement,
            form,
            version_token=version_token,
            original_channel_id=original_channel_id,
        )

    try:
        channel, changed = edit_announcement_service(
            user=request.user,
            server_id=server.pk,
            announcement_id=announcement.pk,
            version_token=version_token,
            cleaned_data=form.cleaned_data,
        )
    except StaleAnnouncementEdit:
        form.add_error(
            None,
            "This announcement changed after you opened it. "
            "Reload the page before trying again.",
        )
        return _render_announcement_edit_form(
            request,
            server,
            announcement,
            form,
            version_token=version_token,
            original_channel_id=original_channel_id,
        )

    if changed:
        refreshed = (
            Announcement.objects.select_related("subject_channel")
            .filter(pk=announcement.pk)
            .first()
        )
        if refreshed is not None:
            from core.sprint4_integrations import dispatch_in_app_event

            def _notify_edited():
                dispatch_in_app_event(
                    event_name="announcement.edited",
                    source_object=refreshed,
                    actor=request.user,
                )

            transaction.on_commit(_notify_edited, robust=True)
        messages.success(request, "Announcement updated successfully.")
    else:
        messages.info(request, "No changes were made.")

    return redirect(
        "announcements:channel",
        server_id=server.pk,
        channel_id=channel.pk,
    )


def _render_announcement_edit_form(
    request,
    server,
    announcement,
    form,
    *,
    version_token,
    original_channel_id=None,
):
    return render(
        request,
        "announcements/create.html",
        {
            "server": server,
            "announcement": announcement,
            "form": form,
            "is_edit": True,
            "version_token": version_token,
            "original_channel_id": (
                original_channel_id
                if original_channel_id is not None
                else announcement.subject_channel_id
            ),
        },
    )


@never_cache
@verified_required
@require_GET
def announcement_feed(request, server_id):
    """Show accessible server announcements grouped by subject."""
    server = get_object_or_404(
        Server,
        pk=server_id,
        is_active=True,
    )
    announcement_channel = get_object_or_404(
        Channel,
        server=server,
        channel_type=ChannelType.ANNOUNCEMENTS,
    )
    if not request.user.is_active or not user_can_access_channel(
        request.user,
        announcement_channel,
    ):
        raise Http404

    accessible_subjects = get_accessible_channels_for_user(
        request.user,
        server,
    ).filter(channel_type=ChannelType.SUBJECT)
    announcements = (
        Announcement.objects.filter(
            subject_channel__in=accessible_subjects,
            subject_channel__server=server,
        )
        .select_related("author", "subject_channel")
        .order_by("-created_at", "-pk")
    )
    feed_page = paginate_announcement_feed(
        announcements,
        request.GET.get("page", "1"),
        scope="server:{}".format(server.pk),
        cursor_value=request.GET.get("cursor"),
    )

    groups_by_subject = {}
    for announcement in feed_page.object_list:
        group = groups_by_subject.setdefault(
            announcement.subject_channel_id,
            {
                "subject": announcement.subject_channel,
                "announcements": [],
            },
        )
        group["announcements"].append(announcement)
    groups = sorted(
        groups_by_subject.values(),
        key=lambda group: (
            group["subject"].name,
            group["subject"].slug,
            group["subject"].pk,
        ),
    )

    return render(
        request,
        "announcements/feed.html",
        {
            "server": server,
            "announcement_channel": announcement_channel,
            "groups": groups,
            "feed_page": feed_page,
            "can_manage_announcements": (
                request.user.is_active
                and can_view_server_member_list(request.user, server)
            ),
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
        Announcement.objects.filter(
            subject_channel=channel,
            subject_channel__server=server,
        )
        .select_related("author", "subject_channel")
        .order_by("-created_at", "-pk")
    )
    announcement_page = paginate_announcement_feed(
        announcements,
        request.GET.get("page", "1"),
        scope="subject:{}:{}".format(server.pk, channel.pk),
        cursor_value=request.GET.get("cursor"),
    )

    return render(
        request,
        "announcements/channel.html",
        {
            "server": server,
            "channel": channel,
            "announcement_page": announcement_page,
            "can_edit_announcements": (
                request.user.is_active
                and can_view_server_member_list(request.user, server)
            ),
        },
    )
