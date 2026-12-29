"""In-memory login failure throttle."""

from __future__ import annotations

import math
import threading
import time
from collections.abc import Callable

_MAX_FAILURES = 5
_WINDOW_SECONDS = 15 * 60


class LoginThrottle:
    """Block repeated failed logins for a fixed window.

    State lives in process memory. Each API worker keeps its own counts.
    """

    def __init__(
        self,
        *,
        max_failures: int = _MAX_FAILURES,
        window_seconds: int = _WINDOW_SECONDS,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self._max_failures = max_failures
        self._window_seconds = window_seconds
        self._clock = clock
        self._failures: dict[str, list[float]] = {}
        self._lock = threading.Lock()

    def _prune(self, key: str, now: float) -> list[float]:
        cutoff = now - self._window_seconds
        attempts = [stamp for stamp in self._failures.get(key, []) if stamp > cutoff]
        if attempts:
            self._failures[key] = attempts
        else:
            self._failures.pop(key, None)
        return attempts

    def retry_after(self, *keys: str) -> int:
        """Return seconds until a blocked key is allowed again, or 0."""
        now = self._clock()
        wait = 0.0
        with self._lock:
            for key in keys:
                attempts = self._prune(key, now)
                if len(attempts) >= self._max_failures:
                    blocking = attempts[-self._max_failures]
                    wait = max(wait, blocking + self._window_seconds - now)
        if wait <= 0:
            return 0
        return max(1, math.ceil(wait))

    def record_failure(self, *keys: str) -> None:
        now = self._clock()
        with self._lock:
            for key in keys:
                attempts = self._prune(key, now)
                attempts.append(now)
                self._failures[key] = attempts

    def clear(self, *keys: str) -> None:
        with self._lock:
            for key in keys:
                self._failures.pop(key, None)
