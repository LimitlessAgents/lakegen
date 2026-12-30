from __future__ import annotations

import os
import threading
import uuid
from dataclasses import asdict, replace
from datetime import datetime

from lakegen.agent import AgentConfig, Conversation
from lakegen.agent.serialization import conversation_from_turn_rows
from lakegen.core.config import EnvConfig
from lakegen.core.error.base import BaseError
from lakegen.core.error.code import ErrorCode
from lakegen.inference import Message, Role
from lakegen.session.cache import SessionCache
from lakegen.session.environment import Environment
from lakegen.session.model import (
    AgentTurnInfo,
    NewSession,
    SessionInfo,
    SessionSettings,
    SessionState,
)
from lakegen.session.session import Session

_DEFAULT_MAX_TURNS = 10
_SESSION_PAGE_SIZE = 10
_DEFAULT_CACHE_SIZE = 32
_TITLE_MAX_CHARS = 20


def derive_session_name(text: str) -> str:
    """Derive a sidebar name from the first user message.

    Whitespace is collapsed so multi-line prompts stay on one line. Long
    messages are clipped at a word boundary, falling back to a hard cut when
    the first word alone fills the limit.
    """
    collapsed = " ".join(text.split())
    if len(collapsed) <= _TITLE_MAX_CHARS:
        return collapsed
    head = collapsed[:_TITLE_MAX_CHARS].rsplit(" ", 1)[0]
    if len(head) < _TITLE_MAX_CHARS // 2:
        head = collapsed[:_TITLE_MAX_CHARS]
    return head.rstrip(" .,;:!?-") + "…"


def _int_env(name: str, default: int) -> int:
    raw = os.environ.get(name)
    if raw is None:
        return default
    try:
        return max(1, int(raw))
    except ValueError:
        return default


def _non_default[T](value: T, default: T) -> T | None:
    """Store ``None`` for a default, so a later default change still applies."""
    return None if value == default else value


# NULL already means "use the current default", so an explicit ``None`` prompt
# name (do not publish) needs its own stored value.
_PROMPT_NAME_UNSET = ""


def _stored_prompt_name(value: str | None, default: str | None) -> str | None:
    """Store a prompt name, keeping an explicit ``None`` distinct from NULL."""
    if value == default:
        return None
    return _PROMPT_NAME_UNSET if value is None else value


def _restored_prompt_name(row: dict[str, object], default: str | None) -> str | None:
    """Read a stored prompt name: NULL keeps the default, "" means ``None``."""
    stored = row.get("prompt_name")
    if not isinstance(stored, str):
        return default
    return None if stored == _PROMPT_NAME_UNSET else stored


def _first_present[T](*values: T | None) -> T | None:
    return next((value for value in values if value is not None), None)


