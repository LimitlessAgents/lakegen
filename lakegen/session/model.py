from dataclasses import dataclass, field
from datetime import datetime

from lakegen.agent import AgentConfig, AgentLoopResult, Conversation


@dataclass(frozen=True)
class SessionInfo:
    id: str
    name: str | None
    created_at: datetime
    catalog_name: str | None


@dataclass
class SessionState:
    id: str
    config: AgentConfig
    owner_id: str
    catalog_name: str | None = None
    closed: bool = False
    parent_id: str | None = None
    children: list[str] = field(default_factory=list)
    created_at: datetime = field(default_factory=datetime.now)
    messages: Conversation = field(default_factory=Conversation)


@dataclass(frozen=True)
class SessionSettings:
    """What a caller may choose at session creation. ``None`` keeps the default."""

    system_prompt: str | None = None
    compression_prompt: str | None = None
    model: str | None = None
    provider: str | None = None
    context_window: int | None = None


@dataclass(frozen=True)
class NewSession:
    """A created session with the config it will run on."""

    id: str
    config: AgentConfig


@dataclass(frozen=True)
class SessionTurnResult:
    """A finished turn, with the config it actually ran on."""

    id: int
    result: AgentLoopResult
    config: AgentConfig


@dataclass(frozen=True)
class AgentTurnInfo:
    id: str
    created_at: datetime
    result: dict[str, object]
    summary: str | None = None
    summary_kind: str | None = None
    context_tokens: int | None = None
    context_source: str | None = None
