from __future__ import annotations

import threading
from collections.abc import Callable
from dataclasses import dataclass
from enum import StrEnum
from typing import Any, Protocol, runtime_checkable

from lakegen.agent import StopReason
from lakegen.session.model import (
    AgentTurnInfo,
    NewSession,
    SessionInfo,
    SessionSettings,
)


class AgentEventType(StrEnum):
    TEXT_DELTA = "text_delta"
    TOOL_CALL = "tool_call"
    TOOL_RESULT = "tool_result"
    SESSION_NAMED = "session_named"
    TURN_DONE = "turn_done"
    ERROR = "error"


@dataclass(frozen=True, slots=True)
class AgentEvent:
    type: AgentEventType
    data: dict[str, Any]

    def to_dict(self) -> dict[str, Any]:
        return {"type": self.type.value, "data": self.data}


@dataclass(frozen=True, slots=True)
class TurnResult:
    final_message: str
    stop_reason: StopReason


@runtime_checkable
class AgentRunner(Protocol):
    def create_session(
        self,
        *,
        owner_id: str,
        settings: SessionSettings | None = None,
    ) -> NewSession: ...

    def list_sessions(
        self,
        *,
        owner_id: str,
        offset: int = 0,
    ) -> list[SessionInfo]: ...

    def delete_session(self, session_id: str, *, owner_id: str) -> None: ...

    def rename_session(self, session_id: str, name: str, *, owner_id: str) -> None: ...

    def list_turns(
        self,
        session_id: str,
        *,
        owner_id: str,
        offset: int = 0,
        limit: int = 20,
    ) -> list[AgentTurnInfo]: ...

    def run_turn(
        self,
        session_id: str,
        user_text: str,
        *,
        owner_id: str,
        catalog_name: str | None = None,
        model: str | None = None,
        provider: str | None = None,
        context_window: int | None = None,
        on_event: Callable[[AgentEvent], None] | None = None,
        cancel_event: threading.Event,
    ) -> TurnResult: ...
