"""Tests for IcebergCatalog output normalization, paging, and streaming."""

import json
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from pyiceberg.conversions import to_bytes
from pyiceberg.manifest import (
    DataFile,
    DataFileContent,
    ManifestContent,
    ManifestEntry,
    ManifestEntryStatus,
)
from pyiceberg.partitioning import PartitionField, PartitionSpec
from pyiceberg.schema import Schema
from pyiceberg.transforms import DayTransform, IdentityTransform
from pyiceberg.types import (
    DateType,
    LongType,
    NestedField,
    StringType,
    TimestampType,
)
from pyiceberg.utils.datetime import datetime_to_micros

from lakegen.core.catalog.iceberg import IcebergCatalog
from lakegen.core.error.base import BaseError
from lakegen.core.error.code import ErrorCode


def _make_catalog():
    """Return an IcebergCatalog with a mocked PyIceberg backend."""
    spec = MagicMock()
    spec.name = "test-catalog"
    spec.catalog_type = "rest"
    spec.iceberg_kwargs.return_value = ("test-catalog", {})

    catalog = IcebergCatalog(spec)
    catalog.catalog = MagicMock()
    return catalog


def _page_rows(result):
    assert result["truncated"] is False
    assert result["next_offset"] is None
    return result["rows"]


# ---------------------------------------------------------------------------
# list_namespaces / list_tables
# ---------------------------------------------------------------------------


def test_list_namespaces_pages_dotted_strings():
    cat = _make_catalog()
    cat.catalog.list_namespaces.return_value = [
        ("sales",),
        ("finance", "q1"),
        ("ops",),
    ]

    first = cat.list_namespaces(offset=0, limit=2)
    assert first == {
        "rows": ["sales", "finance.q1"],
        "offset": 0,
        "limit": 2,
        "truncated": True,
        "next_offset": 2,
    }

    last = cat.list_namespaces(offset=2, limit=2)
    assert last == {
        "rows": ["ops"],
        "offset": 2,
        "limit": 2,
        "truncated": False,
        "next_offset": None,
    }


def test_list_namespaces_empty_and_error_wrapped():
    cat = _make_catalog()
    cat.catalog.list_namespaces.return_value = []
    assert _page_rows(cat.list_namespaces()) == []

    cat.catalog.list_namespaces.side_effect = RuntimeError("network error")
    with pytest.raises(BaseError) as exc_info:
        cat.list_namespaces()
    assert exc_info.value.code == ErrorCode.INTERNAL


def test_list_tables_pages_dotted_strings():
    cat = _make_catalog()
    cat.catalog.list_tables.return_value = [
        ("sales", "orders"),
        ("sales", "items"),
    ]

    result = cat.list_tables("sales", offset=1, limit=10)

    assert result["rows"] == ["sales.items"]
    assert result["truncated"] is False
    cat.catalog.list_tables.assert_called_once_with(namespace="sales")


def test_list_tables_error_wrapped():
    cat = _make_catalog()
    cat.catalog.list_tables.side_effect = RuntimeError("timeout")
    with pytest.raises(BaseError) as exc_info:
        cat.list_tables("sales")
    assert exc_info.value.code == ErrorCode.INTERNAL


# ---------------------------------------------------------------------------
# get_table_metadata / get_raw_table_metadata
# ---------------------------------------------------------------------------


def _mock_field(name, field_type_str):
    field = MagicMock()
    field.name = name
    field.field_type = field_type_str
    return field


def _table_with_metadata():
    table = MagicMock()
    table.name.return_value = ("sales", "orders")
    table.location.return_value = "s3://bucket/sales/orders"
    table.metadata_location = "s3://bucket/sales/orders/metadata/v1.json"
    table.schema.return_value.fields = [
        _mock_field("id", "long"),
        _mock_field("amount", "double"),
    ]
    table.metadata.model_dump.return_value = {
        "format-version": 2,
        "table-uuid": "uuid-123",
        "last-updated-ms": 1_000,
        "current-snapshot-id": 1001,
        "current-schema-id": 0,
        "default-spec-id": 1,
        "properties": {"write.target-file-size-bytes": "134217728"},
        "partition-specs": [
            {"spec-id": 0, "fields": []},
            {
                "spec-id": 1,
                "fields": [
                    {
                        "source-id": 1,
                        "field-id": 1000,
                        "transform": "identity",
                        "name": "day",
                    }
                ],
            },
        ],
        "snapshots": [{"snapshot-id": 1001}],
        "metadata-log": [{"metadata-file": "s3://old.json"}],
    }
    return table


