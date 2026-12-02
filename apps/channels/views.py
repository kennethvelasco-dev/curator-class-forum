
"""Views for class channels."""

from urllib.parse import urlencode

from django.contrib import messages
from django.contrib.auth import get_user_model
from django.core import signing
from django.db import IntegrityError, transaction
from django.db.models import Count, F, OuterRef, Subquery
from django.db.models.functions import Coalesce
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.utils.dateparse import parse_datetime
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_http_methods

from apps.accounts.decorators import verified_required
from apps.announcements.models import Announcement
from apps.announcements.pagination import paginate_announcement_feed
from apps.channels.forms import (
    SubjectChannelEditForm,
    SubjectChannelForm,
)
from apps.channels.models import Channel, ChannelType
from apps.discussions.anonymity.service import resolve_thread_identities
from apps.discussions.models import Reply
from apps.servers.models import (
    Membership,
    MembershipRole,
    MembershipStatus,
    Server,
)
from apps.servers.permissions import can_view_server_member_list
from apps.servers.services.access import user_can_access_channel


THREAD_FEED_PAGE_SIZE = 20
THREAD_FEED_SNAPSHOT_SALT = "channels.subject_thread_feed"
THREAD_FEED_SNAPSHOT_MAX_AGE = 24 * 60 * 60


def _feed_snapshot(token):
    if not token:
        snapshot = timezone.now()
        return snapshot, signing.dumps(
            snapshot.isoformat(),
            salt=THREAD_FEED_SNAPSHOT_SALT,
        )

    try:
        value = signing.loads(
            token,
            salt=THREAD_FEED_SNAPSHOT_SALT,
            max_age=THREAD_FEED_SNAPSHOT_MAX_AGE,
        )
    except signing.BadSignature as exc:
        raise Http404 from exc

    snapshot = parse_datetime(value) if isinstance(value, str) else None
    if snapshot is None or timezone.is_naive(snapshot):
        raise Http404
    return snapshot, token


def _feed_page_url(
    page_number,
    snapshot_token,
    *,
    announcement_page=None,
    announcement_cursor=None,
):
    params = {"page": page_number, "snapshot": snapshot_token}
    if announcement_page is not None:
        params["announcement_page"] = announcement_page
        if announcement_cursor:
            params["announcement_cursor"] = announcement_cursor
    return "?{}".format(urlencode(params))


def _lock_channel_management_access(user, server_id):
    """Revalidate channel-management access using the role-change lock order."""
    server = Server.objects.select_for_update().filter(pk=server_id).first()
    if server is None or not server.is_active:
        raise Http404

    user_state = (
        get_user_model()._default_manager.filter(pk=user.pk)
        .values("is_active", "is_email_verified")
        .first()
    )
    if (
        user_state is None
        or not user_state["is_active"]
        or not user_state["is_email_verified"]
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
@require_GET
def rules_channel(request, server_id):
    """Display the Rules channel to an authorized server member."""
    server = get_object_or_404(
        Server,
        pk=server_id,
        is_active=True,
    )

    rules_channel = get_object_or_404(
        Channel,
        server=server,
        channel_type=ChannelType.RULES,
    )

    if not request.user.is_active or not user_can_access_channel(
        request.user,
        rules_channel,
    ):
        raise Http404

    return render(
        request,
        "channels/rules.html",
        {
            "server": server,
            "channel": rules_channel,
        },
    )

@never_cache
@verified_required
@require_GET
def subject_channel(request, server_id, channel_id):
    """Display an accessible subject channel and professor details."""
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

    if not request.user.is_active or not user_can_access_channel(
        request.user,
        channel,
    ):
        raise Http404

    page_value = request.GET.get("page", "1")
    if not page_value.isascii() or not page_value.isdigit() or int(page_value) < 1:
        raise Http404
    page_number = int(page_value)
    snapshot, snapshot_token = _feed_snapshot(request.GET.get("snapshot"))
    latest_reply = (
        Reply.objects.filter(
            thread_id=OuterRef("pk"),
            created_at__lte=snapshot,
        )
        .order_by("-created_at", "-pk")
    )
    threads_query = (
        channel.threads.filter(created_at__lte=snapshot)
        .annotate(
            last_activity=Coalesce(
                Subquery(latest_reply.values("created_at")[:1]),
                F("created_at"),
            )
        )
        .order_by("-last_activity", "-pk")
    )
    offset = (page_number - 1) * THREAD_FEED_PAGE_SIZE
    page_window = list(
        threads_query[offset : offset + THREAD_FEED_PAGE_SIZE + 1]
    )
    if page_number > 1 and not page_window:
        raise Http404

    has_next = len(page_window) > THREAD_FEED_PAGE_SIZE
    threads = page_window[:THREAD_FEED_PAGE_SIZE]
    reply_counts = {}
    if threads:
        reply_counts = dict(
            Reply.objects.filter(
                thread_id__in=[thread.pk for thread in threads],
                created_at__lte=snapshot,
            )
            .values("thread_id")
            .annotate(total=Count("pk"))
            .values_list("thread_id", "total")
        )
    # Only display-safe fields reach the template: no author, e-mail, or id.
    thread_items = [
        {
            "id": thread.pk,
            "title": thread.title,
            "body": thread.body,
            "created_at": thread.created_at,
            "reply_count": reply_counts.get(thread.pk, 0),
            "last_activity": thread.last_activity,
            "identity": identity,
        }
        for thread, identity in zip(threads, resolve_thread_identities(threads))
    ]
    pagination = {
        "number": page_number,
        "snapshot": snapshot_token,
        "has_other_pages": page_number > 1 or has_next,
        "has_previous": page_number > 1,
        "previous_url": (
            _feed_page_url(
                page_number - 1,
                snapshot_token,
                announcement_page=request.GET.get("announcement_page"),
                announcement_cursor=request.GET.get("announcement_cursor"),
            )
            if page_number > 1
            else ""
        ),
        "has_next": has_next,
        "next_url": (
            _feed_page_url(
                page_number + 1,
                snapshot_token,
                announcement_page=request.GET.get("announcement_page"),
                announcement_cursor=request.GET.get("announcement_cursor"),
            )
            if has_next
            else ""
        ),
    }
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
        request.GET.get("announcement_page", "1"),
        scope="subject:{}:{}".format(server.pk, channel.pk),
        cursor_value=request.GET.get("announcement_cursor"),
        page_param="announcement_page",
        cursor_param="announcement_cursor",
        preserved_params={
            "page": page_number,
            "snapshot": snapshot_token,
        },
    )
    announcement_pagination = {
        "number": announcement_page.number,
        "has_previous": announcement_page.has_previous(),
        "has_next": announcement_page.has_next(),
        "previous_url": announcement_page.previous_url,
        "next_url": announcement_page.next_url,
    }
    return render(
        request,
        "channels/subject.html",
        {
            "server": server,
            "channel": channel,
            "can_edit": can_view_server_member_list(request.user, server),
            "thread_items": thread_items,
            "pagination": pagination,
            "announcement_page": announcement_page,
            "announcement_pagination": announcement_pagination,
        },
    )


