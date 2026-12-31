"""Tests for process logging setup and remaining P0 log sites."""

from __future__ import annotations

import importlib
import logging
import threading
import time
import urllib.error
import urllib.request
from dataclasses import replace
from unittest.mock import MagicMock

import uvicorn
from fastapi.testclient import TestClient

from lakegen import logging_config
from lakegen.agent import AgentConfig, AgentLoopFailure, StopReason
from lakegen.api.app import create_app
from lakegen.api.auth.local import LocalAuth
from lakegen.api.run.local import LocalRunAdapter
from lakegen.core.catalog.service import CatalogService
from lakegen.core.persistence import PostgresPersistence
from lakegen.core.persistence.repository.agent_turn_repository import (
    AgentTurnRepository,
)
from lakegen.core.persistence.repository.catalog_repository import CatalogRepository
from lakegen.helper import phoenix as tracing
from lakegen.inference import StreamChunk
from lakegen.logging_config import format_exception_without_messages
from lakegen.session import Environment, SessionManager
from lakegen.session.context import ContextMeasurement

_SESSION_ID = "550e8400-e29b-41d4-a716-446655440000"


def test_exception_logging_redacts_messages_notes_and_chained_causes(
    caplog, capsys
) -> None:
    logging_config.configure_logging()
    secret = "sk-live-TOP-SECRET"
    inner = ValueError(f"provider echoed {secret}")
    inner.add_note(f"submitted prompt {secret}")
    try:
        raise RuntimeError(f"outer message {secret}") from inner
    except RuntimeError as error:
        logging.getLogger("lakegen.test").warning("operation failed", exc_info=error)

    err = capsys.readouterr().err
    assert secret not in err
    assert secret not in caplog.text
    assert "Traceback (most recent call last):" in err
    assert "RuntimeError" in err
    assert "ValueError" in err
    assert "direct cause" in err
    assert "raise RuntimeError" not in err


def test_format_exception_without_messages_handles_context_chain() -> None:
    secret = "secret-context-text"
    try:
        try:
            raise ValueError(f"inner {secret}")
        except ValueError:
            raise RuntimeError(f"outer {secret}")
    except RuntimeError as error:
        rendered = format_exception_without_messages(
            (type(error), error, error.__traceback__)
        )

    assert secret not in rendered
    assert "ValueError" in rendered
    assert "RuntimeError" in rendered
    assert "another exception occurred" in rendered


def test_format_exception_without_messages_walks_nested_groups() -> None:
    secret = "secret-group-text"
    try:
        try:
            raise ValueError(f"leaf {secret}")
        except ValueError as leaf:
            raise KeyError(f"middle {secret}") from leaf
    except KeyError as middle:
        inner_group = ExceptionGroup(
            f"inner group {secret}",
            [middle, TypeError(f"typed {secret}")],
        )
    outer_group = ExceptionGroup(
        f"outer group {secret}",
        [inner_group, RuntimeError(f"last {secret}")],
    )

    rendered = format_exception_without_messages(
        (type(outer_group), outer_group, outer_group.__traceback__)
    )

    assert secret not in rendered
    assert "ExceptionGroup" in rendered
    assert "ValueError" in rendered
    assert "KeyError" in rendered
    assert "TypeError" in rendered
    assert "RuntimeError" in rendered
    assert "Traceback (most recent call last):" in rendered