def test_get_table_metadata_returns_compact_current_definition():
    cat = _make_catalog()
    cat.catalog.load_table.return_value = _table_with_metadata()

    result = cat.get_table_metadata("sales.orders")

    assert result == {
        "name": "sales.orders",
        "location": "s3://bucket/sales/orders",
        "format_version": 2,
        "table_uuid": "uuid-123",
        "last_updated_at": "1970-01-01T00:00:01+00:00 (UTC)",
        "current_snapshot_id": 1001,
        "current_schema_id": 0,
        "default_spec_id": 1,
        "schema": {"id": "long", "amount": "double"},
        "partition_spec": {
            "spec_id": 1,
            "fields": [
                {
                    "field_id": 1000,
                    "name": "day",
                    "transform": "identity",
                    "source_id": 1,
                }
            ],
        },
        "properties": {"write.target-file-size-bytes": "134217728"},
        "metadata_location": "s3://bucket/sales/orders/metadata/v1.json",
    }
    json.dumps(result)


def test_get_raw_table_metadata_returns_full_document():
    cat = _make_catalog()
    cat.catalog.load_table.return_value = _table_with_metadata()

    result = cat.get_raw_table_metadata("sales.orders")

    assert result["format-version"] == 2
    assert result["current-snapshot-id"] == 1001
    assert result["snapshots"] == [{"snapshot-id": 1001}]
    assert result["metadata-log"] == [{"metadata-file": "s3://old.json"}]
    json.dumps(result)


def test_metadata_errors_are_wrapped():
    cat = _make_catalog()
    cat.catalog.load_table.side_effect = RuntimeError("not found")

    for method in (cat.get_table_metadata, cat.get_raw_table_metadata):
        with pytest.raises(BaseError) as exc_info:
            method("ghost.table")
        assert exc_info.value.code == ErrorCode.INTERNAL


# ---------------------------------------------------------------------------
# inspect_snapshots
# ---------------------------------------------------------------------------


def _snapshot(
    snapshot_id,
    parent_id,
    timestamp_ms,
    *,
    operation="append",
    summary=None,
):
    return SimpleNamespace(
        snapshot_id=snapshot_id,
        parent_snapshot_id=parent_id,
        timestamp_ms=timestamp_ms,
        manifest_list=f"s3://m/{snapshot_id}.avro",
        summary=SimpleNamespace(
            operation=SimpleNamespace(value=operation),
            additional_properties=summary or {"added-records": "3"},
        ),
    )


def _metadata_with_snapshots():
    snapshots = {
        1: _snapshot(1, None, 1_000),
        2: _snapshot(2, 1, 2_000, summary={"added-records": "5"}),
        3: _snapshot(3, 2, 3_000, operation="delete"),
    }
    return SimpleNamespace(
        snapshots=list(snapshots.values()),
        current_snapshot=lambda: snapshots[2],
        snapshot_by_id=snapshots.get,
        snapshot_log=[
            SimpleNamespace(snapshot_id=1, timestamp_ms=1_000),
            SimpleNamespace(snapshot_id=1, timestamp_ms=1_500),
            SimpleNamespace(snapshot_id=2, timestamp_ms=2_500),
        ],
    )


