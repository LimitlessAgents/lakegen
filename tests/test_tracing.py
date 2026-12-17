"""Phoenix tracing wiring: one session, one turn, its LLM and tool spans."""

import hashlib
import threading
from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock
from urllib.parse import unquote

import pytest
from pydantic import BaseModel

from lakegen.agent import AgentConfig
from lakegen.agent.model import CompressionScope, Conversation
from lakegen.core.persistence import PostgresPersistence
from lakegen.helper import phoenix as tracing
from lakegen.inference import Message, Role
from lakegen.inference.model import ChatRequest, StreamChunk, TokenUsage
from lakegen.prompt import COMPRESSION_PROMPT, SYSTEM_PROMPT
from lakegen.session import Environment, Session, SessionManager
from lakegen.session.context import ContextEngine, ContextMeasurement
from lakegen.tool.model import ToolCall
from lakegen.tool.registry import ToolRegistry
from tests.conftest import open_session


class _EchoArguments(BaseModel):
    text: str


class _Router:
    """First call asks for a tool, the second answers with text."""

    def __init__(self, *, fail: bool = False) -> None:
        self.calls = 0
        self.fail = fail

    def complete(self, provider: str, request: ChatRequest) -> Message:
        if self.fail:
            raise RuntimeError("provider down")
        self.calls += 1
        if self.calls == 1:
            return Message(
                role=Role.ASSISTANT,
                tool_calls=[
                    ToolCall(id="call-1", name="echo", arguments={"text": "hi"})
                ],
            )
        return Message(
            role=Role.ASSISTANT,
            content="done",
            tokens=TokenUsage(prompt_tokens=1, completion_tokens=2, total_tokens=3),
        )

    def stream(
        self,
        provider: str,
        request: ChatRequest,
        *,
        cancel_event: threading.Event,
    ) -> Iterator[Any]:
        raise AssertionError("stream should not be used")


def _registry() -> ToolRegistry:
    registry = ToolRegistry()
    registry.register(
        "echo",
        description="Echo the input.",
        arguments_model=_EchoArguments,
        handler=lambda args: {"echo": args.text},
    )
    return registry


def _env(router: _Router) -> Environment:
    env = Environment.default()
    context_engine = MagicMock()
    context_engine.measure.return_value = ContextMeasurement(
        total=10,
        history=10,
        turn=0,
        source="estimated",
    )
    agent_turn_repository = MagicMock()
    agent_turn_repository.create.return_value = 10
    agent_turn_repository.latest_id.return_value = 9
    session_repository = MagicMock()
    session_repository.exists.return_value = True
    session_repository.get.return_value = {
        "id": "session-1",
        "owner_id": "user-1",
        "catalog_name": "prod",
    }
    persistence = MagicMock(spec=PostgresPersistence)
    persistence.transaction.return_value.__enter__.return_value = MagicMock()
    return replace(
        env,
        catalog_service=MagicMock(),
        persistence=persistence,
        context_engine=context_engine,
        session_repository=session_repository,
        agent_turn_repository=agent_turn_repository,
        inference_router=router,
        tool_registry=_registry(),
    )


def _session(router: _Router) -> Session:
    config = AgentConfig(
        model="test-model",
        system_prompt="test",
        provider="openai",
        max_turns=3,
    )
    return open_session(
        SessionManager(env=_env(router)),
        config,
        owner_id="user-1",
        catalog_name="prod",
    )


@pytest.fixture
def exporter(monkeypatch: pytest.MonkeyPatch):
    """Point the wrapper at an in-memory exporter instead of a collector."""
    pytest.importorskip("phoenix.otel")
    import phoenix.otel
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import SimpleSpanProcessor
    from opentelemetry.sdk.trace.export.in_memory_span_exporter import (
        InMemorySpanExporter,
    )

    spans = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(spans))

    monkeypatch.setattr(phoenix.otel, "register", lambda **kwargs: provider)
    monkeypatch.setenv("PHOENIX_COLLECTOR_ENDPOINT", "http://collector.invalid")
    monkeypatch.setenv("LAKEGEN_TRACING", "1")
    monkeypatch.setattr(tracing, "_provider", None)
    monkeypatch.setattr(tracing, "_configured", False)
    monkeypatch.setattr(tracing, "_client", None)
    _reset_prompts()

    yield spans
    provider.shutdown()
    _reset_prompts()


