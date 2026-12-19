"""Process-level logging configuration for LakeGen entrypoints.

Library modules only acquire stdlib loggers and emit records; handlers belong
to the process entrypoint. Call :func:`configure_logging` once at startup.
"""

from __future__ import annotations

import logging
import os
import sys
import traceback
from types import TracebackType

LOG_LEVEL_ENV = "LAKEGEN_LOG_LEVEL"
_DEFAULT_LEVEL = logging.INFO
_HANDLER_MARKER = "_lakegen_stderr_handler"
_LOGGED_ATTR = "_lakegen_logged"
_FORMAT = "%(asctime)s %(levelname)s %(name)s: %(message)s"
_CAUSE_HEADER = "The above exception was the direct cause of the following exception:\n"
_CONTEXT_HEADER = (
    "During handling of the above exception, another exception occurred:\n"
)


def _format_exception(error: BaseException, tb: TracebackType | None) -> str:
    cls = type(error)
    name = (
        cls.__qualname__
        if cls.__module__ == "builtins"
        else f"{cls.__module__}.{cls.__qualname__}"
    )
    if tb is None:
        return f"{name}\n"
    frames = "".join(
        f'  File "{frame.filename}", line {frame.lineno}, in {frame.name}\n'
        for frame in traceback.extract_tb(tb)
    )
    return f"Traceback (most recent call last):\n{frames}{name}\n"


def format_exception_without_messages(exc_info: object) -> str:
    """Format an exception traceback without messages, args, notes or source."""
    if not (isinstance(exc_info, tuple) and len(exc_info) == 3):
        return ""
    error = exc_info[1]
    if not isinstance(error, BaseException):
        return ""

    def render(exc: BaseException, seen: set[int]) -> str:
        if id(exc) in seen:
            return ""
        seen.add(id(exc))
        tb = exc.__traceback__
        if tb is None and exc is error and isinstance(exc_info[2], TracebackType):
            tb = exc_info[2]
        block = _format_exception(exc, tb)
        cause = exc.__cause__
        context = (
            None if cause is not None or exc.__suppress_context__ else exc.__context__
        )
        related = cause if cause is not None else context
        if related is None:
            return block
        inner = render(related, seen)
        if not inner:
            return block
        header = _CAUSE_HEADER if cause is not None else _CONTEXT_HEADER
        return f"{inner}{header}{block}"

    return render(error, set())


def log_error_once(
    logger: logging.Logger,
    message: str,
    *args: object,
    error: BaseException,
) -> None:
    """Log an exception at its owning layer once, skipping later boundaries."""
    if getattr(error, _LOGGED_ATTR, False):
        return
    logger.error(message, *args, exc_info=error)
    setattr(error, _LOGGED_ATTR, True)


class _SanitizingFormatter(logging.Formatter):
    """Formatter whose exception tracebacks omit all exception messages."""

    def formatException(self, ei) -> str:
        return format_exception_without_messages(ei)

    def format(self, record: logging.LogRecord) -> str:
        if record.exc_info:
            # Populate sanitized text before other handlers (e.g. root log
            # capture) can cache and reuse an unsanitized default rendering.
            record.exc_text = self.formatException(record.exc_info)
        return super().format(record)


class _StderrHandler(logging.StreamHandler):
    """Stderr handler that follows the current ``sys.stderr``."""

    @property
    def stream(self):
        return sys.stderr

    @stream.setter
    def stream(self, _value: object) -> None:
        # StreamHandler.__init__ assigns ``stream``; resolving it on every
        # write keeps output attached to the active stderr (including under
        # test capture and reloads).
        pass


def _configured_level() -> int:
    raw = os.getenv(LOG_LEVEL_ENV, "").strip()
    if not raw:
        return _DEFAULT_LEVEL
    level = logging.getLevelNamesMapping().get(raw.upper())
    if level is not None:
        return level
    try:
        numeric = int(raw)
    except ValueError:
        return _DEFAULT_LEVEL
    return numeric if numeric >= 0 else _DEFAULT_LEVEL


def _owned_handler(logger: logging.Logger) -> logging.Handler | None:
    for handler in logger.handlers:
        if getattr(handler, _HANDLER_MARKER, False):
            return handler
    return None


def configure_logging() -> logging.Logger:
    """Install LakeGen's stderr handler once and apply the configured level.

    Safe to call repeatedly (module reloads, multiple ``create_app`` calls).
    """
    logger = logging.getLogger("lakegen")
    level = _configured_level()
    handler = _owned_handler(logger)
    if handler is None:
        handler = _StderrHandler()
        handler.setFormatter(_SanitizingFormatter(_FORMAT))
        setattr(handler, _HANDLER_MARKER, True)
        logger.addHandler(handler)
    handler.setLevel(level)
    logger.setLevel(level)
    return logger
