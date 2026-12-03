from apps.notifications.models import Notification


def notification_context(request):
    if not getattr(request.user, "is_authenticated", False):
        return {"recent_notifications": [], "notification_unread_count": 0}

    notifications = Notification.objects.filter(recipient=request.user)
    return {
        "recent_notifications": list(notifications[:8]),
        "notification_unread_count": notifications.filter(is_read=False).count(),
    }
