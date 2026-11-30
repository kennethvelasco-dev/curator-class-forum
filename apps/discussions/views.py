"""Views for class discussions."""

from urllib.parse import urlencode

from django.core.exceptions import ValidationError
from django.core.paginator import Paginator
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods

from apps.accounts.decorators import verified_required
from apps.channels.models import Channel
from apps.discussions.anonymity.posting import publish_post
from apps.discussions.anonymity.service import (
    AliasAllocationError,
    resolve_identities,
)
from apps.discussions.forms import ReplyCreateForm, ThreadCreateForm
from apps.discussions.models import Reply, Thread
from apps.servers.models import Server
from apps.servers.services.access import user_can_access_channel

REPLY_PAGE_SIZE = 20


def _reply_page_url(thread_id, page_number):
    return "{}?{}".format(
        reverse("discussions:thread_detail", args=[thread_id]),
        urlencode({"replies_page": page_number}),
    )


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
            except ValidationError as exc:
                raise Http404 from exc
            except AliasAllocationError:
                form.add_error(
                    None,
                    "Anonymous aliases are unavailable for this thread. "
                    "Turn off anonymous posting and try again.",
                )
            else:
                reply_pages = Paginator(
                    thread.replies.order_by("created_at", "pk"),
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
        thread.replies.order_by("created_at", "pk"),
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
            },
            "thread_identity": identities[0],
            "reply_items": [
                {
                    "id": reply.pk,
                    "body": reply.body,
                    "created_at": reply.created_at,
                    "is_edited": reply.is_edited,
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
