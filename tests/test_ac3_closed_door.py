"""AC3: closed-door signups wait for review and never consume a slot."""
from __future__ import annotations

import pytest
from sqlalchemy import func, select

from app.models import Signup, Ticket
from tests.support import (
    ORG_ID,
    SITE_ID,
    default_answers,
    mini_client,
    post_signup,
    seed_event,
    seed_member,
    seed_questions,
)

pytestmark = pytest.mark.anyio


def _seed_confirmed(session, event, member, ticket_no="EVSEED00001") -> Signup:
    signup = Signup(
        event_id=event.id,
        member_id=member.id,
        org_id=ORG_ID,
        site_id=SITE_ID,
        status="confirmed",
        form_snapshot={"profile_prefill": {}, "profile_edited": {}, "answers": []},
    )
    session.add(signup)
    session.flush()
    session.add(
        Ticket(
            signup_id=signup.id,
            event_id=event.id,
            org_id=ORG_ID,
            site_id=SITE_ID,
            ticket_no=ticket_no,
        )
    )
    session.flush()
    return signup


async def test_closed_door_signup_is_pending_review_and_confirmed_count_is_unchanged(
    app, session_factory, event_bus
):
    with session_factory() as session:
        event = seed_event(session, capacity=5, mode="closed_door")
        questions = seed_questions(session, event)
        answers = default_answers(questions)
        existing_member = seed_member(session, name="已确认会员")
        applicant = seed_member(session, name="待审核会员")
        _seed_confirmed(session, event, existing_member)
        event_id, applicant_id = event.id, applicant.id
        session.commit()

    async with mini_client(app) as client:
        response = await post_signup(client, event_id, member_id=applicant_id, answers=answers)

    assert response.status_code == 201
    body = response.json()
    assert body["status"] == "pending_review"
    assert body["waitlist_seq"] is None
    assert "ticket_id" not in body

    with session_factory() as session:
        confirmed = session.scalar(
            select(func.count())
            .select_from(Signup)
            .where(Signup.event_id == event_id, Signup.status == "confirmed")
        )
        pending = session.scalar(
            select(func.count())
            .select_from(Signup)
            .where(Signup.event_id == event_id, Signup.status == "pending_review")
        )
        tickets = session.scalar(select(func.count()).select_from(Ticket).where(Ticket.event_id == event_id))
    assert confirmed == 1
    assert pending == 1
    assert tickets == 1
    events = event_bus.published("signup.created")
    assert len(events) == 1
    assert events[0].payload["status"] == "pending_review"


async def test_closed_door_signup_ignores_a_full_capacity(app, session_factory):
    with session_factory() as session:
        event = seed_event(session, capacity=1, mode="closed_door", waitlist_enabled=False)
        questions = seed_questions(session, event)
        answers = default_answers(questions)
        existing_member = seed_member(session, name="占满名额会员")
        applicant = seed_member(session, name="满员待审会员")
        _seed_confirmed(session, event, existing_member)
        event_id, applicant_id = event.id, applicant.id
        session.commit()

    async with mini_client(app) as client:
        response = await post_signup(client, event_id, member_id=applicant_id, answers=answers)

    assert response.status_code == 201
    assert response.json()["status"] == "pending_review"
    with session_factory() as session:
        confirmed = session.scalar(
            select(func.count())
            .select_from(Signup)
            .where(Signup.event_id == event_id, Signup.status == "confirmed")
        )
    assert confirmed == 1
