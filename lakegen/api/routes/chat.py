from __future__ import annotations

import asyncio
import json
import logging
import threading
from collections.abc import AsyncIterator
from queue import Empty, Queue
from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request
from sse_starlette.sse import EventSourceResponse

from lakegen.api.auth.authenticator import Principal
from lakegen.api.deps import (
    AppState,
    get_agent_runner,
    get_app_state,
    require_principal,
)
from lakegen.api.errors import error_body_for
from lakegen.api.responses import SERVICE_ERROR_RESPONSES
from lakegen.api.run.runner import AgentEvent, AgentEventType, AgentRunner
from lakegen.api.schema import ErrorBody, TurnRequest
from lakegen.core.error.base import BaseError
from lakegen.core.error.code import ErrorCode
from lakegen.logging_config import log_error_once
from lakegen.session import AgentTurnInfo

logger = logging.getLogger(__name__)
router = APIRouter(
    prefix="/v1/sessions",
    tags=["chat"],
    responses=SERVICE_ERROR_RESPONSES,
)

_turn_semaphore: asyncio.Semaphore | None = None
_turn_semaphore_limit: int | None = None
_QUEUE_POLL_S = 0.1


def _get_turn_semaphore(limit: int) -> asyncio.Semaphore:
    global _turn_semaphore, _turn_semaphore_limit
    if _turn_semaphore is None or _turn_semaphore_limit != limit:
        _turn_semaphore = asyncio.Semaphore(limit)
        _turn_semaphore_limit = limit
    return _turn_semaphore


def _sse_event(event: AgentEvent) -> dict[str, str]:
    return {
        "event": event.type.value,
        "data": json.dumps(event.data),
    }


@router.post("/{session_id}/turns")
async def run_turn(
    session_id: str,
    body: TurnRequest,
    request: Request,
    principal: Principal = Depends(require_principal),
    agent_runner: AgentRunner = Depends(get_agent_runner),
    state: AppState = Depends(get_app_state),
) -> EventSourceResponse:
    # Sync queue so worker-thread on_event callbacks and the async sentinel
    # share one ordered channel (asyncio.Queue + call_soon_threadsafe races).
    events: Queue[AgentEvent | None] = Queue()
    cancel_event = threading.Event()
    sem = _get_turn_semaphore(state.max_in_flight_turns)

    def on_event(event: AgentEvent) -> None:
        if cancel_event.is_set():
            return
        events.put(event)

    async def run_in_background() -> None:
        await sem.acquire()
        try:
            try:
                await asyncio.to_thread(
                    agent_runner.run_turn,
                    session_id,
                    body.text,
                    owner_id=principal.id,
                    catalog_name=body.catalog_name,
                    model=body.model,
                    provider=body.provider,
                    context_window=body.context_window,
                    on_event=on_event,
                    cancel_event=cancel_event,
                )
            except BaseError as exc:
                events.put(
                    AgentEvent(
                        type=AgentEventType.ERROR,
                        data=error_body_for(exc).model_dump(mode="json"),
                    )
                )
            except Exception as error:  # noqa: BLE001 - surface a generic SSE error
                log_error_once(
                    logger,
                    "Unexpected error while running a turn for session %s.",
                    session_id,
                    error=error,
                )
                events.put(
                    AgentEvent(
                        type=AgentEventType.ERROR,
                        data=ErrorBody(
                            code=ErrorCode.INTERNAL,
                            message="An unexpected error occurred.",
                        ).model_dump(mode="json"),
                    )
                )
        finally:
            sem.release()
            events.put(None)

    async def event_stream() -> AsyncIterator[dict[str, str]]:
        task = asyncio.create_task(run_in_background())
        try:
            while True:
                if await request.is_disconnected():
                    break
                try:
                    item = await asyncio.to_thread(events.get, True, _QUEUE_POLL_S)
                except Empty:
                    continue
                if item is None:
                    break
                yield _sse_event(item)
        finally:
            # Cooperative cancel, then wait so the semaphore is not released
            # while the worker thread is still running.
            cancel_event.set()
            await asyncio.shield(task)

    return EventSourceResponse(event_stream())


@router.get("/{session_id}/turns")
def list_turns(
    session_id: str,
    principal: Principal = Depends(require_principal),
    agent_runner: AgentRunner = Depends(get_agent_runner),
    offset: Annotated[int, Query(ge=0)] = 0,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
) -> list[AgentTurnInfo]:
    return agent_runner.list_turns(
        session_id,
        owner_id=principal.id,
        offset=offset,
        limit=limit,
    )
