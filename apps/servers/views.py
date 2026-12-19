"""Views for class servers."""

import logging

from django.conf import settings
from django.contrib import messages
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import DatabaseError
from django.http import FileResponse, Http404, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.cache import never_cache
from django.views.decorators.http import (
    require_GET,
    require_http_methods,
    require_POST,
)

from apps.accounts.decorators import admin_required, verified_required
from apps.announcements.models import Announcement
from apps.channels.models import ChannelType
from apps.servers.context import set_active_server
from apps.servers.services.access import get_accessible_channels_for_user
from apps.servers.forms import (
    JoinRequestDecisionForm,
    JoinRequestForm,
    MembershipRoleChangeForm,
    PresidentTransferForm,
    ServerRequestDecisionForm,
    ServerRequestForm,
    ServerSwitchForm,
)
from apps.servers.models import (
    JoinRequest,
    Membership,
    MembershipRole,
    MembershipStatus,
    RequestStatus,
    SERVER_REQUEST_PENDING_MESSAGE,
    Server,
    ServerRequest,
)
from apps.servers.permissions import (
    can_view_server_member_list,
    is_active_president_of_server,
)
from apps.servers.services.server_deletion import delete_server
from apps.servers.services.server_requests import (
    create_join_request,
    create_server_request,
    decide_join_request,
    decide_server_request,
)
from apps.servers.services.roles import change_member_role
from apps.servers.services.transfer import transfer_presidency
from apps.servers.storage import (
    delete_cor,
    get_cor_storage,
    read_cor_to_spool,
    save_cor,
)


logger = logging.getLogger(__name__)


def _render_server_request(request, form, *, status=200):
    """Render the server-request form with the supplied validation state."""
    return render(
        request,
        "servers/server_request_form.html",
        {"form": form},
        status=status,
    )


def _render_join_request(request, form, *, status=200):
    """Render the join-request form with the supplied validation state."""
    return render(
        request,
        "servers/join_request_form.html",
        {"form": form},
        status=status,
    )


def _delete_failed_submission_upload(storage, file_name):
    """Retry deletion once for the exact upload left by a failed submission."""
    for attempt in range(2):
        try:
            delete_cor(file_name, storage=storage)
            return True
        except Exception as error:
            if attempt == 1:
                logger.error(
                    "CoR cleanup after failed request submission "
                    "failed after retry (exception type %s).",
                    type(error).__name__,
                )
    return False


def _serve_buffered_cor_response(
    cor_ref,
    *,
    filename,
    inline,
    log_context,
):
    """Buffer the private CoR object before starting the HTTP response."""
    try:
        spool = read_cor_to_spool(cor_ref)
    except FileNotFoundError:
        raise Http404 from None
    except Exception as error:
        logger.error(
            "Private %s CoR access failed (exception type %s).",
            log_context,
            type(error).__name__,
        )
        return HttpResponse(
            "We could not retrieve this document. Please try again later.",
            status=503,
        )

    try:
        if inline:
            response = FileResponse(spool, content_type="application/pdf")
            response["Content-Disposition"] = f'inline; filename="{filename}"'
            response["Cache-Control"] = "private, no-store"
            return response
        return FileResponse(
            spool,
            as_attachment=True,
            filename=filename,
            content_type="application/pdf",
            headers={
                "Cache-Control": "private, no-store",
            },
        )
    except Exception as error:
        spool.close()
        logger.error(
            "Private %s CoR response creation failed (exception type %s).",
            log_context,
            type(error).__name__,
        )
        return HttpResponse(
            "We could not retrieve this document. Please try again later.",
            status=503,
        )


