"""API / BFF tests with mocked CatalogService and AgentRunner."""

from __future__ import annotations

import asyncio
import hashlib
import logging
import threading
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient

from lakegen.agent import AgentConfig, StopReason
from lakegen.api.app import create_app
from lakegen.api.auth.local import LocalAuth
from lakegen.api.errors import code_for_http_status, error_body_for_code
from lakegen.api.routes import chat as chat_routes
from lakegen.api.run.runner import AgentEvent, AgentEventType, TurnResult
from lakegen.api.schema import TurnRequest
from lakegen.core.catalog.service import CatalogInfo, CatalogSettings
from lakegen.core.error.base import BaseError
from lakegen.core.error.code import ErrorCode
from lakegen.logging_config import configure_logging
from lakegen.session import AgentTurnInfo, NewSession, SessionInfo

_SESSION_ID = "550e8400-e29b-41d4-a716-446655440000"


@pytest.fixture()
def catalogs() -> MagicMock:
    svc = MagicMock()
    svc.list.return_value = [
        CatalogInfo(
            name="prod",
            connected=True,
            lakehouse="iceberg",
            catalog_type="rest",
            warehouse="s3://wh",
        )
    ]
    svc.get.return_value = CatalogInfo(
        name="prod",
        connected=True,
        lakehouse="iceberg",
        catalog_type="rest",
        warehouse="s3://wh",
    )
    svc.add.side_effect = lambda spec: CatalogInfo(
        name=spec.name,
        connected=True,
        lakehouse=spec.lakehouse,
        catalog_type=spec.catalog_type,
        warehouse=spec.warehouse,
    )
    svc.update.side_effect = lambda spec, *, expected_version: CatalogInfo(
        name=spec.name,
        connected=True,
        lakehouse=spec.lakehouse,
        catalog_type=spec.catalog_type,
        warehouse=spec.warehouse,
    )
    svc.get_settings.return_value = CatalogSettings(
        connected=True,
        values={
            "name": "prod",
            "lakehouse": "iceberg",
            "catalog_type": "rest",
            "warehouse": "s3://wh",
            "rest_catalog_url": "https://catalog.example",
            "token": "secret-token",
        },
        version=3,
    )
    return svc


@pytest.fixture()
def agent_runner() -> MagicMock:
    runner = MagicMock()
    runner.create_session.return_value = NewSession(
        id=_SESSION_ID,
        config=AgentConfig(
            model="gpt-4o-mini",
            system_prompt="sys",
            provider="openai",
            max_turns=10,
        ),
    )
    runner.list_sessions.return_value = [
        SessionInfo(
            id=_SESSION_ID,
            name="Test",
            created_at=datetime(2026, 9, 22),
            catalog_name="prod",
        )
    ]

    def _run_turn(
        session_id,
        user_text,
        *,
        owner_id=None,
        catalog_name=None,
        model=None,
        provider=None,
        context_window=None,
        on_event=None,
        cancel_event=None,
    ):
        if on_event is not None:
            on_event(
                AgentEvent(
                    type=AgentEventType.TEXT_DELTA,
                    data={"text": "hello"},
                )
            )
            on_event(
                AgentEvent(
                    type=AgentEventType.TURN_DONE,
                    data={
                        "final_message": "hello",
                        "stop_reason": StopReason.COMPLETED.value,
                    },
                )
            )
        return TurnResult(
            final_message="hello",
            stop_reason=StopReason.COMPLETED,
        )

    runner.run_turn.side_effect = _run_turn
    return runner


@pytest.fixture()
def client(catalogs, agent_runner) -> TestClient:
    app = create_app(
        authenticator=LocalAuth(),
        agent_runner=agent_runner,
        catalogs_service=catalogs,
        cors_origins=["http://localhost:3000"],
        max_in_flight_turns=2,
    )
    return TestClient(app)


def test_health(client: TestClient) -> None:
    res = client.get("/health")
    assert res.status_code == 200
    assert res.json() == {"status": "ok"}


def test_list_catalogs(client: TestClient, catalogs: MagicMock) -> None:
    res = client.get("/v1/catalogs")
    assert res.status_code == 200
    assert res.json() == [
        {
            "name": "prod",
            "connected": True,
            "lakehouse": "iceberg",
            "catalog_type": "rest",
            "warehouse": "s3://wh",
        }
    ]
    catalogs.list.assert_called_once()


