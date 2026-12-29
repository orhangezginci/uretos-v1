"""
Slows down guessing of passwords and activation keys. Counted in memory: auth-api runs as one process,
and a restart only resets the counters.
"""
from __future__ import annotations

import math
import threading
import time

WINDOW_SECONDS = 15 * 60
MAX_ENTRIES = 50_000


class TooManyAttempts(Exception):
    def __init__(self, retry_after: int):
        super().__init__("too many attempts")
        self.retry_after = retry_after


_attempts: dict[tuple, list[float]] = {}
_lock = threading.Lock()


def attempt(limits: dict[tuple, int]) -> None:
    """Counts an attempt BEFORE it is checked, so that many requests at once do not slip through."""
    now = time.monotonic()
    with _lock:
        if len(_attempts) > MAX_ENTRIES:
            for key in [k for k, times in _attempts.items() if times[-1] <= now - WINDOW_SECONDS]:
                del _attempts[key]
        for key, limit in limits.items():
            recent = [t for t in _attempts.get(key, ()) if t > now - WINDOW_SECONDS]
            if len(recent) >= limit:
                raise TooManyAttempts(math.ceil(recent[-limit] + WINDOW_SECONDS - now))
        for key in limits:
            _attempts[key] = [t for t in _attempts.get(key, ()) if t > now - WINDOW_SECONDS] + [now]


def succeeded(limits: dict[tuple, int]) -> None:
    """A correct attempt is no guess: take it out again."""
    with _lock:
        for key in limits:
            if _attempts.get(key):
                _attempts[key].pop()
                if not _attempts[key]:
                    del _attempts[key]
