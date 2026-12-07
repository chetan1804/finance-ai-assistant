"""Cost and failure controls around the LLM provider.

* ``TTLCache``: identical context-extraction requests (same conversation, same
  day, same model and prompt version) reuse the earlier parse instead of paying
  for another provider call. Only validated parses are stored, never raw text.
* ``CircuitBreaker``: after repeated provider failures the agent stops calling
  the provider for a cool-down period and answers with the fixed
  "temporarily unavailable" message at once, instead of making every user wait
  for timeouts and retries against a provider that is down.
"""

import hashlib
import json
import os
import threading
import time
from collections import OrderedDict


def _env_int(name, default, minimum, maximum):
    try:
        value = int(os.getenv(name, default))
    except ValueError as error:
        raise RuntimeError(f"{name} must be an integer.") from error
    if not minimum <= value <= maximum:
        raise RuntimeError(f"{name} must be between {minimum} and {maximum}.")
    return value


def cache_key(*parts):
    payload = json.dumps(parts, ensure_ascii=False, sort_keys=True, default=str)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


class TTLCache:
    def __init__(self, max_entries=1024, ttl_seconds=3600, clock=time.monotonic):
        self.max_entries = max_entries
        self.ttl_seconds = ttl_seconds
        self.clock = clock
        self._items = OrderedDict()
        self._lock = threading.Lock()

    def get(self, key):
        with self._lock:
            item = self._items.get(key)
            if item is None:
                return None
            expires_at, value = item
            if expires_at < self.clock():
                del self._items[key]
                return None
            self._items.move_to_end(key)
            return dict(value)

    def set(self, key, value):
        if self.max_entries == 0:
            return
        with self._lock:
            self._items[key] = (self.clock() + self.ttl_seconds, dict(value))
            self._items.move_to_end(key)
            while len(self._items) > self.max_entries:
                self._items.popitem(last=False)

    def clear(self):
        with self._lock:
            self._items.clear()


class CircuitBreaker:
    """Closed -> open after ``threshold`` consecutive failures -> half-open."""

    def __init__(self, threshold=5, cooldown_seconds=30, clock=time.monotonic):
        self.threshold = threshold
        self.cooldown_seconds = cooldown_seconds
        self.clock = clock
        self.failures = 0
        self.opened_at = None
        self._lock = threading.Lock()

    @property
    def state(self):
        if self.opened_at is None:
            return "closed"
        if self.clock() - self.opened_at >= self.cooldown_seconds:
            return "half_open"
        return "open"

    def allow_request(self):
        with self._lock:
            return self.state != "open"

    def record_success(self):
        with self._lock:
            self.failures = 0
            self.opened_at = None

    def record_failure(self):
        with self._lock:
            self.failures += 1
            if self.state == "half_open" or self.failures >= self.threshold:
                self.opened_at = self.clock()

    def reset(self):
        self.record_success()


context_cache = TTLCache(
    max_entries=_env_int("FINANCE_LLM_CACHE_MAX_ENTRIES", 1024, 0, 100_000),
    ttl_seconds=_env_int("FINANCE_LLM_CACHE_TTL_SECONDS", 3600, 1, 86_400),
)
provider_breaker = CircuitBreaker(
    threshold=_env_int("FINANCE_LLM_BREAKER_THRESHOLD", 5, 1, 100),
    cooldown_seconds=_env_int("FINANCE_LLM_BREAKER_COOLDOWN_SECONDS", 30, 1, 3600),
)
