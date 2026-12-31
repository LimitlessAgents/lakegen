from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from lakegen.core.catalog import demo
from lakegen.core.catalog.model import SqlCatalogSpec


def _patch_lock_connection(mocker):
    connection = MagicMock()
    context = MagicMock()
    context.__enter__.return_value = connection
    context.__exit__.return_value = False
    connect = mocker.patch(
        "lakegen.core.catalog.demo.psycopg.connect",
        return_value=context,
    )
    return connect, connection


def test_seed_uses_dedicated_lock_connection_and_skips_existing_demo(
    mocker, monkeypatch
) -> None:
    monkeypatch.setenv("LAKEGEN_SEED_DEMO", "true")
    connect, connection = _patch_lock_connection(mocker)
    mocker.patch.object(
        demo,
        "persistence",
        SimpleNamespace(url="postgresql://localhost/lakegen", transaction=MagicMock()),
    )
    service = MagicMock()
    service.exists.return_value = True

    assert demo.seed_demo_catalog(service) is False

    connect.assert_called_once_with(
        "postgresql://localhost/lakegen",
        autocommit=True,
    )
    assert connection.execute.call_args_list == [
        mocker.call("SELECT pg_advisory_lock(%s)", (demo._SEED_LOCK_KEY,)),
        mocker.call("SELECT pg_advisory_unlock(%s)", (demo._SEED_LOCK_KEY,)),
    ]
    service.exists.assert_called_once_with(demo.DEMO_CATALOG_NAME)


def test_seed_releases_lock_when_seed_fails(mocker, monkeypatch) -> None:
    monkeypatch.setenv("LAKEGEN_SEED_DEMO", "true")
    _connect, connection = _patch_lock_connection(mocker)
    mocker.patch.object(
        demo,
        "persistence",
        SimpleNamespace(url="postgresql://localhost/lakegen"),
    )
    service = MagicMock()
    service.exists.return_value = False
    mocker.patch.object(demo, "_seed", side_effect=RuntimeError("seed failed"))

    with pytest.raises(RuntimeError, match="seed failed"):
        demo.seed_demo_catalog(service)

    assert connection.execute.call_args_list[-1] == mocker.call(
        "SELECT pg_advisory_unlock(%s)", (demo._SEED_LOCK_KEY,)
    )


def test_demo_tables_fill_empty_existing_tables_without_duplicates(
    tmp_path: Path,
) -> None:
    import pyarrow as pa
    from pyiceberg.catalog.sql import SqlCatalog

    spec = SqlCatalogSpec(
        lakehouse="iceberg",
        catalog_type="sql",
        name="demo",
        warehouse=str(tmp_path / "warehouse"),
        database_type="sqlite",
        database=str(tmp_path / "catalog.db"),
    )
    name, properties = spec.iceberg_kwargs()
    catalog = SqlCatalog(name, **properties)
    catalog.create_namespace(demo._NAMESPACE)
    for table_name, arrow_table in demo._sample_tables(pa).items():
        catalog.create_table(
            f"{demo._NAMESPACE}.{table_name}", schema=arrow_table.schema
        )
    catalog = SqlCatalog(name, **properties)
    assert catalog.load_table("analytics.customers").scan().count() == 0
    assert catalog.load_table("analytics.orders").scan().count() == 0

    demo._create_demo_tables(spec)
    catalog = SqlCatalog(name, **properties)
    assert catalog.load_table("analytics.customers").scan().count() == 5
    assert catalog.load_table("analytics.orders").scan().count() == 8

    demo._create_demo_tables(spec)
    catalog = SqlCatalog(name, **properties)
    assert catalog.load_table("analytics.customers").scan().count() == 5
    assert catalog.load_table("analytics.orders").scan().count() == 8
