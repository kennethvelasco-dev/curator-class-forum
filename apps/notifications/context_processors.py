from apps.notifications.services import get_notification_center_data


def notification_center(request):
    return {
        "notification_center": get_notification_center_data(
            user=request.user,
        ),
    }