@never_cache
@verified_required
@require_http_methods(["GET", "POST"])
def create_subject_channel(request, server_id):
    """Allow an active President or Officer to create a subject channel."""
    server = get_object_or_404(
        Server,
        pk=server_id,
        is_active=True,
    )

    if not request.user.is_active or not can_view_server_member_list(
        request.user,
        server,
    ):
        raise Http404

    if request.method == "GET":
        form = SubjectChannelForm()
    else:
        form = SubjectChannelForm(request.POST)

        if form.is_valid():
            subject_code = form.cleaned_data["subject_code"]
            try:
                with transaction.atomic():
                    server = _lock_channel_management_access(
                        request.user,
                        server_id,
                    )
                    if Channel.objects.filter(
                        server=server,
                        slug=subject_code,
                    ).exists():
                        form.add_error(
                            "subject_code",
                            "A channel with this subject code already exists.",
                        )
                    else:
                        Channel.objects.create(
                            server=server,
                            name=form.cleaned_data["name"],
                            slug=subject_code,
                            subject_code=subject_code,
                            channel_type=ChannelType.SUBJECT,
                            professor_name=form.cleaned_data["professor_name"],
                            professor_email=form.cleaned_data["professor_email"],
                            office_hours=form.cleaned_data["office_hours"],
                        )
            except IntegrityError:
                form.add_error(
                    "subject_code",
                    "A channel with this subject code already exists.",
                )
            else:
                if not form.errors:
                    messages.success(
                        request,
                        "Subject channel created successfully.",
                    )
                    return redirect(
                        "channels:create_subject",
                        server_id=server.pk,
                    )

    return render(
        request,
        "channels/create_subject.html",
        {
            "server": server,
            "form": form,
        },
    )
@never_cache
@verified_required
@require_http_methods(["GET", "POST"])
def edit_subject_channel(request, server_id, channel_id):
    """Allow an active President or Officer to edit a subject channel."""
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

    if not request.user.is_active or not can_view_server_member_list(
        request.user,
        server,
    ):
        raise Http404

    initial_data = {
        "edit_version": channel.edit_version,
        "name": channel.name,
        "professor_name": channel.professor_name,
        "professor_email": channel.professor_email,
        "office_hours": channel.office_hours,
    }

    if request.method == "POST":
        form = SubjectChannelEditForm(request.POST)

        if form.is_valid():
            with transaction.atomic():
                server = _lock_channel_management_access(
                    request.user,
                    server_id,
                )
                channel = get_object_or_404(
                    Channel.objects.select_for_update(),
                    pk=channel_id,
                    server=server,
                    channel_type=ChannelType.SUBJECT,
                )

                if channel.edit_version != form.cleaned_data["edit_version"]:
                    form.add_error(
                        None,
                        "Another officer has updated this channel. "
                        "Reload this page before saving your changes.",
                    )
                else:
                    channel.name = form.cleaned_data["name"]
                    channel.professor_name = form.cleaned_data["professor_name"]
                    channel.professor_email = form.cleaned_data["professor_email"]
                    channel.office_hours = form.cleaned_data["office_hours"]
                    channel.edit_version += 1
                    channel.save(
                        update_fields=[
                            "name",
                            "professor_name",
                            "professor_email",
                            "office_hours",
                            "edit_version",
                        ]
                    )

                    messages.success(
                        request,
                        "Subject channel updated successfully.",
                    )
                    return redirect(
                        "channels:subject",
                        server_id=server.pk,
                        channel_id=channel.pk,
                    )

    else:
        form = SubjectChannelEditForm(initial=initial_data)

    return render(
        request,
        "channels/edit_subject.html",
        {
            "server": server,
            "channel": channel,
            "form": form,
        },
    )