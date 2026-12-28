"""Tests for get_table_metadata / inspect_* tool handlers."""

from unittest.mock import MagicMock

import pytest

from lakegen.tool.iceberg.get_table_metadata_tool import get_table_metadata
from lakegen.tool.iceberg.inspect_files_tool import inspect_files
from lakegen.tool.iceberg.inspect_manifests_tool import inspect_manifests
from lakegen.tool.iceberg.inspect_snapshots_tool import inspect_snapshots
from lakegen.tool.iceberg.model import (
    GetTableMetadataArguments,
    InspectTableArguments,
    TimeTravelInspectArguments,
)


@pytest.fixture()
def fake_catalog():
    return MagicMock()


def test_get_table_metadata_delegates(fake_catalog):
    catalog = fake_catalog
    catalog.get_table_metadata.return_value = {
        "name": "sales.orders",
        "location": "s3://wh/sales/orders",
        "schema": {"id": "long"},
    }

    result = get_table_metadata(
        GetTableMetadataArguments(name="prod", table="sales.orders"),
        catalog,
    )

    catalog.get_table_metadata.assert_called_once_with("sales.orders")
    assert result["schema"] == {"id": "long"}


def test_get_table_metadata_raw_delegates_to_full_document(fake_catalog):
    catalog = fake_catalog
    catalog.get_raw_table_metadata.return_value = {
        "format-version": 2,
        "snapshot-log": [],
    }

    result = get_table_metadata(
        GetTableMetadataArguments(name="prod", table="sales.orders", raw=True),
        catalog,
    )

    catalog.get_raw_table_metadata.assert_called_once_with("sales.orders")
    catalog.get_table_metadata.assert_not_called()
    assert result["format-version"] == 2


def test_inspect_snapshots_delegates_with_paging(fake_catalog):
    catalog = fake_catalog
    payload = {"rows": [{"snapshot_id": 1}], "offset": 0, "limit": 50}
    catalog.inspect_snapshots.return_value = payload

    result = inspect_snapshots(
        InspectTableArguments(name="prod", table="sales.orders", limit=50),
        catalog,
    )

    catalog.inspect_snapshots.assert_called_once_with(
        "sales.orders", offset=0, limit=50
    )
    assert result == payload


def test_inspect_manifests_delegates_with_paging(fake_catalog):
    catalog = fake_catalog
    payload = {"rows": [], "offset": 2, "limit": 10}
    catalog.inspect_manifests.return_value = payload

    result = inspect_manifests(
        InspectTableArguments(
            name="prod", table="sales.orders", offset=2, limit=10
        ),
        catalog,
    )

    catalog.inspect_manifests.assert_called_once_with(
        "sales.orders", offset=2, limit=10
    )
    assert result == payload


def test_inspect_files_delegates_with_paging(fake_catalog):
    catalog = fake_catalog
    payload = {"rows": [{"file_path": "s3://a"}], "offset": 0, "limit": 1}
    catalog.inspect_files.return_value = payload

    result = inspect_files(
        TimeTravelInspectArguments(
            name="prod",
            table="sales.orders",
            snapshot_id=999,
            limit=1,
        ),
        catalog,
    )

    catalog.inspect_files.assert_called_once_with(
        "sales.orders",
        snapshot_id=999,
        include_deleted=False,
        offset=0,
        limit=1,
    )
    assert result == payload


def test_inspect_files_delegates_include_deleted(fake_catalog):
    catalog = fake_catalog
    payload = {"rows": [{"status": "DELETED"}], "offset": 0, "limit": 10}
    catalog.inspect_files.return_value = payload

    result = inspect_files(
        TimeTravelInspectArguments(
            name="prod",
            table="sales.orders",
            include_deleted=True,
            limit=10,
        ),
        catalog,
    )

    catalog.inspect_files.assert_called_once_with(
        "sales.orders",
        snapshot_id=None,
        include_deleted=True,
        offset=0,
        limit=10,
    )
    assert result == payload
