"""In-memory login failure throttle."""

from __future__ import annotations

import math
import threading
import time
from collections.abc import Callable, Hashable

_MAX_FAILURES = 5
_WINDOW_SECONDS = 15 * 60
_MAX_KEYS = 10_000


class LoginThrottle:
    """Block repeated failed logins for a fixed window.

    State lives in process memory. Each API worker keeps its own counts.
    Callers choose the keys, so the caller decides what a block covers.
    """

    def __init__(
        self,
        *,
        max_failures: int = _MAX_FAILURES,
        window_seconds: int = _WINDOW_SECONDS,
        max_keys: int = _MAX_KEYS,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self._max_failures = max_failures
        self._window_seconds = window_seconds
        self._max_keys = max_keys
        self._clock = clock
        self._failures: dict[Hashable, list[float]] = {}
        self._last_sweep = 0.0
        self._lock = threading.Lock()

    def _prune(self, key: Hashable, now: float) -> list[float]:
        cutoff = now - self._window_seconds
        attempts = [stamp for stamp in self._failures.get(key, []) if stamp > cutoff]
        if attempts:
            self._failures[key] = attempts
        else:
            self._failures.pop(key, None)
        return attempts

    def _sweep(self, now: float) -> None:
        """Drop expired keys, then oldest keys until under the cap."""
        self._last_sweep = now
        cutoff = now - self._window_seconds
        stale = [
            key
            for key, attempts in self._failures.items()
            if not attempts or attempts[-1] <= cutoff
        ]
        for key in stale:
            del self._failures[key]
        while len(self._failures) > self._max_keys:
            oldest = min(self._failures, key=lambda k: self._failures[k][-1])
            del self._failures[oldest]

    def retry_after(self, *keys: Hashable) -> int:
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

    def record_failure(self, *keys: Hashable) -> None:
        now = self._clock()
        with self._lock:
            for key in keys:
                attempts = self._prune(key, now)
                attempts.append(now)
                self._failures[key] = attempts
            if (
                now - self._last_sweep >= self._window_seconds
                or len(self._failures) > self._max_keys
            ):
                self._sweep(now)

    def clear(self, *keys: Hashable) -> None:
        with self._lock:
            for key in keys:
                self._failures.pop(key, None)
