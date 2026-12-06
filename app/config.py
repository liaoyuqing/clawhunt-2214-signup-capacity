"""Environment-only configuration (no secrets in source)."""
from __future__ import annotations

import os
from dataclasses import dataclass


def _int_env(name: str, default: int) -> int:
    raw = os.environ.get(name)
    return default if raw is None or raw.strip() == "" else int(raw)


def _float_env(name: str, default: float) -> float:
    raw = os.environ.get(name)
    return default if raw is None or raw.strip() == "" else float(raw)


@dataclass(frozen=True)
class Settings:
    """Runtime settings; the database DSN and Redis DSN come from the environment."""

    database_url: str
    redis_url: str | None = None
    redis_prefix: str = "ch2214:"
    idempotency_ttl_seconds: int = 86_400
    idempotency_wait_seconds: float = 5.0
    idempotency_lock_seconds: int = 30
    lock_timeout_ms: int = 8_000
    statement_timeout_ms: int = 15_000
    pool_size: int = 20
    max_overflow: int = 40
    ticket_collision_retries: int = 3

    @classmethod
    def from_env(cls) -> "Settings":
        database_url = os.environ.get("DATABASE_URL", "").strip()
        if not database_url:
            raise RuntimeError("DATABASE_URL is required")
        return cls(
            database_url=database_url,
            redis_url=os.environ.get("REDIS_URL") or None,
            redis_prefix=os.environ.get("REDIS_PREFIX", "ch2214:"),
            idempotency_ttl_seconds=_int_env("IDEMPOTENCY_TTL_SECONDS", 86_400),
            idempotency_wait_seconds=_float_env("IDEMPOTENCY_WAIT_SECONDS", 5.0),
            idempotency_lock_seconds=_int_env("IDEMPOTENCY_LOCK_SECONDS", 30),
            lock_timeout_ms=_int_env("DB_LOCK_TIMEOUT_MS", 8_000),
            statement_timeout_ms=_int_env("DB_STATEMENT_TIMEOUT_MS", 15_000),
            pool_size=_int_env("DB_POOL_SIZE", 20),
            max_overflow=_int_env("DB_MAX_OVERFLOW", 40),
            ticket_collision_retries=_int_env("TICKET_COLLISION_RETRIES", 3),
        )
