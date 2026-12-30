"""HTTP request/response models.

Write bodies reuse domain models (``CatalogSpec``). This module holds shapes
that exist only on the wire: secret-stripped reads, SSE payloads, and the
error envelope.
"""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, TypeAdapter

from lakegen.agent import StopReason
from lakegen.api.auth.config import PASSWORD_MAX_LENGTH, USERNAME_MAX_LENGTH
from lakegen.api.run.runner import AgentEventType
from lakegen.core.error.code import ErrorCode
from lakegen.session.model import SessionSettings


class APIModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


# Prompt text is kept verbatim, but must contain a non-whitespace character.
_Prompt = Annotated[
    str,
    StringConstraints(min_length=1, max_length=100_000, pattern=r"\S"),
]
_ModelName = Annotated[
    str,
    StringConstraints(strip_whitespace=True, min_length=1, max_length=200),
]


class ErrorBody(APIModel):
    """Client-facing error returned by REST and SSE boundaries."""

    code: ErrorCode
    message: str


class LoginRequest(APIModel):
    """Credentials for the single configured account."""

    username: Annotated[
        str,
        StringConstraints(
            strip_whitespace=True, min_length=1, max_length=USERNAME_MAX_LENGTH
        ),
    ]
    password: str = Field(min_length=1, max_length=PASSWORD_MAX_LENGTH)


class MeResponse(APIModel):
    """The signed-in account."""

    username: str


class CatalogResponse(APIModel):
    """Non-secret catalog view. Write path is ``CatalogSpec``."""

    name: str
    connected: bool
    lakehouse: str | None = None
    catalog_type: str | None = None
    warehouse: str | None = None


class CatalogSettingsResponse(APIModel):
    """Full editable catalog configuration including saved secrets."""

    name: str
    connected: bool
    version: int
    lakehouse: str
    catalog_type: str
    warehouse: str
    access_key: str | None = None
    secret_key: str | None = None
    region: str | None = None
    endpoint: str | None = None
    glue_catalog_id: str | None = None
    glue_access_key: str | None = None
    glue_secret_key: str | None = None
    glue_endpoint: str | None = None
    glue_region: str | None = None
    rest_catalog_url: str | None = None
    token: str | None = None
    credential: str | None = None
    oauth2_uri: str | None = None
    scope: str | None = None
    rest_signing_name: str | None = None
    rest_signing_region: str | None = None
    rest_signing_v_4: bool = False
    database_type: str | None = None
    host: str | None = None
    port: int | None = None
    username: str | None = None
    password: str | None = None
    database: str | None = None


class CreateSessionRequest(APIModel):
    """Choices fixed for the whole session. Omitted fields keep the defaults."""

    system_prompt: _Prompt | None = None
    compression_prompt: _Prompt | None = None
    model: _ModelName | None = None
    provider: _ModelName | None = None
    context_window: int | None = Field(None, ge=1_000)

    def to_settings(self) -> SessionSettings:
        return SessionSettings(**self.model_dump())


class CreateSessionResponse(APIModel):
    """The new session and what it will run on.

    The hashes say which exact prompt text it uses, so a caller can verify it
    without receiving the prompt.
    """

    id: str
    model: str
    provider: str
    context_window: int
    system_prompt_sha256: str
    compression_prompt_sha256: str


class SessionResponse(APIModel):
    id: str
    name: str | None
    created_at: datetime
    catalog_name: str | None


class RenameSessionRequest(APIModel):
    """Manual rename. Auto-titling happens inside the first turn."""

    name: Annotated[
        str,
        StringConstraints(strip_whitespace=True, min_length=1, max_length=100),
    ]


class TurnRequest(APIModel):
    """One turn. Omitted inference fields keep the session's current values."""

    text: str = Field(min_length=1)
    catalog_name: str | None = None
    model: _ModelName | None = None
    provider: _ModelName | None = None
    context_window: int | None = Field(None, ge=1_000)


class TextDeltaData(APIModel):
    text: str


class TurnDoneData(APIModel):
    final_message: str
    stop_reason: StopReason
    model: str
    provider: str
    context_window: int


class SessionNamedData(APIModel):
    id: str
    name: str


class SessionNamedEvent(APIModel):
    type: Literal[AgentEventType.SESSION_NAMED] = AgentEventType.SESSION_NAMED
    data: SessionNamedData


class TextDeltaEvent(APIModel):
    type: Literal[AgentEventType.TEXT_DELTA] = AgentEventType.TEXT_DELTA
    data: TextDeltaData


class TurnDoneEvent(APIModel):
    type: Literal[AgentEventType.TURN_DONE] = AgentEventType.TURN_DONE
    data: TurnDoneData


class ErrorEvent(APIModel):
    type: Literal[AgentEventType.ERROR] = AgentEventType.ERROR
    data: ErrorBody


StreamEvent = Annotated[
    TextDeltaEvent | SessionNamedEvent | TurnDoneEvent | ErrorEvent,
    Field(discriminator="type"),
]

stream_event_adapter: TypeAdapter[StreamEvent] = TypeAdapter(StreamEvent)
