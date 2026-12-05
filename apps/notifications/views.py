from django.core.paginator import Paginator
from django.http import Http404, JsonResponse
from django.contrib import messages
from django.shortcuts import redirect, render
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_POST

from apps.accounts.decorators import verified_required
from apps.notifications.models import Notification
from apps.notifications.services import (
    get_notification_center_data,
    get_notification_display_item,
    mark_notification_as_read,
)


@never_cache
@verified_required
def inbox(request):
    notifications = Notification.objects.filter(
        user_id=request.user.pk,
    ).select_related(
        "announcement__subject_channel__server",
        "reply__thread__channel__server",
        "thread__channel__server",
    )
    notification_page = Paginator(notifications, 25).get_page(
        request.GET.get("page")
    )
    notification_items = [
        get_notification_display_item(
            notification=notification,
            user=request.user,
        )
        for notification in notification_page
    ]
    return render(
        request,
        "notifications/inbox.html",
        {
            "notification_page": notification_page,
            "notification_items": notification_items,
        },
    )


@never_cache
@verified_required
@require_GET
def summary(request):
    data = get_notification_center_data(user=request.user)
    return JsonResponse(
        {
            "unread_count": data["unread_count"],
            "items": [
                {
                    "message": item["message"],
                    "target_available": item["target_url"] is not None,
                    "open_url": item["open_url"],
                    "mark_read_url": item["mark_read_url"],
                    "is_read": item["notification"].is_read,
                    "timestamp": item["timestamp"],
                    "timestamp_iso": item["timestamp_iso"],
                }
                for item in data["items"]
            ],
        }
    )


@never_cache
@verified_required
@require_POST
def mark_read(request, notification_id):
    try:
        mark_notification_as_read(
            user=request.user,
            notification_id=notification_id,
        )
    except Notification.DoesNotExist as error:
        raise Http404 from error
    return redirect("notifications:inbox")


@never_cache
@verified_required
@require_POST
def open_notification(request, notification_id):
    try:
        notification = Notification.objects.select_related(
            "announcement__subject_channel__server",
            "reply__thread__channel__server",
            "thread__channel__server",
        ).get(
            pk=notification_id,
            user_id=request.user.pk,
        )
    except Notification.DoesNotExist as error:
        raise Http404 from error

    target_url = get_notification_display_item(
        notification=notification,
        user=request.user,
    )["target_url"]
    if target_url is None:
        messages.info(
            request,
            "This notification's target is no longer available.",
        )
        return redirect("notifications:inbox")

    try:
        mark_notification_as_read(
            user=request.user,
            notification_id=notification_id,
        )
    except Notification.DoesNotExist as error:
        raise Http404 from error
    return redirect(target_url)
