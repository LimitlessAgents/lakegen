from __future__ import annotations

import hashlib
from dataclasses import dataclass, field, replace
from enum import StrEnum

from lakegen.inference import Message
from lakegen.prompt import COMPRESSION_PROMPT, SYSTEM_PROMPT


class StopReason(StrEnum):
    COMPLETED = "completed"
    MAX_ITERATIONS_EXCEEDED = "max_iterations_exceeded"
    CANCELLED = "cancelled"
    INTERNAL_ERROR = "internal_error"


class CompressionScope(StrEnum):
    """Which part of the context a compression replaced."""

    HISTORY = "history"  # everything before the current turn
    TURN = "turn"  # completed iterations of the current turn


@dataclass(frozen=True)
class CompressionEvent:
    """Audit record of one compaction, stored with the turn it changed."""

    scope: CompressionScope
    summary: str
    replaced_messages: int


@dataclass
class Conversation:
    messages: list[Message] = field(default_factory=list)

    def without_anchors(self) -> Conversation:
        """Drop provider usage reports, which describe another request.

        A restored history, or a different model, cannot trust them. The next
        provider response sets a fresh anchor.
        """
        return Conversation(
            [replace(message, tokens=None) for message in self.messages]
        )


@dataclass(frozen=True)
class AgentLoopResult:
    final_message: str
    # The turn as the model saw it, including any summary or trimming. This is
    # the canonical history: its token counts describe exactly this prefix.
    turn_messages: Conversation
    stop_reason: StopReason
    compression_events: tuple[CompressionEvent, ...] = ()
    context_tokens: int | None = None
    context_source: str | None = None


class AgentLoopFailure(Exception):
    """Unexpected loop failure carrying the partial turn for persistence."""

    def __init__(self, result: AgentLoopResult, error: Exception) -> None:
        self.result = result
        self.error = error
        super().__init__(str(error))


@dataclass(frozen=True, kw_only=True)
class AgentConfig:
    model: str
    provider: str
    max_turns: int
    # Both prompts default to the built-in text. Independent of each other:
    # compression has its own job and its own transcript.
    system_prompt: str = SYSTEM_PROMPT
    compression_prompt: str = COMPRESSION_PROMPT
    # ``None`` compresses with the turn's model.
    compression_model: str | None = None
    context_window: int = 200_000
    # Endpoint for OpenAI-compatible providers; ``None`` keeps the SDK default.
    base_url: str | None = None
    # Phoenix prompt registry name for the system prompt; ``None`` skips sync.
    prompt_name: str | None = None

    def with_overrides(
        self,
        *,
        model: str | None = None,
        provider: str | None = None,
        system_prompt: str | None = None,
        compression_prompt: str | None = None,
        compression_model: str | None = None,
        context_window: int | None = None,
    ) -> AgentConfig:
        """Layer explicit settings on top. ``None`` keeps the current value."""
        return replace(
            self,
            model=model if model is not None else self.model,
            provider=provider if provider is not None else self.provider,
            system_prompt=(
                system_prompt if system_prompt is not None else self.system_prompt
            ),
            compression_prompt=(
                compression_prompt
                if compression_prompt is not None
                else self.compression_prompt
            ),
            compression_model=(
                compression_model
                if compression_model is not None
                else self.compression_model
            ),
            context_window=(
                context_window if context_window is not None else self.context_window
            ),
        )

    @property
    def uses_custom_system_prompt(self) -> bool:
        return self.system_prompt != SYSTEM_PROMPT

    @property
    def uses_custom_compression_prompt(self) -> bool:
        return self.compression_prompt != COMPRESSION_PROMPT

    @property
    def system_prompt_sha256(self) -> str:
        """Lets a caller verify the exact text the session runs on."""
        return hashlib.sha256(self.system_prompt.encode()).hexdigest()

    @property
    def compression_prompt_sha256(self) -> str:
        return hashlib.sha256(self.compression_prompt.encode()).hexdigest()
