"""Tests for catalog value serialization and pagination helpers."""

import json
from datetime import date, datetime

from lakegen.core.catalog.serialize import (
    format_timestamp,
    format_timestamp_ms,
    json_safe,
    page_result,
    take_page,
)


def test_json_safe_formats_timestamps_with_utc_suffix():
    rows = json_safe(
        {
            "committed_at": datetime(2024, 3, 15, 15, 1, 25),
            "offset_at": datetime.fromisoformat("2024-03-15T17:01:25+02:00"),
            "dt_day": date(2021, 2, 1),
            "summary": {"added-records": "3"},
        }
    )
    assert rows == {
        "committed_at": "2024-03-15T15:01:25 (UTC)",
        "offset_at": (
            "2024-03-15T17:01:25+02:00 "
            "(UTC: 2024-03-15T15:01:25Z)"
        ),
        "dt_day": "2021-02-01",
        "summary": {"added-records": "3"},
    }
    json.dumps(rows)


def test_format_timestamp_ms():
    assert format_timestamp_ms(1_000) == "1970-01-01T00:00:01+00:00 (UTC)"
    assert format_timestamp(datetime(2024, 1, 2, 3, 4, 5)) == (
        "2024-01-02T03:04:05 (UTC)"
    )


def test_take_page_reports_has_more_without_reading_rest():
    consumed = []

    def numbers():
        for index in range(10):
            consumed.append(index)
            yield index

    page, has_more = take_page(numbers(), offset=2, limit=3)
    assert page == [2, 3, 4]
    assert has_more is True
    # It stops after discovering the 6th item (index 5), not the whole input.
    assert consumed == [0, 1, 2, 3, 4, 5]


def test_take_page_last_page():
    page, has_more = take_page([1, 2], offset=1, limit=5)
    assert page == [2]
    assert has_more is False


def test_page_result_shape():
    assert page_result(
        [{"id": 1}], offset=0, limit=1, has_more=True
    ) == {
        "rows": [{"id": 1}],
        "offset": 0,
        "limit": 1,
        "truncated": True,
        "next_offset": 1,
    }
