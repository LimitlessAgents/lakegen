from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, Query, Response, status

from lakegen.api.auth.authenticator import Principal
from lakegen.api.deps import get_agent_runner, require_principal
from lakegen.api.responses import SERVICE_ERROR_RESPONSES
from lakegen.api.run.runner import AgentRunner
from lakegen.api.schema import (
    CreateSessionRequest,
    CreateSessionResponse,
    RenameSessionRequest,
    SessionResponse,
)

router = APIRouter(
    prefix="/v1/sessions",
    tags=["sessions"],
    responses=SERVICE_ERROR_RESPONSES,
)


@router.get("")
def list_sessions(
    principal: Principal = Depends(require_principal),
    agent_runner: AgentRunner = Depends(get_agent_runner),
    offset: Annotated[int, Query(ge=0)] = 0,
) -> list[SessionResponse]:
    return [
        SessionResponse(
            id=session.id,
            name=session.name,
            created_at=session.created_at,
            catalog_name=session.catalog_name,
        )
        for session in agent_runner.list_sessions(
            owner_id=principal.id,
            offset=offset,
        )
    ]


@router.post("", status_code=status.HTTP_201_CREATED)
def create_session(
    _principal: Principal = Depends(require_principal),
    agent_runner: AgentRunner = Depends(get_agent_runner),
    body: CreateSessionRequest | None = None,
) -> CreateSessionResponse:
    created = agent_runner.create_session(
        owner_id=_principal.id,
        settings=body.to_settings() if body is not None else None,
    )
    config = created.config
    return CreateSessionResponse(
        id=created.id,
        model=config.model,
        provider=config.provider,
        context_window=config.context_window,
        uses_custom_system_prompt=config.uses_custom_system_prompt,
        uses_custom_compression_prompt=config.uses_custom_compression_prompt,
        system_prompt_sha256=config.system_prompt_sha256,
        compression_prompt_sha256=config.compression_prompt_sha256,
    )


@router.patch("/{session_id}", status_code=status.HTTP_204_NO_CONTENT)
def rename_session(
    session_id: str,
    body: RenameSessionRequest,
    principal: Principal = Depends(require_principal),
    agent_runner: AgentRunner = Depends(get_agent_runner),
) -> Response:
    agent_runner.rename_session(session_id, body.name, owner_id=principal.id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.delete("/{session_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_session(
    session_id: str,
    principal: Principal = Depends(require_principal),
    agent_runner: AgentRunner = Depends(get_agent_runner),
) -> Response:
    agent_runner.delete_session(session_id, owner_id=principal.id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
