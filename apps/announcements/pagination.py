"""Pagination helpers for announcement feeds."""

from django.core.paginator import EmptyPage, Paginator
from django.http import Http404


ANNOUNCEMENT_FEED_PAGE_SIZE = 20


def paginate_announcement_feed(queryset, page_value):
    """Return one valid announcement page or raise 404 for an invalid page."""
    if (
        not isinstance(page_value, str)
        or not page_value.isascii()
        or not page_value.isdigit()
    ):
        raise Http404

    try:
        page_number = int(page_value)
    except ValueError as exc:
        raise Http404 from exc
    if page_number < 1:
        raise Http404

    paginator = Paginator(queryset, ANNOUNCEMENT_FEED_PAGE_SIZE)
    try:
        return paginator.page(page_number)
    except EmptyPage as exc:
        raise Http404 from exc
