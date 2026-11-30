"""Views for class discussions."""

from django.core.exceptions import PermissionDenied
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods

from apps.accounts.decorators import verified_required
from apps.channels.models import Channel
from apps.discussions.anonymity.posting import publish_post
from apps.discussions.anonymity.service import resolve_identities
from apps.discussions.forms import (
    ReplyCreateForm,
    ReplyEditForm,
    ThreadCreateForm,
    ThreadEditForm,
)
from apps.discussions.models import Reply, Thread
from apps.servers.models import Server
from apps.servers.services.access import user_can_access_channel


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
            publish_post(
                Thread(
                    channel=channel,
                    title=form.cleaned_data["title"],
                    body=form.cleaned_data["body"],
                ),
                author=request.user,
                is_anonymous=form.is_anonymous_choice,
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

    replies = list(thread.replies.order_by("created_at", "pk"))
    identities = resolve_identities(thread, [thread, *replies])

    if request.method == "POST":
        form = ReplyCreateForm(request.POST)
        if form.is_valid():
            publish_post(
                Reply(thread=thread, body=form.cleaned_data["body"]),
                author=request.user,
                is_anonymous=form.is_anonymous_choice,
            )
            return redirect("discussions:thread_detail", thread_id=thread.pk)
    else:
        form = ReplyCreateForm()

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
            },
            "thread_identity": identities[0],
            "is_thread_author": thread.author_id == request.user.pk,
            "reply_items": [
                {
                    "id": reply.pk,
                    "body": reply.body,
                    "created_at": reply.created_at,
                    "is_edited": reply.is_edited,
                    "is_author": reply.author_id == request.user.pk,
                    "identity": identity,
                }
                for reply, identity in zip(replies, identities[1:])
            ],
            "reply_count": len(replies),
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
    if thread.author_id != request.user.pk:
        raise PermissionDenied
    if not request.user.is_active or not user_can_access_channel(
        request.user,
        thread.channel,
    ):
        raise Http404

    if request.method == "POST":
        form = ThreadEditForm(request.POST)
        if form.is_valid():
            thread.title = form.cleaned_data["title"]
            thread.body = form.cleaned_data["body"]
            thread.is_edited = True
            thread.save(update_fields=["title", "body", "is_edited", "updated_at"])
            return redirect("discussions:thread_detail", thread_id=thread.pk)
    else:
        form = ThreadEditForm(initial={"title": thread.title, "body": thread.body})

    return render(
        request,
        "discussions/edit_thread.html",
        {
            "thread": thread,
            "form": form,
        },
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
    if reply.author_id != request.user.pk:
        raise PermissionDenied
    if not request.user.is_active or not user_can_access_channel(
        request.user,
        reply.thread.channel,
    ):
        raise Http404

    if request.method == "POST":
        form = ReplyEditForm(request.POST)
        if form.is_valid():
            reply.body = form.cleaned_data["body"]
            reply.is_edited = True
            reply.save(update_fields=["body", "is_edited", "updated_at"])
            return redirect(
                "discussions:thread_detail",
                thread_id=reply.thread_id,
            )
    else:
        form = ReplyEditForm(initial={"body": reply.body})

    return render(
        request,
        "discussions/edit_reply.html",
        {
            "thread": reply.thread,
            "reply": reply,
            "form": form,
        },
    )