@verified_required
@require_http_methods(["GET", "POST"])
def server_request(request):
    """Accept a verified student's private CoR-backed server request."""
    if request.method == "GET":
        return _render_server_request(request, ServerRequestForm())

    if not getattr(settings, "PRIVATE_COR_UPLOADS_ENABLED", True):
        messages.error(
            request,
            "CoR uploads are temporarily disabled",
        )
        form = ServerRequestForm()
        return _render_server_request(request, form, status=503)

    form = ServerRequestForm(request.POST, request.FILES)
    if not form.is_valid():
        return _render_server_request(request, form)

    if ServerRequest.objects.filter(
        requester=request.user,
        status=RequestStatus.PENDING,
    ).exists():
        form.add_error(None, SERVER_REQUEST_PENDING_MESSAGE)
        return _render_server_request(request, form)

    uploaded_file = form.cleaned_data["cor_file"]
    try:
        storage = get_cor_storage()
        stored_file = save_cor(uploaded_file, storage=storage)
    except Exception as error:
        logger.error(
            "Private CoR storage failed during server-request submission "
            "(exception type %s).",
            type(error).__name__,
        )
        form.add_error(
            "cor_file",
            "We could not securely store your document. Please try again.",
        )
        return _render_server_request(request, form, status=503)

    try:
        create_server_request(
            requester=request.user,
            proposed_name=form.cleaned_data["proposed_name"],
            proposed_section=form.cleaned_data["proposed_section"],
            cor_file=stored_file,
        )
    except ValidationError as error:
        _delete_failed_submission_upload(storage, stored_file)
        form.add_error(None, error.messages)
        return _render_server_request(request, form)
    except DatabaseError as error:
        _delete_failed_submission_upload(storage, stored_file)
        logger.error(
            "Server-request persistence failed (exception type %s).",
            type(error).__name__,
        )
        form.add_error(
            None,
            "We could not submit your request. Please try again.",
        )
        return _render_server_request(request, form, status=503)
    except Exception as error:
        _delete_failed_submission_upload(storage, stored_file)
        logger.error(
            "Server-request submission failed (exception type %s).",
            type(error).__name__,
        )
        form.add_error(
            None,
            "We could not submit your request. Please try again.",
        )
        return _render_server_request(request, form, status=503)

    messages.success(
        request,
        "Your server request was submitted and is pending Admin review.",
    )
    return redirect("servers:server_request")


@verified_required
@require_http_methods(["GET", "POST"])
def join_request(request):
    """Accept a verified student's private CoR-backed join request."""
    if request.method == "GET":
        return _render_join_request(request, JoinRequestForm(request=request))

    if not getattr(settings, "PRIVATE_COR_UPLOADS_ENABLED", True):
        messages.error(
            request,
            "CoR uploads are temporarily disabled",
        )
        form = JoinRequestForm(request=request)
        return _render_join_request(request, form, status=503)

    form = JoinRequestForm(request.POST, request.FILES, request=request)
    if not form.is_valid():
        return _render_join_request(request, form)

    server = form.cleaned_data["server"]
    if Membership.objects.filter(
        user=request.user,
        server=server,
        status=MembershipStatus.ACTIVE,
    ).exists():
        form.add_error("server", "You already belong to this server.")
        return _render_join_request(request, form)

    if JoinRequest.objects.filter(
        user=request.user,
        server=server,
        status=RequestStatus.PENDING,
    ).exists():
        form.add_error("server", "You already have a pending join request for this server.")
        return _render_join_request(request, form)

    uploaded_file = form.cleaned_data["cor_file"]
    try:
        storage = get_cor_storage()
        stored_file = save_cor(uploaded_file, storage=storage)
    except Exception as error:
        logger.error(
            "Private CoR storage failed during join-request submission "
            "(exception type %s).",
            type(error).__name__,
        )
        form.add_error(
            "cor_file",
            "We could not securely store your document. Please try again.",
        )
        return _render_join_request(request, form, status=503)

    try:
        create_join_request(
            user=request.user,
            server=server,
            student_number=form.cleaned_data["student_number"],
            subjects=form.cleaned_data["subject_entries"],
            cor_file=stored_file,
        )
    except ValidationError as error:
        _delete_failed_submission_upload(storage, stored_file)
        form.add_error(None, error.messages)
        return _render_join_request(request, form)
    except DatabaseError as error:
        _delete_failed_submission_upload(storage, stored_file)
        logger.error(
            "Join-request persistence failed (exception type %s).",
            type(error).__name__,
        )
        form.add_error(
            None,
            "We could not submit your request. Please try again.",
        )
        return _render_join_request(request, form, status=503)
    except Exception as error:
        _delete_failed_submission_upload(storage, stored_file)
        logger.error(
            "Join-request submission failed (exception type %s).",
            type(error).__name__,
        )
        form.add_error(
            None,
            "We could not submit your request. Please try again.",
        )
        return _render_join_request(request, form, status=503)

    messages.success(
        request,
        "Your join request has been submitted successfully and is pending President review.",
    )
    return redirect("servers:join_request")


