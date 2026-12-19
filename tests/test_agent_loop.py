"""Tests for lakegen.agent.loop.AgentLoop cancel and completion."""

import logging
import threading
from collections.abc import Iterator

import pytest

from lakegen.agent.loop import AgentLoop
from lakegen.agent.model import (
    AgentConfig,
    AgentLoopFailure,
    Conversation,
    StopReason,
)
from lakegen.agent.policy import ContextPolicy
from lakegen.core.error.base import BaseError
from lakegen.core.error.code import ErrorCode
from lakegen.inference.model import (
    ChatRequest,
    Message,
    Role,
    StreamChunk,
)
from lakegen.logging_config import configure_logging
from lakegen.session.context import Compression, ContextMeasurement
from lakegen.tool.model import ToolCall, ToolOutput
from lakegen.tool.runtime import ToolRuntime


def _config(*, max_turns: int = 3) -> AgentConfig:
    return AgentConfig(
        model="test-model",
        system_prompt="test",
        provider="fake",
        max_turns=max_turns,
    )


class _FakeRouter:
    def __init__(self, chunks: list[StreamChunk] | None = None) -> None:
        self.chunks = (
            chunks
            if chunks is not None
            else [
                StreamChunk(text="hello"),
                StreamChunk(done=True),
            ]
        )
        self.stream_calls = 0

    def complete(self, provider: str, request: ChatRequest) -> Message:
        raise AssertionError("complete should not be used")

    def stream(
        self,
        provider: str,
        request: ChatRequest,
        *,
        cancel_event: threading.Event,
    ) -> Iterator[StreamChunk]:
        self.stream_calls += 1
        yield from self.chunks


class _FakeTools(ToolRuntime):
    def __init__(self) -> None:
        self.dispatch_calls = 0

    def list_definitions(self):
        return []

    def dispatch(self, tools_to_call, *, catalog_name, cancel_event=None):
        self.dispatch_calls += 1
        return [
            ToolOutput(
                tool_name=call.name,
                tool_call_id=call.id,
                ok=True,
                response={"ok": True},
            )
            for call in tools_to_call
        ]


def test_completed_text_response():
    loop = AgentLoop(router=_FakeRouter(), tool_runtime=_FakeTools())
    existing = Message(role=Role.ASSISTANT, content="earlier")
    conversation = Conversation(messages=[existing])
    result = loop.invoke(
        _config(),
        conversation,
        "hi",
        catalog_name="prod",
        stream=True,
        cancel_event=threading.Event(),
    )
    assert result.stop_reason is StopReason.COMPLETED
    assert result.final_message == "hello"
    assert conversation.messages == [existing]
    assert [message.role for message in result.turn_messages.messages] == [
        Role.USER,
        Role.ASSISTANT,
    ]


def test_cancel_before_first_model_call(caplog):
    caplog.set_level(logging.WARNING, logger="lakegen.agent.loop")
    cancel_event = threading.Event()
    cancel_event.set()
    router = _FakeRouter()
    loop = AgentLoop(router=router, tool_runtime=_FakeTools())
    result = loop.invoke(
        _config(),
        Conversation(),
        "hi",
        catalog_name="prod",
        stream=True,
        cancel_event=cancel_event,
    )
    assert result.stop_reason is StopReason.CANCELLED
    assert router.stream_calls == 0
    assert result.final_message == ""
    assert result.turn_messages.messages[-1].role is Role.SYSTEM
    assert "stopped by the user" in result.turn_messages.messages[-1].content
    assert [r for r in caplog.records if r.name == "lakegen.agent.loop"] == []


def test_cancel_during_stream_preserves_visible_output():
    cancel_event = threading.Event()

    class _CancellingRouter(_FakeRouter):
        def stream(self, provider, request, *, cancel_event):
            self.stream_calls += 1
            yield StreamChunk(text="partial")
            cancel_event.set()
            yield StreamChunk(text="more")
            yield StreamChunk(done=True)

    loop = AgentLoop(router=_CancellingRouter(), tool_runtime=_FakeTools())
    conversation = Conversation()
    result = loop.invoke(
        _config(),
        conversation,
        "hi",
        catalog_name="prod",
        stream=True,
        cancel_event=cancel_event,
    )
    assert result.stop_reason is StopReason.CANCELLED
    assert conversation.messages == []
    roles = [m.role for m in result.turn_messages.messages]
    assert roles == [Role.USER, Role.ASSISTANT, Role.SYSTEM]
    assert result.turn_messages.messages[1].content == "partial"


