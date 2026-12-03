from django.contrib.auth.decorators import login_required
from django.core.paginator import Paginator
from django.shortcuts import get_object_or_404, redirect
from django.template.response import TemplateResponse
from django.urls import reverse
from django.utils import timezone
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.http import require_GET, require_POST

from apps.notifications.models import Notification


@login_required
@require_GET
def history(request):
    notifications = Notification.objects.filter(recipient=request.user)
    page = Paginator(notifications, 20).get_page(request.GET.get("page"))
    return TemplateResponse(
        request,
        "notifications/history.html",
        {
            "notifications": page,
            "unread_count": notifications.filter(is_read=False).count(),
        },
    )


@login_required
@require_POST
def mark_read(request, notification_id):
    notification = get_object_or_404(
        Notification,
        pk=notification_id,
        recipient=request.user,
    )
    if not notification.is_read:
        notification.is_read = True
        notification.read_at = timezone.now()
        notification.save(update_fields=("is_read", "read_at"))

    target = notification.link or notification.get_absolute_url()
    if not url_has_allowed_host_and_scheme(
        target,
        allowed_hosts={request.get_host()},
        require_https=request.is_secure(),
    ):
        target = reverse("notifications:history")
    return redirect(target)
