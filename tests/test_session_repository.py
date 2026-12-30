from datetime import datetime
from unittest.mock import MagicMock

import pytest

from lakegen.core.error.base import BaseError
from lakegen.core.error.code import ErrorCode
from lakegen.core.persistence import PostgresPersistence
from lakegen.core.persistence.repository.base import Repository
from lakegen.core.persistence.repository.session_repository import SessionRepository


def test_repository_contract_is_abstract() -> None:
    with pytest.raises(TypeError):
        Repository()


def test_set_catalog_name_updates_when_unset() -> None:
    database = MagicMock(spec=PostgresPersistence)
    database.fetch_one.side_effect = [
        {"catalog_name": "prod"},
        None,
    ]

    SessionRepository(database).set_catalog_name("session-1", "prod")

    database.fetch_one.assert_called_once()
    assert "UPDATE sessions" in database.fetch_one.call_args.args[0]


def test_set_catalog_name_rejects_change() -> None:
    database = MagicMock(spec=PostgresPersistence)
    database.fetch_one.side_effect = [
        None,
        {"catalog_name": "prod"},
    ]

    with pytest.raises(BaseError) as exc_info:
        SessionRepository(database).set_catalog_name("session-1", "staging")

    assert exc_info.value.code == ErrorCode.INVALID_ARGUMENT


def test_set_name_if_empty_claims_unnamed_session() -> None:
    database = MagicMock(spec=PostgresPersistence)
    database.fetch_one.return_value = {"name": "Fix the pipeline"}

    assert (
        SessionRepository(database).set_name_if_empty("session-1", "Fix the pipeline")
        == "Fix the pipeline"
    )
    statement, parameters = database.fetch_one.call_args.args
    assert "AND name IS NULL" in statement
    assert parameters == ("Fix the pipeline", "session-1")


def test_set_name_if_empty_keeps_existing_name() -> None:
    database = MagicMock(spec=PostgresPersistence)
    database.fetch_one.return_value = None

    assert SessionRepository(database).set_name_if_empty("session-1", "auto") is None


def test_rename_overwrites_name() -> None:
    database = MagicMock(spec=PostgresPersistence)
    database.fetch_one.return_value = {"name": "Mine"}

    SessionRepository(database).rename("session-1", "Mine")

    statement, parameters = database.fetch_one.call_args.args
    assert "SET name = %s" in statement
    assert "name IS NULL" not in statement
    assert parameters == ("Mine", "session-1")


def test_rename_missing_raises_not_found() -> None:
    database = MagicMock(spec=PostgresPersistence)
    database.fetch_one.return_value = None

    with pytest.raises(BaseError) as exc_info:
        SessionRepository(database).rename("missing", "Mine")

    assert exc_info.value.code == ErrorCode.SESSION_NOT_FOUND


def test_create_inserts_session() -> None:
    database = MagicMock(spec=PostgresPersistence)

    SessionRepository(database).create(
        {"id": "session-1", "owner_id": "user-1", "name": "Test"}
    )

    database.insert.assert_called_once_with(
        "sessions",
        {
            "id": "session-1",
            "owner_id": "user-1",
            "name": "Test",
            "catalog_name": None,
            "parent_id": None,
            "system_prompt": None,
            "compression_prompt": None,
            "compression_model": None,
            "prompt_name": None,
            "model": None,
            "provider": None,
            "context_window": None,
        },
    )


def test_create_persists_parent_id() -> None:
    database = MagicMock(spec=PostgresPersistence)

    SessionRepository(database).create(
        {
            "id": "session-1",
            "owner_id": "user-1",
            "name": "Test",
            "parent_id": "parent-1",
        }
    )

    assert database.insert.call_args.args[1]["parent_id"] == "parent-1"


def test_get_returns_session() -> None:
    database = MagicMock(spec=PostgresPersistence)
    row = {
        "id": "session-1",
        "owner_id": "user-1",
        "name": "Test",
        "created_at": datetime.now(),
    }
    database.fetch_one.return_value = row

    assert SessionRepository(database).get("session-1") == row
    statement, parameters = database.fetch_one.call_args.args
    assert "owner_id" in statement
    assert "parent_id" in statement
    assert "prompt_name" in statement
    assert parameters == ("session-1",)