def _reset_prompts() -> None:
    tracing._prompt_versions.clear()
    tracing._prompt_retry_at.clear()


class _FakeResponse:
    def __init__(self, status_code: int, payload: Any = None) -> None:
        self.status_code = status_code
        self._payload = payload

    def raise_for_status(self) -> None:
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")

    def json(self) -> Any:
        return self._payload


class _FakeHTTPClient:
    def __init__(self, api: "_FakePromptsAPI") -> None:
        self.api = api
        self.lookups = 0
        self.statuses: list[int] = []

    def get(
        self, path: str, *, params: dict[str, object] | None = None
    ) -> _FakeResponse:
        self.lookups += 1
        name = unquote(path.split("/")[-2])
        if name not in self.api.versions:
            self.statuses.append(404)
            return _FakeResponse(404)
        self.statuses.append(200)
        return _FakeResponse(
            200,
            {"data": self.api.versions[name], "next_cursor": None},
        )


class _FakePromptsAPI:
    def __init__(self) -> None:
        self.versions: dict[str, list[dict[str, Any]]] = {}
        self.created: list[dict[str, Any]] = []
        self.http = _FakeHTTPClient(self)

    def create(self, *, name: str, version: Any, **kwargs: Any) -> Any:
        version_id = f"pv-{len(self.created) + 1}"
        self.versions.setdefault(name, []).insert(
            0,
            {"id": version_id, "metadata": dict(version.metadata)},
        )
        self.created.append({"name": name, "version": version, "id": version_id})
        record = MagicMock()
        record.id = version_id
        record.metadata = dict(version.metadata)
        return record


@pytest.fixture
def fake_phoenix_prompts(monkeypatch: pytest.MonkeyPatch) -> _FakePromptsAPI:
    pytest.importorskip("phoenix.client")
    import phoenix.client

    api = _FakePromptsAPI()
    fake_client = MagicMock()
    fake_client.prompts = api
    fake_client._client = api.http
    monkeypatch.setattr(phoenix.client, "Client", lambda **kwargs: fake_client)
    monkeypatch.setattr(tracing, "_client", None)
    _reset_prompts()
    return api


def test_send_traces_the_turn_tree(exporter) -> None:
    session = _session(_Router())

    session.send("go")

    spans = exporter.get_finished_spans()
    turn = next(span for span in spans if span.name == "turn")
    llm_spans = [span for span in spans if span.name == "llm.complete"]
    tool = next(span for span in spans if span.name == "echo")

    assert turn.attributes["openinference.span.kind"] == "AGENT"
    assert turn.attributes["session.id"] == session.id
    assert turn.attributes["model"] == "test-model"
    assert turn.attributes["provider"] == "openai"
    assert turn.attributes["uses_custom_system_prompt"] is True
    assert turn.attributes["uses_custom_compression_prompt"] is False
    assert (
        turn.attributes["system_prompt_sha256"] == hashlib.sha256(b"test").hexdigest()
    )
    assert (
        turn.attributes["compression_prompt_sha256"]
        == hashlib.sha256(COMPRESSION_PROMPT.encode("utf-8")).hexdigest()
    )
    assert turn.attributes["input.value"] == "go"
    assert turn.attributes["output.value"] == "done"
    assert turn.attributes["stop_reason"] == "completed"

    # One LLM span per model call, both nested under the turn.
    assert len(llm_spans) == 2
    for span in llm_spans:
        assert span.attributes["openinference.span.kind"] == "LLM"
        assert span.attributes["model"] == "test-model"
        assert span.attributes["provider"] == "openai"
        assert span.attributes["uses_custom_system_prompt"] is True
        assert span.attributes["uses_custom_compression_prompt"] is False
        assert (
            span.attributes["system_prompt_sha256"]
            == hashlib.sha256(b"test").hexdigest()
        )
        assert (
            span.attributes["compression_prompt_sha256"]
            == hashlib.sha256(COMPRESSION_PROMPT.encode("utf-8")).hexdigest()
        )
        assert span.parent.span_id == turn.context.span_id

    # Token counts are only known for the call that reported usage.
    assert llm_spans[0].attributes.get("llm.token_count.total") is None
    assert llm_spans[1].attributes["llm.token_count.total"] == 3

    # Tool spans hang off the turn too, with their arguments and result.
    assert tool.attributes["openinference.span.kind"] == "TOOL"
    assert tool.attributes["tool.name"] == "echo"
    assert tool.attributes["tool.id"] == "call-1"
    assert tool.attributes["input.value"] == '{"text": "hi"}'
    assert tool.attributes["output.value"] == '{"echo": "hi"}'
    assert tool.attributes["ok"] is True
    assert tool.parent.span_id == turn.context.span_id