def _real_runner_client(router, *, agent_turn_repository=None):
    persistence = MagicMock(spec=PostgresPersistence)
    persistence.configured = False
    context_engine = MagicMock()
    context_engine.measure.return_value = ContextMeasurement(
        total=10, history=10, turn=0, source="estimated"
    )
    session_repository = MagicMock()
    session_repository.exists.return_value = True
    session_repository.set_name_if_empty.return_value = None
    if agent_turn_repository is None:
        agent_turn_repository = MagicMock()
        agent_turn_repository.create.return_value = 10
        agent_turn_repository.latest_id.return_value = 9
    env = replace(
        Environment.default(),
        catalog_service=MagicMock(),
        inference_router=router,
        persistence=persistence,
        context_engine=context_engine,
        session_repository=session_repository,
        agent_turn_repository=agent_turn_repository,
    )
    manager = SessionManager(env=env)
    created = manager.create(
        AgentConfig(
            model="test-model",
            system_prompt="test",
            provider="openai",
            max_turns=3,
        ),
        owner_id="local",
        catalog_name="prod",
    )
    client = TestClient(
        create_app(
            authenticator=LocalAuth(),
            agent_runner=LocalRunAdapter(manager=manager),
            catalogs_service=MagicMock(),
            cors_origins=[],
            max_in_flight_turns=1,
        )
    )
    return client, created.id


def _run_turn(client: TestClient, session_id: str) -> str:
    with client.stream(
        "POST",
        f"/v1/sessions/{session_id}/turns",
        json={"text": "hello", "catalog_name": "prod"},
    ) as res:
        assert res.status_code == 200
        return "".join(res.iter_text())


def test_unexpected_loop_failure_logs_once_through_real_runner(caplog) -> None:
    logging_config.configure_logging()
    caplog.set_level(logging.ERROR)
    secret = "SECRET PROVIDER TOKEN"

    class _CrashingRouter:
        def stream(self, provider, request, *, cancel_event):
            raise RuntimeError(f"provider echoed {secret}")

    client, session_id = _real_runner_client(_CrashingRouter())
    body = _run_turn(client, session_id)

    assert "event: error" in body
    assert secret not in body
    records = [
        record
        for record in caplog.records
        if record.name in {"lakegen.agent.loop", "lakegen.api.routes.chat"}
    ]
    assert len(records) == 1
    assert records[0].name == "lakegen.api.routes.chat"
    assert records[0].levelno == logging.ERROR
    assert records[0].exc_info is not None
    assert session_id in records[0].getMessage()
    assert secret not in caplog.text
    assert "RuntimeError" in caplog.text


def _pool_ok_then_fail(secret: str) -> MagicMock:
    """Let the latest-id lookup succeed, then fail the following write."""
    connection = MagicMock()
    cursor = connection.cursor.return_value.__enter__.return_value
    cursor.fetchone.return_value = {"id": 9}
    context = MagicMock()
    context.__enter__.return_value = connection
    context.__exit__.return_value = False
    pool = MagicMock()
    pool.connection.side_effect = [context, RuntimeError(f"save failed: {secret}")]
    return MagicMock(return_value=pool)


def _turn_log_records(caplog) -> list[logging.LogRecord]:
    return [
        record
        for record in caplog.records
        if record.name
        in {
            "lakegen.core.persistence.postgres",
            "lakegen.agent.loop",
            "lakegen.api.routes.chat",
        }
    ]


def test_save_failure_logs_once_at_turn_boundary_through_real_runner(
    caplog, monkeypatch
) -> None:
    logging_config.configure_logging()
    caplog.set_level(logging.ERROR)
    secret = "SECRET DB FAILURE"
    monkeypatch.setattr(
        "lakegen.core.persistence.postgres.ConnectionPool",
        _pool_ok_then_fail(secret),
    )

    class _SuccessfulRouter:
        def __init__(self) -> None:
            self.stream_calls = 0

        def stream(self, provider, request, *, cancel_event):
            self.stream_calls += 1
            yield StreamChunk(text="hello")
            yield StreamChunk(done=True)

    router = _SuccessfulRouter()
    repository = AgentTurnRepository(
        PostgresPersistence(
            host="localhost",
            port=5432,
            database="lakegen",
            user="lakegen",
            password="lakegen",
        )
    )
    client, session_id = _real_runner_client(
        router,
        agent_turn_repository=repository,
    )
    body = _run_turn(client, session_id)

    assert router.stream_calls == 1
    assert "event: error" in body
    assert secret not in body
    records = _turn_log_records(caplog)
    assert len(records) == 1
    assert records[0].name == "lakegen.api.routes.chat"
    assert records[0].levelno == logging.ERROR
    assert records[0].exc_info is not None
    assert session_id in records[0].getMessage()
    assert secret not in caplog.text
    assert "RuntimeError" in caplog.text


