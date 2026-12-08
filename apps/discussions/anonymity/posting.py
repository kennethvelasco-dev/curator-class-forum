"""Single save path for posts that may be anonymous (Issue #36).

Thread and reply views call ``publish_post`` so the contract is the same in
both workflows: set the author from the request, take the anonymity choice from
the validated form, save, and allocate the alias, all in one transaction. If
the save or the allocation fails nothing is kept, so no orphaned alias remains.

The active-server check is enforced at the write boundary under a Server row
lock so concurrent logical deletion cannot race past a stale view-level check.
"""

from django.core.exceptions import ValidationError
from django.db import transaction

from apps.discussions.anonymity.service import ensure_alias_for_post
from apps.discussions.models import Reply, Thread
from apps.notifications.services import notify_reply_created
from apps.servers.models import Server


class ServerPublicationRaceError(ValidationError):
    """Raised when a publication races with server logical deletion.

    This is a distinct error from ordinary validation failures so views can
    return 404 for the race condition while preserving other validation handling.
    """

    def __init__(self):
        super().__init__(
            {"server": "This server is no longer active; content cannot be published."}
        )


def publish_post(post, *, author, is_anonymous, submission_key=None):
    """Save a Thread or Reply authored by ``author`` and return it.

    ``author`` must be the authenticated request user and ``is_anonymous`` the
    validated checkbox value; neither may come from client-supplied identity
    data.
    """
    with transaction.atomic():
        if isinstance(post, Reply):
            candidate_thread = Thread.objects.select_related("channel").get(
                pk=post.thread_id
            )
            server_id = candidate_thread.channel.server_id
        else:
            server_id = post.channel.server_id

        server = Server.objects.select_for_update().get(pk=server_id)

        if isinstance(post, Reply):
            post.thread = (
                Thread.objects.select_for_update(of=("self",))
                .select_related("channel")
                .get(pk=post.thread_id)
            )
            if post.thread.channel.server_id != server.pk:
                raise ServerPublicationRaceError()
            if submission_key is not None:
                existing = Reply.objects.filter(
                    thread_id=post.thread_id,
                    author=author,
                    submission_key=submission_key,
                ).first()
                if existing is not None:
                    return existing
                post.submission_key = submission_key

        if not server.is_active:
            raise ServerPublicationRaceError()

        post.author = author
        post.is_anonymous = bool(is_anonymous)
        post.save()
        ensure_alias_for_post(post)
        if isinstance(post, Reply):
            notify_reply_created(post)
    return post
