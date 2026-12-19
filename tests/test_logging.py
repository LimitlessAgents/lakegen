"""Tests for process logging setup and remaining P0 log sites."""

from __future__ import annotations

import importlib
import logging
import threading
from unittest.mock import MagicMock

from fastapi.testclient import TestClient

from lakegen import logging_config
from lakegen.agent import AgentConfig, StopReason
from lakegen.api.app import create_app
from lakegen.api.auth.local import LocalAuth
from lakegen.api.run.local import LocalRunAdapter
from lakegen.helper import phoenix as tracing
from lakegen.session import SessionManager

_SESSION_ID = "550e8400-e29b-41d4-a716-446655440000"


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
    secret_dsn = "postgresql://lakegen:supersecret@db.internal:5432/lakegen"
    monkeypatch.setenv("LAKEGEN_DATABASE_URL", secret_dsn)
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
    assert secret_dsn not in caplog.text
    assert "supersecret" not in caplog.text


def test_startup_logs_disabled_features(monkeypatch, caplog) -> None:
    monkeypatch.setenv("LAKEGEN_DATABASE_URL", "")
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
    manager.set_name_if_empty.side_effect = RuntimeError("name write failed")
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
    caplog.set_level(logging.WARNING, logger="lakegen.helper.phoenix")
    monkeypatch.setenv("PHOENIX_COLLECTOR_ENDPOINT", "http://phoenix.test")
    monkeypatch.setenv("LAKEGEN_TRACING", "1")
    monkeypatch.setattr(tracing, "_warned_failures", set())
    monkeypatch.setattr(tracing, "_prompt_versions", {})
    monkeypatch.setattr(tracing, "_prompt_retry_at", {})
    monkeypatch.setattr(tracing, "_client", MagicMock())
    monkeypatch.setattr(
        tracing,
        "_list_prompt_versions",
        MagicMock(side_effect=RuntimeError("phoenix down")),
    )

    prompt_text = "SECRET PROMPT TEXT"
    for index in range(3):
        assert (
            tracing.sync_prompt(
                "lakegen-system",
                f"{prompt_text} {index}",
                model="gpt-4o-mini",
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