@never_cache
@verified_required
@require_http_methods(["GET"])
def join_request_queue(request):
    """Show the pending join requests for the acting President's server(s)."""
    president_memberships = Membership.objects.filter(
        user=request.user,
        role=MembershipRole.PRESIDENT,
        status=MembershipStatus.ACTIVE,
    ).select_related("server")
    if not president_memberships.exists():
        return render(
            request,
            "servers/join_request_queue.html",
            {"review_items": []},
            status=403,
        )

    server_ids = [membership.server_id for membership in president_memberships]
    pending_requests = list(
        JoinRequest.objects.filter(
            server_id__in=server_ids,
            status=RequestStatus.PENDING,
        )
        .select_related("user", "server")
        .order_by("created_at", "pk")
    )
    return render(
        request,
        "servers/join_request_queue.html",
        {"review_items": pending_requests},
    )


@never_cache
@verified_required
@require_POST
def decide_join_request_view(request, request_id):
    """Record a pending join-request decision from the active President."""
    form = JoinRequestDecisionForm(request.POST)
    if not form.is_valid():
        messages.error(
            request,
            "; ".join(error for errors in form.errors.values() for error in errors),
        )
        return redirect("servers:join_request_queue")

    try:
        decided_request = decide_join_request(
            request_id=request_id,
            reviewer=request.user,
            decision=form.cleaned_data["decision"],
            decision_reason=form.cleaned_data["decision_reason"],
            membership_role=form.cleaned_data.get("membership_role"),
        )
    except JoinRequest.DoesNotExist:
        raise Http404 from None
    except ValidationError as error:
        messages.error(request, "; ".join(error.messages))
        return redirect("servers:join_request_queue")
    except DatabaseError as error:
        logger.error(
            "Join-request decision failed (exception type %s).",
            type(error).__name__,
        )
        messages.error(
            request,
            "We could not record this decision. Please try again.",
        )
        return redirect("servers:join_request_queue")

    if decided_request.status == RequestStatus.APPROVED:
        messages.success(request, "The join request was approved.")
    else:
        messages.success(request, "The join request was rejected.")
    return redirect("servers:join_request_queue")


@require_http_methods(["GET"])
def join_request_cor(request, request_id):
    """Serve a pending join request's CoR to its verified active President."""
    if not request.user.is_authenticated:
        return HttpResponse(status=403)
    if not request.user.is_email_verified:
        return HttpResponse(status=403)
    request_obj = get_object_or_404(
        JoinRequest,
        pk=request_id,
        status=RequestStatus.PENDING,
    )
    if not is_active_president_of_server(request.user, request_obj.server):
        raise Http404
    if not request_obj.cor_file:
        raise Http404

    return _serve_buffered_cor_response(
        request_obj.cor_file,
        filename="join-request-cor.pdf",
        inline=False,
        log_context="join-request",
    )


def _render_admin_server_request_queue(
    request,
    *,
    form=None,
    decision_request_id=None,
    status=200,
):
    server_requests = list(
        ServerRequest.objects.filter(status=RequestStatus.PENDING)
        .select_related("requester")
        .order_by("created_at", "pk")
    )
    review_items = [
        {
            "server_request": server_request,
            "form": (
                form
                if server_request.pk == decision_request_id and form is not None
                else ServerRequestDecisionForm(
                    prefix=f"request-{server_request.pk}"
                )
            ),
        }
        for server_request in server_requests
    ]
    return render(
        request,
        "servers/admin_server_request_queue.html",
        {
            "review_items": review_items,
        },
        status=status,
    )


@never_cache
@admin_required
@require_http_methods(["GET"])
def admin_server_request_queue(request):
    """Show pending server requests to active platform staff."""
    return _render_admin_server_request_queue(request)


@never_cache
@admin_required
@require_POST
def decide_server_request_view(request, request_id):
    """Record an Admin decision for a pending server request."""
    form = ServerRequestDecisionForm(
        request.POST,
        prefix=f"request-{request_id}",
    )
    if not form.is_valid():
        return _render_admin_server_request_queue(
            request,
            form=form,
            decision_request_id=request_id,
            status=400,
        )

    try:
        decided_request = decide_server_request(
            request_id=request_id,
            reviewer=request.user,
            decision=form.cleaned_data["decision"],
            decision_reason=form.cleaned_data["decision_reason"],
        )
    except ServerRequest.DoesNotExist:
        raise Http404 from None
    except ValidationError as error:
        messages.error(request, "; ".join(error.messages))
        return redirect("servers:admin_server_request_queue")
    except DatabaseError as error:
        logger.error(
            "Server-request decision failed "
            "(exception type %s).",
            type(error).__name__,
        )
        messages.error(
            request,
            "We could not record this decision. Please try again.",
        )
        return redirect("servers:admin_server_request_queue")

    if decided_request.status == RequestStatus.APPROVED:
        messages.success(
            request,
            "The server request was approved and the class server was created.",
        )
    else:
        messages.success(request, "The server request was rejected.")
    return redirect("servers:admin_server_request_queue")


