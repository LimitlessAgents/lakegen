"""Process-level logging configuration for LakeGen entrypoints.

Library modules only acquire stdlib loggers and emit records; handlers belong
to the process entrypoint. Call :func:`configure_logging` once at startup.
"""

from __future__ import annotations

import logging
import os
import sys

LOG_LEVEL_ENV = "LAKEGEN_LOG_LEVEL"
_DEFAULT_LEVEL = logging.INFO
_HANDLER_MARKER = "_lakegen_stderr_handler"
_FORMAT = "%(asctime)s %(levelname)s %(name)s: %(message)s"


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
        handler.setFormatter(logging.Formatter(_FORMAT))
        setattr(handler, _HANDLER_MARKER, True)
        logger.addHandler(handler)
    handler.setLevel(level)
    logger.setLevel(level)
    return logger
