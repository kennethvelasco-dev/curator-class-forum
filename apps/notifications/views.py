from django.core.paginator import Paginator
from django.http import Http404
from django.shortcuts import redirect, render
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_POST

from apps.accounts.decorators import verified_required
from apps.notifications.models import Notification
from apps.notifications.services import mark_notification_as_read


@never_cache
@verified_required
def inbox(request):
    notifications = Notification.objects.filter(user_id=request.user.pk)
    notification_page = Paginator(notifications, 25).get_page(
        request.GET.get("page")
    )
    return render(
        request,
        "notifications/inbox.html",
        {"notification_page": notification_page},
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