def test_add_catalog(client: TestClient, catalogs: MagicMock) -> None:
    body = {
        "lakehouse": "iceberg",
        "catalog_type": "rest",
        "name": "dev",
        "warehouse": "s3://dev",
        "rest_catalog_url": "http://catalog.example",
    }
    res = client.post("/v1/catalogs", json=body)
    assert res.status_code == 201
    assert res.json()["name"] == "dev"
    catalogs.add.assert_called_once()


def test_get_catalog_settings_includes_saved_secrets(
    client: TestClient,
    catalogs: MagicMock,
) -> None:
    res = client.get("/v1/catalogs/prod/settings")
    assert res.status_code == 200
    body = res.json()
    assert body["rest_catalog_url"] == "https://catalog.example"
    assert body["token"] == "secret-token"
    assert body["version"] == 3
    assert "configured_secrets" not in body
    catalogs.get_settings.assert_called_once_with("prod")


def test_update_catalog(client: TestClient, catalogs: MagicMock) -> None:
    body = {
        "lakehouse": "iceberg",
        "catalog_type": "rest",
        "name": "prod",
        "warehouse": "s3://new",
        "rest_catalog_url": "http://catalog.example",
        "token": "rotated-token",
    }
    res = client.put(
        "/v1/catalogs/prod",
        json=body,
        headers={"If-Match": "3"},
    )
    assert res.status_code == 200
    assert res.json()["warehouse"] == "s3://new"
    catalogs.update.assert_called_once()
    spec = catalogs.update.call_args.args[0]
    assert spec.name == "prod"
    assert spec.token == "rotated-token"
    assert catalogs.update.call_args.kwargs == {"expected_version": 3}


def test_update_catalog_accepts_quoted_if_match(
    client: TestClient,
    catalogs: MagicMock,
) -> None:
    body = {
        "lakehouse": "iceberg",
        "catalog_type": "rest",
        "name": "prod",
        "warehouse": "s3://new",
        "rest_catalog_url": "http://catalog.example",
    }
    res = client.put(
        "/v1/catalogs/prod",
        json=body,
        headers={"If-Match": '"3"'},
    )
    assert res.status_code == 200
    assert catalogs.update.call_args.kwargs == {"expected_version": 3}


def test_update_catalog_stale_version_returns_conflict(
    client: TestClient,
    catalogs: MagicMock,
) -> None:
    catalogs.update.side_effect = BaseError(
        ErrorCode.CONFLICT,
        "Catalog changed since it was loaded. Reload it and try again.",
    )
    body = {
        "lakehouse": "iceberg",
        "catalog_type": "rest",
        "name": "prod",
        "warehouse": "s3://new",
        "rest_catalog_url": "http://catalog.example",
    }
    res = client.put(
        "/v1/catalogs/prod",
        json=body,
        headers={"If-Match": "1"},
    )
    assert res.status_code == 409
    assert res.json() == {
        "code": "CONFLICT",
        "message": "Catalog changed since it was loaded. Reload it and try again.",
    }


def test_update_catalog_requires_if_match(
    client: TestClient,
    catalogs: MagicMock,
) -> None:
    body = {
        "lakehouse": "iceberg",
        "catalog_type": "rest",
        "name": "prod",
        "warehouse": "s3://new",
        "rest_catalog_url": "http://catalog.example",
    }
    res = client.put("/v1/catalogs/prod", json=body)
    assert res.status_code == 400
    assert res.json()["code"] == "INVALID_ARGUMENT"
    catalogs.update.assert_not_called()


def test_update_catalog_rejects_invalid_if_match(
    client: TestClient,
    catalogs: MagicMock,
) -> None:
    body = {
        "lakehouse": "iceberg",
        "catalog_type": "rest",
        "name": "prod",
        "warehouse": "s3://new",
        "rest_catalog_url": "http://catalog.example",
    }
    res = client.put(
        "/v1/catalogs/prod",
        json=body,
        headers={"If-Match": "abc"},
    )
    assert res.status_code == 400
    assert res.json() == {
        "code": "INVALID_ARGUMENT",
        "message": "If-Match must be a catalog version.",
    }
    catalogs.update.assert_not_called()


