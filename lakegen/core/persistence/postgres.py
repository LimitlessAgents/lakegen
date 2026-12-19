import logging
import os
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from functools import wraps
from pathlib import Path

import psycopg
from psycopg import sql
from psycopg.errors import UniqueViolation
from psycopg.rows import dict_row

from lakegen.core.error.base import BaseError
from lakegen.core.persistence.migrations import migrate
from lakegen.logging_config import log_error_once

_SCHEMA_PATH = Path(__file__).with_name("schema")
logger = logging.getLogger(__name__)


def _log_persistence_errors(fn):
    @wraps(fn)
    def wrapped(self, *args, **kwargs):
        try:
            return fn(self, *args, **kwargs)
        except (BaseError, UniqueViolation, TypeError, ValueError):
            raise
        except Exception as error:
            log_error_once(
                logger,
                "Persistence operation %s failed.",
                fn.__name__,
                error=error,
            )
            raise

    return wrapped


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

    @property
    def url(self) -> str | None:
        return self._host_url or os.getenv("LAKEGEN_DATABASE_URL")

    @property
    def configured(self) -> bool:
        return bool(self.url)

    @contextmanager
    def transaction(self) -> Iterator[psycopg.Connection]:
        """Yield one connection that commits or rolls back as a unit."""
        if not self.url:
            raise RuntimeError(
                "PostgreSQL persistence is not configured; set LAKEGEN_DATABASE_URL."
            )

        try:
            with psycopg.connect(self.url) as connection:
                yield connection
        except (BaseError, UniqueViolation, TypeError, ValueError):
            raise
        except Exception as error:
            log_error_once(
                logger,
                "Persistence transaction failed.",
                error=error,
            )
            raise

    @_log_persistence_errors
    def ensure_schema(self) -> None:
        """Apply migrations and schema files in order. Call at process startup."""
        with self.transaction() as connection:
            migrate(connection)
            for schema_file in sorted(_SCHEMA_PATH.glob("*.sql")):
                for statement in _statements(schema_file.read_text()):
                    connection.execute(statement)

    @_log_persistence_errors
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

    @_log_persistence_errors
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

    @_log_persistence_errors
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

    @_log_persistence_errors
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