def test_get_missing_raises_not_found() -> None:
    database = MagicMock(spec=PostgresPersistence)
    database.fetch_one.return_value = None

    with pytest.raises(BaseError) as exc_info:
        SessionRepository(database).get("missing")

    assert exc_info.value.code == ErrorCode.SESSION_NOT_FOUND


def test_exists_queries_by_id() -> None:
    database = MagicMock(spec=PostgresPersistence)
    database.fetch_one.return_value = {"found": 1}

    assert SessionRepository(database).exists("session-1") is True
    database.fetch_one.assert_called_once_with(
        "SELECT 1 AS found FROM sessions WHERE id = %s",
        ("session-1",),
    )


def test_list_is_owner_scoped_and_paginated() -> None:
    database = MagicMock(spec=PostgresPersistence)
    database.fetch_all.return_value = []

    assert (
        SessionRepository(database).list(
            "user-1",
            10,
            10,
        )
        == []
    )
    statement, parameters = database.fetch_all.call_args.args
    assert "WHERE owner_id = %s" in statement
    assert "ORDER BY created_at DESC, id DESC" in statement
    assert "LIMIT %s OFFSET %s" in statement
    assert parameters == ("user-1", 10, 10)


def _transaction_connection(database: MagicMock) -> MagicMock:
    connection = MagicMock()
    cursor = MagicMock()
    connection.cursor.return_value.__enter__.return_value = cursor
    database.transaction.return_value.__enter__.return_value = connection
    return connection, cursor


def test_list_children_returns_direct_children() -> None:
    database = MagicMock(spec=PostgresPersistence)
    database.fetch_all.return_value = [{"id": "child-1"}, {"id": "child-2"}]

    assert SessionRepository(database).list_children("parent-1") == [
        "child-1",
        "child-2",
    ]
    statement, parameters = database.fetch_all.call_args.args
    assert "WHERE parent_id = %s" in statement
    assert "ORDER BY created_at ASC, id ASC" in statement
    assert parameters == ("parent-1",)


def test_list_descendant_ids_walks_recursive_tree() -> None:
    database = MagicMock(spec=PostgresPersistence)
    database.fetch_all.return_value = [{"id": "child"}, {"id": "grandchild"}]

    assert SessionRepository(database).list_descendant_ids("parent") == [
        "child",
        "grandchild",
    ]
    statement, parameters = database.fetch_all.call_args.args
    assert "WITH RECURSIVE subtree" in statement
    assert "JOIN subtree ON child.parent_id = subtree.id" in statement
    assert parameters == ("parent",)


def test_delete_delegates_to_recursive_subtree_delete() -> None:
    database = MagicMock(spec=PostgresPersistence)
    _connection, cursor = _transaction_connection(database)
    cursor.fetchall.side_effect = [
        [{"requested_id": "session-1", "has_requested_ancestor": False}],
        [{"id": "session-1", "depth": 0}],
        [{"id": "session-1"}],
    ]

    assert SessionRepository(database).delete("session-1") is None
    assert database.transaction.called


def test_delete_removes_subtree_turns_then_sessions_deepest_first() -> None:
    database = MagicMock(spec=PostgresPersistence)
    connection, cursor = _transaction_connection(database)
    cursor.fetchall.side_effect = [
        [{"requested_id": "parent", "has_requested_ancestor": False}],
        [
            {"id": "grandchild", "depth": 2},
            {"id": "child", "depth": 1},
            {"id": "parent", "depth": 0},
        ],
        [{"id": "grandchild"}],
        [{"id": "child"}],
        [{"id": "parent"}],
    ]

    assert SessionRepository(database).delete_subtree("parent") == [
        "grandchild",
        "child",
        "parent",
    ]

    database.transaction.assert_called_once()
    database.execute.assert_called_once_with(
        "DELETE FROM agent_turns WHERE session_id = ANY(%s)",
        (["grandchild", "child", "parent"],),
        connection=connection,
    )
    calls = cursor.execute.call_args_list
    assert "WITH RECURSIVE requested" in calls[0].args[0]
    assert calls[0].args[1] == (["parent"], ["parent"])
    assert "WITH RECURSIVE subtree" in calls[1].args[0]
    assert calls[1].args[1] == (["parent"],)
    assert [call.args for call in calls[2:]] == [
        (
            "DELETE FROM sessions WHERE id = ANY(%s) RETURNING id",
            (["grandchild"],),
        ),
        (
            "DELETE FROM sessions WHERE id = ANY(%s) RETURNING id",
            (["child"],),
        ),
        (
            "DELETE FROM sessions WHERE id = ANY(%s) RETURNING id",
            (["parent"],),
        ),
    ]


