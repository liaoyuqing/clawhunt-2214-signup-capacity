"""AC2 evidence probe: replay one Idempotency-Key three times.

Uses Redis when REDIS_URL is present (the production path) and the in-process store
otherwise; the log prints which backend was exercised.
"""
from __future__ import annotations

import asyncio
import os
import sys
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from alembic import command  # noqa: E402
from alembic.config import Config  # noqa: E402
from sqlalchemy import func, select, text  # noqa: E402

from app.config import Settings  # noqa: E402
from app.db import build_engine, build_session_factory  # noqa: E402
from app.events import InProcessEventBus  # noqa: E402
from app.idempotency import InMemoryIdempotencyStore, RedisIdempotencyStore  # noqa: E402
from app.main import create_app  # noqa: E402
from app.models import Signup  # noqa: E402
from tests.support import (  # noqa: E402
    default_answers,
    mini_client,
    post_signup,
    seed_event,
    seed_member,
    seed_questions,
)


def migrate(database_url: str) -> None:
    os.environ["DATABASE_URL"] = database_url
    config = Config(str(ROOT / "alembic.ini"))
    config.set_main_option("script_location", str(ROOT / "migrations"))
    command.upgrade(config, "head")


async def run() -> int:
    database_url = os.environ.get("DATABASE_URL") or os.environ.get("TEST_DATABASE_URL")
    if not database_url:
        print("DATABASE_URL (or TEST_DATABASE_URL) is required")
        return 2
    migrate(database_url)

    redis_url = os.environ.get("REDIS_URL") or None
    settings = Settings(database_url=database_url, redis_url=redis_url)
    engine = build_engine(settings)
    session_factory = build_session_factory(engine)
    with engine.begin() as connection:
        connection.execute(
            text(
                "TRUNCATE tickets, signups, event_form_questions, events, members "
                "RESTART IDENTITY CASCADE"
            )
        )

    if redis_url:
        store = RedisIdempotencyStore(
            redis_url, settings.redis_prefix, settings.idempotency_lock_seconds
        )
        assert store.ping()
        store.flush_prefix()
        backend = "redis"
    else:
        store = InMemoryIdempotencyStore()
        backend = "in-memory"

    with session_factory() as session:
        event = seed_event(session, capacity=5, title="AC2 idempotent event")
        questions = seed_questions(session, event)
        answers = default_answers(questions)
        member = seed_member(session, name="idempotent-member")
        event_id, member_id = event.id, member.id
        session.commit()

    application = create_app(
        settings=settings,
        engine=engine,
        idempotency=store,
        event_bus=InProcessEventBus(),
    )
    key = "probe-" + uuid.uuid4().hex
    print("backend=%s idempotency_key_prefix=%s" % (backend, key[:12]))

    results = []
    async with mini_client(application) as client:
        for attempt in range(1, 4):
            response = await post_signup(
                client,
                event_id,
                member_id=member_id,
                answers=answers,
                idempotency_key=key,
            )
            results.append(response)
            print(
                "attempt=%d http=%d replay=%s signup_id=%s"
                % (
                    attempt,
                    response.status_code,
                    response.headers.get("Idempotency-Replay", "false"),
                    response.json().get("signup_id"),
                )
            )

    with session_factory() as session:
        rows = session.scalar(
            select(func.count()).select_from(Signup).where(Signup.event_id == event_id)
        )
    signup_ids = {response.json()["signup_id"] for response in results}
    print("db_signups_for_event=%s distinct_signup_ids=%s" % (rows, len(signup_ids)))
    checks = {
        "first_created": results[0].status_code == 201,
        "replays_return_200": [r.status_code for r in results[1:]] == [200, 200],
        "replay_header": all(
            r.headers.get("Idempotency-Replay") == "true" for r in results[1:]
        ),
        "one_signup_row": rows == 1,
        "same_signup_id": len(signup_ids) == 1,
    }
    for name, ok in checks.items():
        print("check %s=%s" % (name, "PASS" if ok else "FAIL"))
    if redis_url:
        print("redis_keys_under_prefix=%d" % store.count_keys())
        store.flush_prefix()
    passed = all(checks.values())
    print("AC2 RESULT: " + ("PASS" if passed else "FAIL"))
    engine.dispose()
    return 0 if passed else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(run()))
