from unittest.mock import MagicMock

import pytest
from psycopg.conninfo import conninfo_to_dict
from psycopg_pool import PoolClosed, PoolTimeout

from lakegen.core.error.base import BaseError
from lakegen.core.error.code import ErrorCode
from lakegen.core.persistence import PostgresPersistence
from lakegen.core.persistence.postgres import _statements

_URL = "postgresql://lakegen:lakegen@localhost:5432/lakegen"
_OTHER_URL = "postgresql://lakegen:lakegen@localhost:5432/other"
_FIELDS = {
    "host": "localhost",
    "port": 5432,
    "database": "lakegen",
    "user": "lakegen",
    "password": "lakegen",
}
_ENV_FIELDS = {
    "host": "LAKEGEN_DATABASE_HOST",
    "port": "LAKEGEN_DATABASE_PORT",
    "database": "LAKEGEN_DATABASE_NAME",
    "user": "LAKEGEN_DATABASE_USER",
    "password": "LAKEGEN_DATABASE_PASSWORD",
}


def _persistence() -> PostgresPersistence:
    return PostgresPersistence(**_FIELDS)


def _set_fields(monkeypatch, **overrides) -> None:
    fields = {**_FIELDS, **overrides}
    for key, value in fields.items():
        monkeypatch.setenv(_ENV_FIELDS[key], str(value))


def _clear_fields(monkeypatch) -> None:
    for name in _ENV_FIELDS.values():
        monkeypatch.setenv(name, "")


def _patch_pool(mocker):
    connection = MagicMock()
    cursor = MagicMock()
    connection.cursor.return_value.__enter__.return_value = cursor
    context = MagicMock()
    context.__enter__.return_value = connection
    context.__exit__.return_value = False
    pool = MagicMock()
    pool.connection.return_value = context
    pool_cls = mocker.patch(
        "lakegen.core.persistence.postgres.ConnectionPool",
        return_value=pool,
    )
    return pool_cls, pool, connection, cursor


def test_store_uses_parameterized_insert(mocker) -> None:
    pool_cls, _pool, _connection, cursor = _patch_pool(mocker)

    _persistence()._store("messages", {"session_id": "abc", "content": "hello"})

    pool_cls.assert_called_once_with(
        _URL, min_size=1, max_size=10, timeout=30, open=True
    )
    statement, values = cursor.execute.call_args.args
    assert statement.as_string() == (
        'INSERT INTO "messages" ("session_id", "content") VALUES (%s, %s)'
    )
    assert values == ("abc", "hello")


def test_ensure_schema_applies_schema_sql(mocker) -> None:
    pool_cls, _pool, connection, _cursor = _patch_pool(mocker)

    _persistence().ensure_schema()

    pool_cls.assert_called_once_with(
        _URL, min_size=1, max_size=10, timeout=30, open=True
    )
    statements = [call.args[0] for call in connection.execute.call_args_list]
    assert any("CREATE TABLE IF NOT EXISTS agent_turns" in s for s in statements)
    assert any(
        "CREATE INDEX IF NOT EXISTS agent_turns_session_id_created_at_idx" in s
        for s in statements
    )
    assert any("CREATE TABLE IF NOT EXISTS deployment_meta" in s for s in statements)
    assert any("ON CONFLICT (singleton) DO NOTHING" in s for s in statements)


def test_deployment_id_is_read_once_and_cached(mocker) -> None:
    _pool_cls, _pool, connection, _cursor = _patch_pool(mocker)
    connection.execute.return_value.fetchone.return_value = ("deploy-uuid",)
    persistence = _persistence()

    assert persistence.deployment_id() == "deploy-uuid"
    assert persistence.deployment_id() == "deploy-uuid"
    connection.execute.assert_called_once_with(
        "SELECT id::text FROM deployment_meta LIMIT 1"
    )

    persistence.close()
    persistence.deployment_id()
    assert connection.execute.call_count == 2


def test_deployment_id_is_none_without_database(monkeypatch) -> None:
    _clear_fields(monkeypatch)
    assert PostgresPersistence().deployment_id() is None


def test_statements_ignore_semicolons_in_comments() -> None:
    sql_text = "-- a `;` in a comment\nALTER TABLE t ADD COLUMN a INT;\n"
    assert _statements(sql_text) == ["ALTER TABLE t ADD COLUMN a INT"]


def test_pool_is_created_lazily_and_reused(mocker) -> None:
    pool_cls, pool, _connection, _cursor = _patch_pool(mocker)
    persistence = _persistence()

    pool_cls.assert_not_called()
    with persistence.transaction():
        pass
    with persistence.transaction():
        pass

    pool_cls.assert_called_once()
    assert pool.connection.call_count == 2


def test_pool_recreated_when_url_changes(mocker, monkeypatch) -> None:
    pool_cls, pool, _connection, _cursor = _patch_pool(mocker)
    _set_fields(monkeypatch)
    persistence = PostgresPersistence()

    with persistence.transaction():
        pass
    _set_fields(monkeypatch, database="other")
    with persistence.transaction():
        pass

    assert pool_cls.call_count == 2
    assert [call.args[0] for call in pool_cls.call_args_list] == [
        _URL,
        _OTHER_URL,
    ]
    pool.close.assert_called_once()