def test_failed_turn_records_stop_reason_and_error(exporter) -> None:
    session = _session(_Router(fail=True))

    with pytest.raises(RuntimeError, match="provider down"):
        session.send("go")

    turn = next(span for span in exporter.get_finished_spans() if span.name == "turn")
    assert turn.attributes["stop_reason"] == "internal_error"
    assert turn.status.status_code.name == "ERROR"
    assert [event.name for event in turn.events] == ["exception"]


def test_disabled_tracing_exports_nothing(exporter, monkeypatch) -> None:
    monkeypatch.setenv("LAKEGEN_TRACING", "0")
    session = _session(_Router())

    session.send("go")

    assert exporter.get_finished_spans() == ()


def test_sync_prompt_creates_reuses_and_versions(
    exporter, fake_phoenix_prompts: _FakePromptsAPI
) -> None:
    v1 = tracing.sync_prompt(
        "lakegen-system",
        "prompt v1",
        model="gpt-4o-mini",
        provider="openai",
    )
    assert v1 == "pv-1"
    assert len(fake_phoenix_prompts.created) == 1

    # Repeated calls with the same content hit the local cache without network calls.
    assert (
        tracing.sync_prompt(
            "lakegen-system",
            "prompt v1",
            model="gpt-4o-mini",
            provider="openai",
        )
        == "pv-1"
    )
    assert fake_phoenix_prompts.http.lookups == 1

    # Clearing local cache still reuses the matching version stored in Phoenix.
    tracing._prompt_versions.clear()
    assert (
        tracing.sync_prompt(
            "lakegen-system",
            "prompt v1",
            model="gpt-4o-mini",
            provider="openai",
        )
        == "pv-1"
    )
    assert len(fake_phoenix_prompts.created) == 1
    assert fake_phoenix_prompts.http.lookups == 2

    # Updating the prompt text mints a new version in Phoenix.
    v2 = tracing.sync_prompt(
        "lakegen-system",
        "prompt v2",
        model="gpt-4o-mini",
        provider="openai",
    )
    assert v2 == "pv-2"
    assert len(fake_phoenix_prompts.created) == 2


def test_sync_prompt_creates_when_lookup_returns_404(
    exporter, fake_phoenix_prompts: _FakePromptsAPI
) -> None:
    version_id = tracing.sync_prompt(
        "new-prompt",
        "fresh prompt",
        model="gpt-4o-mini",
        provider="openai",
    )

    assert version_id == "pv-1"
    assert fake_phoenix_prompts.http.statuses == [404]
    assert [created["id"] for created in fake_phoenix_prompts.created] == ["pv-1"]


