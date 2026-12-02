"""
Lightweight Thread-Safe Circuit Breaker for External API Providers.
Prevents cascading failures and wasted latency when an upstream API is down,
rate-limited, or misconfigured.
"""

import threading
import time
from typing import Optional


class CircuitBreaker:
    """
    Closed -> Open (after `failure_threshold` consecutive failures or immediate trip)
    Open -> Half-Open (after `recovery_seconds` elapse, allowing a probe request)
    Half-Open -> Closed (on success) or Open (on failure)
    """

    def __init__(self, name: str, failure_threshold: int = 4, recovery_seconds: float = 60.0):
        self.name = name
        self.failure_threshold = failure_threshold
        self.recovery_seconds = recovery_seconds
        self._lock = threading.Lock()
        self._failures = 0
        self._open_until: Optional[float] = None
        self._last_reason: str = ""

    def allow_request(self) -> bool:
        now = time.monotonic()
        with self._lock:
            if self._open_until is None:
                return True
            if now >= self._open_until:
                # Half-open: allow one probe attempt
                return True
            return False

    def record_success(self) -> None:
        with self._lock:
            self._failures = 0
            self._open_until = None
            self._last_reason = ""

    def record_failure(self, reason: str = "", *, open_immediately: bool = False, cooldown_seconds: Optional[float] = None) -> None:
        now = time.monotonic()
        with self._lock:
            self._failures += 1
            if reason:
                self._last_reason = reason
            if open_immediately or self._failures >= self.failure_threshold:
                wait = cooldown_seconds if cooldown_seconds is not None else self.recovery_seconds
                self._open_until = now + wait

    def status(self) -> dict:
        now = time.monotonic()
        with self._lock:
            is_open = self._open_until is not None and now < self._open_until
            remaining = max(0, int(self._open_until - now)) if is_open else 0
            return {
                "state": "open" if is_open else "closed",
                "consecutive_failures": self._failures,
                "retry_in_seconds": remaining,
                "last_reason": self._last_reason or None,
            }


class TTLCache:
    """Bounded thread-safe in-memory TTL cache."""

    def __init__(self, ttl_seconds: float = 300.0, max_entries: int = 128):
        self.ttl_seconds = ttl_seconds
        self.max_entries = max_entries
        self._lock = threading.Lock()
        self._store: dict[str, tuple[float, object]] = {}

    def get(self, key: str):
        now = time.monotonic()
        with self._lock:
            entry = self._store.get(key)
            if not entry:
                return None
            expires_at, value = entry
            if now >= expires_at:
                del self._store[key]
                return None
            return value

    def set(self, key: str, value: object) -> None:
        now = time.monotonic()
        with self._lock:
            if len(self._store) >= self.max_entries and key not in self._store:
                expired = [k for k, (exp, _) in self._store.items() if now >= exp]
                for k in expired:
                    del self._store[k]
                if len(self._store) >= self.max_entries:
                    oldest_key = next(iter(self._store))
                    del self._store[oldest_key]
            self._store[key] = (now + self.ttl_seconds, value)