def test_cancel_skips_tools_after_tool_call():
    cancel_event = threading.Event()
    tools = _FakeTools()

    class _ToolRouter(_FakeRouter):
        def stream(self, provider, request, *, cancel_event):
            self.stream_calls += 1
            yield StreamChunk(
                done=True,
                tool_calls=[ToolCall(id="c1", name="list_tables", arguments={})],
            )
            cancel_event.set()

    loop = AgentLoop(router=_ToolRouter(), tool_runtime=tools)
    result = loop.invoke(
        _config(),
        Conversation(),
        "hi",
        catalog_name="prod",
        stream=True,
        cancel_event=cancel_event,
    )
    assert result.stop_reason is StopReason.CANCELLED
    assert tools.dispatch_calls == 0
    assert [message.role for message in result.turn_messages.messages] == [
        Role.USER,
        Role.ASSISTANT,
        Role.TOOL,
        Role.SYSTEM,
    ]
    synthetic_result = result.turn_messages.messages[-2]
    assert synthetic_result.tool_call_id == "c1"
    assert '"ok": false' in synthetic_result.content


def test_max_iterations_adds_terminal_marker():
    tool_call = ToolCall(id="c1", name="list_tables", arguments={})
    loop = AgentLoop(
        router=_FakeRouter(chunks=[StreamChunk(done=True, tool_calls=[tool_call])]),
        tool_runtime=_FakeTools(),
    )

    result = loop.invoke(
        _config(max_turns=1),
        Conversation(),
        "hi",
        catalog_name="prod",
        stream=True,
        cancel_event=threading.Event(),
    )

    assert result.stop_reason is StopReason.MAX_ITERATIONS_EXCEEDED
    assert result.turn_messages.messages[-1].role is Role.SYSTEM
    assert "reaching 1 agent iteration" in result.turn_messages.messages[-1].content


def test_crash_preserves_visible_output_and_terminal_marker(caplog):
    configure_logging()
    caplog.set_level(logging.ERROR, logger="lakegen.agent.loop")
    secret = "SECRET ERROR DETAIL"

    class _CrashingRouter(_FakeRouter):
        def stream(self, provider, request, *, cancel_event):
            self.stream_calls += 1
            yield StreamChunk(text="partial")
            raise RuntimeError(f"provider disconnected: {secret}")

    loop = AgentLoop(router=_CrashingRouter(), tool_runtime=_FakeTools())

    with pytest.raises(AgentLoopFailure) as exc_info:
        loop.invoke(
            _config(),
            Conversation(),
            "hi",
            catalog_name="prod",
            stream=True,
            cancel_event=threading.Event(),
        )

    failure = exc_info.value
    assert isinstance(failure.error, RuntimeError)
    assert failure.result.stop_reason is StopReason.INTERNAL_ERROR
    assert [message.role for message in failure.result.turn_messages.messages] == [
        Role.USER,
        Role.ASSISTANT,
        Role.SYSTEM,
    ]
    assert failure.result.turn_messages.messages[1].content == "partial"
    assert "crashed" in failure.result.turn_messages.messages[-1].content
    records = [r for r in caplog.records if r.name == "lakegen.agent.loop"]
    assert len(records) == 1
    assert records[0].levelno == logging.ERROR
    assert records[0].exc_info is not None
    assert "partial" not in records[0].getMessage()
    assert secret not in caplog.text
    assert "RuntimeError" in caplog.text


def test_base_error_crash_is_not_logged(caplog):
    caplog.set_level(logging.ERROR, logger="lakegen.agent.loop")

    class _BaseErrorRouter(_FakeRouter):
        def stream(self, provider, request, *, cancel_event):
            raise BaseError(ErrorCode.CONNECTION_FAILED, "provider unavailable")

    loop = AgentLoop(router=_BaseErrorRouter(), tool_runtime=_FakeTools())

    with pytest.raises(AgentLoopFailure):
        loop.invoke(
            _config(),
            Conversation(),
            "hi",
            catalog_name="prod",
            stream=True,
            cancel_event=threading.Event(),
        )

    assert [r for r in caplog.records if r.name == "lakegen.agent.loop"] == []


class _CapturingRouter(_FakeRouter):
    """Fake router that keeps every request the loop builds."""

    def __init__(self) -> None:
        super().__init__()
        self.requests: list[ChatRequest] = []

    def stream(
        self,
        provider: str,
        request: ChatRequest,
        *,
        cancel_event: threading.Event,
    ) -> Iterator[StreamChunk]:
        self.requests.append(request)
        self.stream_calls += 1
        yield from self.chunks


def _invoke_with(router: _CapturingRouter, config: AgentConfig):
    loop = AgentLoop(router=router, tool_runtime=_FakeTools())
    loop.invoke(
        config,
        Conversation(),
        "hi",
        catalog_name="prod",
        stream=True,
        cancel_event=threading.Event(),
    )
    return router.requests


def test_agent_config_base_url_reaches_chat_request():
    requests = _invoke_with(
        _CapturingRouter(),
        AgentConfig(
            model="test-model",
            system_prompt="test",
            provider="fake",
            max_turns=1,
            base_url="https://openrouter.ai/api/v1",
        ),
    )

    assert [request.base_url for request in requests] == [
        "https://openrouter.ai/api/v1"
    ]