def test_update_catalog_rejects_name_mismatch(
    client: TestClient,
    catalogs: MagicMock,
) -> None:
    body = {
        "lakehouse": "iceberg",
        "catalog_type": "rest",
        "name": "other",
        "warehouse": "s3://new",
        "rest_catalog_url": "http://catalog.example",
    }
    res = client.put(
        "/v1/catalogs/prod",
        json=body,
        headers={"If-Match": "3"},
    )
    assert res.status_code == 400
    assert res.json()["code"] == "INVALID_ARGUMENT"
    catalogs.update.assert_not_called()


def test_add_catalog_invalid(client: TestClient) -> None:
    res = client.post("/v1/catalogs", json={"name": "x"})
    assert res.status_code == 400
    assert res.json() == {
        "code": "INVALID_ARGUMENT",
        "message": "Request validation failed.",
    }


def test_get_catalog_not_found(client: TestClient, catalogs: MagicMock) -> None:
    catalogs.get.side_effect = BaseError(
        ErrorCode.NOT_FOUND,
        "Catalog 'missing' is not registered.",
    )
    res = client.get("/v1/catalogs/missing")
    assert res.status_code == 404
    assert res.json() == {
        "code": "NOT_FOUND",
        "message": "Catalog 'missing' is not registered.",
    }


def test_server_error_hides_internal_error_context(
    client: TestClient, catalogs: MagicMock
) -> None:
    catalogs.get.side_effect = BaseError(
        ErrorCode.CONNECTION_FAILED,
        "Connection to internal-host:8181 failed.",
        details={"credential": "secret"},
    )
    res = client.get("/v1/catalogs/prod")
    assert res.status_code == 502
    assert res.json() == {
        "code": "CONNECTION_FAILED",
        "message": (
            "Could not connect to the catalog. "
            "Check the endpoint, credentials, and warehouse."
        ),
    }


def test_fastapi_http_error_uses_service_error_contract(client: TestClient) -> None:
    res = client.get("/missing")
    assert res.status_code == 404
    assert res.json() == {"code": "NOT_FOUND", "message": "Not Found"}


def test_unsupported_method_is_not_a_server_failure(client: TestClient) -> None:
    res = client.request("PATCH", "/v1/catalogs")
    assert res.status_code == 405
    assert res.json() == {
        "code": "METHOD_NOT_ALLOWED",
        "message": "Method Not Allowed",
    }


def test_delete_catalog(client: TestClient, catalogs: MagicMock) -> None:
    res = client.delete("/v1/catalogs/prod")
    assert res.status_code == 204
    catalogs.delete.assert_called_once_with("prod")


def test_create_session(client: TestClient, agent_runner: MagicMock) -> None:
    res = client.post("/v1/sessions")

    assert res.status_code == 201
    body = res.json()
    assert body["id"] == _SESSION_ID
    assert body["model"] == "gpt-4o-mini"
    assert body["provider"] == "openai"
    assert body["context_window"] == 128_000
    # A caller can check the exact text without receiving it.
    assert body["system_prompt_sha256"] == hashlib.sha256(b"sys").hexdigest()
    assert len(body["compression_prompt_sha256"]) == 64
    agent_runner.create_session.assert_called_once_with(owner_id="local", settings=None)


def test_create_session_forwards_settings(
    client: TestClient, agent_runner: MagicMock
) -> None:
    res = client.post(
        "/v1/sessions",
        json={
            "system_prompt": "be brief",
            "compression_prompt": "keep facts",
            "model": "gpt-4o",
            "provider": "openai",
            "context_window": 64_000,
        },
    )

    assert res.status_code == 201
    settings = agent_runner.create_session.call_args.kwargs["settings"]
    assert settings.system_prompt == "be brief"
    assert settings.compression_prompt == "keep facts"
    assert settings.model == "gpt-4o"
    assert settings.provider == "openai"
    assert settings.context_window == 64_000


def test_create_session_rejects_blank_settings(
    client: TestClient, agent_runner: MagicMock
) -> None:
    for body in (
        {"system_prompt": "   "},
        {"compression_prompt": "   "},
        {"model": "   "},
        {"provider": "   "},
    ):
        res = client.post("/v1/sessions", json=body)
        assert res.status_code == 400
    agent_runner.create_session.assert_not_called()


