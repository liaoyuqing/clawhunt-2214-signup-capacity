"""AC1 evidence probe: 50 concurrent in-process HTTP requests against a capacity-10 event.

Prints a machine-readable summary and exits non-zero when any invariant breaks.
Run from the repository root:
    python scripts/ac1_concurrency.py
"""
from __future__ import annotations

import asyncio
import os
import sys
import time
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import anyio  # noqa: E402
from alembic import command  # noqa: E402
from alembic.config import Config  # noqa: E402
from sqlalchemy import func, select, text  # noqa: E402

from app.config import Settings  # noqa: E402
from app.db import build_engine, build_session_factory  # noqa: E402
from app.events import InProcessEventBus  # noqa: E402
from app.idempotency import InMemoryIdempotencyStore  # noqa: E402
from app.main import create_app  # noqa: E402
from app.models import Signup, Ticket  # noqa: E402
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

    settings = Settings(
        database_url=database_url,
        redis_url=os.environ.get("REDIS_URL") or None,
        pool_size=20,
        max_overflow=60,
        lock_timeout_ms=120000,
        statement_timeout_ms=180000,
    )
    engine = build_engine(settings)
    session_factory = build_session_factory(engine)
    with engine.begin() as connection:
        connection.execute(
            text(
                "TRUNCATE tickets, signups, event_form_questions, events, members "
                "RESTART IDENTITY CASCADE"
            )
        )

    with session_factory() as session:
        event = seed_event(session, capacity=10, waitlist_enabled=True, title="AC1 concurrent event")
        questions = seed_questions(session, event)
        answers = default_answers(questions)
        members = [seed_member(session, name="concurrent-%02d" % index) for index in range(50)]
        member_ids = [member.id for member in members]
        event_id = event.id
        session.commit()

    anyio.to_thread.current_default_thread_limiter().total_tokens = 160
    application = create_app(
        settings=settings,
        engine=engine,
        idempotency=InMemoryIdempotencyStore(),
        event_bus=InProcessEventBus(),
    )

    started = time.perf_counter()
    async with mini_client(application, timeout=180) as client:
        responses = await asyncio.gather(
            *[
                post_signup(client, event_id, member_id=member_id, answers=answers)
                for member_id in member_ids
            ]
        )
    elapsed = time.perf_counter() - started

    bodies = [response.json() for response in responses]
    codes = Counter(response.status_code for response in responses)
    statuses = Counter(body.get("status") for body in bodies)
    sequences = sorted(
        body["waitlist_seq"] for body in bodies if body.get("status") == "waitlisted"
    )

    with session_factory() as session:
        confirmed_rows = session.scalar(
            select(func.count())
            .select_from(Signup)
            .where(Signup.event_id == event_id, Signup.status == "confirmed")
        )
        waitlisted_rows = session.scalar(
            select(func.count())
            .select_from(Signup)
            .where(Signup.event_id == event_id, Signup.status == "waitlisted")
        )
        ticket_numbers = session.scalars(select(Ticket.ticket_no)).all()
        total_rows = session.scalar(
            select(func.count()).select_from(Signup).where(Signup.event_id == event_id)
        )

    print("requests=50 elapsed_seconds=%.2f" % elapsed)
    print("http_status=%s" % dict(sorted(codes.items())))
    print("confirmed=%d waitlisted=%d" % (statuses.get("confirmed", 0), statuses.get("waitlisted", 0)))
    print("db_signups total=%s confirmed=%s waitlisted=%s" % (total_rows, confirmed_rows, waitlisted_rows))
    print("waitlist_seq=%s" % sequences)
    print("tickets=%d unique_ticket_no=%d" % (len(ticket_numbers), len(set(ticket_numbers))))

    checks = {
        "http_all_created": codes.get(201, 0) == 50,
        "confirmed_exactly_ten": statuses.get("confirmed", 0) == 10 and confirmed_rows == 10,
        "waitlisted_forty": statuses.get("waitlisted", 0) == 40 and waitlisted_rows == 40,
        "waitlist_seq_contiguous": sequences == list(range(1, 41)),
        "tickets_ten_unique": len(ticket_numbers) == 10 and len(set(ticket_numbers)) == 10,
        "no_overbooking": total_rows == 50,
    }
    for name, ok in checks.items():
        print("check %s=%s" % (name, "PASS" if ok else "FAIL"))
    passed = all(checks.values())
    print("AC1 RESULT: " + ("PASS" if passed else "FAIL"))
    engine.dispose()
    return 0 if passed else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(run()))