def test_inspect_snapshots_enriches_history_and_pages():
    cat = _make_catalog()
    table = MagicMock()
    table.metadata = _metadata_with_snapshots()
    cat.catalog.load_table.return_value = table

    first = cat.inspect_snapshots("sales.orders", offset=0, limit=2)

    assert first["truncated"] is True
    assert first["next_offset"] == 2
    assert first["rows"] == [
        {
            "committed_at": "1970-01-01T00:00:01+00:00 (UTC)",
            "snapshot_id": 1,
            "parent_id": None,
            "operation": "append",
            "manifest_list": "s3://m/1.avro",
            "summary": {"added-records": "3"},
            "made_current_at": "1970-01-01T00:00:01.500000+00:00 (UTC)",
            "is_current_ancestor": True,
        },
        {
            "committed_at": "1970-01-01T00:00:02+00:00 (UTC)",
            "snapshot_id": 2,
            "parent_id": 1,
            "operation": "append",
            "manifest_list": "s3://m/2.avro",
            "summary": {"added-records": "5"},
            "made_current_at": "1970-01-01T00:00:02.500000+00:00 (UTC)",
            "is_current_ancestor": True,
        },
    ]

    second = cat.inspect_snapshots("sales.orders", offset=2, limit=2)
    assert second["truncated"] is False
    row = second["rows"][0]
    assert row["snapshot_id"] == 3
    assert row["made_current_at"] is None
    assert row["is_current_ancestor"] is False


def test_inspect_snapshots_error_wrapped():
    cat = _make_catalog()
    cat.catalog.load_table.side_effect = RuntimeError("boom")
    with pytest.raises(BaseError) as exc_info:
        cat.inspect_snapshots("sales.orders")
    assert exc_info.value.code == ErrorCode.INTERNAL


# ---------------------------------------------------------------------------
# inspect_manifests / inspect_files / scan_files
# ---------------------------------------------------------------------------


def _manifest(manifests=None, *, path="s3://m.avro", entries=()):
    manifest = SimpleNamespace(
        content=ManifestContent.DATA,
        manifest_path=path,
        manifest_length=123,
        partition_spec_id=0,
        added_snapshot_id=5,
        added_files_count=1,
        existing_files_count=2,
        deleted_files_count=0,
        partitions=[],
        fetch_manifest_entry=MagicMock(return_value=list(entries)),
    )
    if manifests is not None:
        manifests.append(manifest)
    return manifest


def _entry(
    path,
    *,
    content=DataFileContent.DATA,
    snapshot_id=5,
    status=ManifestEntryStatus.ADDED,
    spec_id=0,
    partition=("2024-01-01",),
):
    data_file = SimpleNamespace(
        content=content,
        file_path=path,
        file_format="PARQUET",
        spec_id=spec_id,
        partition=partition,
        record_count=5,
        file_size_in_bytes=1024,
        column_sizes={1: 100},
        value_counts={1: 5},
        null_value_counts={1: 0},
        nan_value_counts={1: 0},
        lower_bounds={1: to_bytes(LongType(), 42)},
        upper_bounds={},
        key_metadata=None,
        split_offsets=[0],
        equality_ids=None,
        sort_order_id=None,
    )
    return SimpleNamespace(
        status=status,
        snapshot_id=snapshot_id,
        sequence_number=3,
        file_sequence_number=4,
        data_file=data_file,
    )


def _table_for_files(manifests, *, schema=None, spec=None):
    schema = schema or Schema(
        NestedField(1, "id", LongType(), required=False),
        NestedField(2, "day", StringType(), required=False),
    )
    spec = spec or PartitionSpec(
        PartitionField(
            source_id=2,
            field_id=1000,
            transform=IdentityTransform(),
            name="day",
        )
    )
    snapshot = SimpleNamespace(
        snapshot_id=2,
        timestamp_ms=2_000,
        manifest_list="s3://m/list.avro",
        manifests=MagicMock(return_value=manifests),
    )
    snapshots = {2: snapshot}
    metadata = SimpleNamespace(
        current_snapshot=lambda: snapshot,
        snapshot_by_id=snapshots.get,
        specs=lambda: {0: spec},
    )
    table = SimpleNamespace(
        io=MagicMock(),
        schema=lambda: schema,
        metadata=metadata,
    )
    return table, metadata, snapshot