def test_turn_rejects_blank_model_and_provider(
    client: TestClient, agent_runner: MagicMock
) -> None:
    for body in (
        {"text": "hi", "model": "   "},
        {"text": "hi", "provider": "   "},
    ):
        res = client.post(f"/v1/sessions/{_SESSION_ID}/turns", json=body)
        assert res.status_code == 400
    agent_runner.run_turn.assert_not_called()


def test_list_sessions_uses_fixed_page_and_offset(
    client: TestClient,
    agent_runner: MagicMock,
) -> None:
    res = client.get("/v1/sessions?offset=10", headers={"X-User": "alice"})

    assert res.status_code == 200
    assert res.json() == [
        {
            "id": _SESSION_ID,
            "name": "Test",
            "created_at": "2026-09-22T00:00:00",
            "catalog_name": "prod",
        }
    ]
    agent_runner.list_sessions.assert_called_once_with(
        owner_id="alice",
        offset=10,
    )


def test_list_sessions_rejects_negative_offset(
    client: TestClient,
    agent_runner: MagicMock,
) -> None:
    res = client.get("/v1/sessions?offset=-1")

    assert res.status_code == 400
    agent_runner.list_sessions.assert_not_called()


def test_delete_session(client: TestClient, agent_runner: MagicMock) -> None:
    res = client.delete(f"/v1/sessions/{_SESSION_ID}")
    assert res.status_code == 204
    agent_runner.delete_session.assert_called_once_with(_SESSION_ID, owner_id="local")


def test_delete_session_passes_x_user(
    client: TestClient, agent_runner: MagicMock
) -> None:
    res = client.delete(f"/v1/sessions/{_SESSION_ID}", headers={"X-User": "alice"})
    assert res.status_code == 204
    agent_runner.delete_session.assert_called_once_with(_SESSION_ID, owner_id="alice")


def test_rename_session(client: TestClient, agent_runner: MagicMock) -> None:
    res = client.patch(
        f"/v1/sessions/{_SESSION_ID}",
        json={"name": "  My session  "},
        headers={"X-User": "alice"},
    )

    assert res.status_code == 204
    # The wire model strips surrounding whitespace before the runner sees it.
    agent_runner.rename_session.assert_called_once_with(
        _SESSION_ID, "My session", owner_id="alice"
    )


def test_rename_session_rejects_blank_name(
    client: TestClient, agent_runner: MagicMock
) -> None:
    res = client.patch(f"/v1/sessions/{_SESSION_ID}", json={"name": "   "})

    assert res.status_code == 400
    assert res.json()["code"] == ErrorCode.INVALID_ARGUMENT.value
    agent_runner.rename_session.assert_not_called()


def test_local_auth_x_user_header(client: TestClient, agent_runner: MagicMock) -> None:
    res = client.post("/v1/sessions", headers={"X-User": "alice"})
    assert res.status_code == 201
    agent_runner.create_session.assert_called_once_with(owner_id="alice", settings=None)


def test_list_turns(client: TestClient, agent_runner: MagicMock) -> None:
    agent_runner.list_turns.return_value = [
        AgentTurnInfo(
            id="turn-1",
            created_at=datetime(2026, 9, 22),
            result={
                "final_message": "hello",
                "stop_reason": "completed",
                "turn_messages": {"messages": [{"role": "user", "content": "hi"}]},
            },
        )
    ]
    res = client.get(
        f"/v1/sessions/{_SESSION_ID}/turns?offset=0&limit=20",
        headers={"X-User": "alice"},
    )
    assert res.status_code == 200
    assert res.json() == [
        {
            "id": "turn-1",
            "created_at": "2026-09-22T00:00:00",
            "result": {
                "final_message": "hello",
                "stop_reason": "completed",
                "turn_messages": {"messages": [{"role": "user", "content": "hi"}]},
            },
            "summary": None,
            "summary_kind": None,
            "context_tokens": None,
            "context_source": None,
        }
    ]
    agent_runner.list_turns.assert_called_once_with(
        _SESSION_ID,
        owner_id="alice",
        offset=0,
        limit=20,
    )


