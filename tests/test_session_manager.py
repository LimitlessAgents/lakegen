"""Tests for lakegen.session.manager.SessionManager."""

import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import datetime
from unittest.mock import MagicMock
from uuid import UUID

import pytest

from lakegen.agent import (
    AgentConfig,
    AgentLoopFailure,
    AgentLoopResult,
    Conversation,
    StopReason,
)
from lakegen.core.config import EnvConfig
from lakegen.core.error.base import BaseError
from lakegen.core.error.code import ErrorCode
from lakegen.core.persistence import PostgresPersistence
from lakegen.inference import Message, Role, TokenUsage
from lakegen.prompt import COMPRESSION_PROMPT, SYSTEM_PROMPT
from lakegen.session import Environment, SessionManager, derive_session_name
from tests.conftest import open_session


@pytest.fixture()
def registered_catalog():
    return "prod"


def _config(**overrides) -> AgentConfig:
    base = {
        "model": "test-model",
        "system_prompt": "test",
        "provider": "openai",
        "max_turns": 3,
    }
    base.update(overrides)
    return AgentConfig(**base)


_OWNER = "test-user"


def _env():
    catalogs = MagicMock()

    def require(name):
        if name == "missing":
            raise BaseError(ErrorCode.NOT_FOUND, "Catalog is not registered.")

    catalogs.require.side_effect = require
    persistence = MagicMock(spec=PostgresPersistence)
    persistence.configured = False
    return replace(
        Environment.default(),
        catalog_service=catalogs,
        persistence=persistence,
        session_repository=MagicMock(),
        agent_turn_repository=MagicMock(),
    )


