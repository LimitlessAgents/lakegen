"""Optional Phoenix tracing for lakegen.

Tracing is instrumentation, not an eval concern, and it must cost nothing when
it is not configured. Nothing here imports ``phoenix`` or ``opentelemetry`` at
module import time, and every public entry point degrades to a no-op, so agent
code can always call it unconditionally::

    from lakegen.helper.phoenix import SpanKind, span

    with span("llm.complete", kind=SpanKind.LLM, model=model) as traced:
        response = router.complete(provider, request)
        traced.set_output(response.content)

Enabling it requires ``PHOENIX_COLLECTOR_ENDPOINT`` (e.g.
``http://localhost:6006``) and the ``arize-phoenix-client`` and
``arize-phoenix-otel`` packages (installed by ``uv sync`` via the ``dev``
group).
``LAKEGEN_TRACING=0`` forces tracing off; otherwise the endpoint enables it.
``PHOENIX_PROJECT_NAME`` overrides the project name (default ``lakegen``).

Prompt versioning mirrors the static system prompts into Phoenix and tags each
LLM span with the version that produced it. Only the prompt as written is
versioned: the per-turn text built from it (active catalog, tools) is not.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import threading
from collections.abc import Iterator, Mapping
from contextlib import contextmanager, nullcontext
from dataclasses import dataclass
from enum import StrEnum
from time import monotonic
from typing import TYPE_CHECKING, Any
from urllib.parse import quote

if TYPE_CHECKING:
    from opentelemetry.trace import Span as OtelSpan

    from lakegen.agent.model import AgentConfig

logger = logging.getLogger(__name__)

TRACING_ENV = "LAKEGEN_TRACING"
_ENDPOINT_ENV = "PHOENIX_COLLECTOR_ENDPOINT"
_FALSY = {"0", "false", "no", "off"}

# A registry that keeps failing is retried at most once per interval rather
# than on every turn.
_PROMPT_RETRY_SECONDS = 30.0

# Broken instrumentation must not flood the logs either: each failure class
# warns once per process.
_warn_lock = threading.Lock()
_warned_failures: set[str] = set()


def _warn_failure_once(
    kind: str,
    error: BaseException,
    message: str,
    *args: Any,
) -> None:
    with _warn_lock:
        if kind in _warned_failures:
            return
        _warned_failures.add(kind)
    logger.warning(message, *args, exc_info=error)


class SpanKind(StrEnum):
    """OpenInference span kind, used by Phoenix to render an LLM app."""

    CHAIN = "CHAIN"
    AGENT = "AGENT"
    LLM = "LLM"
    TOOL = "TOOL"


@dataclass(frozen=True)
class PromptRef:
    """The versioned prompt a traced LLM call was made with."""

    template: str
    version: str | None = None


def enabled() -> bool:
    """Whether tracing is requested for this process."""
    if not os.getenv(_ENDPOINT_ENV):
        return False
    return os.getenv(TRACING_ENV, "").strip().lower() not in _FALSY


class Span:
    """Thin span handle.

    Attribute writes are best-effort: tracing must never change agent
    behaviour, so anything Phoenix or OpenTelemetry rejects is dropped rather
    than raised. An inactive ``Span`` silently discards everything.
    """

    __slots__ = ("_span",)

    def __init__(self, span: OtelSpan | None = None) -> None:
        self._span = span

    @property
    def active(self) -> bool:
        return self._span is not None and self._span.is_recording()

    def set_attribute(self, key: str, value: Any) -> None:
        if self._span is None:
            return
        cleaned = _attribute_value(value)
        if cleaned is None:
            return
        try:
            self._span.set_attribute(key, cleaned)
        except Exception as error:  # noqa: BLE001 - telemetry is best-effort
            _warn_failure_once(
                "span-attribute",
                error,
                "Phoenix span attribute update failed; continuing without it.",
            )

    def set_attributes(self, attributes: Mapping[str, Any]) -> None:
        for key, value in attributes.items():
            self.set_attribute(key, value)

    def set_input(self, value: Any) -> None:
        """Record a value the agent sent to the model or tool."""
        self._set_message("input", value)

    def set_output(self, value: Any) -> None:
        """Record a value the agent received from the model or tool."""
        self._set_message("output", value)

    def set_prompt(self, prompt: PromptRef) -> None:
        """Record the OpenInference prompt-template attributes on this span."""
        self.set_attribute("llm.prompt_template.template", prompt.template)
        self.set_attribute("llm.prompt_template.version", prompt.version)

    def set_token_usage(self, usage: Any) -> None:
        """Record OpenInference token counts from a provider usage report."""
        if usage is None:
            return
        self.set_attributes(
            {
                "llm.token_count.prompt": usage.prompt_tokens,
                "llm.token_count.completion": usage.completion_tokens,
                "llm.token_count.total": usage.total_tokens,
            }
        )

    def record_exception(self, error: BaseException) -> None:
        if self._span is None:
            return
        try:
            self._span.record_exception(error)
            self._span.set_status(_error_status())
        except Exception as record_error:  # noqa: BLE001 - telemetry is best-effort
            _warn_failure_once(
                "span-record",
                record_error,
                "Phoenix span exception recording failed; continuing.",
            )

    def _set_message(self, direction: str, value: Any) -> None:
        if self._span is None:
            return
        text = isinstance(value, str)
        self.set_attribute(f"{direction}.value", value)
        self.set_attribute(
            f"{direction}.mime_type", "text/plain" if text else "application/json"
        )


def _error_status() -> Any:
    try:
        from opentelemetry.trace import Status, StatusCode
    except ImportError:  # pragma: no cover - opentelemetry is a hard test dep
        return None
    return Status(StatusCode.ERROR)


def _attribute_value(value: Any) -> Any:
    if value is None:
        return None
    if isinstance(value, bool | int | float | str):
        return value
    if isinstance(value, bytes):
        return value.decode("utf-8", "replace")
    return _json(value)


def _json(value: Any) -> str:
    try:
        return json.dumps(value, default=str)
    except (TypeError, ValueError):  # pragma: no cover - default=str is total
        return repr(value)


_lock = threading.Lock()
_provider: Any = None
_configured = False

_prompt_lock = threading.Lock()
_client: Any = None
_prompt_versions: dict[tuple[str, str], str] = {}
_prompt_retry_at: dict[tuple[str, str], float] = {}
_prompt_key_locks: dict[tuple[str, str], threading.Lock] = {}

# Phoenix validates ``model_provider`` against its own enum; an unknown value
# silently disables versioning, so map only what we can name.
_PHOENIX_PROVIDERS = frozenset(
    {
        "OPENAI",
        "AZURE_OPENAI",
        "ANTHROPIC",
        "GOOGLE",
        "DEEPSEEK",
        "XAI",
        "AWS",
        "OLLAMA",
        "CEREBRAS",
        "FIREWORKS",
        "GROQ",
        "MOONSHOT",
        "MINIMAX",
        "PERPLEXITY",
        "TOGETHER",
        "ZAI",
        "META",
    }
)


def _phoenix_provider(provider: str) -> str:
    upper = provider.strip().upper()
    return upper if upper in _PHOENIX_PROVIDERS else "OPENAI"


def _get_client() -> Any | None:
    global _client
    if _client is not None:
        return _client
    try:
        from phoenix.client import Client
    except ImportError:
        return None
    try:
        # The client reads its endpoint, credentials and timeouts from env.
        _client = Client()
    except Exception as error:  # noqa: BLE001 - a broken client must not break turns
        _warn_failure_once(
            "client",
            error,
            "Phoenix client initialisation failed; prompt versioning disabled.",
        )
        return None
    return _client


def _list_prompt_versions(client: Any, name: str) -> list[Mapping[str, Any]]:
    """Fetch every stored version of prompt ``name`` through the Phoenix client."""
    http = getattr(client, "_client", None)
    if http is None:
        return []
    path = f"v1/prompts/{quote(name, safe='')}/versions"
    versions: list[Mapping[str, Any]] = []
    cursor: str | None = None
    while True:
        params: dict[str, object] = {"limit": 100}
        if cursor is not None:
            params["cursor"] = cursor
        response = http.get(path, params=params)
        if response.status_code == 404:
            return []
        response.raise_for_status()
        payload = response.json()
        data = payload.get("data")
        if not isinstance(data, list) or not all(
            isinstance(item, Mapping) for item in data
        ):
            raise ValueError("Phoenix returned a malformed prompt version list.")
        versions.extend(data)
        next_cursor = payload.get("next_cursor")
        if not isinstance(next_cursor, str) or not next_cursor:
            return versions
        cursor = next_cursor


_FINGERPRINT_LIMIT = 5
_FINGERPRINT_MAX_CHARS = 200


def _clip_fingerprint(line: str) -> str:
    if len(line) <= _FINGERPRINT_MAX_CHARS:
        return line
    clipped = line[:_FINGERPRINT_MAX_CHARS]
    head, separator, _ = clipped.rpartition(" ")
    return head if separator and head else clipped


def _fingerprints_from_template(template: str) -> tuple[str, ...]:
    """Pick a few distinctive lines from a prompt to use as fingerprints."""
    fingerprints: list[str] = []
    fallback: str | None = None
    in_code_block = False
    for raw_line in template.splitlines():
        stripped = raw_line.strip()
        if stripped.startswith("```"):
            in_code_block = not in_code_block
            continue
        if in_code_block:
            continue
        line = " ".join(stripped.lstrip("#-*+").split()).lower()
        if not line:
            continue
        line = _clip_fingerprint(line)
        if fallback is None:
            fallback = line
        if len(line) < 18 or len(line.split()) < 3:
            continue
        if line not in fingerprints:
            fingerprints.append(line)
        if len(fingerprints) >= _FINGERPRINT_LIMIT:
            break
    if not fingerprints and fallback:
        fingerprints.append(fallback)
    return tuple(fingerprints)


def _prompt_metadata(digest: str, fingerprints: tuple[str, ...]) -> dict[str, Any]:
    metadata: dict[str, Any] = {"sha256": digest}
    if fingerprints:
        metadata["fingerprints"] = list(fingerprints)
    return metadata


def _sync_prompt_version(
    key: tuple[str, str],
    *,
    template: str,
    model: str,
    provider: str,
) -> str | None:
    """Reuse the Phoenix version whose content matches, or create a new one."""
    name, digest = key
    client = _get_client()
    if client is None:
        return None

    try:
        versions = _list_prompt_versions(client, name)
    except Exception as error:  # noqa: BLE001 - prompt sync is best-effort
        _warn_failure_once(
            "prompt-sync",
            error,
            "Phoenix prompt version lookup failed; skipping prompt sync.",
        )
        return None

    for version in versions:
        existing_metadata = version.get("metadata")
        if (
            isinstance(existing_metadata, Mapping)
            and existing_metadata.get("sha256") == digest
        ):
            version_id = version.get("id")
            if isinstance(version_id, str):
                return version_id

    metadata = _prompt_metadata(digest, _fingerprints_from_template(template))

    try:
        from phoenix.client.types.prompts import PromptVersion
    except ImportError:
        return None

    try:
        created = client.prompts.create(
            name=name,
            version=PromptVersion(
                [{"role": "system", "content": template}],
                model_name=model,
                model_provider=_phoenix_provider(provider),
                template_format="NONE",
                metadata=metadata,
            ),
        )
    except Exception as error:  # noqa: BLE001 - prompt sync is best-effort
        _warn_failure_once(
            "prompt-sync",
            error,
            "Phoenix prompt version creation failed; skipping prompt sync.",
        )
        return None

    return created.id if isinstance(created.id, str) else None


def _key_lock(key: tuple[str, str]) -> threading.Lock:
    with _prompt_lock:
        return _prompt_key_locks.setdefault(key, threading.Lock())


def sync_prompt(
    name: str,
    template: str,
    *,
    model: str,
    provider: str = "openai",
) -> str | None:
    """Ensure ``template`` is versioned in Phoenix under ``name`` and return its ID.

    Identical content is stored once: versions are matched by a content hash in
    their metadata, and the result is cached for the life of the process. A
    failed lookup backs off instead of retrying on every turn. Fingerprints are
    extracted from the template and fixed in the version metadata when it is
    created. Degrades to ``None`` when Phoenix is disabled, unconfigured, or
    unreachable.
    """
    if not enabled() or not template:
        return None
    key = (name, hashlib.sha256(template.encode("utf-8")).hexdigest())

    with _prompt_lock:  # cheap check
        if key in _prompt_versions:
            return _prompt_versions[key]
        if _prompt_retry_at.get(key, 0.0) > monotonic():
            return None

    with _key_lock(key):  # only same-prompt callers wait
        with _prompt_lock:  # re-check: leader may have finished
            if key in _prompt_versions:
                return _prompt_versions[key]
            if _prompt_retry_at.get(key, 0.0) > monotonic():
                return None
        version = _sync_prompt_version(  # network, no shared lock held
            key,
            template=template,
            model=model,
            provider=provider,
        )
        with _prompt_lock:
            if version is None:
                _prompt_retry_at[key] = monotonic() + _PROMPT_RETRY_SECONDS
            else:
                _prompt_versions[key] = version
        return version


def resolve_prompt(
    name: str,
    template: str,
    *,
    model: str,
    provider: str = "openai",
) -> PromptRef:
    """Return the versioned reference for ``template``, synced when enabled."""
    return PromptRef(
        template=template,
        version=sync_prompt(name, template, model=model, provider=provider),
    )


def agent_attributes(agent_config: AgentConfig) -> dict[str, Any]:
    """Span attributes describing the agent configuration a span ran under."""
    return {
        "model": agent_config.model,
        "provider": agent_config.provider,
        "system_prompt_sha256": agent_config.system_prompt_sha256,
        "compression_prompt_sha256": agent_config.compression_prompt_sha256,
    }


def _tracer() -> Any | None:
    """Return a tracer, registering a Phoenix provider on first use."""
    global _provider, _configured

    if not enabled():
        return None
    if _configured:
        return _provider.get_tracer("lakegen") if _provider is not None else None

    with _lock:
        if not _configured:
            _provider = _register()
            _configured = True
    return _provider.get_tracer("lakegen") if _provider is not None else None


def _register() -> Any | None:
    try:
        from phoenix.otel import register
    except ImportError:
        # Tracing is optional: without the extra, stay silent and inert.
        return None
    try:
        return register(
            project_name=os.getenv("PHOENIX_PROJECT_NAME") or "lakegen",
            # batching keeps export off the agent's critical path
            batch=True,
            verbose=False,
            auto_instrument=False,
            set_global_tracer_provider=False,
        )
    except Exception as error:  # noqa: BLE001 - a broken collector must not break turns
        _warn_failure_once(
            "registration",
            error,
            "Phoenix tracing registration failed; tracing disabled.",
        )
        return None


@contextmanager
def span(
    name: str,
    *,
    kind: SpanKind | str = SpanKind.CHAIN,
    attributes: Mapping[str, Any] | None = None,
    **extra: Any,
) -> Iterator[Span]:
    """Open a span as the current span for the duration of the block.

    ``extra`` keyword arguments become span attributes, so call sites can stay
    declarative: ``span("llm.complete", kind=SpanKind.LLM, model=model)``.
    """
    tracer = _tracer()
    if tracer is None:
        yield Span()
        return

    try:
        # Error recording stays explicit so an exception is recorded exactly
        # once, by the handler below rather than by the span manager as well.
        manager = tracer.start_as_current_span(
            name,
            record_exception=False,
            set_status_on_exception=False,
        )
        otel_span = manager.__enter__()
    except Exception as error:  # noqa: BLE001 - telemetry is best-effort
        _warn_failure_once(
            "span-start",
            error,
            "Phoenix span failed to start; continuing without tracing.",
        )
        yield Span()
        return

    handle = Span(otel_span)
    handle.set_attribute("openinference.span.kind", str(kind))
    if attributes:
        handle.set_attributes(attributes)
    if extra:
        handle.set_attributes(extra)
    try:
        yield handle
    except BaseException as error:
        handle.record_exception(error)
        _exit_quietly(manager, error)
        raise
    else:
        _exit_quietly(manager, None)


def _exit_quietly(manager: Any, error: BaseException | None) -> None:
    try:
        manager.__exit__(
            type(error) if error is not None else None,
            error,
            error.__traceback__ if error is not None else None,
        )
    except Exception as exit_error:  # noqa: BLE001 - telemetry is best-effort
        _warn_failure_once(
            "span-exit",
            exit_error,
            "Phoenix span failed to finish; continuing.",
        )


@contextmanager
def session(session_id: str) -> Iterator[None]:
    """Group spans under one Phoenix session."""
    context = nullcontext()
    if enabled():
        try:
            from phoenix.otel import using_session
        except ImportError:
            pass
        else:
            context = using_session(session_id)
    with context:
        yield


def flush() -> None:
    """Wait for buffered spans to export; call before a short-lived process exits."""
    if not _configured or _provider is None:
        return
    try:
        _provider.force_flush()
    except Exception as error:  # noqa: BLE001 - flush is best-effort
        _warn_failure_once(
            "flush",
            error,
            "Phoenix trace flush failed; buffered spans may be lost.",
        )