class SessionManager:
    """Owns session persistence and a bounded in-process session cache."""

    def __init__(
        self,
        env: Environment | None = None,
        *,
        config: EnvConfig | None = None,
        cache_size: int | None = None,
    ) -> None:
        self.env = env if env is not None else Environment.default()
        self.config = config if config is not None else EnvConfig.from_env()
        self._cache = SessionCache(
            cache_size
            if cache_size is not None
            else _int_env(
                "LAKEGEN_SESSION_CACHE_SIZE",
                _DEFAULT_CACHE_SIZE,
            )
        )
        self._deleting: set[str] = set()
        self._hydrate_locks: dict[str, threading.Lock] = {}
        self._lock = threading.Lock()
        # The database is required. Missing config or a dead database fails here.
        self.env.persistence.ensure_schema()

    def _default_agent_config(self) -> AgentConfig:
        return AgentConfig(
            model=self.config.model,
            provider=self.config.provider,
            max_turns=_DEFAULT_MAX_TURNS,
            compression_model=self.config.compression_model,
            context_window=self.env.context_policy.window,
            base_url=self.config.base_url,
            prompt_name="lakegen-system",
        )

    def pin_session(self, session_id: str, session: Session | None = None) -> None:
        with self._lock:
            if session_id in self._deleting:
                raise BaseError(
                    ErrorCode.SESSION_NOT_FOUND,
                    f"Session {session_id!r} not found.",
                )
            if not self.env.session_repository.exists(session_id):
                raise BaseError(
                    ErrorCode.SESSION_NOT_FOUND,
                    f"Session {session_id!r} not found.",
                )
            self._cache.pin(session_id, session)

    def unpin_session(self, session_id: str) -> None:
        with self._lock:
            self._cache.unpin(session_id)

    def create(
        self,
        config: AgentConfig | None = None,
        *,
        owner_id: str,
        settings: SessionSettings | None = None,
        catalog_name: str | None = None,
        parent_id: str | None = None,
    ) -> NewSession:
        """Create a new session. Pass ``parent_id`` for a subagent thread.

        Returns the new session; use :meth:`get` before running turns.

        ``config`` is the full config to start from; ``settings`` layers a
        caller's choices over the defaults. Root sessions may omit
        ``catalog_name``; it must be supplied on the first turn. Child sessions
        inherit the parent's active catalog.
        """
        defaults = self._default_agent_config()
        if config is None:
            config = defaults
        if settings is not None:
            config = config.with_overrides(**asdict(settings))
        self.env.require_provider(config.provider)

        with self._lock:
            if parent_id is not None and parent_id in self._deleting:
                raise BaseError(
                    ErrorCode.SESSION_NOT_FOUND,
                    f"Parent session {parent_id!r} not found.",
                )

            if parent_id is not None:
                catalog_name = self._catalog_name_for_parent(parent_id)
            elif catalog_name is not None:
                self.env.catalog_service.require(catalog_name)

            session_id = str(uuid.uuid4())

            state = SessionState(
                id=session_id,
                config=config,
                owner_id=owner_id,
                catalog_name=catalog_name,
                parent_id=parent_id,
            )
            session = Session(
                state=state,
                env=self.env,
                manager=self,
            )
            self.env.session_repository.create(
                {
                    "id": session_id,
                    "owner_id": owner_id,
                    "catalog_name": catalog_name,
                    "parent_id": parent_id,
                    "system_prompt": _non_default(
                        config.system_prompt, defaults.system_prompt
                    ),
                    "compression_prompt": _non_default(
                        config.compression_prompt, defaults.compression_prompt
                    ),
                    "compression_model": _non_default(
                        config.compression_model, defaults.compression_model
                    ),
                    "prompt_name": _stored_prompt_name(
                        config.prompt_name, defaults.prompt_name
                    ),
                    "model": _non_default(config.model, defaults.model),
                    "provider": _non_default(config.provider, defaults.provider),
                    "context_window": _non_default(
                        config.context_window, defaults.context_window
                    ),
                }
            )
            self._cache.set(session_id, session)

            if parent_id is not None:
                parent = self._cache.get(parent_id)
                if parent is not None:
                    parent.state.children.append(session_id)

            return NewSession(id=session_id, config=config)

    def get(self, session_id: str) -> Session:
        with self._lock:
            if session_id in self._deleting:
                raise BaseError(
                    ErrorCode.SESSION_NOT_FOUND,
                    f"Session {session_id!r} not found.",
                )
            cached = self._cache.get(session_id)
            if cached is not None:
                return cached
            hydrate_lock = self._hydrate_locks.setdefault(session_id, threading.Lock())

        with hydrate_lock:
            with self._lock:
                if session_id in self._deleting:
                    raise BaseError(
                        ErrorCode.SESSION_NOT_FOUND,
                        f"Session {session_id!r} not found.",
                    )
                cached = self._cache.get(session_id)
                if cached is not None:
                    return cached

            session = self._hydrate(session_id)

            with self._lock:
                if (
                    session_id in self._deleting
                    or not self.env.session_repository.exists(session_id)
                ):
                    raise BaseError(
                        ErrorCode.SESSION_NOT_FOUND,
                        f"Session {session_id!r} not found.",
                    )
                cached = self._cache.get(session_id)
                if cached is not None:
                    return cached
                session.state.children = list(
                    self.env.session_repository.list_children(session_id)
                )
                self._cache.set(session_id, session)
                self._hydrate_locks.pop(session_id, None)
                return session

    def set_name_if_empty(self, session_id: str, name: str) -> str | None:
        """Store ``name`` only while the session is unnamed.

        Returns the stored name, or ``None`` when a name already existed or the
        session no longer exists.
        """
        return self.env.session_repository.set_name_if_empty(session_id, name)

    def rename(self, session_id: str, name: str) -> None:
        """Overwrite the session name unconditionally."""
        self.env.session_repository.rename(session_id, name)

    def list(self, *, owner_id: str, offset: int = 0) -> list[SessionInfo]:
        """Return one persisted page, newest first."""
        if offset < 0:
            raise ValueError("offset must be non-negative.")

        rows = self.env.session_repository.list(
            owner_id,
            offset,
            _SESSION_PAGE_SIZE,
        )
        return [
            SessionInfo(
                id=str(row["id"]),
                name=row["name"] if isinstance(row["name"], str) else None,
                created_at=self._created_at(row),
                catalog_name=self._optional_catalog_name(row),
            )
            for row in rows
        ]

    def list_turns(
        self,
        session_id: str,
        *,
        owner_id: str,
        offset: int = 0,
        limit: int = 20,
    ) -> list[AgentTurnInfo]:
        if offset < 0:
            raise ValueError("offset must be non-negative.")
        if limit <= 0:
            raise ValueError("limit must be positive.")
        row = self.env.session_repository.get(session_id)
        if row.get("owner_id") != owner_id:
            raise BaseError(
                ErrorCode.SESSION_NOT_FOUND,
                f"Session {session_id!r} not found.",
            )
        rows = self.env.agent_turn_repository.list(session_id, offset, limit)
        return [self._agent_turn_info(row) for row in rows]

    def delete(self, session_id: str) -> None:
        """Remove a persisted session, all descendants, and their cached copies."""
        with self._lock:
            if session_id in self._deleting:
                raise BaseError(
                    ErrorCode.SESSION_NOT_FOUND,
                    f"Session {session_id!r} not found.",
                )

        subtree_ids = list(
            dict.fromkeys(
                [
                    session_id,
                    *self.env.session_repository.list_descendant_ids(session_id),
                ]
            )
        )
        marked: list[str] = []
        closed: list[tuple[Session, bool]] = []
        try:
            for target_id in subtree_ids:
                cached = self._cache.get(target_id)
                if cached is not None:
                    with cached._lock:
                        self._mark_deleting(target_id)
                        marked.append(target_id)
                        was_closed = cached.state.closed
                        cached.state.closed = True
                        closed.append((cached, was_closed))
                    self._cache.pop(target_id)
                else:
                    self._mark_deleting(target_id)
                    marked.append(target_id)

            returned_ids = self.env.session_repository.delete_subtree(session_id) or []
        except Exception:
            for session, was_closed in reversed(closed):
                if not was_closed:
                    session._reopen()
                self._cache.set(session.id, session)
            with self._lock:
                for target_id in marked:
                    self._deleting.discard(target_id)
            raise

        deleted = set(subtree_ids) | {str(identifier) for identifier in returned_ids}
        try:
            for target_id in deleted - set(subtree_ids):
                cached = self._cache.get(target_id)
                if cached is None:
                    continue
                with cached._lock:
                    try:
                        self._mark_deleting(target_id)
                    except BaseError:
                        continue
                    marked.append(target_id)
                    cached.state.closed = True
                self._cache.pop(target_id)
        finally:
            with self._lock:
                for target_id in marked:
                    self._deleting.discard(target_id)

        with self._lock:
            for session in self._cache.snapshot():
                if not any(child_id in deleted for child_id in session.state.children):
                    continue
                session.state.children = [
                    child_id
                    for child_id in session.state.children
                    if child_id not in deleted
                ]

    def _mark_deleting(self, session_id: str) -> None:
        with self._lock:
            if session_id in self._deleting:
                raise BaseError(
                    ErrorCode.SESSION_NOT_FOUND,
                    f"Session {session_id!r} not found.",
                )
            self._deleting.add(session_id)

    def _hydrate(self, session_id: str) -> Session:
        row = self.env.session_repository.get(session_id)
        summary_row = self.env.agent_turn_repository.latest_with_summary(session_id)
        summary = summary_row.get("summary") if summary_row else None

        if isinstance(summary, str) and summary.strip():
            # A summary replaces all history up to its turn. Everything after
            # is replayed exactly as stored, so the context is deterministic.
            turn_rows = self.env.agent_turn_repository.list_where(
                session_id,
                "id > %s",
                (summary_row["id"],),
            )
            messages = Conversation(
                [
                    Message(role=Role.USER, content=summary, is_summary=True),
                    *conversation_from_turn_rows(turn_rows).messages,
                ]
            )
        else:
            turn_rows = self.env.agent_turn_repository.list(session_id, 0, None)
            messages = conversation_from_turn_rows(turn_rows)

        state = SessionState(
            id=session_id,
            config=self._restored_config(
                row,
                turn_rows[0] if turn_rows else summary_row,
            ),
            owner_id=str(row["owner_id"]),
            catalog_name=self._optional_catalog_name(row),
            parent_id=self._optional_id(row, "parent_id"),
            created_at=self._created_at(row),
            messages=messages.without_anchors(),
        )
        return Session(state=state, env=self.env, manager=self)

    def _catalog_name_for_parent(self, parent_id: str) -> str | None:
        parent = self._cache.get(parent_id)
        if parent is not None:
            return parent.state.catalog_name
        row = self.env.session_repository.get(parent_id)
        return self._optional_catalog_name(row)

    def _restored_config(
        self,
        row: dict[str, object],
        last_turn: dict[str, object] | None,
    ) -> AgentConfig:
        """Rebuild the config the session ran on.

        Prompts and the prompt registry name are fixed at creation and come
        from the session row, including an explicit ``None`` name. Inference
        settings may have changed, so the newest turn is the truth; the session
        row holds the ones it was created with.
        """
        defaults = self._default_agent_config()
        config = defaults.with_overrides(
            system_prompt=self._optional_string(row, "system_prompt"),
            compression_prompt=self._optional_string(row, "compression_prompt"),
            compression_model=self._optional_string(row, "compression_model"),
            model=_first_present(
                self._optional_string(last_turn, "model"),
                self._optional_string(row, "model"),
            ),
            provider=_first_present(
                self._optional_string(last_turn, "provider"),
                self._optional_string(row, "provider"),
            ),
            context_window=_first_present(
                self._optional_int(last_turn, "context_window"),
                self._optional_int(row, "context_window"),
            ),
        )
        # ``with_overrides`` treats ``None`` as "keep the current value", but a
        # stored ``None`` prompt name means the session publishes nothing.
        return replace(
            config,
            prompt_name=_restored_prompt_name(row, defaults.prompt_name),
        )

    @staticmethod
    def _optional_catalog_name(row: dict[str, object]) -> str | None:
        catalog_name = row.get("catalog_name")
        return catalog_name if isinstance(catalog_name, str) else None

    @staticmethod
    def _optional_id(row: dict[str, object], field: str) -> str | None:
        value = row.get(field)
        return str(value) if value is not None else None

    @staticmethod
    def _created_at(row: dict[str, object]) -> datetime:
        created_at = row["created_at"]
        if not isinstance(created_at, datetime):
            raise TypeError("Stored session created_at must be a datetime.")
        return created_at

    @staticmethod
    def _agent_turn_info(row: dict[str, object]) -> AgentTurnInfo:
        result = row["result"]
        if not isinstance(result, dict):
            raise TypeError("Stored agent turn result must be an object.")
        return AgentTurnInfo(
            id=str(row["id"]),
            created_at=SessionManager._created_at(row),
            result=result,
            summary=SessionManager._optional_string(row, "summary"),
            summary_kind=SessionManager._optional_string(row, "summary_kind"),
            context_tokens=SessionManager._optional_int(row, "context_tokens"),
            context_source=SessionManager._optional_string(row, "context_source"),
        )

    @staticmethod
    def _optional_string(row: dict[str, object] | None, field: str) -> str | None:
        value = (row or {}).get(field)
        return value if isinstance(value, str) else None

    @staticmethod
    def _optional_int(row: dict[str, object] | None, field: str) -> int | None:
        value = (row or {}).get(field)
        return value if isinstance(value, int) and not isinstance(value, bool) else None
