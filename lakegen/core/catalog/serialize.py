"""Convert catalog values into JSON-native values and page results."""

from __future__ import annotations

from collections.abc import Iterable
from datetime import UTC, date, datetime, time, timedelta
from typing import Any


def format_timestamp(value: datetime) -> str:
    """Render a timestamp with an explicit UTC annotation."""
    if value.tzinfo is None:
        return f"{value.isoformat()} (UTC)"
    if value.utcoffset() == timedelta(0):
        return f"{value.isoformat()} (UTC)"
    utc = value.astimezone(UTC).isoformat().replace("+00:00", "Z")
    return f"{value.isoformat()} (UTC: {utc})"


def format_timestamp_ms(value: int) -> str:
    return format_timestamp(datetime.fromtimestamp(value / 1000, tz=UTC))


def json_safe(value: Any) -> Any:
    """Convert Arrow/PyIceberg values into JSON-serializable values."""
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    if isinstance(value, datetime):
        return format_timestamp(value)
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, time):
        return value.isoformat()
    if isinstance(value, bytes):
        return value.hex()
    if isinstance(value, dict):
        return {str(key): json_safe(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        # Arrow maps often become a list of (key, value) pairs via to_pylist.
        if value and all(
            isinstance(item, (list, tuple)) and len(item) == 2 for item in value
        ):
            return {str(json_safe(key)): json_safe(item) for key, item in value}
        return [json_safe(item) for item in value]
    return str(value)


def take_page[T](items: Iterable[T], offset: int, limit: int) -> tuple[list[T], bool]:
    """Return one page and whether another item exists after it."""
    page: list[T] = []
    for index, item in enumerate(items):
        if index < offset:
            continue
        if len(page) == limit:
            return page, True
        page.append(item)
    return page, False


def page_result(
    rows: list[dict[str, Any]],
    *,
    offset: int,
    limit: int,
    has_more: bool,
) -> dict[str, Any]:
    return {
        "rows": rows,
        "offset": offset,
        "limit": limit,
        "truncated": has_more,
        "next_offset": offset + len(rows) if has_more else None,
    }
