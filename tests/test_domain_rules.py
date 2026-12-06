"""Every 409 code in the order is reachable through the HTTP endpoint."""
from __future__ import annotations

import uuid

import pytest
from sqlalchemy import select

from app.models import Signup
from tests.support import default_answers, mini_client, post_signup, seed_event, seed_member, seed_questions

pytestmark = pytest.mark.anyio


async def _prepare(session_factory, **event_kwargs):
    with session_factory() as session:
        event = seed_event(session, **event_kwargs)
        questions = seed_questions(session, event)
        member = seed_member(session, name="规则会员")
        answers = default_answers(questions)
        session.commit()
        return event.id, member.id, answers


async def test_missing_identity_is_need_auth(app, session_factory):
    event_id, _, answers = await _prepare(session_factory, capacity=5)
    async with mini_client(app) as client:
        response = await post_signup(client, event_id, member_id=None, answers=answers)
    assert response.status_code == 409
    assert response.json()["code"] == "NEED_AUTH"


async def test_unknown_member_is_need_auth(app, session_factory):
    event_id, _, answers = await _prepare(session_factory, capacity=5)
    async with mini_client(app) as client:
        response = await post_signup(client, event_id, member_id=uuid.uuid4(), answers=answers)
    assert response.status_code == 409
    assert response.json()["code"] == "NEED_AUTH"


async def test_event_that_already_ended_is_event_ended(app, session_factory):
    event_id, member_id, answers = await _prepare(session_factory, capacity=5, end_hours=-1)
    async with mini_client(app) as client:
        response = await post_signup(client, event_id, member_id=member_id, answers=answers)
    assert response.status_code == 409
    assert response.json()["code"] == "EVENT_ENDED"


async def test_signup_switch_off_is_signup_closed(app, session_factory):
    event_id, member_id, answers = await _prepare(session_factory, capacity=5, signup_enabled=False)
    async with mini_client(app) as client:
        response = await post_signup(client, event_id, member_id=member_id, answers=answers)
    assert response.status_code == 409
    assert response.json()["code"] == "SIGNUP_CLOSED"


async def test_window_not_yet_open_is_signup_closed(app, session_factory):
    event_id, member_id, answers = await _prepare(session_factory, capacity=5, signup_open_hours=5)
    async with mini_client(app) as client:
        response = await post_signup(client, event_id, member_id=member_id, answers=answers)
    assert response.status_code == 409
    assert response.json()["code"] == "SIGNUP_CLOSED"


async def test_window_already_closed_is_signup_closed(app, session_factory):
    event_id, member_id, answers = await _prepare(session_factory, capacity=5, signup_close_hours=-2)
    async with mini_client(app) as client:
        response = await post_signup(client, event_id, member_id=member_id, answers=answers)
    assert response.status_code == 409
    assert response.json()["code"] == "SIGNUP_CLOSED"


async def test_full_without_waitlist_is_full(app, session_factory):
    with session_factory() as session:
        event = seed_event(session, capacity=1, waitlist_enabled=False)
        questions = seed_questions(session, event)
        first = seed_member(session, name="第一位会员")
        second = seed_member(session, name="第二位会员")
        answers = default_answers(questions)
        event_id = event.id
        session.commit()

    async with mini_client(app) as client:
        first_response = await post_signup(client, event_id, member_id=first.id, answers=answers)
        second_response = await post_signup(client, event_id, member_id=second.id, answers=answers)
    assert first_response.status_code == 201
    assert second_response.status_code == 409
    body = second_response.json()
    assert body["code"] == "FULL"
    assert body["details"]["capacity"] == 1
    assert body["details"]["confirmed"] == 1


async def test_unknown_event_is_404(app, session_factory):
    _, member_id, answers = await _prepare(session_factory, capacity=5)
    async with mini_client(app) as client:
        response = await post_signup(client, uuid.uuid4(), member_id=member_id, answers=answers)
    assert response.status_code == 404
    assert response.json()["code"] == "EVENT_NOT_FOUND"


async def test_soft_deleted_event_is_404(app, session_factory):
    with session_factory() as session:
        event = seed_event(session, capacity=5)
        seed_questions(session, event)
        member = seed_member(session, name="已删活动会员")
        event.deleted_at = seed_event.__globals__["datetime"].now(seed_event.__globals__["timezone"].utc)
        event_id, member_id = event.id, member.id
        session.commit()

    async with mini_client(app) as client:
        response = await post_signup(client, event_id, member_id=member_id, answers=[])
    assert response.status_code == 404
    assert response.json()["code"] == "EVENT_NOT_FOUND"


async def test_overlong_idempotency_key_is_rejected(app, session_factory):
    event_id, member_id, answers = await _prepare(session_factory, capacity=5)
    async with mini_client(app) as client:
        response = await post_signup(
            client, event_id, member_id=member_id, answers=answers, idempotency_key="k" * 201
        )
    assert response.status_code == 400
    assert response.json()["code"] == "INVALID_IDEMPOTENCY_KEY"
