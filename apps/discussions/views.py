"""Views for class discussions."""

from urllib.parse import urlencode

from django.contrib.auth import get_user_model
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.db.models import Q
from django.core.paginator import Paginator
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods

from apps.accounts.decorators import verified_required
from apps.channels.models import Channel, ChannelType
from apps.discussions.anonymity.posting import (
    ServerPublicationRaceError,
    publish_post,
)
from apps.discussions.anonymity.service import (
    AliasAllocationError,
    resolve_identities,
)
from apps.discussions.forms import (
    ReplyCreateForm,
    ReplyEditForm,
    ThreadCreateForm,
    ThreadEditForm,
)
from apps.discussions.models import ModerationStatus, Reply, Thread
from apps.servers.models import Membership, MembershipStatus, Server
from apps.servers.services.access import user_can_access_channel

REPLY_PAGE_SIZE = 20


def _reply_page_url(thread_id, page_number):
    return "{}?{}".format(
        reverse("discussions:thread_detail", args=[thread_id]),
        urlencode({"replies_page": page_number}),
    )


def _lock_edit_access(user, channel):
    server = Server.objects.select_for_update().filter(
        pk=channel.server_id,
        is_active=True,
    ).first()
    if server is None:
        raise Http404

    account = get_user_model()._default_manager.select_for_update().filter(
        pk=user.pk,
        is_active=True,
        is_email_verified=True,
    ).first()
    if account is None:
        raise Http404

    membership = Membership.objects.select_for_update().filter(
        user_id=user.pk,
        server_id=server.pk,
        status=MembershipStatus.ACTIVE,
    ).first()
    if membership is None or not user_can_access_channel(user, channel):
        raise Http404


@never_cache
@verified_required
@require_http_methods(["GET", "POST"])
def create_thread(request, server_id, channel_id):
    """Allow an authorized channel member to publish a new thread."""
    server = get_object_or_404(
        Server,
        pk=server_id,
        is_active=True,
    )

    channel = get_object_or_404(
        Channel,
        pk=channel_id,
        server=server,
    )

    if not request.user.is_active or not user_can_access_channel(
        request.user,
        channel,
    ):
        raise Http404
    if request.method == "POST":
        form = ThreadCreateForm(request.POST)

        if form.is_valid():
            try:
                publish_post(
                    Thread(
                        channel=channel,
                        title=form.cleaned_data["title"],
                        body=form.cleaned_data["body"],
                    ),
                    author=request.user,
                    is_anonymous=form.is_anonymous_choice,
                )
            except ServerPublicationRaceError:
                raise Http404

            if channel.channel_type == ChannelType.FORUM:
                return redirect(
                    "channels:forum",
                    server_id=server.pk,
                    channel_id=channel.pk,
                )
            return redirect(
                "channels:subject",
                server_id=server.pk,
                channel_id=channel.pk,
            )
    else:
        form = ThreadCreateForm()

    return render(
        request,
        "discussions/create_thread.html",
        {
            "server": server,
            "channel": channel,
            "form": form,
        },
    )


@never_cache
@verified_required
@require_http_methods(["GET", "POST"])
def thread_detail(request, thread_id):
    """Display a thread and accept single-level replies from channel members."""
    thread = get_object_or_404(
        Thread.objects.select_related("channel", "channel__server"),
        pk=thread_id,
    )
    channel = thread.channel
    server = channel.server
    if not request.user.is_active or not user_can_access_channel(
        request.user,
        channel,
    ):
        raise Http404
    is_thread_author = thread.author_id == request.user.pk
    if (
        thread.moderation_status != ModerationStatus.VISIBLE
        and not is_thread_author
    ):
        raise Http404
    if (
        request.method == "POST"
        and thread.moderation_status != ModerationStatus.VISIBLE
    ):
        raise Http404

    if request.method == "POST":
        form = ReplyCreateForm(request.POST)
        if form.is_valid():
            try:
                publish_post(
                    Reply(thread=thread, body=form.cleaned_data["body"]),
                    author=request.user,
                    is_anonymous=form.is_anonymous_choice,
                    submission_key=form.cleaned_data["submission_key"],
                )
            except ServerPublicationRaceError:
                raise Http404
            except AliasAllocationError:
                form.add_error(
                    None,
                    "Anonymous aliases are unavailable for this thread. "
                    "Turn off anonymous posting and try again.",
                )
            else:
                reply_pages = Paginator(
                    thread.replies.filter(
                        Q(moderation_status=ModerationStatus.VISIBLE)
                        | Q(author_id=request.user.pk)
                    ).order_by("created_at", "pk"),
                    REPLY_PAGE_SIZE,
                )
                if reply_pages.num_pages == 1:
                    return redirect(
                        "discussions:thread_detail",
                        thread_id=thread.pk,
                    )
                return redirect(
                    _reply_page_url(thread.pk, reply_pages.num_pages)
                )
    else:
        form = ReplyCreateForm()

    reply_pages = Paginator(
        thread.replies.filter(
            Q(moderation_status=ModerationStatus.VISIBLE)
            | Q(author_id=request.user.pk)
        ).order_by("created_at", "pk"),
        REPLY_PAGE_SIZE,
    )
    reply_page = reply_pages.get_page(request.GET.get("replies_page"))
    replies = list(reply_page.object_list)
    identities = resolve_identities(thread, [thread, *replies])

    return render(
        request,
        "discussions/thread_detail.html",
        {
            "server": server,
            "channel": channel,
            "thread": {
                "id": thread.pk,
                "title": thread.title,
                "body": thread.body,
                "created_at": thread.created_at,
                "is_edited": thread.is_edited,
                "moderation_status": thread.moderation_status,
                "moderation_reason": (
                    thread.moderation_reason if is_thread_author else ""
                ),
            },
            "thread_identity": identities[0],
            "is_thread_author": is_thread_author,
            "thread_is_moderated": (
                thread.moderation_status != ModerationStatus.VISIBLE
            ),
            "reply_items": [
                {
                    "id": reply.pk,
                    "body": reply.body,
                    "created_at": reply.created_at,
                    "is_edited": reply.is_edited,
                    "is_author": reply.author_id == request.user.pk,
                    "moderation_status": reply.moderation_status,
                    "moderation_reason": (
                        reply.moderation_reason
                        if reply.author_id == request.user.pk
                        else ""
                    ),
                    "identity": identity,
                }
                for reply, identity in zip(replies, identities[1:])
            ],
            "reply_count": reply_pages.count,
            "reply_pagination": {
                "number": reply_page.number,
                "num_pages": reply_pages.num_pages,
                "has_other_pages": reply_pages.num_pages > 1,
                "has_previous": reply_page.has_previous(),
                "previous_url": (
                    _reply_page_url(thread.pk, reply_page.previous_page_number())
                    if reply_page.has_previous()
                    else ""
                ),
                "has_next": reply_page.has_next(),
                "next_url": (
                    _reply_page_url(thread.pk, reply_page.next_page_number())
                    if reply_page.has_next()
                    else ""
                ),
            },
            "form": form,
        },
    )