def test_inspect_manifests_returns_summary_and_pages():
    cat = _make_catalog()
    manifests = [_manifest(path=f"s3://m/{i}.avro") for i in range(3)]
    table, _, _ = _table_for_files(manifests)
    cat.catalog.load_table.return_value = table

    result = cat.inspect_manifests("sales.orders", offset=1, limit=1)

    assert result["truncated"] is True
    assert result["next_offset"] == 2
    assert result["rows"] == [
        {
            "content": 0,
            "path": "s3://m/1.avro",
            "length": 123,
            "partition_spec_id": 0,
            "added_snapshot_id": 5,
            "added_data_files_count": 1,
            "existing_data_files_count": 2,
            "deleted_data_files_count": 0,
            "added_delete_files_count": 0,
            "existing_delete_files_count": 0,
            "deleted_delete_files_count": 0,
            "partition_summaries": [],
        }
    ]


def test_inspect_files_pages_live_entries_with_metrics():
    cat = _make_catalog()
    manifests = [
        _manifest(path="s3://m/1.avro", entries=[_entry("s3://f/1")]),
        _manifest(path="s3://m/2.avro", entries=[_entry("s3://f/2")]),
        _manifest(path="s3://m/3.avro", entries=[_entry("s3://f/3")]),
    ]
    table, _, snapshot = _table_for_files(manifests)
    cat.catalog.load_table.return_value = table

    result = cat.inspect_files("sales.orders", offset=0, limit=1)

    assert result["truncated"] is True
    assert result["next_offset"] == 1
    row = result["rows"][0]
    assert row["status"] == ManifestEntryStatus.ADDED.value
    assert row["snapshot_id"] == 5
    assert row["sequence_number"] == 3
    assert row["file_sequence_number"] == 4
    assert row["file_path"] == "s3://f/1"
    assert row["partition"] == {"day": "2024-01-01"}
    assert row["readable_metrics"]["id"]["lower_bound"] == 42
    assert row["readable_metrics"]["id"]["column_size"] == 100
    # The first page only reads far enough into the next manifest to know
    # more entries exist; later manifests are never opened.
    assert manifests[2].fetch_manifest_entry.call_count == 0
    assert snapshot.manifests.call_count == 1
    assert snapshot.manifests.call_args.args == (table.io,)
    manifests[0].fetch_manifest_entry.assert_called_with(table.io, discard_deleted=True)


def test_inspect_files_include_deleted_pages_with_time_travel():
    cat = _make_catalog()
    entries = [
        _entry("s3://f/1", status=ManifestEntryStatus.ADDED),
        _entry(
            "s3://f/del",
            content=DataFileContent.POSITION_DELETES,
            status=ManifestEntryStatus.DELETED,
        ),
    ]
    manifests = [_manifest(path="s3://m/1.avro", entries=entries)]
    table, _, snapshot = _table_for_files(manifests)
    snapshot.snapshot_id = 7
    table.metadata.snapshot_by_id = {7: snapshot}.get
    cat.catalog.load_table.return_value = table

    result = cat.inspect_files(
        "sales.orders",
        snapshot_id=7,
        include_deleted=True,
        offset=1,
        limit=10,
    )

    assert result["truncated"] is False
    row = result["rows"][0]
    assert row["status"] == ManifestEntryStatus.DELETED.value
    assert row["snapshot_id"] == 5
    assert row["content"] == 1
    manifests[0].fetch_manifest_entry.assert_called_with(
        table.io, discard_deleted=False
    )


def test_partition_values_are_converted_using_field_types():
    cat = _make_catalog()
    schema = Schema(
        NestedField(1, "id", LongType(), required=False),
        NestedField(2, "event_date", DateType(), required=False),
        NestedField(3, "ts", TimestampType(), required=False),
    )
    spec = PartitionSpec(
        PartitionField(
            source_id=2,
            field_id=1000,
            transform=IdentityTransform(),
            name="event_date",
        ),
        PartitionField(
            source_id=3,
            field_id=1001,
            transform=DayTransform(),
            name="day",
        ),
        PartitionField(
            source_id=3,
            field_id=1002,
            transform=IdentityTransform(),
            name="ts",
        ),
    )
    micros = datetime_to_micros(datetime(2024, 1, 1, 12, 34, 56))
    entry = _entry(
        "s3://f/1",
        partition=(19723, 19723, micros),
    )
    manifests = [_manifest(path="s3://m/1.avro", entries=[entry])]
    table, _, _ = _table_for_files(manifests, schema=schema, spec=spec)
    cat.catalog.load_table.return_value = table

    row = _page_rows(cat.inspect_files("sales.orders"))[0]

    assert row["partition"] == {
        "event_date": "2024-01-01",
        "day": "2024-01-01",
        "ts": "2024-01-01T12:34:56",
    }
    scanned = next(cat.scan_files("sales.orders"))
    assert scanned["partition"] == row["partition"]