def test_sync_prompt_fingerprints_are_fixed_at_creation(
    exporter, fake_phoenix_prompts: _FakePromptsAPI
) -> None:
    version_id = tracing.sync_prompt(
        "lakegen-system",
        "prompt v1",
        model="gpt-4o-mini",
        provider="openai",
    )

    assert version_id == "pv-1"
    digest = hashlib.sha256(b"prompt v1").hexdigest()
    expected = {"sha256": digest, "fingerprints": ["prompt v1"]}
    assert fake_phoenix_prompts.created[0]["version"].metadata == expected

    # A subsequent sync reuses the version and its creation-time metadata.
    tracing._prompt_versions.clear()
    assert (
        tracing.sync_prompt(
            "lakegen-system",
            "prompt v1",
            model="gpt-4o-mini",
            provider="openai",
        )
        == "pv-1"
    )
    assert len(fake_phoenix_prompts.created) == 1
    assert fake_phoenix_prompts.versions["lakegen-system"][0]["metadata"] == expected


def test_sync_prompt_derives_fingerprints_for_new_custom_prompt(
    exporter, fake_phoenix_prompts: _FakePromptsAPI
) -> None:
    template = """## Role
You are a careful custom assistant for warehouse inspections.

- Always verify the active catalog before answering a question.
- Never invent table names, row counts, or snapshot identifiers.
"""
    version_id = tracing.sync_prompt(
        "custom-system",
        template,
        model="gpt-4o-mini",
        provider="openai",
    )

    assert version_id == "pv-1"
    assert fake_phoenix_prompts.created[0]["version"].metadata == {
        "sha256": hashlib.sha256(template.encode("utf-8")).hexdigest(),
        "fingerprints": [
            "you are a careful custom assistant for warehouse inspections.",
            "always verify the active catalog before answering a question.",
            "never invent table names, row counts, or snapshot identifiers.",
        ],
    }


def test_fingerprints_from_template_skips_code_and_caps_length() -> None:
    long_line = " ".join(f"word{index}" for index in range(80))
    template = f"""You are a careful custom assistant for warehouse inspections.
```
def internal_helper(value):
    return value
```
{long_line}
"""
    fingerprints = tracing._fingerprints_from_template(template)

    assert fingerprints[0] == (
        "you are a careful custom assistant for warehouse inspections."
    )
    assert all(
        len(fingerprint) <= tracing._FINGERPRINT_MAX_CHARS
        for fingerprint in fingerprints
    )
    assert not any("internal_helper" in fingerprint for fingerprint in fingerprints)
    assert all(fingerprint in template.lower() for fingerprint in fingerprints)


def test_sync_prompt_reuses_existing_custom_version_fingerprints(
    exporter, fake_phoenix_prompts: _FakePromptsAPI
) -> None:
    template = "You are a custom assistant for warehouse inspections."
    fake_phoenix_prompts.versions["custom-system"] = [
        {
            "id": "pv-existing",
            "metadata": {
                "sha256": hashlib.sha256(template.encode("utf-8")).hexdigest(),
                "fingerprints": ["existing fingerprint"],
            },
        }
    ]

    version_id = tracing.sync_prompt(
        "custom-system",
        template,
        model="gpt-4o-mini",
        provider="openai",
    )

    assert version_id == "pv-existing"
    assert fake_phoenix_prompts.created == []


def test_sync_prompt_reuses_an_older_version(
    exporter, fake_phoenix_prompts: _FakePromptsAPI
) -> None:
    v1 = tracing.sync_prompt(
        "lakegen-system",
        "prompt v1",
        model="gpt-4o-mini",
        provider="openai",
    )
    v2 = tracing.sync_prompt(
        "lakegen-system",
        "prompt v2",
        model="gpt-4o-mini",
        provider="openai",
    )
    assert (v1, v2) == ("pv-1", "pv-2")
    tracing._prompt_versions.clear()

    assert (
        tracing.sync_prompt(
            "lakegen-system",
            "prompt v1",
            model="gpt-4o-mini",
            provider="openai",
        )
        == "pv-1"
    )
    assert len(fake_phoenix_prompts.created) == 2
    # The newest version in Phoenix is unchanged.
    assert fake_phoenix_prompts.versions["lakegen-system"][0]["id"] == "pv-2"