def test_crashed_turn_save_failure_keeps_original_error_in_log_chain(
    caplog, monkeypatch
) -> None:
    logging_config.configure_logging()
    caplog.set_level(logging.ERROR)
    secret = "SECRET PROVIDER FAILURE"
    provider_error = ValueError(f"provider crashed: {secret}")
    monkeypatch.setattr(
        "lakegen.core.persistence.postgres.ConnectionPool",
        _pool_ok_then_fail(secret),
    )

    class _CrashingRouter:
        def stream(self, provider, request, *, cancel_event):
            raise provider_error

    repository = AgentTurnRepository(
        PostgresPersistence(
            host="localhost",
            port=5432,
            database="lakegen",
            user="lakegen",
            password="lakegen",
        )
    )
    client, session_id = _real_runner_client(
        _CrashingRouter(),
        agent_turn_repository=repository,
    )
    body = _run_turn(client, session_id)

    assert "event: error" in body
    assert secret not in body
    records = _turn_log_records(caplog)
    assert len(records) == 1
    assert records[0].name == "lakegen.api.routes.chat"
    assert records[0].levelno == logging.ERROR
    error = records[0].exc_info[1]
    assert isinstance(error.__context__, AgentLoopFailure)
    assert error.__context__.__cause__ is provider_error
    assert secret not in caplog.text
    assert "RuntimeError" in caplog.text
    assert "ValueError" in caplog.text
    assert "AgentLoopFailure" in caplog.text
    assert "in stream" in caplog.text


def test_catalog_db_failure_returns_safe_500_without_app_log(
    caplog, monkeypatch
) -> None:
    logging_config.configure_logging()
    caplog.set_level(logging.ERROR)
    secret = "SECRET DB FAILURE"
    monkeypatch.setattr(
        "lakegen.core.persistence.postgres.ConnectionPool",
        MagicMock(side_effect=RuntimeError(f"database unavailable: {secret}")),
    )
    service = CatalogService(
        repository=CatalogRepository(
            PostgresPersistence(
                host="localhost",
                port=5432,
                database="lakegen",
                user="lakegen",
                password="lakegen",
            )
        )
    )
    client = TestClient(
        create_app(
            authenticator=LocalAuth(),
            agent_runner=MagicMock(),
            catalogs_service=service,
            cors_origins=[],
            max_in_flight_turns=1,
        ),
        raise_server_exceptions=False,
    )

    res = client.get("/v1/catalogs")

    assert res.status_code == 500
    assert secret not in res.text
    records = [
        record
        for record in caplog.records
        if record.name
        in {
            "lakegen.core.persistence.postgres",
            "lakegen.api.errors",
        }
    ]
    assert records == []
    assert secret not in caplog.text


def test_http_failure_logs_once_with_real_uvicorn_server(capfd) -> None:
    secret = "SECRET SERVER FAILURE"
    catalogs = MagicMock()
    catalogs.list.side_effect = RuntimeError(f"database unavailable: {secret}")
    app = create_app(
        authenticator=LocalAuth(),
        agent_runner=MagicMock(),
        catalogs_service=catalogs,
        cors_origins=[],
        max_in_flight_turns=1,
    )
    config = uvicorn.Config(
        app,
        host="127.0.0.1",
        port=0,
        lifespan="off",
        access_log=False,
    )
    logging_config.configure_logging()
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    try:
        deadline = time.monotonic() + 5
        while not server.started:
            assert time.monotonic() < deadline
            time.sleep(0.01)
        port = server.servers[0].sockets[0].getsockname()[1]
        try:
            urllib.request.urlopen(f"http://127.0.0.1:{port}/v1/catalogs")
        except urllib.error.HTTPError as error:
            assert error.code == 500
    finally:
        server.should_exit = True
        thread.join(timeout=5)

    output = "".join(capfd.readouterr())
    assert "Unhandled error while processing" not in output
    assert output.count("Exception in ASGI application") == 1
    assert output.count("Traceback (most recent call last):") == 1
    assert "RuntimeError" in output
    assert secret not in output