def test_turn_sse(client: TestClient, agent_runner: MagicMock) -> None:
    with client.stream(
        "POST",
        f"/v1/sessions/{_SESSION_ID}/turns",
        json={
            "text": "hi",
            "catalog_name": "prod",
            "model": "test-model",
        },
    ) as res:
        assert res.status_code == 200
        body = "".join(res.iter_text())

    assert "event: text_delta" in body
    assert "event: turn_done" in body
    assert '"text": "hello"' in body
    agent_runner.run_turn.assert_called_once()
    kwargs = agent_runner.run_turn.call_args.kwargs
    assert agent_runner.run_turn.call_args.args[0] == _SESSION_ID
    assert agent_runner.run_turn.call_args.args[1] == "hi"
    assert kwargs["owner_id"] == "local"
    assert kwargs["catalog_name"] == "prod"
    assert kwargs["model"] == "test-model"
    assert kwargs["context_window"] is None


def test_turn_stream_wait_does_not_use_worker_threads(
    client: TestClient, agent_runner: MagicMock, monkeypatch
) -> None:
    import asyncio
    import time

    real_to_thread = asyncio.to_thread
    workers: list[object] = []

    async def tracking(func, /, *args, **kwargs):
        workers.append(func)
        return await real_to_thread(func, *args, **kwargs)

    monkeypatch.setattr(asyncio, "to_thread", tracking)

    def _slow_turn(
        session_id,
        user_text,
        *,
        owner_id=None,
        catalog_name=None,
        model=None,
        provider=None,
        context_window=None,
        on_event=None,
        cancel_event=None,
    ):
        time.sleep(0.25)
        on_event(AgentEvent(type=AgentEventType.TEXT_DELTA, data={"text": "hello"}))
        on_event(
            AgentEvent(
                type=AgentEventType.TURN_DONE,
                data={
                    "final_message": "hello",
                    "stop_reason": "completed",
                    "model": "test-model",
                    "provider": "openai",
                    "context_window": 1000,
                },
            )
        )

    agent_runner.run_turn.side_effect = _slow_turn
    with client.stream(
        "POST",
        f"/v1/sessions/{_SESSION_ID}/turns",
        json={"text": "hi", "catalog_name": "prod"},
    ) as res:
        body = "".join(res.iter_text())

    assert "event: text_delta" in body
    assert "event: turn_done" in body
    # Only the turn itself runs in a worker thread; waiting for events is async.
    assert len(workers) == 1


def test_turn_sse_error(client: TestClient, agent_runner: MagicMock, caplog) -> None:
    def _boom(*_a, **_k):
        raise BaseError(ErrorCode.SESSION_NOT_FOUND, "Session not found.")

    agent_runner.run_turn.side_effect = _boom
    with client.stream(
        "POST",
        f"/v1/sessions/{_SESSION_ID}/turns",
        json={"text": "hi", "catalog_name": "prod"},
    ) as res:
        assert res.status_code == 200
        body = "".join(res.iter_text())

    assert "event: error" in body
    assert '"message": "Session not found."' in body
    assert f'"code": "{ErrorCode.SESSION_NOT_FOUND.value}"' in body
    assert [r for r in caplog.records if r.name == "lakegen.api.routes.chat"] == []


def test_turn_sse_unexpected_error_returns_generic_error(
    client: TestClient, agent_runner: MagicMock, caplog
) -> None:
    configure_logging()
    caplog.set_level(logging.ERROR)
    secret_text = "SECRET USER MESSAGE"
    inner = ValueError(f"provider echoed {secret_text}")
    error = RuntimeError(f"worker crashed on {secret_text}")
    error.__cause__ = inner
    agent_runner.run_turn.side_effect = error
    with client.stream(
        "POST",
        f"/v1/sessions/{_SESSION_ID}/turns",
        json={"text": secret_text, "catalog_name": "prod"},
    ) as res:
        assert res.status_code == 200
        body = "".join(res.iter_text())

    assert "event: error" in body
    assert '"message": "Something went wrong. Try again in a moment."' in body
    assert secret_text not in body
    records = [r for r in caplog.records if r.name == "lakegen.api.routes.chat"]
    assert len(records) == 1
    assert records[0].levelno == logging.ERROR
    assert records[0].exc_info is not None
    assert _SESSION_ID in records[0].getMessage()
    assert secret_text not in caplog.text
    assert "RuntimeError" in caplog.text
    assert "ValueError" in caplog.text