def test_close_is_idempotent_and_forgets_pool(mocker) -> None:
    pool_cls, pool, _connection, _cursor = _patch_pool(mocker)
    persistence = _persistence()

    persistence.close()
    with persistence.transaction():
        pass
    persistence.close()
    persistence.close()
    with persistence.transaction():
        pass

    pool.close.assert_called_once()
    assert pool_cls.call_count == 2


def test_pool_settings_are_configurable(mocker, monkeypatch) -> None:
    pool_cls, _pool, _connection, _cursor = _patch_pool(mocker)
    monkeypatch.setenv("LAKEGEN_DATABASE_POOL_MIN_SIZE", "2")
    monkeypatch.setenv("LAKEGEN_DATABASE_POOL_MAX_SIZE", "7")
    monkeypatch.setenv("LAKEGEN_DATABASE_POOL_TIMEOUT", "5")

    with _persistence().transaction():
        pass

    pool_cls.assert_called_once_with(_URL, min_size=2, max_size=7, timeout=5, open=True)


@pytest.mark.parametrize(
    ("name", "value", "message"),
    [
        ("LAKEGEN_DATABASE_POOL_MIN_SIZE", "abc", "must be an integer"),
        ("LAKEGEN_DATABASE_POOL_MAX_SIZE", "0", "at least 1"),
        ("LAKEGEN_DATABASE_POOL_TIMEOUT", "-1", "at least 1"),
    ],
)
def test_invalid_pool_setting_fails_clearly(monkeypatch, name, value, message) -> None:
    monkeypatch.setenv(name, value)
    with (
        pytest.raises(ValueError, match=message),
        _persistence().transaction(),
    ):
        pass


def test_pool_min_greater_than_max_fails_clearly(monkeypatch) -> None:
    monkeypatch.setenv("LAKEGEN_DATABASE_POOL_MIN_SIZE", "5")
    monkeypatch.setenv("LAKEGEN_DATABASE_POOL_MAX_SIZE", "2")
    with (
        pytest.raises(ValueError, match="must not exceed"),
        _persistence().transaction(),
    ):
        pass


@pytest.mark.parametrize(
    ("pool_error", "message"),
    [
        (PoolTimeout(), "pool is busy"),
        (PoolClosed(), "pool is closed"),
    ],
)
def test_pool_errors_become_unavailable(mocker, pool_error, message) -> None:
    _pool_cls, pool, _connection, _cursor = _patch_pool(mocker)
    pool.connection.side_effect = pool_error

    with (
        pytest.raises(BaseError, match=message) as exc_info,
        _persistence().transaction(),
    ):
        pass

    assert exc_info.value.code == ErrorCode.UNAVAILABLE
    assert exc_info.value.is_retryable is True


def test_failed_pool_rebuild_does_not_keep_stale_pool(mocker, monkeypatch) -> None:
    pool_cls, pool, _connection, _cursor = _patch_pool(mocker)
    _set_fields(monkeypatch)
    persistence = PostgresPersistence()
    with persistence.transaction():
        pass

    pool_cls.side_effect = RuntimeError("bad pool config")
    _set_fields(monkeypatch, database="other")
    with (
        pytest.raises(RuntimeError, match="bad pool config"),
        persistence.transaction(),
    ):
        pass
    pool.close.assert_called_once()

    pool_cls.side_effect = None
    with persistence.transaction():
        pass

    assert pool_cls.call_count == 3


def test_ensure_schema_requires_configuration(monkeypatch) -> None:
    _clear_fields(monkeypatch)
    with pytest.raises(RuntimeError, match="LAKEGEN_DATABASE_HOST"):
        PostgresPersistence().ensure_schema()


def test_store_requires_configuration(monkeypatch) -> None:
    _clear_fields(monkeypatch)
    with pytest.raises(RuntimeError, match="LAKEGEN_DATABASE_HOST"):
        PostgresPersistence()._store("messages", {"content": "hello"})


@pytest.mark.parametrize(
    ("table_name", "data", "message"),
    [
        ("", {"content": "hello"}, "table_name"),
        ("messages", {}, "at least one column"),
    ],
)
def test_store_validates_input(table_name, data, message) -> None:
    with pytest.raises(ValueError, match=message):
        _persistence()._store(
            table_name,
            data,
        )


def test_url_encodes_special_characters_in_fields(monkeypatch) -> None:
    _set_fields(
        monkeypatch,
        password="lake/gen@:#%? &",
        user="lake/user",
        database="lake gen",
    )

    url = PostgresPersistence().url

    assert url == (
        "postgresql://lake%2Fuser:lake%2Fgen%40%3A%23%25%3F%20%26"
        "@localhost:5432/lake%20gen"
    )
    parsed = conninfo_to_dict(url)
    assert parsed["user"] == "lake/user"
    assert parsed["password"] == "lake/gen@:#%? &"
    assert parsed["dbname"] == "lake gen"


@pytest.mark.parametrize("missing", list(_FIELDS))
def test_url_requires_every_field(monkeypatch, missing) -> None:
    _set_fields(monkeypatch)
    monkeypatch.setenv(_ENV_FIELDS[missing], "")

    assert PostgresPersistence().url is None
    assert PostgresPersistence().configured is False


def test_url_rejects_invalid_port() -> None:
    persistence = PostgresPersistence(**{**_FIELDS, "port": "abc"})
    with pytest.raises(ValueError, match="LAKEGEN_DATABASE_PORT"):
        assert persistence.url
