"""AC2: replaying the same Idempotency-Key three times yields one signup."""
from __future__ import annotations

import asyncio
import uuid

import pytest
from sqlalchemy import func, select

from app.idempotency import InMemoryIdempotencyStore, RedisIdempotencyStore
from app.main import create_app
from app.models import Signup
from tests.support import default_answers, mini_client, post_signup, seed_event, seed_member, seed_questions

pytestmark = pytest.mark.anyio


def _build_app(settings, engine, store, bus):
    return create_app(settings=settings, engine=engine, idempotency=store, event_bus=bus)


@pytest.mark.parametrize("backend", ["memory", "redis"])
async def test_three_replays_of_one_key_create_one_signup(
    backend, settings, engine, event_bus, session_factory
):
    if backend == "redis":
        if not settings.redis_url:
            pytest.skip("REDIS_URL is not configured for this run")
        store = RedisIdempotencyStore(
            settings.redis_url, settings.redis_prefix, settings.idempotency_lock_seconds
        )
        store.flush_prefix()
    else:
        store = InMemoryIdempotencyStore()

    application = _build_app(settings, engine, store, event_bus)
    with session_factory() as session:
        event = seed_event(session, capacity=5)
        questions = seed_questions(session, event)
        answers = default_answers(questions)
        member = seed_member(session, name="幂等会员")
        event_id, member_id = event.id, member.id
        session.commit()

    key = f"replay-{uuid.uuid4().hex}"
    async with mini_client(application) as client:
        first = await post_signup(client, event_id, member_id=member_id, answers=answers, idempotency_key=key)
        second = await post_signup(client, event_id, member_id=member_id, answers=answers, idempotency_key=key)
        third = await post_signup(client, event_id, member_id=member_id, answers=answers, idempotency_key=key)

    assert first.status_code == 201
    assert second.status_code == 200 and second.headers.get("Idempotency-Replay") == "true"
    assert third.status_code == 200 and third.headers.get("Idempotency-Replay") == "true"

    bodies = [first.json(), second.json(), third.json()]
    assert len({body["signup_id"] for body in bodies}) == 1
    assert len({body["status"] for body in bodies}) == 1
    assert bodies[0]["ticket_id"] == bodies[1]["ticket_id"] == bodies[2]["ticket_id"]

    with session_factory() as session:
        rows = session.scalar(select(func.count()).select_from(Signup).where(Signup.event_id == event_id))
    assert rows == 1
    assert len(event_bus.published("signup.created")) == 1
    assert store.count_keys() >= 1
    if backend == "redis":
        store.flush_prefix()


async def test_concurrent_replays_of_one_key_still_yield_one_signup(
    app, session_factory
):
    with session_factory() as session:
        event = seed_event(session, capacity=5)
        questions = seed_questions(session, event)
        answers = default_answers(questions)
        member = seed_member(session, name="并发幂等会员")
        event_id, member_id = event.id, member.id
        session.commit()

    key = f"burst-{uuid.uuid4().hex}"
    async with mini_client(app) as client:
        responses = await asyncio.gather(
            *[
                post_signup(client, event_id, member_id=member_id, answers=answers, idempotency_key=key)
                for _ in range(4)
            ]
        )

    statuses = [response.status_code for response in responses]
    assert statuses.count(201) == 1
    assert statuses.count(200) == 3
    body = responses[0].json()
    assert all(response.json()["signup_id"] == body["signup_id"] for response in responses)
    with session_factory() as session:
        rows = session.scalar(select(func.count()).select_from(Signup).where(Signup.event_id == event_id))
    assert rows == 1


async def test_new_key_for_an_already_signed_member_is_rejected(app, session_factory):
    with session_factory() as session:
        event = seed_event(session, capacity=5)
        questions = seed_questions(session, event)
        answers = default_answers(questions)
        member = seed_member(session, name="重复报名会员")
        event_id, member_id = event.id, member.id
        session.commit()

    async with mini_client(app) as client:
        first = await post_signup(client, event_id, member_id=member_id, answers=answers)
        second = await post_signup(
            client, event_id, member_id=member_id, answers=answers, idempotency_key=uuid.uuid4().hex
        )

    assert first.status_code == 201
    assert second.status_code == 409
    assert second.json()["code"] == "ALREADY_SIGNED"
    with session_factory() as session:
        rows = session.scalar(select(func.count()).select_from(Signup).where(Signup.event_id == event_id))
    assert rows == 1