@require_http_methods(["GET"])
def server_request_cor(request, request_id):
    """Serve a pending request's CoR only to verified platform staff."""
    if not request.user.is_authenticated:
        return HttpResponse(status=403)
    if not request.user.is_email_verified:
        return HttpResponse(status=403)
    if not (request.user.is_active and request.user.is_staff):
        return HttpResponse(status=403)
    request_obj = get_object_or_404(
        ServerRequest,
        pk=request_id,
        status=RequestStatus.PENDING,
    )
    if not request_obj.cor_file:
        raise Http404

    return _serve_buffered_cor_response(
        request_obj.cor_file,
        filename="server-request-cor.pdf",
        inline=True,
        log_context="server-request",
    )


@verified_required
@require_POST
def switch_server(request):
    """Switch the user's active server context after membership validation."""
    form = ServerSwitchForm(request.POST)
    if not form.is_valid():
        messages.error(request, "Select a valid server.")
        return redirect("accounts:dashboard")

    if set_active_server(request, form.cleaned_data["server_id"]):
        messages.success(request, "Server context updated.")
        return redirect("servers:server_home", server_id=form.cleaned_data["server_id"])
    else:
        messages.error(
            request,
            "You do not have an active membership in that server.",
        )
    return redirect("accounts:dashboard")


@never_cache
@verified_required
@require_GET
def server_home(request, server_id):
    """Display the dedicated space for one class server."""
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
        raise Http404

    server = membership.server
    set_active_server(request, server.pk)
    channels = get_accessible_channels_for_user(request.user, server)
    accessible_subjects = channels.filter(channel_type=ChannelType.SUBJECT)
    workspace_announcements = (
        Announcement.objects.filter(
            subject_channel__in=accessible_subjects,
            subject_channel__server=server,
        )
        .select_related("author", "subject_channel")
        .order_by("-created_at", "-pk")[:6]
    )
    is_president = membership.role == MembershipRole.PRESIDENT
    is_officer = membership.role == MembershipRole.OFFICER
    can_manage_channels = is_president or is_officer
    can_manage_members = is_president

    return render(
        request,
        "servers/server_home.html",
        {
            "server": server,
            "membership": membership,
            "channels": channels,
            "subject_channels": channels.filter(
                channel_type="subject"
            ).order_by("name"),
            "is_president": is_president,
            "is_officer": is_officer,
            "can_manage_channels": can_manage_channels,
            "can_manage_members": can_manage_members,
            "workspace_announcements": workspace_announcements,
        },
    )


@never_cache
@verified_required
@require_GET
def server_member_list(request, server_id):
    """Show active server members to its active President or Officers."""
    server = get_object_or_404(Server, pk=server_id, is_active=True)
    if not request.user.is_active or not can_view_server_member_list(
        request.user,
        server,
    ):
        raise Http404

    memberships = (
        Membership.objects.filter(
            server=server,
            status=MembershipStatus.ACTIVE,
        )
        .select_related("user")
        .order_by("user__full_name", "pk")
    )
    can_manage_roles = is_active_president_of_server(request.user, server)
    member_rows = [
        {
            "membership": membership,
            "role_form": MembershipRoleChangeForm(
                initial={
                    "new_role": membership.role,
                    "expected_role": membership.role,
                }
            ),
            "can_change_role": (
                can_manage_roles
                and membership.user_id != request.user.pk
                and membership.role
                in (MembershipRole.STUDENT, MembershipRole.OFFICER)
                and membership.user.is_active
                and membership.user.is_email_verified
            ),
        }
        for membership in memberships
    ]
    return render(
        request,
        "servers/member_list.html",
        {
            "server": server,
            "member_rows": member_rows,
        },
    )


