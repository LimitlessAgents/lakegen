from __future__ import annotations

import logging
import threading
from collections.abc import Callable

from lakegen.api.run.runner import AgentEvent, AgentEventType, TurnResult
from lakegen.core.error.base import BaseError
from lakegen.core.error.code import ErrorCode
from lakegen.inference import StreamChunk
from lakegen.session import (
    AgentTurnInfo,
    NewSession,
    Session,
    SessionInfo,
    SessionManager,
    SessionSettings,
    derive_session_name,
)
from lakegen.session.environment import Environment

logger = logging.getLogger(__name__)


class LocalRunAdapter:
    """In-process AgentRunner backed by ``SessionManager``."""

    def __init__(
        self,
        manager: SessionManager | None = None,
        *,
        env: Environment | None = None,
    ) -> None:
        self._manager = manager if manager is not None else SessionManager(env=env)

    def create_session(
        self,
        *,
        owner_id: str,
        settings: SessionSettings | None = None,
    ) -> NewSession:
        return self._manager.create(owner_id=owner_id, settings=settings)

    def list_sessions(self, *, owner_id: str, offset: int = 0) -> list[SessionInfo]:
        return self._manager.list(owner_id=owner_id, offset=offset)

    def delete_session(self, session_id: str, *, owner_id: str) -> None:
        self._require_owner(session_id, owner_id)
        self._manager.delete(session_id)

    def rename_session(self, session_id: str, name: str, *, owner_id: str) -> None:
        self._require_owner(session_id, owner_id)
        self._manager.rename(session_id, name)

    def list_turns(
        self,
        session_id: str,
        *,
        owner_id: str,
        offset: int = 0,
        limit: int = 20,
    ) -> list[AgentTurnInfo]:
        return self._manager.list_turns(
            session_id,
            owner_id=owner_id,
            offset=offset,
            limit=limit,
        )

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
    ) -> TurnResult:
        session = self._require_owner(session_id, owner_id)

        # Name the session from its first message before inference starts, so
        # the sidebar shows a title while the turn is still streaming. The first
        # turn that finds the name empty claims it: the store refuses to
        # overwrite an existing name, so a user rename always wins and a later
        # turn only titles a session an earlier one left unnamed. A title must
        # never break an otherwise-successful turn.
        name = derive_session_name(user_text)
        if name:
            try:
                stored = self._manager.set_name_if_empty(session_id, name)
            except Exception as error:
                logger.warning(
                    "Auto-naming failed for session %s; continuing unnamed.",
                    session_id,
                    exc_info=error,
                )
                stored = None
            if stored is not None and on_event is not None:
                on_event(
                    AgentEvent(
                        type=AgentEventType.SESSION_NAMED,
                        data={"id": session_id, "name": stored},
                    )
                )

        def _on_chunk(chunk: StreamChunk) -> None:
            if on_event is None or cancel_event.is_set():
                return
            if chunk.text:
                on_event(
                    AgentEvent(
                        type=AgentEventType.TEXT_DELTA,
                        data={"text": chunk.text},
                    )
                )

        result = session.send(
            user_text,
            catalog_name=catalog_name,
            model=model,
            provider=provider,
            context_window=context_window,
            stream=True,
            on_chunk=_on_chunk,
            cancel_event=cancel_event,
        )

        config = result.config
        turn = TurnResult(
            final_message=result.result.final_message,
            stop_reason=result.result.stop_reason,
        )
        if on_event is not None:
            on_event(
                AgentEvent(
                    type=AgentEventType.TURN_DONE,
                    data={
                        "final_message": turn.final_message,
                        "stop_reason": turn.stop_reason.value,
                        # What actually ran: a turn may omit these fields.
                        "model": config.model,
                        "provider": config.provider,
                        "context_window": config.context_window,
                    },
                )
            )
        return turn

    def _require_owner(self, session_id: str, owner_id: str) -> Session:
        session = self._manager.get(session_id)
        if session.state.owner_id != owner_id:
            raise BaseError(
                ErrorCode.SESSION_NOT_FOUND,
                f"Session {session_id!r} not found.",
            )
        return session