def test_unexpected_server_error_returns_safe_500_without_app_log(
    client: TestClient, catalogs: MagicMock, caplog
) -> None:
    configure_logging()
    caplog.set_level(logging.ERROR, logger="lakegen.api.errors")
    secret = "SECRET DB PASSWORD"
    catalogs.list.side_effect = RuntimeError(f"unexpected failure with {secret}")
    unraising_client = TestClient(client.app, raise_server_exceptions=False)

    res = unraising_client.get("/v1/catalogs")

    assert res.status_code == 500
    assert res.json() == {
        "code": ErrorCode.INTERNAL.value,
        "message": "Something went wrong. Try again in a moment.",
    }
    assert [r for r in caplog.records if r.name == "lakegen.api.errors"] == []
    assert secret not in caplog.text


def test_local_run_adapter_create_and_turn() -> None:
    from lakegen.api.run.local import LocalRunAdapter
    from lakegen.session import SessionManager

    manager = MagicMock(spec=SessionManager)
    session = MagicMock()
    session.id = _SESSION_ID
    session.state.owner_id = "alice"
    manager.create.return_value = NewSession(
        id=_SESSION_ID,
        config=AgentConfig(
            model="m", system_prompt="test", provider="openai", max_turns=3
        ),
    )

    def _send(
        text,
        *,
        catalog_name=None,
        model=None,
        provider=None,
        context_window=None,
        stream=False,
        on_chunk=None,
        cancel_event=None,
    ):
        if on_chunk is not None:
            from lakegen.inference import StreamChunk

            on_chunk(StreamChunk(text="yo"))
            on_chunk(StreamChunk(done=True))
        return MagicMock(
            result=MagicMock(
                final_message="yo",
                stop_reason=StopReason.COMPLETED,
            ),
            config=AgentConfig(
                model="turned-model",
                provider="turned-provider",
                max_turns=1,
                context_window=128_000,
            ),
        )

    session.send.side_effect = _send
    manager.get.return_value = session
    manager.set_name_if_empty.return_value = "hi"

    adapter = LocalRunAdapter(manager=manager)
    created = adapter.create_session(owner_id="alice")
    assert created.id == _SESSION_ID
    manager.create.assert_called_once()
    assert manager.create.call_args.kwargs["owner_id"] == "alice"

    events: list[AgentEvent] = []
    result = adapter.run_turn(
        _SESSION_ID,
        "hi",
        owner_id="alice",
        catalog_name="prod",
        model="m",
        on_event=events.append,
        cancel_event=threading.Event(),
    )
    assert result.final_message == "yo"
    session.send.assert_called_once()
    assert session.send.call_args.kwargs["catalog_name"] == "prod"
    assert session.send.call_args.kwargs["model"] == "m"
    assert [e.type for e in events] == [
        AgentEventType.SESSION_NAMED,
        AgentEventType.TEXT_DELTA,
        AgentEventType.TURN_DONE,
    ]
    assert events[0].data == {"id": _SESSION_ID, "name": "hi"}
    # The completion reports the settings the turn ran on.
    assert events[2].data["model"] == "turned-model"
    assert events[2].data["provider"] == "turned-provider"
    assert events[2].data["context_window"] == 128_000
    # The name is claimed before inference, from this turn's message.
    manager.set_name_if_empty.assert_called_once_with(_SESSION_ID, "hi")


def test_local_run_adapter_skips_session_named_when_already_named() -> None:
    from lakegen.api.run.local import LocalRunAdapter
    from lakegen.session import SessionManager

    manager = MagicMock(spec=SessionManager)
    session = MagicMock()
    session.state.owner_id = "alice"
    session.send.return_value = MagicMock(
        result=MagicMock(final_message="yo", stop_reason=StopReason.COMPLETED)
    )
    manager.get.return_value = session
    manager.set_name_if_empty.return_value = None

    events: list[AgentEvent] = []
    LocalRunAdapter(manager=manager).run_turn(
        _SESSION_ID,
        "second turn",
        owner_id="alice",
        on_event=events.append,
        cancel_event=threading.Event(),
    )

    assert AgentEventType.SESSION_NAMED not in [e.type for e in events]


