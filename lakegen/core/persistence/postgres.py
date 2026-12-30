import os
import threading
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from pathlib import Path

import psycopg
from psycopg import sql
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool, PoolClosed, PoolTimeout

from lakegen.core.error.base import BaseError
from lakegen.core.error.code import ErrorCode
from lakegen.core.persistence.migrations import migrate

_SCHEMA_PATH = Path(__file__).with_name("schema")
# Arbitrary constant key for the transaction-scoped migration lock.
_MIGRATION_LOCK_KEY = 728319402
_DEFAULT_POOL_MIN_SIZE = 1
_DEFAULT_POOL_MAX_SIZE = 10
_DEFAULT_POOL_TIMEOUT = 30


def _pool_setting(name: str, default: int) -> int:
    raw = os.environ.get(name)
    if raw is None:
        return default
    try:
        value = int(raw)
    except ValueError:
        raise ValueError(f"{name} must be an integer.") from None
    if value < 1:
        raise ValueError(f"{name} must be at least 1.")
    return value


def _statements(sql_text: str) -> list[str]:
    """Split one schema file into statements.

    Full-line ``--`` comments are removed first: a comment may contain a
    semicolon, and splitting inside it would send half a sentence to the server.
    """
    lines = [
        line for line in sql_text.splitlines() if not line.lstrip().startswith("--")
    ]
    return [
        statement.strip()
        for statement in "\n".join(lines).split(";")
        if statement.strip()
    ]


class PostgresPersistence:
    def __init__(
        self,
        host_url: str | None = None,
    ) -> None:
        self._host_url = host_url
        self._pool: ConnectionPool | None = None
        self._pool_url: str | None = None
        self._pool_lock = threading.Lock()
        self._deployment_id: str | None = None
        self._deployment_id_lock = threading.Lock()

    @property
    def url(self) -> str | None:
        return self._host_url or os.getenv("LAKEGEN_DATABASE_URL")

    @property
    def configured(self) -> bool:
        return bool(self.url)

    def _get_pool(self, url: str) -> ConnectionPool:
        with self._pool_lock:
            if self._pool is not None and self._pool_url == url:
                return self._pool

            min_size = _pool_setting(
                "LAKEGEN_DATABASE_POOL_MIN_SIZE", _DEFAULT_POOL_MIN_SIZE
            )
            max_size = _pool_setting(
                "LAKEGEN_DATABASE_POOL_MAX_SIZE", _DEFAULT_POOL_MAX_SIZE
            )
            timeout = _pool_setting(
                "LAKEGEN_DATABASE_POOL_TIMEOUT", _DEFAULT_POOL_TIMEOUT
            )
            if min_size > max_size:
                raise ValueError(
                    "LAKEGEN_DATABASE_POOL_MIN_SIZE must not exceed "
                    "LAKEGEN_DATABASE_POOL_MAX_SIZE."
                )

            if self._pool is not None:
                self._pool.close()
                self._pool = None
                self._pool_url = None
            self._pool = ConnectionPool(
                url,
                min_size=min_size,
                max_size=max_size,
                timeout=timeout,
                open=True,
            )
            self._pool_url = url
            return self._pool

    def close(self) -> None:
        """Close and forget the connection pool, if one was opened."""
        with self._pool_lock:
            if self._pool is not None:
                self._pool.close()
                self._pool = None
                self._pool_url = None
            self._deployment_id = None

    @contextmanager
    def transaction(self) -> Iterator[psycopg.Connection]:
        """Yield one connection that commits or rolls back as a unit."""
        url = self.url
        if not url:
            raise RuntimeError(
                "PostgreSQL persistence is not configured; set LAKEGEN_DATABASE_URL."
            )

        try:
            with self._get_pool(url).connection() as connection:
                yield connection
        except PoolTimeout as error:
            raise BaseError(
                ErrorCode.UNAVAILABLE,
                "The database connection pool is busy. Try again in a moment.",
                is_retryable=True,
            ) from error
        except PoolClosed as error:
            raise BaseError(
                ErrorCode.UNAVAILABLE,
                "The database connection pool is closed.",
                is_retryable=True,
            ) from error

    def ensure_schema(self) -> None:
        """Apply migrations and schema files in order. Call at process startup."""
        with self.transaction() as connection:
            # Serialize concurrent startup (for example several API replicas).
            connection.execute(
                "SELECT pg_advisory_xact_lock(%s)",
                (_MIGRATION_LOCK_KEY,),
            )
            migrate(connection)
            for schema_file in sorted(_SCHEMA_PATH.glob("*.sql")):
                for statement in _statements(schema_file.read_text()):
                    connection.execute(statement)

    def deployment_id(self) -> str | None:
        """Return this deployment's generated UUID, cached per process.

        Returns ``None`` when no database is configured; the id lives in the
        ``deployment_meta`` one-row table created by the schema files.
        """
        if not self.configured:
            return None
        if self._deployment_id is not None:
            return self._deployment_id
        with self._deployment_id_lock:
            if self._deployment_id is None:
                with self.transaction() as connection:
                    row = connection.execute(
                        "SELECT id::text FROM deployment_meta LIMIT 1"
                    ).fetchone()
                if row is not None:
                    self._deployment_id = str(row[0])
            return self._deployment_id

    def insert(
        self,
        table_name: str,
        data: Mapping[str, object],
        *,
        returning: str | None = None,
        connection: psycopg.Connection | None = None,
    ) -> dict[str, object] | None:
        """Insert one row, optionally returning columns as a mapping."""
        if not table_name:
            raise ValueError("table_name must not be empty.")
        if not data:
            raise ValueError("data must contain at least one column.")

        if connection is None:
            with self.transaction() as transaction:
                return self.insert(
                    table_name,
                    data,
                    returning=returning,
                    connection=transaction,
                )

        columns = tuple(data)
        statement = sql.SQL("INSERT INTO {} ({}) VALUES ({})").format(
            sql.Identifier(table_name),
            sql.SQL(", ").join(sql.Identifier(column) for column in columns),
            sql.SQL(", ").join(sql.Placeholder() for _ in columns),
        )
        if returning is not None:
            statement += sql.SQL(" RETURNING {}").format(sql.Identifier(returning))

        with connection.cursor(row_factory=dict_row) as cursor:
            cursor.execute(statement, tuple(data[column] for column in columns))
            return cursor.fetchone() if returning is not None else None

    def execute(
        self,
        statement: str,
        parameters: Sequence[object] = (),
        *,
        connection: psycopg.Connection | None = None,
    ) -> None:
        """Execute a parameterized statement."""
        if connection is None:
            with self.transaction() as transaction:
                self.execute(statement, parameters, connection=transaction)
            return

        connection.execute(statement, parameters)

    def fetch_one(
        self,
        statement: str,
        parameters: Sequence[object] = (),
    ) -> dict[str, object] | None:
        """Return one row as a dictionary."""
        with (
            self.transaction() as connection,
            connection.cursor(row_factory=dict_row) as cursor,
        ):
            cursor.execute(statement, parameters)
            return cursor.fetchone()

    def fetch_all(
        self,
        statement: str,
        parameters: Sequence[object] = (),
    ) -> list[dict[str, object]]:
        """Return all rows as dictionaries."""
        with (
            self.transaction() as connection,
            connection.cursor(row_factory=dict_row) as cursor,
        ):
            cursor.execute(statement, parameters)
            return cursor.fetchall()

    def _store(
        self,
        table_name: str,
        data: Mapping[str, object],
    ) -> None:
        self.insert(table_name, data)


persistence = PostgresPersistence()