def test_chat_request_base_url_defaults_to_none():
    requests = _invoke_with(_CapturingRouter(), _config())

    assert [request.base_url for request in requests] == [None]


class _CompressingContext:
    def measure(self, *, history, turn, system_prompt, tools) -> ContextMeasurement:
        # Trigger only once a completed iteration can be summarized while the
        # latest one is preserved.
        turn_tokens = 100 if len(turn.messages) > 4 else 0
        return ContextMeasurement(
            total=turn_tokens,
            history=0,
            turn=turn_tokens,
            source="estimated",
        )

    def compress(self, scope, conversation, **_kwargs) -> Compression:
        # Mirror ContextEngine.compress: keep the opening request and the
        # in-flight iteration, replace the completed middle with a summary.
        messages = conversation.messages
        request = next(
            index
            for index, message in enumerate(messages)
            if message.role is Role.USER and not message.is_summary
        )
        latest = next(
            index
            for index in range(len(messages) - 1, -1, -1)
            if messages[index].role is Role.ASSISTANT and messages[index].tool_calls
        )
        assert latest > request + 1
        summary = Message(role=Role.USER, content="summary", is_summary=True)
        return Compression(
            scope=scope,
            messages=Conversation(
                messages=[*messages[: request + 1], summary, *messages[latest:]]
            ),
            summary=summary,
            replaced_messages=latest - request - 1,
        )

    def fit(self, messages, *, budget) -> Conversation:
        return Conversation(messages=messages)


class _TwoToolThenTextRouter(_CapturingRouter):
    """Two tool iterations, so the first one is safe to summarize."""

    def stream(self, provider, request, *, cancel_event):
        self.requests.append(request)
        self.stream_calls += 1
        if self.stream_calls <= 2:
            yield StreamChunk(
                done=True,
                tool_calls=[
                    ToolCall(
                        id=f"c{self.stream_calls}",
                        name="list_tables",
                        arguments={},
                    )
                ],
            )
            return
        yield StreamChunk(text="final")
        yield StreamChunk(done=True)


def test_loop_compresses_after_tools_and_returns_the_visible_turn():
    router = _TwoToolThenTextRouter()
    loop = AgentLoop(
        router=router,
        tool_runtime=_FakeTools(),
        context_engine=_CompressingContext(),
    )

    result = loop.invoke(
        _config(max_turns=4),
        Conversation(messages=[Message(role=Role.USER, content="old")]),
        "hi",
        catalog_name="prod",
        stream=True,
        cancel_event=threading.Event(),
        context_policy=ContextPolicy(window=200, reserve_ratio=0),
    )

    # The model saw a summary of the first iteration instead of its messages,
    # and the persisted turn is that same view.
    assert router.requests[2].messages[2].is_summary is True
    assert [message.role for message in result.turn_messages.messages] == [
        Role.USER,
        Role.USER,
        Role.ASSISTANT,
        Role.TOOL,
        Role.ASSISTANT,
    ]
    assert result.turn_messages.messages[1].is_summary is True
    preserved_call = result.turn_messages.messages[2].tool_calls[0]
    assert preserved_call.id == "c2"
    assert all(
        call.id != "c1"
        for message in result.turn_messages.messages
        for call in message.tool_calls or []
    )
    assert len(result.compression_events) == 1
    assert result.compression_events[0].scope == "turn"
    assert result.compression_events[0].summary == "summary"


class _FailingContext(_CompressingContext):
    def compress(self, *_args, **_kwargs):
        raise RuntimeError("summarizer down with SECRET TURN TEXT")


def test_turn_compression_failure_does_not_break_the_turn(caplog):
    configure_logging()
    caplog.set_level(logging.WARNING, logger="lakegen.agent.loop")
    router = _TwoToolThenTextRouter()
    loop = AgentLoop(
        router=router,
        tool_runtime=_FakeTools(),
        context_engine=_FailingContext(),
    )

    result = loop.invoke(
        _config(max_turns=4),
        Conversation(),
        "hi",
        catalog_name="prod",
        stream=True,
        cancel_event=threading.Event(),
        context_policy=ContextPolicy(window=200, reserve_ratio=0),
    )

    # The turn still completes on the uncompressed context.
    assert result.stop_reason is StopReason.COMPLETED
    assert result.final_message == "final"
    assert result.compression_events == ()
    assert router.requests[2].messages[-1].role is Role.TOOL
    records = [r for r in caplog.records if r.name == "lakegen.agent.loop"]
    assert len(records) == 1
    assert records[0].levelno == logging.WARNING
    assert records[0].exc_info is not None
    assert "hi" not in records[0].getMessage()
    assert "SECRET TURN TEXT" not in caplog.text
    assert "RuntimeError" in caplog.text