def test_create_get_list(registered_catalog, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.delenv("OPENAI_MODEL", raising=False)
    monkeypatch.delenv("COMPRESSION_MODEL", raising=False)
    monkeypatch.delenv("LAKEGEN_CONTEXT_WINDOW", raising=False)
    env = _env()
    mgr = SessionManager(env=env)
    a_id = mgr.create(_config(), owner_id=_OWNER, catalog_name=registered_catalog).id
    b_id = mgr.create(_config(), owner_id=_OWNER, catalog_name=registered_catalog).id
    a = mgr.get(a_id)
    b = mgr.get(b_id)
    created_at = datetime.now()
    env.session_repository.list.return_value = [
        {
            "id": b_id,
            "name": None,
            "catalog_name": registered_catalog,
            "created_at": created_at,
        },
        {
            "id": a_id,
            "name": "First",
            "catalog_name": registered_catalog,
            "created_at": created_at,
        },
    ]

    assert env.session_repository.create.call_count == 2
    # Defaults are stored as NULL so a later default change still applies.
    stored = {
        "owner_id": _OWNER,
        "catalog_name": registered_catalog,
        "parent_id": None,
        "system_prompt": "test",
        "compression_prompt": None,
        "compression_model": None,
        # An explicit ``None`` prompt name is stored as "" because NULL means
        # "use the current default".
        "prompt_name": "",
        "model": "test-model",
        "provider": None,
        "context_window": None,
    }
    env.session_repository.create.assert_any_call({"id": a_id, **stored})
    env.session_repository.create.assert_any_call({"id": b_id, **stored})
    assert mgr.get(a_id) is a
    assert mgr.get(b_id) is b
    listed = mgr.list(owner_id=_OWNER)
    assert [session.id for session in listed] == [b.id, a.id]
    assert all(session.catalog_name == registered_catalog for session in listed)
    env.session_repository.list.assert_called_once_with(_OWNER, 0, 10)
    assert a.state.catalog_name == registered_catalog
    env.persistence.ensure_schema.assert_called_once_with()


def test_session_manager_requires_database() -> None:
    with pytest.raises(RuntimeError, match="LAKEGEN_DATABASE_URL"):
        SessionManager()


def test_list_does_not_block_create(registered_catalog):
    env = _env()
    mgr = SessionManager(env=env)
    query_started = threading.Event()
    release_query = threading.Event()

    def list_rows(*_args):
        query_started.set()
        assert release_query.wait(timeout=1)
        return []

    env.session_repository.list.side_effect = list_rows

    list_thread = threading.Thread(
        target=lambda: mgr.list(owner_id=_OWNER),
    )
    list_thread.start()
    assert query_started.wait(timeout=1)

    create_finished = threading.Event()

    def create_while_listing() -> None:
        mgr.create(
            _config(),
            owner_id=_OWNER,
            catalog_name=registered_catalog,
        )
        create_finished.set()

    create_thread = threading.Thread(target=create_while_listing)
    create_thread.start()
    assert create_finished.wait(timeout=1)

    release_query.set()
    list_thread.join(timeout=2)
    create_thread.join(timeout=2)


def test_list_uses_requested_offset():
    env = _env()
    mgr = SessionManager(env=env)
    env.session_repository.list.return_value = []

    assert mgr.list(owner_id=_OWNER, offset=10) == []
    env.session_repository.list.assert_called_once_with(_OWNER, 10, 10)


def test_list_turns_requires_persisted_owner():
    env = _env()
    mgr = SessionManager(env=env)
    env.session_repository.get.return_value = {
        "id": "session-1",
        "owner_id": _OWNER,
    }
    created_at = datetime.now()
    env.agent_turn_repository.list.return_value = [
        {"id": "turn-1", "created_at": created_at, "result": {}}
    ]

    turns = mgr.list_turns(
        "session-1",
        owner_id=_OWNER,
        offset=10,
        limit=20,
    )

    assert [turn.id for turn in turns] == ["turn-1"]
    env.agent_turn_repository.list.assert_called_once_with("session-1", 10, 20)


def test_list_turns_hides_another_owners_session():
    env = _env()
    mgr = SessionManager(env=env)
    env.session_repository.get.return_value = {
        "id": "session-1",
        "owner_id": "another-user",
    }

    with pytest.raises(BaseError) as exc_info:
        mgr.list_turns("session-1", owner_id=_OWNER)

    assert exc_info.value.code == ErrorCode.SESSION_NOT_FOUND
    env.agent_turn_repository.list.assert_not_called()


def test_create_does_not_register_session_when_persistence_fails(
    registered_catalog,
):
    env = _env()
    env.session_repository.create.side_effect = RuntimeError("database unavailable")
    mgr = SessionManager(env=env)

    with pytest.raises(RuntimeError, match="database unavailable"):
        mgr.create(_config(), owner_id=_OWNER, catalog_name=registered_catalog)

    env.session_repository.list.return_value = []
    assert mgr.list(owner_id=_OWNER) == []


def test_create_without_catalog(registered_catalog):
    mgr = SessionManager(env=_env())
    session = open_session(mgr, _config(), owner_id=_OWNER)
    assert session.state.catalog_name is None
    assert session.state.owner_id == _OWNER


def test_send_requires_catalog_on_first_turn(registered_catalog):
    mgr = SessionManager(env=_env())
    session = open_session(mgr, _config(), owner_id=_OWNER)
    with pytest.raises(BaseError, match="catalog_name is required"):
        session.send("hello")


def test_create_unknown_catalog_raises(registered_catalog):
    mgr = SessionManager(env=_env())
    with pytest.raises(BaseError, match="not registered"):
        mgr.create(_config(), owner_id=_OWNER, catalog_name="missing")


def test_create_rejects_unknown_provider(registered_catalog):
    env = _env()
    mgr = SessionManager(env=env)

    with pytest.raises(BaseError) as exc_info:
        mgr.create(_config(provider="nope"), owner_id=_OWNER)

    assert exc_info.value.code == ErrorCode.PROVIDER_NOT_FOUND
    env.session_repository.create.assert_not_called()


def test_send_rejects_unknown_provider(registered_catalog):
    mgr = SessionManager(env=_env())
    session = open_session(
        mgr,
        _config(),
        owner_id=_OWNER,
        catalog_name=registered_catalog,
    )

    with pytest.raises(BaseError, match="doesn't exist") as exc_info:
        session.send("hello", provider="nope")

    assert exc_info.value.code == ErrorCode.PROVIDER_NOT_FOUND
    assert session.state.config.provider == "openai"


def test_failed_turn_keeps_requested_config(registered_catalog, monkeypatch):
    env = _env()
    env.agent_turn_repository.create.return_value = 1
    mgr = SessionManager(env=env)
    session = open_session(
        mgr,
        _config(),
        owner_id=_OWNER,
        catalog_name=registered_catalog,
    )
    loop_result = AgentLoopResult(
        final_message="",
        turn_messages=Conversation(
            messages=[
                Message(
                    role=Role.ASSISTANT,
                    content="partial",
                    tokens=TokenUsage(
                        prompt_tokens=10,
                        completion_tokens=5,
                        total_tokens=15,
                    ),
                )
            ]
        ),
        stop_reason=StopReason.INTERNAL_ERROR,
    )

    def fail_invoke(**kwargs):
        raise AgentLoopFailure(loop_result, RuntimeError("boom"))

    monkeypatch.setattr(session._loop, "invoke", fail_invoke)

    with pytest.raises(RuntimeError, match="boom"):
        session.send("hello", model="other-model", context_window=64_000)

    assert session.state.config.model == "other-model"
    assert session.state.config.context_window == 64_000
    stored = env.agent_turn_repository.create.call_args.args[0]
    assert stored["model"] == "other-model"
    assert stored["context_window"] == 64_000
    assert session.state.messages.messages[0].tokens is not None


def test_spawn_inherits_catalog(registered_catalog):
    env = _env()
    mgr = SessionManager(env=env)
    parent = open_session(
        mgr, _config(), owner_id=_OWNER, catalog_name=registered_catalog
    )
    child = mgr.get(parent.spawn(_config(system_prompt="child")))

    assert child.parent_id == parent.id
    assert child.id in parent.state.children
    assert child.env is parent.env
    assert child.state.catalog_name == registered_catalog
    assert child.state.messages.messages == []
    assert env.session_repository.create.call_args.args[0]["parent_id"] == parent.id


def test_delete_keeps_registry_when_persistence_fails(registered_catalog):
    env = _env()
    mgr = SessionManager(env=env)
    parent = open_session(
        mgr, _config(), owner_id=_OWNER, catalog_name=registered_catalog
    )
    child = mgr.get(parent.spawn(_config()))
    env.session_repository.delete_subtree.side_effect = RuntimeError(
        "database unavailable"
    )

    with pytest.raises(RuntimeError, match="database unavailable"):
        mgr.delete(child.id)

    assert mgr.get(child.id) is child
    assert mgr.get(parent.id) is parent
    assert child.state.closed is False


def test_delete_removes_only_requested_session(registered_catalog):
    env = _env()
    mgr = SessionManager(env=env)
    parent = open_session(
        mgr, _config(), owner_id=_OWNER, catalog_name=registered_catalog
    )
    child = mgr.get(parent.spawn(_config()))

    mgr.delete(child.id)

    env.session_repository.delete_subtree.assert_called_once_with(child.id)
    env.session_repository.list_descendant_ids.assert_called_once_with(child.id)
    assert child.id not in parent.state.children
    env.session_repository.get.side_effect = BaseError(
        ErrorCode.NOT_FOUND,
        "missing",
    )
    with pytest.raises(BaseError):
        mgr.get(child.id)
    assert mgr.get(parent.id) is parent


def test_get_missing_raises(registered_catalog):
    env = _env()
    env.session_repository.get.side_effect = BaseError(
        ErrorCode.NOT_FOUND,
        "missing",
    )
    mgr = SessionManager(env=env)
    with pytest.raises(BaseError):
        mgr.get("00000000-0000-0000-0000-000000000099")


def test_create_with_missing_parent_raises(registered_catalog):
    env = _env()
    env.session_repository.get.side_effect = BaseError(
        ErrorCode.NOT_FOUND,
        "missing parent",
    )
    mgr = SessionManager(env=env)
    with pytest.raises(BaseError):
        mgr.create(
            _config(),
            owner_id=_OWNER,
            catalog_name=registered_catalog,
            parent_id="00000000-0000-0000-0000-000000000042",
        )


def test_delete_closes_session_so_send_and_spawn_fail(registered_catalog):
    mgr = SessionManager(env=_env())
    session = open_session(
        mgr, _config(), owner_id=_OWNER, catalog_name=registered_catalog
    )

    mgr.delete(session.id)

    assert session.state.closed is True
    with pytest.raises(BaseError, match="closed"):
        session.send("hello")
    with pytest.raises(BaseError, match="closed"):
        session.spawn(_config())


def test_delete_closes_cached_descendants(registered_catalog):
    env = _env()
    mgr = SessionManager(env=env)
    parent = open_session(
        mgr, _config(), owner_id=_OWNER, catalog_name=registered_catalog
    )
    child = mgr.get(parent.spawn(_config()))
    grandchild = mgr.get(child.spawn(_config()))
    other = open_session(
        mgr, _config(), owner_id=_OWNER, catalog_name=registered_catalog
    )
    env.session_repository.list_descendant_ids.return_value = [
        grandchild.id,
        child.id,
    ]

    mgr.delete(parent.id)

    assert parent.state.closed is True
    assert child.state.closed is True
    assert grandchild.state.closed is True
    assert other.state.closed is False
    env.session_repository.list_descendant_ids.assert_called_once_with(parent.id)
    env.session_repository.delete_subtree.assert_called_once_with(parent.id)
    env.session_repository.get.side_effect = BaseError(
        ErrorCode.NOT_FOUND,
        "missing",
    )
    for session_id in (parent.id, child.id, grandchild.id):
        with pytest.raises(BaseError):
            mgr.get(session_id)
    assert mgr.get(other.id) is other


def test_delete_subtree_failure_restores_cached_descendants(registered_catalog):
    env = _env()
    mgr = SessionManager(env=env)
    parent = open_session(
        mgr, _config(), owner_id=_OWNER, catalog_name=registered_catalog
    )
    child = mgr.get(parent.spawn(_config()))
    grandchild = mgr.get(child.spawn(_config()))
    env.session_repository.list_descendant_ids.return_value = [
        grandchild.id,
        child.id,
    ]
    env.session_repository.delete_subtree.side_effect = RuntimeError(
        "database unavailable"
    )

    with pytest.raises(RuntimeError, match="database unavailable"):
        mgr.delete(parent.id)

    assert parent.state.closed is False
    assert child.state.closed is False
    assert grandchild.state.closed is False
    assert mgr.get(parent.id) is parent
    assert mgr.get(child.id) is child
    assert mgr.get(grandchild.id) is grandchild
    assert child.id in parent.state.children
    assert grandchild.id in child.state.children
    env.session_repository.delete_subtree.assert_called_once_with(parent.id)


def test_close_blocks_further_send_and_spawn(registered_catalog):
    mgr = SessionManager(env=_env())
    session = open_session(
        mgr, _config(), owner_id=_OWNER, catalog_name=registered_catalog
    )

    session.close()

    assert session.state.closed is True
    with pytest.raises(BaseError, match="closed"):
        session.send("hello")
    with pytest.raises(BaseError, match="closed"):
        session.spawn(_config())
    # Still registered until delete; close alone does not unregister.
    assert mgr.get(session.id) is session


def test_delete_blocks_descendant_spawn_and_send_before_deleting_rows(
    registered_catalog,
):
    env = _env()
    mgr = SessionManager(env=env)
    parent = open_session(
        mgr,
        _config(),
        owner_id=_OWNER,
        catalog_name=registered_catalog,
    )
    child = mgr.get(parent.spawn(_config()))
    env.session_repository.list_descendant_ids.return_value = [child.id]
    deleting_rows = threading.Event()
    release_delete = threading.Event()

    def delete_rows(_ids) -> None:
        deleting_rows.set()
        assert release_delete.wait(timeout=2)

    env.session_repository.delete_subtree.side_effect = delete_rows
    executor = ThreadPoolExecutor(max_workers=1)
    future = executor.submit(mgr.delete, parent.id)
    try:
        assert deleting_rows.wait(timeout=1)

        with pytest.raises(BaseError, match="closed"):
            child.spawn(_config())
        with pytest.raises(BaseError, match="not found"):
            child.send("hello")
    finally:
        release_delete.set()
        executor.shutdown(wait=True)

    future.result(timeout=2)


def test_delete_blocks_child_creation_during_descendant_lookup(
    registered_catalog,
):
    env = _env()
    mgr = SessionManager(env=env)
    parent = open_session(
        mgr,
        _config(),
        owner_id=_OWNER,
        catalog_name=registered_catalog,
    )
    lookup_started = threading.Event()
    release_lookup = threading.Event()
    deleting_rows = threading.Event()
    release_delete = threading.Event()

    def list_descendants(session_id):
        assert session_id == parent.id
        lookup_started.set()
        assert release_lookup.wait(timeout=2)
        return []

    def delete_rows(_ids):
        deleting_rows.set()
        assert release_delete.wait(timeout=2)
        return []

    env.session_repository.list_descendant_ids.side_effect = list_descendants
    env.session_repository.delete_subtree.side_effect = delete_rows
    create_started = threading.Event()
    create_errors: list[BaseError] = []

    def create_child() -> None:
        create_started.set()
        try:
            mgr.create(_config(), owner_id=_OWNER, parent_id=parent.id)
        except BaseError as error:
            create_errors.append(error)

    executor = ThreadPoolExecutor(max_workers=2)
    try:
        delete_future = executor.submit(mgr.delete, parent.id)
        assert lookup_started.wait(timeout=1)
        create_future = executor.submit(create_child)
        assert create_started.wait(timeout=1)
        time.sleep(0.05)
        assert not create_future.done()

        release_lookup.set()
        assert deleting_rows.wait(timeout=1)
        create_future.result(timeout=1)
        assert len(create_errors) == 1
        assert isinstance(create_errors[0], BaseError)
        assert "not found" in str(create_errors[0])
        env.session_repository.create.assert_called_once()
    finally:
        release_lookup.set()
        release_delete.set()
        executor.shutdown(wait=True)

    delete_future.result(timeout=2)


def test_delete_waits_for_active_descendant_before_deleting_rows(
    registered_catalog,
):
    env = _env()
    mgr = SessionManager(env=env)
    parent = open_session(
        mgr,
        _config(),
        owner_id=_OWNER,
        catalog_name=registered_catalog,
    )
    child = mgr.get(parent.spawn(_config()))
    lookup_finished = threading.Event()

    def list_descendants(_session_id):
        lookup_finished.set()
        return [child.id]

    env.session_repository.list_descendant_ids.side_effect = list_descendants
    holding = threading.Event()
    release = threading.Event()

    def hold_child_lock() -> None:
        with child._lock:
            holding.set()
            release.wait(timeout=5)

    holder = threading.Thread(target=hold_child_lock)
    holder.start()
    assert holding.wait(timeout=1)

    delete_done = threading.Event()

    def do_delete() -> None:
        mgr.delete(parent.id)
        delete_done.set()

    deleter = threading.Thread(target=do_delete)
    deleter.start()
    try:
        assert lookup_finished.wait(timeout=1)
        time.sleep(0.05)
        assert not delete_done.is_set()
        assert child.state.closed is False
        env.session_repository.delete_subtree.assert_not_called()
    finally:
        release.set()
        holder.join(timeout=2)
        deleter.join(timeout=2)

    assert delete_done.is_set()
    assert child.state.closed is True
    assert parent.state.closed is True
    env.session_repository.delete_subtree.assert_called_once_with(parent.id)


def test_delete_quiesces_session_without_blocking_unrelated_sessions(
    registered_catalog,
):
    env = _env()
    mgr = SessionManager(env=env)
    active = open_session(
        mgr, _config(), owner_id=_OWNER, catalog_name=registered_catalog
    )
    other = open_session(
        mgr, _config(), owner_id=_OWNER, catalog_name=registered_catalog
    )

    holding = threading.Event()
    release = threading.Event()

    def hold_session_lock() -> None:
        with active._lock:
            holding.set()
            release.wait(timeout=5)

    holder = threading.Thread(target=hold_session_lock)
    holder.start()
    assert holding.wait(timeout=1)

    delete_done = threading.Event()

    def do_delete() -> None:
        mgr.delete(active.id)
        delete_done.set()

    deleter = threading.Thread(target=do_delete)
    deleter.start()

    time.sleep(0.05)
    assert not delete_done.is_set()
    assert active.state.closed is False
    with pytest.raises(BaseError, match="not found"):
        mgr.get(active.id)
    assert mgr.get(other.id) is other
    created_id = mgr.create(
        _config(), owner_id=_OWNER, catalog_name=registered_catalog
    ).id
    created = mgr.get(created_id)
    assert mgr.get(created_id) is created

    release.set()
    holder.join(timeout=2)
    deleter.join(timeout=2)
    assert delete_done.is_set()
    assert active.state.closed is True
    env.session_repository.get.side_effect = BaseError(
        ErrorCode.NOT_FOUND,
        "missing",
    )
    with pytest.raises(BaseError):
        mgr.get(active.id)


def test_delete_closes_evicted_session_when_pinned(registered_catalog):
    env = _env()
    mgr = SessionManager(env=env, cache_size=1)
    evicted = open_session(
        mgr,
        _config(),
        owner_id=_OWNER,
        catalog_name=registered_catalog,
    )
    mgr.create(_config(), owner_id=_OWNER, catalog_name=registered_catalog)

    mgr.pin_session(evicted.id, evicted)
    mgr.delete(evicted.id)

    assert evicted.state.closed is True


def test_pin_session_rejects_deleted_session(registered_catalog):
    env = _env()
    mgr = SessionManager(env=env, cache_size=1)
    session = open_session(
        mgr,
        _config(),
        owner_id=_OWNER,
        catalog_name=registered_catalog,
    )
    session_id = session.id
    mgr.create(_config(), owner_id=_OWNER, catalog_name=registered_catalog)

    mgr.delete(session_id)
    env.session_repository.exists.return_value = False
    with pytest.raises(BaseError, match="not found"):
        mgr.pin_session(session_id, session)


def test_get_does_not_cache_session_deleted_during_hydrate(registered_catalog):
    env = _env()
    mgr = SessionManager(env=env)
    session_id = "00000000-0000-0000-0000-000000000001"
    created_at = datetime.now()
    env.session_repository.get.return_value = {
        "id": session_id,
        "owner_id": _OWNER,
        "catalog_name": registered_catalog,
        "created_at": created_at,
    }
    env.session_repository.exists.return_value = False

    with pytest.raises(BaseError, match="not found"):
        mgr.get(session_id)

    env.session_repository.exists.assert_called_once_with(session_id)


def test_get_concurrent_hydrate_returns_same_session(registered_catalog):
    env = _env()
    mgr = SessionManager(env=env)
    session_id = "00000000-0000-0000-0000-000000000001"
    created_at = datetime.now()
    env.session_repository.get.return_value = {
        "id": session_id,
        "owner_id": _OWNER,
        "catalog_name": registered_catalog,
        "created_at": created_at,
    }
    hydrate_calls = 0
    release_hydrate = threading.Event()

    def slow_list(*_args, **_kwargs):
        nonlocal hydrate_calls
        hydrate_calls += 1
        if hydrate_calls == 1:
            release_hydrate.wait(timeout=2)
        return []

    env.agent_turn_repository.list.side_effect = slow_list

    first: list = []

    def first_get() -> None:
        first.append(mgr.get(session_id))

    thread = threading.Thread(target=first_get)
    thread.start()
    time.sleep(0.05)
    second = mgr.get(session_id)
    release_hydrate.set()
    thread.join(timeout=2)

    assert hydrate_calls == 1
    assert first[0] is second


def test_get_hydrates_persisted_session(registered_catalog):
    env = _env()
    mgr = SessionManager(env=env, cache_size=8)
    created_at = datetime.now()
    session_id = "00000000-0000-0000-0000-000000000001"
    env.session_repository.get.return_value = {
        "id": session_id,
        "owner_id": _OWNER,
        "catalog_name": registered_catalog,
        "created_at": created_at,
    }
    env.agent_turn_repository.latest_with_summary.return_value = None
    env.agent_turn_repository.list.return_value = [
        {
            "id": "turn-1",
            "created_at": created_at,
            "result": {
                "final_message": "ok",
                "stop_reason": "completed",
                "turn_messages": {
                    "messages": [
                        {
                            "role": "user",
                            "content": "hello",
                            "tool_calls": None,
                            "tool_call_id": None,
                            "tool_name": None,
                        }
                    ]
                },
            },
        }
    ]

    session = mgr.get(session_id)

    assert session.state.owner_id == _OWNER
    assert session.state.catalog_name == registered_catalog
    assert [message.content for message in session.state.messages.messages] == ["hello"]
    env.agent_turn_repository.list.assert_called_once_with(session_id, 0, None)


def test_hydrate_restores_parent_id_and_children(registered_catalog):
    env = _env()
    mgr = SessionManager(env=env, cache_size=8)
    session_id = "00000000-0000-0000-0000-000000000010"
    parent_id = "00000000-0000-0000-0000-000000000011"
    env.session_repository.get.return_value = {
        "id": session_id,
        "owner_id": _OWNER,
        "catalog_name": registered_catalog,
        "parent_id": UUID(parent_id),
        "created_at": datetime.now(),
    }
    env.session_repository.list_children.return_value = [
        "00000000-0000-0000-0000-000000000012",
        "00000000-0000-0000-0000-000000000013",
    ]
    env.agent_turn_repository.latest_with_summary.return_value = None
    env.agent_turn_repository.list.return_value = []

    session = mgr.get(session_id)

    assert session.parent_id == parent_id
    assert session.state.children == [
        "00000000-0000-0000-0000-000000000012",
        "00000000-0000-0000-0000-000000000013",
    ]
    env.session_repository.list_children.assert_called_once_with(session_id)


def test_create_stores_prompt_name_including_an_explicit_none(registered_catalog):
    env = _env()
    mgr = SessionManager(env=env)

    mgr.create(
        _config(prompt_name="custom-registry"),
        owner_id=_OWNER,
        catalog_name=registered_catalog,
    )
    assert (
        env.session_repository.create.call_args.args[0]["prompt_name"]
        == "custom-registry"
    )

    mgr.create(
        _config(prompt_name=None),
        owner_id=_OWNER,
        catalog_name=registered_catalog,
    )
    assert env.session_repository.create.call_args.args[0]["prompt_name"] == ""

    mgr.create(
        _config(prompt_name="lakegen-system"),
        owner_id=_OWNER,
        catalog_name=registered_catalog,
    )
    assert env.session_repository.create.call_args.args[0]["prompt_name"] is None


@pytest.mark.parametrize(
    ("stored", "expected"),
    [
        ("custom-registry", "custom-registry"),
        ("", None),
        (None, "lakegen-system"),
    ],
)
def test_hydrate_restores_prompt_name(
    registered_catalog,
    stored: str | None,
    expected: str | None,
):
    env = _env()
    mgr = SessionManager(env=env, cache_size=8)
    session_id = "00000000-0000-0000-0000-000000000006"
    env.session_repository.get.return_value = {
        "id": session_id,
        "owner_id": _OWNER,
        "catalog_name": registered_catalog,
        "created_at": datetime.now(),
        "prompt_name": stored,
    }
    env.agent_turn_repository.latest_with_summary.return_value = None
    env.agent_turn_repository.list.return_value = []

    assert mgr.get(session_id).state.config.prompt_name == expected


def test_hydrate_restores_prompts_and_the_last_turn_inference(registered_catalog):
    """Prompts are fixed for the session; inference follows the newest turn."""
    env = _env()
    mgr = SessionManager(env=env, cache_size=8)
    session_id = "00000000-0000-0000-0000-000000000002"
    env.session_repository.get.return_value = {
        "id": session_id,
        "owner_id": _OWNER,
        "catalog_name": registered_catalog,
        "created_at": datetime.now(),
        "system_prompt": "custom system",
        "compression_prompt": "custom compression",
    }
    env.agent_turn_repository.latest_with_summary.return_value = None
    env.agent_turn_repository.list.return_value = [
        {
            "id": "turn-1",
            "created_at": datetime.now(),
            "result": {
                "final_message": "ok",
                "stop_reason": "completed",
                "turn_messages": {"messages": []},
            },
            "model": "other-model",
            "provider": "other-provider",
            "context_window": 64_000,
        }
    ]

    config = mgr.get(session_id).state.config

    assert config.system_prompt == "custom system"
    assert config.compression_prompt == "custom compression"
    assert config.model == "other-model"
    assert config.provider == "other-provider"
    assert config.context_window == 64_000


def test_hydrate_falls_back_to_session_settings_when_turn_has_none(
    registered_catalog,
):
    env = _env()
    mgr = SessionManager(env=env, cache_size=8)
    session_id = "00000000-0000-0000-0000-000000000005"
    env.session_repository.get.return_value = {
        "id": session_id,
        "owner_id": _OWNER,
        "catalog_name": registered_catalog,
        "created_at": datetime.now(),
        "system_prompt": None,
        "compression_prompt": None,
        "model": "chosen-model",
        "provider": "openai",
        "context_window": 128_000,
    }
    env.agent_turn_repository.latest_with_summary.return_value = None
    env.agent_turn_repository.list.return_value = [
        {
            "id": "turn-1",
            "created_at": datetime.now(),
            "result": {
                "final_message": "ok",
                "stop_reason": "completed",
                "turn_messages": {"messages": []},
            },
            "model": None,
            "provider": None,
            "context_window": None,
        }
    ]

    config = mgr.get(session_id).state.config

    assert config.model == "chosen-model"
    assert config.provider == "openai"
    assert config.context_window == 128_000


def test_hydrate_uses_the_creation_settings_before_the_first_turn(
    registered_catalog,
):
    env = _env()
    mgr = SessionManager(env=env, cache_size=8)
    session_id = "00000000-0000-0000-0000-000000000004"
    env.session_repository.get.return_value = {
        "id": session_id,
        "owner_id": _OWNER,
        "catalog_name": registered_catalog,
        "created_at": datetime.now(),
        "system_prompt": None,
        "compression_prompt": None,
        "model": "chosen-model",
        "provider": "chosen-provider",
        "context_window": 128_000,
    }
    env.agent_turn_repository.latest_with_summary.return_value = None
    env.agent_turn_repository.list.return_value = []

    config = mgr.get(session_id).state.config

    assert config.model == "chosen-model"
    assert config.provider == "chosen-provider"
    assert config.context_window == 128_000


def test_hydrate_falls_back_to_defaults_for_an_old_session(
    registered_catalog, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.delenv("OPENAI_MODEL", raising=False)
    env = _env()
    mgr = SessionManager(env=env, cache_size=8)
    session_id = "00000000-0000-0000-0000-000000000003"
    env.session_repository.get.return_value = {
        "id": session_id,
        "owner_id": _OWNER,
        "catalog_name": registered_catalog,
        "created_at": datetime.now(),
        "system_prompt": None,
        "compression_prompt": None,
    }
    env.agent_turn_repository.latest_with_summary.return_value = None
    env.agent_turn_repository.list.return_value = []

    config = mgr.get(session_id).state.config

    assert config.system_prompt == SYSTEM_PROMPT
    assert config.compression_prompt == COMPRESSION_PROMPT
    assert config.model == "o3"
    assert config.context_window == 200_000


def test_get_hydrates_persisted_session_with_compression(registered_catalog):
    env = _env()
    mgr = SessionManager(env=env, cache_size=8)
    created_at = datetime.now()
    session_id = "00000000-0000-0000-0000-000000000001"
    env.session_repository.get.return_value = {
        "id": session_id,
        "owner_id": _OWNER,
        "catalog_name": registered_catalog,
        "created_at": created_at,
    }
    env.agent_turn_repository.latest_with_summary.return_value = {
        "id": 10,
        "summary": "Compressed summary of previous conversation",
        "summary_kind": "history",
        "context_tokens": 500,
        "context_source": "estimated",
        "created_at": created_at,
    }
    env.agent_turn_repository.list_where.return_value = [
        {
            "id": 11,
            "created_at": datetime.now(),
            "result": {
                "final_message": "table info",
                "stop_reason": "completed",
                "turn_messages": {
                    "messages": [
                        {
                            "role": "user",
                            "content": "show table schema",
                            "tool_calls": None,
                            "tool_call_id": None,
                            "tool_name": None,
                        },
                        {
                            "role": "assistant",
                            "content": "schema is ...",
                            "tool_calls": None,
                            "tool_call_id": None,
                            "tool_name": None,
                            "tokens": {
                                "prompt_tokens": 10,
                                "completion_tokens": 5,
                                "total_tokens": 15,
                            },
                        },
                    ]
                },
            },
        }
    ]

    session = mgr.get(session_id)

    env.agent_turn_repository.latest_with_summary.assert_called_once_with(session_id)
    env.agent_turn_repository.list_where.assert_called_once_with(
        session_id,
        "id > %s",
        (10,),
    )
    env.agent_turn_repository.list.assert_not_called()

    messages = session.state.messages.messages
    assert len(messages) == 3
    assert messages[0].content == "Compressed summary of previous conversation"
    assert messages[0].is_summary is True
    assert messages[1].content == "show table schema"
    assert messages[2].content == "schema is ..."
    # Restored usage reports describe another request, so they are dropped.
    assert messages[2].tokens is None


def test_hydrate_keeps_only_the_summary_when_no_turn_follows(registered_catalog):
    env = _env()
    mgr = SessionManager(env=env, cache_size=8)
    created_at = datetime.now()
    session_id = "00000000-0000-0000-0000-000000000001"
    env.session_repository.get.return_value = {
        "id": session_id,
        "owner_id": _OWNER,
        "catalog_name": registered_catalog,
        "created_at": created_at,
    }
    env.agent_turn_repository.latest_with_summary.return_value = {
        "id": 10,
        "summary": "Compressed summary of previous conversation",
        "summary_kind": "history",
        "created_at": created_at,
        "model": "other-model",
        "provider": "other-provider",
        "context_window": 64_000,
    }
    env.agent_turn_repository.list_where.return_value = []

    session = mgr.get(session_id)

    # The summary row is the newest turn, so it holds the settings to resume.
    assert session.state.config.model == "other-model"
    assert session.state.config.provider == "other-provider"
    assert session.state.config.context_window == 64_000

    messages = session.state.messages.messages
    assert [message.content for message in messages] == [
        "Compressed summary of previous conversation"
    ]
    assert messages[0].is_summary is True
    # Raw turns are the replay source; hydration never writes new rows.
    env.agent_turn_repository.create.assert_not_called()


def test_pin_session_does_not_replace_fresher_cached_session(registered_catalog):
    env = _env()
    mgr = SessionManager(env=env, cache_size=1)
    stale = open_session(
        mgr,
        _config(),
        owner_id=_OWNER,
        catalog_name=registered_catalog,
    )
    session_id = stale.id
    mgr.create(_config(), owner_id=_OWNER, catalog_name=registered_catalog)

    created_at = datetime.now()
    env.session_repository.get.return_value = {
        "id": session_id,
        "owner_id": _OWNER,
        "catalog_name": registered_catalog,
        "created_at": created_at,
    }
    env.agent_turn_repository.list.return_value = []

    fresh = mgr.get(session_id)
    assert fresh is not stale

    mgr.pin_session(session_id, stale)
    assert mgr.get(session_id) is fresh


def test_get_hydration_does_not_block_other_sessions(registered_catalog):
    env = _env()
    mgr = SessionManager(env=env)
    slow_id = "00000000-0000-0000-0000-000000000001"
    hydrate_started = threading.Event()
    release_hydrate = threading.Event()

    def get_row(session_id: str):
        return {
            "id": session_id,
            "owner_id": _OWNER,
            "catalog_name": registered_catalog,
            "created_at": datetime.now(),
        }

    env.session_repository.get.side_effect = get_row

    def list_turns(session_id: str, *_args, **_kwargs):
        if session_id == slow_id:
            hydrate_started.set()
            assert release_hydrate.wait(timeout=2)
        return []

    env.agent_turn_repository.list.side_effect = list_turns

    hydrator = threading.Thread(target=lambda: mgr.get(slow_id))
    hydrator.start()
    assert hydrate_started.wait(timeout=2)

    other_id = mgr.create(_config(), owner_id=_OWNER, catalog_name=registered_catalog)
    other = mgr.get(other_id)
    assert other.id == other_id

    release_hydrate.set()
    hydrator.join(timeout=2)


def test_delete_blocks_spawn_and_send_before_deleting_rows(registered_catalog):
    env = _env()
    mgr = SessionManager(env=env)
    session = open_session(
        mgr,
        _config(),
        owner_id=_OWNER,
        catalog_name=registered_catalog,
    )
    deleting_rows = threading.Event()
    release_delete = threading.Event()

    def delete_rows(_ids) -> None:
        deleting_rows.set()
        assert release_delete.wait(timeout=2)

    env.session_repository.delete_subtree.side_effect = delete_rows
    deleter = threading.Thread(target=lambda: mgr.delete(session.id))
    deleter.start()
    assert deleting_rows.wait(timeout=1)

    with pytest.raises(BaseError, match="closed"):
        session.spawn(_config())
    with pytest.raises(BaseError, match="not found"):
        session.send("hello")

    release_delete.set()
    deleter.join(timeout=2)
    assert not deleter.is_alive()


def test_create_uses_injected_env_config() -> None:
    config = EnvConfig(
        base_url="https://openrouter.ai/api/v1",
        model="injected-model",
        provider="openai",
    )
    mgr = SessionManager(env=_env(), config=config)

    session = mgr.get(mgr.create(owner_id=_OWNER).id)

    assert session.state.config.model == "injected-model"
    assert session.state.config.provider == "openai"
    assert session.state.config.base_url == "https://openrouter.ai/api/v1"


def test_env_config_base_url_reaches_the_turn(monkeypatch: pytest.MonkeyPatch) -> None:
    """The endpoint resolved by ``EnvConfig`` is what the agent loop is asked to use."""
    mgr = SessionManager(
        env=_env(),
        config=EnvConfig(
            base_url="https://proxy.example/v1", model="m", provider="openai"
        ),
    )
    session = mgr.get(mgr.create(owner_id=_OWNER, catalog_name="prod").id)

    seen: list[AgentConfig] = []

    def fake_invoke(**kwargs):
        seen.append(kwargs["agent_config"])
        return AgentLoopResult(
            final_message="ok",
            turn_messages=Conversation(messages=[]),
            stop_reason=StopReason.COMPLETED,
        )

    monkeypatch.setattr(session._loop, "invoke", fake_invoke)
    session.send("hello", model="other-model")

    assert len(seen) == 1
    # The turn overrides the model but keeps the session's endpoint.
    assert seen[0].model == "other-model"
    assert seen[0].base_url == "https://proxy.example/v1"


def test_base_url_defaults_to_none_without_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("OPENAI_BASE_URL", raising=False)
    mgr = SessionManager(env=_env())

    session = mgr.get(mgr.create(owner_id=_OWNER).id)

    assert session.state.config.base_url is None


def test_create_falls_back_to_default_model(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("OPENAI_MODEL", raising=False)
    mgr = SessionManager(env=_env())

    session = mgr.get(mgr.create(owner_id=_OWNER).id)

    assert session.state.config.model == "o3"
    assert session.state.config.provider == "openai"


def test_session_creation_uses_default_model(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OPENAI_MODEL", "custom-openai-model")
    mgr = SessionManager(env=_env())
    session_id = mgr.create(owner_id=_OWNER).id
    session = mgr.get(session_id)
    assert session.state.config.model == "custom-openai-model"
    assert session.state.config.provider == "openai"


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("hi", "hi"),
        ("  fix   the\npipeline  ", "fix the pipeline"),
        ("Fix the broken nightly pipeline run", "Fix the broken…"),
        ("abcdefghijklmnopqrstuvwxyz", "abcdefghijklmnopqrst…"),
        ("   ", ""),
    ],
)
def test_derive_session_name(text: str, expected: str) -> None:
    assert derive_session_name(text) == expected