def test_configure_logging_is_idempotent_and_reads_level_env(
    monkeypatch,
) -> None:
    logger = logging.getLogger("lakegen")
    monkeypatch.setenv("LAKEGEN_LOG_LEVEL", "DEBUG")
    try:
        logging_config.configure_logging()
        handlers = [
            handler
            for handler in logger.handlers
            if not isinstance(handler, logging.NullHandler)
        ]
        assert len(handlers) == 1
        handler = handlers[0]
        assert isinstance(handler, logging.StreamHandler)
        assert logger.level == logging.DEBUG
        assert handler.level == logging.DEBUG

        before = list(logger.handlers)
        logging_config.configure_logging()
        importlib.reload(logging_config)
        logging_config.configure_logging()
        assert list(logger.handlers) == before

        monkeypatch.setenv("LAKEGEN_LOG_LEVEL", "not-a-level")
        logging_config.configure_logging()
        assert logger.level == logging.INFO
        assert handler.level == logging.INFO
    finally:
        monkeypatch.setenv("LAKEGEN_LOG_LEVEL", "INFO")
        logging_config.configure_logging()


def test_startup_logs_configuration_without_dsn(monkeypatch, caplog) -> None:
    secret_password = "supersecret"
    monkeypatch.setenv("LAKEGEN_DATABASE_HOST", "db.internal")
    monkeypatch.setenv("LAKEGEN_DATABASE_PORT", "5432")
    monkeypatch.setenv("LAKEGEN_DATABASE_NAME", "lakegen")
    monkeypatch.setenv("LAKEGEN_DATABASE_USER", "lakegen")
    monkeypatch.setenv("LAKEGEN_DATABASE_PASSWORD", secret_password)
    monkeypatch.setenv("PHOENIX_COLLECTOR_ENDPOINT", "http://phoenix.test")
    monkeypatch.setenv("LAKEGEN_TRACING", "1")
    caplog.set_level(logging.INFO, logger="lakegen.api.app")

    create_app(
        authenticator=LocalAuth(),
        agent_runner=MagicMock(),
        catalogs_service=MagicMock(),
        cors_origins=[],
        max_in_flight_turns=1,
    )

    records = [r for r in caplog.records if r.name == "lakegen.api.app"]
    assert len(records) == 1
    assert records[0].levelno == logging.INFO
    message = records[0].getMessage()
    assert "persistence configured: yes" in message
    assert "tracing: enabled" in message
    assert secret_password not in caplog.text


def test_startup_logs_disabled_features(monkeypatch, caplog) -> None:
    monkeypatch.setenv("LAKEGEN_DATABASE_HOST", "")
    monkeypatch.setenv("PHOENIX_COLLECTOR_ENDPOINT", "")
    caplog.set_level(logging.INFO, logger="lakegen.api.app")

    create_app(
        authenticator=LocalAuth(),
        agent_runner=MagicMock(),
        catalogs_service=MagicMock(),
        cors_origins=[],
        max_in_flight_turns=1,
    )

    records = [r for r in caplog.records if r.name == "lakegen.api.app"]
    assert len(records) == 1
    message = records[0].getMessage()
    assert "persistence configured: no" in message
    assert "tracing: disabled" in message


