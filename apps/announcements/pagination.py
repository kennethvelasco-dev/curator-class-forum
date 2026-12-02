"""Cursor pagination helpers for announcement feeds."""

from urllib.parse import urlencode

from django.core import signing
from django.core.paginator import EmptyPage, Page, Paginator
from django.db.models import Q
from django.http import Http404
from django.utils.dateparse import parse_datetime
from django.utils.timezone import is_naive


ANNOUNCEMENT_FEED_PAGE_SIZE = 20
ANNOUNCEMENT_CURSOR_SALT = "announcements.feed.cursor"
ANNOUNCEMENT_CURSOR_MAX_AGE = 24 * 60 * 60


class AnnouncementFeedPage(Page):
    def __init__(
        self,
        object_list,
        number,
        paginator,
        *,
        has_previous,
        has_next,
        previous_url,
        next_url,
    ):
        super().__init__(object_list, number, paginator)
        self._has_previous = has_previous
        self._has_next = has_next
        self.previous_url = previous_url
        self.next_url = next_url

    def has_previous(self):
        return self._has_previous

    def has_next(self):
        return self._has_next

    def has_other_pages(self):
        return self.has_previous() or self.has_next()

    def previous_page_number(self):
        if not self.has_previous():
            raise EmptyPage("There is no previous page.")
        return self.number - 1

    def next_page_number(self):
        if not self.has_next():
            raise EmptyPage("There is no next page.")
        return self.number + 1


def _read_cursor(cursor_value, scope, expected_page):
    try:
        cursor = signing.loads(
            cursor_value,
            salt=ANNOUNCEMENT_CURSOR_SALT,
            max_age=ANNOUNCEMENT_CURSOR_MAX_AGE,
        )
    except signing.BadSignature as exc:
        raise Http404 from exc

    if not isinstance(cursor, dict) or cursor.get("scope") != scope:
        raise Http404

    direction = cursor.get("direction")
    created_at_value = cursor.get("created_at")
    pk = cursor.get("pk")
    cursor_page = cursor.get("page")
    if (
        direction not in ("next", "previous")
        or not isinstance(created_at_value, str)
        or isinstance(pk, bool)
        or not isinstance(pk, int)
        or pk < 1
        or isinstance(cursor_page, bool)
        or not isinstance(cursor_page, int)
        or cursor_page < 1
        or cursor_page != expected_page
    ):
        raise Http404

    created_at = parse_datetime(created_at_value)
    if created_at is None or is_naive(created_at):
        raise Http404
    return direction, created_at, pk


def _make_cursor(announcement, direction, scope, page_number):
    return signing.dumps(
        {
            "scope": scope,
            "direction": direction,
            "page": page_number,
            "created_at": announcement.created_at.isoformat(),
            "pk": announcement.pk,
        },
        salt=ANNOUNCEMENT_CURSOR_SALT,
        compress=True,
    )


def _cursor_queryset(queryset, direction, created_at, pk):
    if direction == "next":
        return queryset.filter(
            Q(created_at__lt=created_at)
            | Q(created_at=created_at, pk__lt=pk)
        ).order_by("-created_at", "-pk")

    return queryset.filter(
        Q(created_at__gt=created_at)
        | Q(created_at=created_at, pk__gt=pk)
    ).order_by("created_at", "pk")


def _page_url(
    page_number,
    cursor_value,
    *,
    page_param,
    cursor_param,
    preserved_params,
):
    params = dict(preserved_params or {})
    params[page_param] = page_number
    if cursor_value:
        params[cursor_param] = cursor_value
    else:
        params.pop(cursor_param, None)
    return "?{}".format(urlencode(params))


def paginate_announcement_feed(
    queryset,
    page_value,
    *,
    scope,
    cursor_value=None,
    page_param="page",
    cursor_param="cursor",
    preserved_params=None,
):
    """Return a feed page using a signed cursor for generated navigation."""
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
    if cursor_value:
        direction, created_at, pk = _read_cursor(
            cursor_value,
            scope,
            page_number,
        )
        rows = list(
            _cursor_queryset(queryset, direction, created_at, pk)[
                : ANNOUNCEMENT_FEED_PAGE_SIZE + 1
            ]
        )
        if not rows:
            raise Http404

        if direction == "next":
            has_previous = page_number > 1
            has_next = len(rows) > ANNOUNCEMENT_FEED_PAGE_SIZE
            rows = rows[:ANNOUNCEMENT_FEED_PAGE_SIZE]
        else:
            has_previous = (
                page_number > 1
                and len(rows) > ANNOUNCEMENT_FEED_PAGE_SIZE
            )
            has_next = True
            rows = rows[:ANNOUNCEMENT_FEED_PAGE_SIZE]
            rows.reverse()
    elif page_number == 1:
        rows = list(
            queryset.order_by("-created_at", "-pk")[
                : ANNOUNCEMENT_FEED_PAGE_SIZE + 1
            ]
        )
        has_previous = False
        has_next = len(rows) > ANNOUNCEMENT_FEED_PAGE_SIZE
        rows = rows[:ANNOUNCEMENT_FEED_PAGE_SIZE]
    else:
        raise Http404

    previous_cursor = (
        _make_cursor(rows[0], "previous", scope, page_number - 1)
        if has_previous and rows
        else None
    )
    next_cursor = (
        _make_cursor(rows[-1], "next", scope, page_number + 1)
        if has_next and rows
        else None
    )

    previous_url = (
        _page_url(
            page_number - 1,
            previous_cursor,
            page_param=page_param,
            cursor_param=cursor_param,
            preserved_params=preserved_params,
        )
        if has_previous
        else ""
    )
    next_url = (
        _page_url(
            page_number + 1,
            next_cursor,
            page_param=page_param,
            cursor_param=cursor_param,
            preserved_params=preserved_params,
        )
        if has_next
        else ""
    )
    return AnnouncementFeedPage(
        rows,
        page_number,
        paginator,
        has_previous=has_previous,
        has_next=has_next,
        previous_url=previous_url,
        next_url=next_url,
    )