def test_delete_accepts_multiple_ids_atomically() -> None:
    database = MagicMock(spec=PostgresPersistence)
    connection, cursor = _transaction_connection(database)
    cursor.fetchall.side_effect = [
        [
            {"requested_id": "parent", "has_requested_ancestor": False},
            {"requested_id": "child", "has_requested_ancestor": False},
        ],
        [
            {"id": "parent", "depth": 0},
            {"id": "child", "depth": 0},
        ],
        [{"id": "parent"}, {"id": "child"}],
    ]

    assert SessionRepository(database).delete_subtree(["parent", "child"]) == [
        "parent",
        "child",
    ]

    database.transaction.assert_called_once()
    database.execute.assert_called_once_with(
        "DELETE FROM agent_turns WHERE session_id = ANY(%s)",
        (["parent", "child"],),
        connection=connection,
    )
    assert cursor.execute.call_args.args[1] == (["parent", "child"],)


def test_delete_normalizes_ancestor_and_descendant_roots() -> None:
    database = MagicMock(spec=PostgresPersistence)
    connection, cursor = _transaction_connection(database)
    cursor.fetchall.side_effect = [
        [
            {"requested_id": "root", "has_requested_ancestor": False},
            {"requested_id": "leaf", "has_requested_ancestor": True},
        ],
        [
            {"id": "leaf", "depth": 2},
            {"id": "middle", "depth": 1},
            {"id": "root", "depth": 0},
        ],
        [{"id": "leaf"}],
        [{"id": "middle"}],
        [{"id": "root"}],
    ]

    assert SessionRepository(database).delete_subtree(["root", "leaf"]) == [
        "leaf",
        "middle",
        "root",
    ]

    database.execute.assert_called_once_with(
        "DELETE FROM agent_turns WHERE session_id = ANY(%s)",
        (["leaf", "middle", "root"],),
        connection=connection,
    )
    calls = cursor.execute.call_args_list
    assert "WITH RECURSIVE requested" in calls[0].args[0]
    assert calls[0].args[1] == (["root", "leaf"], ["root", "leaf"])
    assert "WITH RECURSIVE subtree" in calls[1].args[0]
    assert calls[1].args[1] == (["root"],)
    assert [call.args for call in calls[2:]] == [
        (
            "DELETE FROM sessions WHERE id = ANY(%s) RETURNING id",
            (["leaf"],),
        ),
        (
            "DELETE FROM sessions WHERE id = ANY(%s) RETURNING id",
            (["middle"],),
        ),
        (
            "DELETE FROM sessions WHERE id = ANY(%s) RETURNING id",
            (["root"],),
        ),
    ]


def test_delete_missing_raises_not_found() -> None:
    database = MagicMock(spec=PostgresPersistence)
    _connection, cursor = _transaction_connection(database)
    cursor.fetchall.return_value = []

    with pytest.raises(BaseError) as exc_info:
        SessionRepository(database).delete_subtree("missing")

    assert exc_info.value.code == ErrorCode.SESSION_NOT_FOUND
    database.execute.assert_not_called()
    assert len(cursor.execute.call_args_list) == 1
    transaction = database.transaction.return_value
    assert transaction.__exit__.call_args.args[0] is BaseError


def test_delete_rolls_back_all_rows_when_any_id_is_missing() -> None:
    database = MagicMock(spec=PostgresPersistence)
    _connection, cursor = _transaction_connection(database)
    cursor.fetchall.return_value = [
        {"requested_id": "existing", "has_requested_ancestor": False}
    ]

    with pytest.raises(BaseError):
        SessionRepository(database).delete_subtree(["existing", "missing"])

    database.execute.assert_not_called()
    transaction = database.transaction.return_value
    assert transaction.__exit__.call_args.args[0] is BaseError
