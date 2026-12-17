"""PyIceberg property mapping for each catalog spec."""

from __future__ import annotations

from pathlib import Path

import pytest
from pydantic import ValidationError

from lakegen.core.catalog.model import (
    GlueCatalogSpec,
    RestCatalogSpec,
    SqlCatalogSpec,
    resolve_catalog_spec,
)


def test_glue_maps_catalog_and_shared_credentials() -> None:
    spec = GlueCatalogSpec(
        name="glue",
        warehouse="s3://warehouse",
        region="us-east-1",
        access_key="shared",
        secret_key="shared-secret",
        glue_catalog_id="123456789012",
        glue_region="eu-west-1",
        glue_access_key="catalog",
        glue_secret_key="catalog-secret",
    )

    _, props = spec.iceberg_kwargs()

    assert props == {
        "type": "glue",
        "warehouse": "s3://warehouse",
        "client.region": "us-east-1",
        "client.access-key-id": "shared",
        "client.secret-access-key": "shared-secret",
        "glue.id": "123456789012",
        "glue.region": "eu-west-1",
        "glue.access-key-id": "catalog",
        "glue.secret-access-key": "catalog-secret",
    }


def test_rest_maps_sigv4_properties() -> None:
    spec = RestCatalogSpec(
        name="rest",
        warehouse="s3://warehouse",
        rest_catalog_url="https://catalog.example",
        rest_signing_name="execute-api",
        rest_signing_region="us-east-1",
        rest_signing_v_4=True,
    )

    _, props = spec.iceberg_kwargs()

    assert props == {
        "type": "rest",
        "warehouse": "s3://warehouse",
        "uri": "https://catalog.example",
        "rest.signing-name": "execute-api",
        "rest.signing-region": "us-east-1",
        "rest.sigv4-enabled": "true",
    }


def test_sql_builds_postgres_uri() -> None:
    spec = SqlCatalogSpec(
        name="sql",
        warehouse="s3://warehouse",
        database_type="postgresql",
        host="db.internal",
        username="lakegen",
        password="secret",
        database="iceberg",
    )

    assert spec.iceberg_kwargs() == (
        "sql",
        {
            "type": "sql",
            "warehouse": "s3://warehouse",
            "uri": "postgresql://lakegen:secret@db.internal:5432/iceberg",
        },
    )


def test_sql_builds_sqlite_uri() -> None:
    spec = SqlCatalogSpec(
        name="sql",
        warehouse="s3://warehouse",
        database_type="sqlite",
        database="/tmp/catalog.db",
    )

    assert spec.iceberg_kwargs()[1]["uri"] == "sqlite:////tmp/catalog.db"


def test_sqlite_catalog_connects_and_lists_namespaces(tmp_path: Path) -> None:
    from pyiceberg.catalog import load_catalog

    spec = SqlCatalogSpec(
        name="sqlite-smoke",
        warehouse=str(tmp_path / "warehouse"),
        database_type="sqlite",
        database=str(tmp_path / "catalog.db"),
    )

    name, props = spec.iceberg_kwargs()
    catalog = load_catalog(name, **props)

    assert catalog.list_namespaces() == []
    assert (tmp_path / "catalog.db").exists()


def test_sql_rejects_unsupported_database() -> None:
    with pytest.raises(ValidationError):
        resolve_catalog_spec(
            {
                "lakehouse": "iceberg",
                "catalog_type": "sql",
                "name": "sql",
                "warehouse": "s3://warehouse",
                "database_type": "mysql",
                "database": "iceberg",
            }
        )


def test_sql_requires_postgres_connection_fields() -> None:
    with pytest.raises(ValidationError):
        SqlCatalogSpec(
            name="sql",
            warehouse="s3://warehouse",
            database_type="postgresql",
            database="iceberg",
        )
