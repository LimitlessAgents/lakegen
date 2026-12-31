"""Optional demo catalog with sample tables.

Set ``LAKEGEN_SEED_DEMO=true`` to seed one local Iceberg catalog (SQLite
catalog database and local warehouse directory) with two small tables. Docker
Compose enables this by default. The seed is idempotent and safe when several
API replicas start at the same time.
"""

from __future__ import annotations

import logging
import os
from datetime import date
from pathlib import Path

import psycopg

from lakegen.core.catalog.model import SqlCatalogSpec
from lakegen.core.catalog.service import CatalogService, catalog_service
from lakegen.core.error.base import BaseError
from lakegen.core.error.code import ErrorCode
from lakegen.core.persistence import persistence

logger = logging.getLogger(__name__)

ENV_SEED_DEMO = "LAKEGEN_SEED_DEMO"
ENV_DEMO_DATA_DIR = "LAKEGEN_DEMO_DATA_DIR"
DEFAULT_DEMO_DATA_DIR = "./.lakegen-demo"
DEMO_CATALOG_NAME = "demo"
_NAMESPACE = "analytics"
# Separate from the migration lock key in persistence.postgres.
_SEED_LOCK_KEY = 728319403


def seed_demo_enabled() -> bool:
    """Return whether the demo seed flag is on."""
    raw = os.environ.get(ENV_SEED_DEMO, "")
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def seed_demo_catalog(service: CatalogService | None = None) -> bool:
    """Create the demo catalog and tables when missing.

    Returns True only when this call created the catalog.
    """
    if not seed_demo_enabled():
        return False
    url = persistence.url
    if not url:
        return False

    catalogs = service or catalog_service
    # Hold the advisory lock on a dedicated session connection so the seed's
    # catalog queries use the pool without borrowing a second connection.
    with psycopg.connect(url, autocommit=True) as lock_connection:
        lock_connection.execute(
            "SELECT pg_advisory_lock(%s)",
            (_SEED_LOCK_KEY,),
        )
        try:
            if catalogs.exists(DEMO_CATALOG_NAME):
                return False
            return _seed(catalogs)
        finally:
            lock_connection.execute(
                "SELECT pg_advisory_unlock(%s)",
                (_SEED_LOCK_KEY,),
            )


def _seed(catalogs: CatalogService) -> bool:
    data_dir = Path(os.environ.get(ENV_DEMO_DATA_DIR) or DEFAULT_DEMO_DATA_DIR)
    data_dir = data_dir.expanduser().resolve()
    warehouse_dir = data_dir / "warehouse"
    db_path = data_dir / "catalog.db"
    warehouse_dir.mkdir(parents=True, exist_ok=True)

    spec = SqlCatalogSpec(
        lakehouse="iceberg",
        catalog_type="sql",
        name=DEMO_CATALOG_NAME,
        warehouse=warehouse_dir.as_uri(),
        database_type="sqlite",
        database=str(db_path),
    )
    _create_demo_tables(spec)

    try:
        catalogs.add(spec)
    except BaseError as error:
        if error.code != ErrorCode.ALREADY_EXISTS:
            raise
        return False
    return True


def _create_demo_tables(spec: SqlCatalogSpec) -> None:
    import pyarrow as pa
    from pyiceberg.catalog.sql import SqlCatalog
    from pyiceberg.exceptions import (
        NamespaceAlreadyExistsError,
        NoSuchTableError,
        TableAlreadyExistsError,
    )

    name, properties = spec.iceberg_kwargs()
    catalog = SqlCatalog(name, **properties)
    try:
        catalog.create_namespace(_NAMESPACE)
    except NamespaceAlreadyExistsError:
        pass

    tables = _sample_tables(pa)
    for table_name, arrow_table in tables.items():
        identifier = f"{_NAMESPACE}.{table_name}"
        try:
            table = catalog.load_table(identifier)
        except NoSuchTableError:
            try:
                table = catalog.create_table(identifier, schema=arrow_table.schema)
            except TableAlreadyExistsError:
                table = catalog.load_table(identifier)
        if table.scan().count() == 0:
            table.append(arrow_table)


def _sample_tables(pa):
    customers = pa.table(
        {
            "customer_id": pa.array([1, 2, 3, 4, 5], type=pa.int64()),
            "name": pa.array(
                ["Alice Tan", "Ben Ortiz", "Chao Li", "Dina Roy", "Eli Novak"],
                type=pa.string(),
            ),
            "country": pa.array(["SG", "US", "CN", "IN", "DE"], type=pa.string()),
            "signup_date": pa.array(
                [
                    date(2024, 1, 15),
                    date(2024, 2, 3),
                    date(2024, 2, 20),
                    date(2024, 3, 8),
                    date(2024, 4, 1),
                ],
                type=pa.date32(),
            ),
        }
    )
    orders = pa.table(
        {
            "order_id": pa.array([1001, 1002, 1003, 1004, 1005, 1006, 1007, 1008]),
            "customer_id": pa.array([1, 2, 1, 3, 4, 2, 5, 3], type=pa.int64()),
            "order_date": pa.array(
                [
                    date(2024, 5, 1),
                    date(2024, 5, 2),
                    date(2024, 5, 3),
                    date(2024, 5, 5),
                    date(2024, 5, 7),
                    date(2024, 5, 9),
                    date(2024, 5, 11),
                    date(2024, 5, 12),
                ],
                type=pa.date32(),
            ),
            "status": pa.array(
                ["paid", "paid", "refunded", "paid", "pending", "paid", "paid", "paid"],
                type=pa.string(),
            ),
            "amount": pa.array(
                [120.5, 42.0, 18.75, 310.0, 76.2, 54.9, 99.99, 205.0],
                type=pa.float64(),
            ),
        }
    )
    return {"customers": customers, "orders": orders}
