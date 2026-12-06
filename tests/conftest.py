"""Shared fixtures: a real PostgreSQL 16 schema built by Alembic, one app per test."""
from __future__ import annotations

import os
import uuid
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import text

from app.config import Settings
from app.db import build_engine, build_session_factory
from app.events import InProcessEventBus
from app.idempotency import InMemoryIdempotencyStore
from app.main import create_app

ROOT = Path(__file__).resolve().parents[1]
DATABASE_URL = os.environ.get("TEST_DATABASE_URL") or os.environ.get("DATABASE_URL")


@pytest.fixture(scope="session")
def database_url() -> str:
    if not DATABASE_URL:
        pytest.skip("TEST_DATABASE_URL (or DATABASE_URL) must point at PostgreSQL 16")
    return DATABASE_URL


@pytest.fixture(scope="session")
def migrated(database_url: str):
    """Drop the schema and rebuild it through Alembic so tests exercise the migration."""
    os.environ["DATABASE_URL"] = database_url
    bootstrap = build_engine(
        Settings(database_url=database_url, pool_size=1, max_overflow=2), database_url
    )
    with bootstrap.begin() as connection:
        connection.execute(text("DROP SCHEMA IF EXISTS public CASCADE"))
        connection.execute(text("CREATE SCHEMA public"))
    bootstrap.dispose()

    config = Config(str(ROOT / "alembic.ini"))
    config.set_main_option("script_location", str(ROOT / "migrations"))
    command.upgrade(config, "head")
    return database_url


@pytest.fixture(scope="session")
def engine(migrated: str):
    settings = Settings(
        database_url=migrated,
        pool_size=20,
        max_overflow=60,
        # 50 requests serialize on the event row lock; the sandbox PG is reached over a
        # tunnel, so the budget must cover the whole queue rather than one holder.
        lock_timeout_ms=120_000,
        statement_timeout_ms=180_000,
    )
    engine = build_engine(settings, migrated)
    yield engine
    engine.dispose()


@pytest.fixture(scope="session")
def session_factory(engine):
    return build_session_factory(engine)


@pytest.fixture(autouse=True)
def clean_tables(engine):
    with engine.begin() as connection:
        connection.execute(
            text(
                "TRUNCATE tickets, signups, event_form_questions, events, members "
                "RESTART IDENTITY CASCADE"
            )
        )
    yield


@pytest.fixture()
def settings(migrated: str) -> Settings:
    return Settings(
        database_url=migrated,
        redis_url=os.environ.get("REDIS_URL") or None,
        redis_prefix=f"ch2214:test:{uuid.uuid4().hex[:8]}:",
        pool_size=20,
        max_overflow=60,
        lock_timeout_ms=120_000,
        statement_timeout_ms=180_000,
        idempotency_wait_seconds=8.0,
    )


@pytest.fixture()
def event_bus() -> InProcessEventBus:
    return InProcessEventBus()


@pytest.fixture()
def app(settings: Settings, engine, event_bus):
    return create_app(
        settings=settings,
        engine=engine,
        idempotency=InMemoryIdempotencyStore(),
        event_bus=event_bus,
    )


@pytest.fixture()
def anyio_backend() -> str:
    return "asyncio"