@never_cache
@verified_required
@require_POST
def change_member_role_view(request, server_id, membership_id):
    """Change one member's role after server-scoped President authorization."""
    server = get_object_or_404(Server, pk=server_id, is_active=True)
    if (
        not request.user.is_active
        or not is_active_president_of_server(request.user, server)
    ):
        raise Http404

    form = MembershipRoleChangeForm(request.POST)
    if not form.is_valid():
        return render(
            request,
            "servers/member_role_change_error.html",
            {"server": server, "form": form},
            status=400,
        )
    expected_role = form.cleaned_data.get("expected_role") or None
    try:
        _, changed = change_member_role(
            server=server,
            acting_user=request.user,
            target_membership_id=membership_id,
            new_role=form.cleaned_data["new_role"],
            expected_role=expected_role,
        )
    except ValidationError as error:
        if hasattr(error, "message_dict"):
            for field, errors in error.message_dict.items():
                if field in form.fields:
                    for message in errors:
                        form.add_error(field, message)
                else:
                    form.add_error(None, errors)
        else:
            form.add_error(None, error.messages)
        return render(
            request,
            "servers/member_role_change_error.html",
            {"server": server, "form": form},
            status=400,
        )
    except DatabaseError as error:
        logger.error(
            "Member role change failed (exception type %s).",
            type(error).__name__,
        )
        form.add_error(
            None,
            "We could not update this member's role. Please try again.",
        )
        return render(
            request,
            "servers/member_role_change_error.html",
            {"server": server, "form": form},
            status=503,
        )

    if changed:
        messages.success(request, "The member's role was updated.")
    else:
        messages.info(request, "The member already has that role.")
    return redirect("servers:server_member_list", server_id=server.pk)


@never_cache
@verified_required
@require_http_methods(["GET", "POST"])
def transfer_presidency_view(request, server_id):
    """Allow the active President to transfer title to another active member."""
    server = get_object_or_404(Server, pk=server_id, is_active=True)
    if not is_active_president_of_server(request.user, server):
        raise Http404

    eligible = (
        Membership.objects.filter(
            server=server,
            status=MembershipStatus.ACTIVE,
            user__is_email_verified=True,
            user__is_active=True,
        )
        .exclude(user=request.user)
        .select_related("user")
        .order_by("user__full_name", "pk")
    )

    if request.method == "GET":
        form = PresidentTransferForm()
        return render(
            request,
            "servers/transfer_presidency.html",
            {
                "server": server,
                "form": form,
                "eligible_members": eligible,
            },
        )

    form = PresidentTransferForm(request.POST)
    if not form.is_valid():
        return render(
            request,
            "servers/transfer_presidency.html",
            {
                "server": server,
                "form": form,
                "eligible_members": eligible,
            },
            status=400,
        )

    try:
        transfer_presidency(
            server=server,
            acting_user=request.user,
            target_membership_id=form.cleaned_data["target_membership_id"],
            password=form.cleaned_data["password"],
        )
    except ValidationError as error:
        messages.error(request, "; ".join(error.messages))
        return render(
            request,
            "servers/transfer_presidency.html",
            {
                "server": server,
                "form": form,
                "eligible_members": eligible,
            },
            status=400,
        )
    except DatabaseError as error:
        logger.error(
            "President transfer failed (exception type %s).",
            type(error).__name__,
        )
        messages.error(
            request,
            "We could not complete the transfer. Please try again.",
        )
        return redirect("accounts:dashboard")

    messages.success(
        request,
        "President title transferred successfully. You are now a student in this server.",
    )
    return redirect("accounts:dashboard")


@never_cache
@admin_required
@require_http_methods(["GET", "POST"])
def admin_delete_server(request, server_id):
    """Platform Admin view to logically delete a server.

    GET shows a confirmation page. POST removes the server from active use,
    revokes active memberships, and preserves historical content and audit logs.
    """
    server = get_object_or_404(Server, pk=server_id)

    if request.method == "POST":
        reason = request.POST.get("reason", "").strip()
        if not reason:
            return render(
                request,
                "servers/admin_delete_server.html",
                {
                    "server": server,
                    "error": "A reason is required to delete a server.",
                },
                status=400,
            )

        try:
            delete_server(
                server_id=server.pk,
                actor=request.user,
                reason=reason,
            )
        except ValidationError as exc:
            return render(
                request,
                "servers/admin_delete_server.html",
                {
                    "server": server,
                    "error": str(exc),
                },
                status=400,
            )
        except PermissionDenied as exc:
            return render(
                request,
                "servers/admin_delete_server.html",
                {
                    "server": server,
                    "error": str(exc),
                },
                status=403,
            )

        from django.contrib import messages

        messages.success(request, f"Server '{server.name}' was deleted.")
        return redirect("servers:admin_server_request_queue")

    return render(
        request,
        "servers/admin_delete_server.html",
        {"server": server},
    )
