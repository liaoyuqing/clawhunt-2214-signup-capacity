"""Evidence: runtime versions, server build and the live index definitions.

Prints no connection strings and no credentials.
"""
from __future__ import annotations

import importlib.metadata as metadata
import os
import platform
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import redis  # noqa: E402
from sqlalchemy import create_engine, text  # noqa: E402

PACKAGES = (
    "fastapi",
    "uvicorn",
    "SQLAlchemy",
    "psycopg",
    "alembic",
    "redis",
    "pydantic",
    "httpx",
    "anyio",
    "pytest",
)


def main() -> int:
    database_url = os.environ.get("DATABASE_URL") or os.environ.get("TEST_DATABASE_URL")
    if not database_url:
        print("DATABASE_URL (or TEST_DATABASE_URL) is required")
        return 2

    print("python=%s" % sys.version.split()[0])
    print("platform=%s" % platform.platform())
    for name in PACKAGES:
        print("%s=%s" % (name, metadata.version(name)))

    engine = create_engine(database_url)
    with engine.connect() as connection:
        print("postgres=%s" % connection.execute(text("SELECT version()")).scalar())
        print(
            "default_transaction_isolation=%s"
            % connection.execute(text("SHOW default_transaction_isolation")).scalar()
        )
        print(
            "alembic_version=%s"
            % connection.execute(text("SELECT version_num FROM alembic_version")).scalar()
        )
        print("indexes_on_signups:")
        rows = connection.execute(
            text(
                "SELECT indexname, indexdef FROM pg_indexes "
                "WHERE tablename = 'signups' ORDER BY indexname"
            )
        ).all()
        for name, definition in rows:
            print("  %s :: %s" % (name, definition))
    engine.dispose()

    redis_url = os.environ.get("REDIS_URL")
    if redis_url:
        client = redis.Redis.from_url(redis_url, decode_responses=True)
        info = client.info("server")
        print("redis_server=%s" % info.get("redis_version"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