def test_list_prompt_versions_uses_client_auth_and_paginates() -> None:
    httpx = pytest.importorskip("httpx")
    pytest.importorskip("phoenix.client")
    from phoenix.client import Client

    pages = [
        {"data": [{"id": "pv-2"}], "next_cursor": "page+2"},
        {"data": [{"id": "pv-1"}], "next_cursor": None},
    ]
    requests: list[Any] = []

    def handler(request: Any) -> Any:
        requests.append(request)
        return httpx.Response(200, json=pages[len(requests) - 1])

    with httpx.Client(
        base_url="http://phoenix.test/",
        headers={"Authorization": "Bearer token"},
        transport=httpx.MockTransport(handler),
    ) as http_client:
        client = Client(http_client=http_client)
        versions = tracing._list_prompt_versions(client, "lakegen system/v1")

    assert [version["id"] for version in versions] == ["pv-2", "pv-1"]
    assert [str(request.url) for request in requests] == [
        "http://phoenix.test/v1/prompts/lakegen%20system%2Fv1/versions?limit=100",
        (
            "http://phoenix.test/v1/prompts/lakegen%20system%2Fv1/versions?"
            "limit=100&cursor=page%2B2"
        ),
    ]
    assert all(
        request.headers["authorization"] == "Bearer token" for request in requests
    )


def test_sync_prompt_degrades_when_disabled_or_unreachable(
    exporter, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        tracing,
        "_list_prompt_versions",
        MagicMock(side_effect=RuntimeError("phoenix unreachable")),
    )

    assert (
        tracing.sync_prompt(
            "lakegen-system",
            "prompt",
            model="gpt-4o-mini",
        )
        is None
    )

    monkeypatch.setenv("LAKEGEN_TRACING", "0")
    assert (
        tracing.sync_prompt(
            "lakegen-system",
            "prompt 2",
            model="gpt-4o-mini",
        )
        is None
    )


def test_sync_prompt_backs_off_after_failure(
    exporter, monkeypatch: pytest.MonkeyPatch
) -> None:
    list_versions = MagicMock(side_effect=RuntimeError("phoenix unreachable"))
    monkeypatch.setattr(tracing, "_list_prompt_versions", list_versions)
    monkeypatch.setattr(tracing, "_client", None)

    for _ in range(3):
        assert (
            tracing.sync_prompt(
                "lakegen-system",
                "prompt",
                model="gpt-4o-mini",
            )
            is None
        )

    # One failed attempt is remembered instead of retried on every turn.
    assert list_versions.call_count == 1


def test_default_session_tags_llm_spans_with_system_prompt_version(
    exporter, fake_phoenix_prompts: _FakePromptsAPI
) -> None:
    session = open_session(
        SessionManager(env=_env(_Router())),
        owner_id="user-1",
        catalog_name="prod",
    )

    session.send("go")

    llm_spans = [
        span for span in exporter.get_finished_spans() if span.name == "llm.complete"
    ]
    assert len(llm_spans) == 2
    assert len(fake_phoenix_prompts.created) == 1
    created = fake_phoenix_prompts.created[0]
    assert (
        created["version"].metadata["sha256"]
        == hashlib.sha256(SYSTEM_PROMPT.encode("utf-8")).hexdigest()
    )
    assert created["version"].metadata["fingerprints"] == list(
        tracing._fingerprints_from_template(SYSTEM_PROMPT)
    )
    # Only the static prompt is versioned; the per-turn catalog line is not.
    assert created["version"]._dumps()["template"]["messages"][0]["content"] == (
        SYSTEM_PROMPT
    )

    for span in llm_spans:
        assert span.attributes["llm.prompt_template.template"] == SYSTEM_PROMPT
        assert span.attributes["llm.prompt_template.version"] == "pv-1"
        assert "llm.prompt_template.variables" not in span.attributes
        assert span.attributes["uses_custom_system_prompt"] is False
        assert span.attributes["uses_custom_compression_prompt"] is False
        assert (
            span.attributes["system_prompt_sha256"]
            == hashlib.sha256(SYSTEM_PROMPT.encode("utf-8")).hexdigest()
        )
        assert (
            span.attributes["compression_prompt_sha256"]
            == hashlib.sha256(COMPRESSION_PROMPT.encode("utf-8")).hexdigest()
        )