def test_local_run_adapter_rename_session_checks_owner() -> None:
    from lakegen.api.run.local import LocalRunAdapter
    from lakegen.session import SessionManager

    manager = MagicMock(spec=SessionManager)
    session = MagicMock()
    session.state.owner_id = "alice"
    manager.get.return_value = session
    adapter = LocalRunAdapter(manager=manager)

    adapter.rename_session(_SESSION_ID, "Mine", owner_id="alice")
    manager.rename.assert_called_once_with(_SESSION_ID, "Mine")

    with pytest.raises(BaseError) as exc_info:
        adapter.rename_session(_SESSION_ID, "Mine", owner_id="bob")
    assert exc_info.value.code == ErrorCode.SESSION_NOT_FOUND


def test_local_run_adapter_rejects_non_owner_delete() -> None:
    from lakegen.api.run.local import LocalRunAdapter
    from lakegen.session import SessionManager

    manager = MagicMock(spec=SessionManager)
    session = MagicMock()
    session.state.owner_id = "alice"
    manager.get.return_value = session

    adapter = LocalRunAdapter(manager=manager)
    with pytest.raises(BaseError) as exc_info:
        adapter.delete_session(_SESSION_ID, owner_id="bob")
    assert exc_info.value.code == ErrorCode.SESSION_NOT_FOUND
    manager.delete.assert_not_called()


def test_local_run_adapter_rejects_non_owner_turn() -> None:
    from lakegen.api.run.local import LocalRunAdapter
    from lakegen.session import SessionManager

    manager = MagicMock(spec=SessionManager)
    session = MagicMock()
    session.state.owner_id = "alice"
    manager.get.return_value = session

    adapter = LocalRunAdapter(manager=manager)
    with pytest.raises(BaseError) as exc_info:
        adapter.run_turn(
            _SESSION_ID, "hi", owner_id="bob", cancel_event=threading.Event()
        )
    assert exc_info.value.code == ErrorCode.SESSION_NOT_FOUND
    session.send.assert_not_called()


def test_ambiguous_http_statuses_never_guess_a_domain_code() -> None:
    assert code_for_http_status(404) == ErrorCode.NOT_FOUND
    assert code_for_http_status(405) == ErrorCode.METHOD_NOT_ALLOWED
    assert code_for_http_status(429) == ErrorCode.RATE_LIMITED
    assert code_for_http_status(500) == ErrorCode.INTERNAL
    assert code_for_http_status(502) == ErrorCode.INTERNAL
    assert code_for_http_status(504) == ErrorCode.CONNECTION_TIMEOUT


def test_server_error_public_messages_are_code_specific_and_safe() -> None:
    server_codes = (
        ErrorCode.CONNECTION_FAILED,
        ErrorCode.CONNECTION_TIMEOUT,
        ErrorCode.UNAVAILABLE,
        ErrorCode.INFERENCE_FAILED,
        ErrorCode.KEYRING,
        ErrorCode.JSON,
        ErrorCode.INTERNAL,
    )
    messages = {
        code: error_body_for_code(code, "internal-host:8181 secret").message
        for code in server_codes
    }
    assert all("secret" not in message for message in messages.values())
    assert all("internal-host" not in message for message in messages.values())
    assert len(set(messages.values())) == len(messages)
    assert error_body_for_code(ErrorCode.NOT_FOUND, "Catalog missing.").message == (
        "Catalog missing."
    )


def test_turn_sse_missing_provider_is_not_session_expiry(
    client: TestClient, agent_runner: MagicMock
) -> None:
    def _boom(*_a, **_k):
        raise BaseError(
            ErrorCode.PROVIDER_NOT_FOUND,
            "Inference provider 'missing' doesn't exist.",
        )

    agent_runner.run_turn.side_effect = _boom
    with client.stream(
        "POST",
        f"/v1/sessions/{_SESSION_ID}/turns",
        json={"text": "hi", "catalog_name": "prod"},
    ) as res:
        assert res.status_code == 200
        body = "".join(res.iter_text())

    assert f'"code": "{ErrorCode.PROVIDER_NOT_FOUND.value}"' in body
    assert "Inference provider 'missing' doesn't exist." in body
    assert ErrorCode.SESSION_NOT_FOUND.value not in body