def test_inspect_files_exposes_v3_deletion_vector_fields():
    cat = _make_catalog()
    data_file = DataFile.from_args(
        _table_format_version=3,
        content=DataFileContent.POSITION_DELETES,
        file_path="s3://f/dv.puffin",
        file_format="PUFFIN",
        partition=("2024-01-01",),
        record_count=5,
        file_size_in_bytes=1024,
        column_sizes={1: 100},
        value_counts={1: 5},
        null_value_counts={1: 0},
        nan_value_counts={1: 0},
        lower_bounds={1: to_bytes(LongType(), 42)},
        upper_bounds={},
        key_metadata=None,
        split_offsets=[0],
        equality_ids=None,
        sort_order_id=None,
        first_row_id=10,
        referenced_data_file="s3://f/data.parquet",
        content_offset=4,
        content_size_in_bytes=64,
    )
    data_file.spec_id = 0
    entry = ManifestEntry.from_args(
        _table_format_version=3,
        status=ManifestEntryStatus.ADDED,
        snapshot_id=5,
        sequence_number=3,
        file_sequence_number=4,
        data_file=data_file,
    )
    manifests = [_manifest(path="s3://m/1.avro", entries=[entry])]
    table, _, _ = _table_for_files(manifests)
    cat.catalog.load_table.return_value = table

    row = _page_rows(cat.inspect_files("sales.orders"))[0]

    assert row["content"] == 1
    assert row["file_format"] == "PUFFIN"
    assert row["first_row_id"] == 10
    assert row["referenced_data_file"] == "s3://f/data.parquet"
    assert row["content_offset"] == 4
    assert row["content_size_in_bytes"] == 64


def test_inspect_files_without_current_snapshot_returns_empty_page():
    cat = _make_catalog()
    table, _, _ = _table_for_files([])
    table.metadata.current_snapshot = lambda: None
    cat.catalog.load_table.return_value = table

    assert _page_rows(cat.inspect_files("sales.orders")) == []


def test_inspect_files_missing_snapshot_is_not_found():
    cat = _make_catalog()
    table, _, _ = _table_for_files([])
    table.metadata.snapshot_by_id = lambda snapshot_id: None
    cat.catalog.load_table.return_value = table

    with pytest.raises(BaseError) as exc_info:
        cat.inspect_files("sales.orders", snapshot_id=999)
    assert exc_info.value.code == ErrorCode.INTERNAL


def test_scan_files_streams_lightweight_rows_one_manifest_at_a_time():
    cat = _make_catalog()
    manifests = [
        _manifest(
            path="s3://m/1.avro",
            entries=[_entry("s3://f/1", snapshot_id=2, spec_id=None)],
        ),
        _manifest(path="s3://m/2.avro", entries=[_entry("s3://f/2")]),
    ]
    table, _, _ = _table_for_files(manifests)
    cat.catalog.load_table.return_value = table

    rows = cat.scan_files("sales.orders")

    first = next(rows)
    assert first == {
        "content": 0,
        "file_format": "PARQUET",
        "partition": {"day": "2024-01-01"},
        "spec_id": 0,
        "record_count": 5,
        "file_size_in_bytes": 1024,
        "last_updated_at": "1970-01-01T00:00:02+00:00 (UTC)",
        "last_updated_snapshot_id": 2,
    }
    # The second manifest has not been read yet.
    assert manifests[1].fetch_manifest_entry.call_count == 0
    assert next(rows)["partition"] == {"day": "2024-01-01"}
    assert list(rows) == []