def test_lifespan_logs_ready_once(caplog) -> None:
    app = create_app(
        authenticator=LocalAuth(),
        agent_runner=MagicMock(),
        catalogs_service=MagicMock(),
        cors_origins=[],
        max_in_flight_turns=1,
    )
    caplog.clear()
    caplog.set_level(logging.INFO, logger="lakegen.api.app")

    with TestClient(app):
        pass

    records = [r for r in caplog.records if r.name == "lakegen.api.app"]
    assert len(records) == 1
    assert "ready" in records[0].getMessage().lower()


def test_auto_naming_failure_logs_warning_and_continues(caplog) -> None:
    logging_config.configure_logging()
    caplog.set_level(logging.WARNING, logger="lakegen.api.run.local")
    secret_text = "SECRET USER PROMPT"
    manager = MagicMock(spec=SessionManager)
    session = MagicMock()
    session.state.owner_id = "alice"
    session.send.return_value = MagicMock(
        result=MagicMock(final_message="yo", stop_reason=StopReason.COMPLETED),
        config=AgentConfig(
            model="m",
            system_prompt="test",
            provider="openai",
            max_turns=3,
        ),
    )
    manager.get.return_value = session
    manager.set_name_if_empty.side_effect = RuntimeError(
        f"could not store {secret_text}"
    )
    adapter = LocalRunAdapter(manager=manager)

    turn = adapter.run_turn(
        _SESSION_ID,
        secret_text,
        owner_id="alice",
        cancel_event=threading.Event(),
    )

    assert turn.final_message == "yo"
    records = [r for r in caplog.records if r.name == "lakegen.api.run.local"]
    assert len(records) == 1
    assert records[0].levelno == logging.WARNING
    assert records[0].exc_info is not None
    assert secret_text not in caplog.text


def test_phoenix_failures_warn_once_per_class_without_prompt_text(
    monkeypatch, caplog
) -> None:
    logging_config.configure_logging()
    caplog.set_level(logging.WARNING, logger="lakegen.helper.phoenix")
    monkeypatch.setenv("PHOENIX_COLLECTOR_ENDPOINT", "http://phoenix.test")
    monkeypatch.setenv("LAKEGEN_TRACING", "1")
    monkeypatch.setattr(tracing, "_warned_failures", set())
    monkeypatch.setattr(tracing, "_prompt_versions", {})
    monkeypatch.setattr(tracing, "_prompt_retry_at", {})
    monkeypatch.setattr(tracing, "_client", MagicMock())
    prompt_text = "SECRET PROMPT TEXT"
    monkeypatch.setattr(
        tracing,
        "_list_prompt_versions",
        MagicMock(side_effect=RuntimeError(f"phoenix echoed {prompt_text}")),
    )

    for index in range(3):
        assert (
            tracing.sync_prompt(
                "lakegen-system",
                f"{prompt_text} {index}",
                model="o3",
            )
            is None
        )
    records = [r for r in caplog.records if r.name == "lakegen.helper.phoenix"]
    assert len(records) == 1
    assert records[0].levelno == logging.WARNING
    assert records[0].exc_info is not None
    assert prompt_text not in caplog.text

    caplog.clear()
    provider = MagicMock()
    provider.force_flush.side_effect = RuntimeError("flush failed")
    monkeypatch.setattr(tracing, "_configured", True)
    monkeypatch.setattr(tracing, "_provider", provider)
    tracing.flush()
    tracing.flush()
    records = [r for r in caplog.records if r.name == "lakegen.helper.phoenix"]
    assert len(records) == 1
    assert records[0].levelno == logging.WARNING
    assert records[0].exc_info is not None

    caplog.clear()

    class _BrokenTracer:
        def start_as_current_span(self, *args, **kwargs):
            raise RuntimeError("span start failed")

    monkeypatch.setattr(tracing, "_tracer", lambda: _BrokenTracer())
    for _ in range(2):
        with tracing.span("test") as handle:
            assert not handle.active
    records = [r for r in caplog.records if r.name == "lakegen.helper.phoenix"]
    assert len(records) == 1
    assert records[0].levelno == logging.WARNING
    assert records[0].exc_info is not None