def test_list_turns_session_not_found_has_specific_code(
    client: TestClient, agent_runner: MagicMock
) -> None:
    agent_runner.list_turns.side_effect = BaseError(
        ErrorCode.SESSION_NOT_FOUND,
        "Session 'missing' not found.",
    )
    res = client.get("/v1/sessions/missing/turns")
    assert res.status_code == 404
    assert res.json() == {
        "code": ErrorCode.SESSION_NOT_FOUND.value,
        "message": "Session 'missing' not found.",
    }


class _FakeRequest:
    def __init__(self) -> None:
        self.disconnected = False

    async def is_disconnected(self) -> bool:
        return self.disconnected


async def _stream_turn(agent_runner, request: _FakeRequest):
    return await chat_routes.run_turn(
        _SESSION_ID,
        TurnRequest(text="hi", catalog_name="prod"),
        request,
        SimpleNamespace(id="local"),
        agent_runner,
        SimpleNamespace(max_in_flight_turns=1),
    )


async def _consume_turn(response) -> None:
    async for _chunk in response.body_iterator:
        pass


def test_disconnect_while_turn_running_keeps_slot_until_worker_exits(
    monkeypatch,
) -> None:
    monkeypatch.setattr(chat_routes, "_turn_semaphore", None)
    monkeypatch.setattr(chat_routes, "_turn_semaphore_limit", None)
    monkeypatch.setattr(chat_routes, "_QUEUE_POLL_S", 0.01)
    entered = threading.Event()
    release = threading.Event()
    cancel_events: list[threading.Event] = []

    class Runner:
        def run_turn(self, *_args, cancel_event: threading.Event, **_kwargs) -> None:
            cancel_events.append(cancel_event)
            entered.set()
            assert release.wait(2)

    async def scenario() -> None:
        request = _FakeRequest()
        response = await _stream_turn(Runner(), request)
        task = asyncio.create_task(_consume_turn(response))
        await asyncio.to_thread(entered.wait, 2)
        request.disconnected = True
        await asyncio.to_thread(cancel_events[0].wait, 2)

        assert cancel_events[0].is_set()
        assert not task.done()
        semaphore = chat_routes._get_turn_semaphore(1)
        assert semaphore.locked()

        release.set()
        await asyncio.wait_for(task, 2)
        assert not semaphore.locked()

    asyncio.run(scenario())


def test_disconnect_while_waiting_for_capacity_never_runs_turn(monkeypatch) -> None:
    monkeypatch.setattr(chat_routes, "_turn_semaphore", None)
    monkeypatch.setattr(chat_routes, "_turn_semaphore_limit", None)
    monkeypatch.setattr(chat_routes, "_QUEUE_POLL_S", 0.01)
    entered = threading.Event()
    release = threading.Event()
    cancel_events: list[threading.Event] = []

    class Runner:
        def run_turn(self, *_args, cancel_event: threading.Event, **_kwargs) -> None:
            cancel_events.append(cancel_event)
            if len(cancel_events) == 1:
                entered.set()
                assert release.wait(2)

    async def scenario() -> None:
        first_request = _FakeRequest()
        first = await _stream_turn(Runner(), first_request)
        first_task = asyncio.create_task(_consume_turn(first))
        await asyncio.to_thread(entered.wait, 2)

        waiting_request = _FakeRequest()
        waiting = await _stream_turn(Runner(), waiting_request)
        waiting_task = asyncio.create_task(_consume_turn(waiting))
        semaphore = chat_routes._get_turn_semaphore(1)
        while not semaphore._waiters:
            await asyncio.sleep(0.001)

        waiting_request.disconnected = True
        await asyncio.sleep(0.05)
        assert first_task.done() is False

        release.set()
        await asyncio.wait_for(asyncio.gather(first_task, waiting_task), 2)

        assert len(cancel_events) == 1
        assert cancel_events[0].is_set()
        assert not semaphore.locked()

    asyncio.run(scenario())


def test_app_shutdown_closes_persistence_pool(client: TestClient, mocker) -> None:
    close = mocker.patch("lakegen.api.app.persistence.close")
    with TestClient(client.app):
        pass
    close.assert_called_once_with()
