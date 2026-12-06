"""AC1: 50 concurrent requests against a capacity-10 event.

The test drives the real ASGI app, so routing, validation, the dependency session and
the PostgreSQL transaction all run; only the network hop is in-process.
"""
from __future__ import annotations

import asyncio
from collections import Counter

import anyio
import pytest
from sqlalchemy import func, select

from app.models import Signup, Ticket
from tests.support import (
    default_answers,
    mini_client,
    post_signup,
    seed_event,
    seed_member,
    seed_questions,
)

pytestmark = pytest.mark.anyio


def _raise_thread_limit(tokens: int = 160) -> None:
    anyio.to_thread.current_default_thread_limiter().total_tokens = tokens


async def test_fifty_concurrent_requests_take_exactly_ten_slots(
    app, settings, session_factory
):
    _raise_thread_limit()
    with session_factory() as session:
        event = seed_event(session, capacity=10, waitlist_enabled=True)
        questions = seed_questions(session, event)
        answers = default_answers(questions)
        members = [seed_member(session, name=f"测试会员{i:02d}") for i in range(50)]
        member_ids = [member.id for member in members]
        event_id = event.id
        session.commit()

    async with mini_client(app) as client:
        responses = await asyncio.gather(
            *[
                post_signup(client, event_id, member_id=member_id, answers=answers)
                for member_id in member_ids
            ]
        )

    codes = [response.status_code for response in responses]
    assert codes == [201] * 50, Counter(codes)

    bodies = [response.json() for response in responses]
    counts = Counter(body["status"] for body in bodies)
    assert counts["confirmed"] == 10
    assert counts["waitlisted"] == 40
    assert counts["pending_review"] == 0

    sequences = sorted(body["waitlist_seq"] for body in bodies if body["status"] == "waitlisted")
    assert sequences == list(range(1, 41)), "waitlist_seq must be contiguous and unique"
    assert len({body["signup_id"] for body in bodies}) == 50
    assert all("ticket_id" in body for body in bodies if body["status"] == "confirmed")
    assert all("ticket_id" not in body for body in bodies if body["status"] != "confirmed")

    with session_factory() as session:
        confirmed = session.scalar(
            select(func.count())
            .select_from(Signup)
            .where(Signup.event_id == event_id, Signup.status == "confirmed")
        )
        waitlisted = session.scalar(
            select(func.count())
            .select_from(Signup)
            .where(Signup.event_id == event_id, Signup.status == "waitlisted")
        )
        seqs = session.scalars(
            select(Signup.waitlist_seq)
            .where(Signup.event_id == event_id, Signup.status == "waitlisted")
            .order_by(Signup.waitlist_seq)
        ).all()
        ticket_numbers = session.scalars(select(Ticket.ticket_no)).all()
    assert (confirmed, waitlisted) == (10, 40)
    assert list(seqs) == list(range(1, 41))
    assert len(ticket_numbers) == 10
    assert len(set(ticket_numbers)) == 10


async def test_fifty_concurrent_requests_without_waitlist_reject_the_overflow(
    app, session_factory
):
    _raise_thread_limit()
    with session_factory() as session:
        event = seed_event(session, capacity=10, waitlist_enabled=False)
        questions = seed_questions(session, event)
        answers = default_answers(questions)
        members = [seed_member(session, name=f"满员会员{i:02d}") for i in range(50)]
        member_ids = [member.id for member in members]
        event_id = event.id
        session.commit()

    async with mini_client(app) as client:
        responses = await asyncio.gather(
            *[
                post_signup(client, event_id, member_id=member_id, answers=answers)
                for member_id in member_ids
            ]
        )

    accepted = [response for response in responses if response.status_code == 201]
    rejected = [response for response in responses if response.status_code == 409]
    assert len(accepted) == 10
    assert len(rejected) == 40
    assert {response.json()["code"] for response in rejected} == {"FULL"}

    with session_factory() as session:
        confirmed = session.scalar(
            select(func.count())
            .select_from(Signup)
            .where(Signup.event_id == event_id, Signup.status == "confirmed")
        )
        total = session.scalar(
            select(func.count()).select_from(Signup).where(Signup.event_id == event_id)
        )
    assert (confirmed, total) == (10, 10)