@never_cache
@verified_required
@require_http_methods(["GET", "POST"])
def edit_thread(request, thread_id):
    """Allow only the original author to edit a thread."""
    thread = get_object_or_404(
        Thread.objects.select_related("channel", "channel__server"),
        pk=thread_id,
    )
    if not request.user.is_active or not user_can_access_channel(
        request.user,
        thread.channel,
    ):
        raise Http404
    if thread.author_id != request.user.pk:
        raise PermissionDenied

    response_status = 200
    if request.method == "POST":
        form = ThreadEditForm(request.POST)
        if form.is_valid():
            with transaction.atomic():
                _lock_edit_access(request.user, thread.channel)
                thread = get_object_or_404(
                    Thread.objects.select_for_update().select_related(
                        "channel",
                        "channel__server",
                    ),
                    pk=thread_id,
                )
                if not user_can_access_channel(
                    request.user,
                    thread.channel,
                ):
                    raise Http404
                if thread.author_id != request.user.pk:
                    raise PermissionDenied
                if form.cleaned_data["revision"] != thread.updated_at:
                    form.add_error(
                        None,
                        "This thread changed after the form was opened. "
                        "Reload it before trying again.",
                    )
                    response_status = 409
                else:
                    thread.title = form.cleaned_data["title"]
                    thread.body = form.cleaned_data["body"]
                    thread.is_edited = True
                    thread.save(
                        update_fields=[
                            "title",
                            "body",
                            "is_edited",
                            "updated_at",
                        ]
                    )
                    return redirect(
                        "discussions:thread_detail",
                        thread_id=thread.pk,
                    )
    else:
        form = ThreadEditForm(
            initial={
                "title": thread.title,
                "body": thread.body,
                "revision": thread.updated_at,
            }
        )

    return render(
        request,
        "discussions/edit_thread.html",
        {
            "thread": thread,
            "form": form,
        },
        status=response_status,
    )


@never_cache
@verified_required
@require_http_methods(["GET", "POST"])
def edit_reply(request, reply_id):
    """Allow only the original author to edit a reply."""
    reply = get_object_or_404(
        Reply.objects.select_related(
            "thread",
            "thread__channel",
            "thread__channel__server",
        ),
        pk=reply_id,
    )
    if not request.user.is_active or not user_can_access_channel(
        request.user,
        reply.thread.channel,
    ):
        raise Http404
    if reply.author_id != request.user.pk:
        raise PermissionDenied

    response_status = 200
    if request.method == "POST":
        form = ReplyEditForm(request.POST)
        if form.is_valid():
            with transaction.atomic():
                _lock_edit_access(request.user, reply.thread.channel)
                reply = get_object_or_404(
                    Reply.objects.select_for_update().select_related(
                        "thread",
                        "thread__channel",
                        "thread__channel__server",
                    ),
                    pk=reply_id,
                )
                if not user_can_access_channel(
                    request.user,
                    reply.thread.channel,
                ):
                    raise Http404
                if reply.author_id != request.user.pk:
                    raise PermissionDenied
                if form.cleaned_data["revision"] != reply.updated_at:
                    form.add_error(
                        None,
                        "This reply changed after the form was opened. "
                        "Reload it before trying again.",
                    )
                    response_status = 409
                else:
                    reply.body = form.cleaned_data["body"]
                    reply.is_edited = True
                    reply.save(
                        update_fields=["body", "is_edited", "updated_at"]
                    )
                    return redirect(
                        "discussions:thread_detail",
                        thread_id=reply.thread_id,
                    )
    else:
        form = ReplyEditForm(
            initial={"body": reply.body, "revision": reply.updated_at}
        )

    return render(
        request,
        "discussions/edit_reply.html",
        {
            "thread": reply.thread,
            "reply": reply,
            "form": form,
        },
        status=response_status,
    )