def test_compression_tags_llm_span_with_compression_prompt_version(
    exporter, fake_phoenix_prompts: _FakePromptsAPI
) -> None:
    router = MagicMock()

    def fake_stream(
        provider: str, request: ChatRequest, *, cancel_event: threading.Event
    ):
        yield StreamChunk(text="summary", done=True, tokens=TokenUsage(50, 10, 60))

    router.stream.side_effect = fake_stream
    conversation = Conversation(
        messages=[
            Message(role=Role.USER, content="old"),
            Message(role=Role.ASSISTANT, content="old answer"),
        ]
    )

    compression = ContextEngine().compress(
        CompressionScope.HISTORY,
        conversation,
        router=router,
        provider="openai",
        model="gpt-4o-mini",
        compression_prompt=COMPRESSION_PROMPT,
        cancel_event=threading.Event(),
    )

    assert compression is not None
    compress_span = next(
        span for span in exporter.get_finished_spans() if span.name == "llm.compress"
    )
    assert compress_span.attributes["openinference.span.kind"] == "LLM"
    assert (
        compress_span.attributes["llm.prompt_template.template"] == COMPRESSION_PROMPT
    )
    assert compress_span.attributes["llm.prompt_template.version"] == "pv-1"
    assert compress_span.attributes["llm.token_count.total"] == 60


def test_compression_span_records_agent_metadata_and_actual_model(exporter) -> None:
    config = AgentConfig(
        model="main-model",
        provider="anthropic",
        max_turns=2,
        system_prompt="custom system",
        compression_prompt="custom compression",
        compression_model="cheap-model",
    )
    router = MagicMock()

    def fake_stream(
        provider: str, request: ChatRequest, *, cancel_event: threading.Event
    ):
        yield StreamChunk(text="summary", done=True, tokens=TokenUsage(5, 1, 6))

    router.stream.side_effect = fake_stream
    conversation = Conversation(
        messages=[
            Message(role=Role.USER, content="old"),
            Message(role=Role.ASSISTANT, content="old answer"),
        ]
    )

    ContextEngine().compress(
        CompressionScope.HISTORY,
        conversation,
        router=router,
        provider=config.provider,
        model=config.compression_model or config.model,
        compression_prompt=config.compression_prompt,
        cancel_event=threading.Event(),
        trace_attributes=tracing.agent_attributes(config),
    )

    compress_span = next(
        span for span in exporter.get_finished_spans() if span.name == "llm.compress"
    )
    # The span keeps the model that actually ran the compression call.
    assert compress_span.attributes["model"] == "cheap-model"
    assert compress_span.attributes["provider"] == "anthropic"
    assert compress_span.attributes["uses_custom_system_prompt"] is True
    assert compress_span.attributes["uses_custom_compression_prompt"] is True
    assert (
        compress_span.attributes["system_prompt_sha256"]
        == hashlib.sha256(b"custom system").hexdigest()
    )
    assert (
        compress_span.attributes["compression_prompt_sha256"]
        == hashlib.sha256(b"custom compression").hexdigest()
    )


def test_only_helper_phoenix_imports_phoenix() -> None:
    root = Path(__file__).resolve().parent.parent / "lakegen"
    offenders = []
    for path in root.rglob("*.py"):
        if path.name == "phoenix.py" and path.parent.name == "helper":
            continue
        text = path.read_text(encoding="utf-8")
        for line in text.splitlines():
            stripped = line.lstrip()
            if stripped.startswith(("import phoenix", "from phoenix")):
                offenders.append(str(path))
    assert offenders == []
