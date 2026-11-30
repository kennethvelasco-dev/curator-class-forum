
"""Views for class announcements."""

from django.contrib import messages
from django.core.exceptions import ValidationError
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods

from apps.accounts.decorators import verified_required
from apps.announcements.forms import AnnouncementForm
from apps.servers.models import Server
from apps.servers.permissions import can_view_server_member_list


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

    if (
        not request.user.is_active
        or not can_view_server_member_list(request.user, server)
    ):
        from django.http import Http404
        raise Http404

    if request.method == "POST":
        form = AnnouncementForm(request.POST, server=server)

        if form.is_valid():
            announcement = form.save(commit=False)
            announcement.server = server
            announcement.author = request.user

            try:
                announcement.full_clean()
                announcement.save()
            except ValidationError as exc:
                for field, errors in exc.message_dict.items():
                    if field in form.fields:
                        for error in errors:
                            form.add_error(field, error)
                    else:
                        for error in errors:
                            form.add_error(None, error)
            else:
                messages.success(
                    request,
                    "Announcement published successfully.",
                )
                return redirect(
                    "announcements:create",
                    server_id=server.pk,
                )
    else:
        form = AnnouncementForm(server=server)

    return render(
        request,
        "announcements/create.html",
        {
            "server": server,
            "form": form,
        },
    )
