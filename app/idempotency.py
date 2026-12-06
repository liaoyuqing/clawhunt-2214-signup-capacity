"""Idempotency-Key storage with a single-flight claim (Redis in production).

Contract: the first successful response for a key is stored for 24 hours and every
replay inside the window returns that exact payload. A failed attempt releases the
claim so the client may retry. The in-memory store implements the same contract and is
only used when REDIS_URL is absent (tests, single-process local run).
"""
from __future__ import annotations

import json
import threading
import time
from typing import Any, Protocol

import redis

from app.config import Settings


class IdempotencyStore(Protocol):
    def get(self, key: str) -> dict[str, Any] | None: ...

    def claim(self, key: str) -> bool: ...

    def release(self, key: str) -> None: ...

    def save(self, key: str, payload: dict[str, Any], ttl_seconds: int) -> None: ...


class InMemoryIdempotencyStore:
    """Thread-safe store for tests and single-process runs; state dies with the process."""

    def __init__(self, clock=time.monotonic) -> None:
        self._clock = clock
        self._lock = threading.Lock()
        self._values: dict[str, tuple[float, dict[str, Any]]] = {}
        self._claims: dict[str, float] = {}

    def get(self, key: str) -> dict[str, Any] | None:
        with self._lock:
            item = self._values.get(key)
            if item is None:
                return None
            expires_at, payload = item
            if expires_at <= self._clock():
                self._values.pop(key, None)
                return None
            return payload

    def claim(self, key: str) -> bool:
        now = self._clock()
        with self._lock:
            expires_at = self._claims.get(key)
            if expires_at is not None and expires_at > now:
                return False
            self._claims[key] = now + 30.0
            return True

    def release(self, key: str) -> None:
        with self._lock:
            self._claims.pop(key, None)

    def save(self, key: str, payload: dict[str, Any], ttl_seconds: int) -> None:
        with self._lock:
            self._values[key] = (self._clock() + ttl_seconds, payload)

    def count_keys(self) -> int:
        """Diagnostics helper: number of stored results (expired entries included until read)."""
        with self._lock:
            return len(self._values)


class RedisIdempotencyStore:
    """Redis-backed store; keys are namespaced and every value carries a TTL."""

    def __init__(self, url: str, prefix: str, lock_seconds: int = 30) -> None:
        self._redis = redis.Redis.from_url(url, decode_responses=True)
        self._prefix = prefix
        self._lock_seconds = lock_seconds

    def _k(self, key: str) -> str:
        return f"{self._prefix}{key}"

    def get(self, key: str) -> dict[str, Any] | None:
        raw = self._redis.get(self._k(key))
        if raw is None:
            return None
        try:
            return json.loads(raw)
        except json.JSONDecodeError:
            return None

    def claim(self, key: str) -> bool:
        return bool(self._redis.set(self._k(key), "1", nx=True, ex=self._lock_seconds))

    def release(self, key: str) -> None:
        self._redis.delete(self._k(key))

    def save(self, key: str, payload: dict[str, Any], ttl_seconds: int) -> None:
        self._redis.set(self._k(key), json.dumps(payload, ensure_ascii=False), ex=ttl_seconds)

    def count_keys(self) -> int:
        """Diagnostics helper: number of keys under this store's prefix."""
        return sum(1 for _ in self._redis.scan_iter(match=f"{self._prefix}*"))

    def ping(self) -> bool:
        """Readiness probe used by the evidence scripts and the health check."""
        return bool(self._redis.ping())

    def flush_prefix(self) -> int:
        """Test helper: delete every key under this store's prefix."""
        keys = list(self._redis.scan_iter(match=f"{self._prefix}*"))
        if keys:
            self._redis.delete(*keys)
        return len(keys)


def build_idempotency_store(settings: Settings) -> IdempotencyStore:
    if settings.redis_url:
        store = RedisIdempotencyStore(
            settings.redis_url, settings.redis_prefix, settings.idempotency_lock_seconds
        )
        try:
            store.ping()
            return store
        except redis.RedisError:
            # A Redis outage must not take signup down; the fallback is process-local.
            pass
    return InMemoryIdempotencyStore()
