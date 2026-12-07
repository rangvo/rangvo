"""Thread-safe token bucket used for global and per-download speed limits."""
from __future__ import annotations

import threading
import time


class TokenBucket:
    """rate = bytes per second; 0 or less means unlimited. Rate can change at runtime."""

    def __init__(self, rate: float = 0):
        self._rate = float(rate)
        self._tokens = 0.0
        self._last = time.monotonic()
        self._lock = threading.Lock()

    @property
    def rate(self) -> float:
        return self._rate

    def set_rate(self, rate: float) -> None:
        with self._lock:
            self._rate = float(rate)
            self._tokens = 0.0
            self._last = time.monotonic()

    def consume(self, n: int, stop_event: threading.Event | None = None) -> None:
        """Take n bytes worth of tokens, sleeping as long as needed (debt model)."""
        with self._lock:
            rate = self._rate
            if rate <= 0:
                return
            now = time.monotonic()
            burst = rate * 0.5
            self._tokens = min(burst, self._tokens + (now - self._last) * rate)
            self._last = now
            self._tokens -= n
            wait = -self._tokens / rate if self._tokens < 0 else 0.0
        # sleep in small steps so pause/cancel stays responsive
        end = time.monotonic() + wait
        while True:
            left = end - time.monotonic()
            if left <= 0:
                return
            if stop_event is not None and stop_event.is_set():
                return
            time.sleep(min(left, 0.2))
