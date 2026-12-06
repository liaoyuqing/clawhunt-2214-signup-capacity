"""Ticket number collisions are retried three times inside savepoints."""
from __future__ import annotations

import uuid

import pytest
from sqlalchemy import func, select

from app.errors import DomainError
from app.models import Signup, Ticket
from app.services.signup_service import TICKET_ALPHABET, generate_ticket_no
from tests.support import (
    ORG_ID,
    SITE_ID,
    answer_models,
    build_service,
    seed_event,
    seed_member,
    seed_questions,
)


def _seed_taken_ticket(session, event, holder, ticket_no: str) -> None:
    signup = Signup(
        event_id=event.id,
        member_id=holder.id,
        org_id=ORG_ID,
        site_id=SITE_ID,
        status="cancelled",
        form_snapshot={},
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


def test_generated_ticket_numbers_use_the_safe_alphabet():
    for _ in range(50):
        ticket_no = generate_ticket_no()
        assert len(ticket_no) == 12
        assert ticket_no.startswith("EV")
        assert set(ticket_no[2:]) <= set(TICKET_ALPHABET)
        assert not any(character in ticket_no for character in "01IO")


def test_collision_is_retried_and_the_third_attempt_wins(settings, session_factory):
    with session_factory() as session:
        event = seed_event(session, capacity=5)
        questions = seed_questions(session, event)
        holder = seed_member(session, name="占号会员")
        applicant = seed_member(session, name="取号会员")
        session.commit()
        _seed_taken_ticket(session, event, holder, "EVCOLLIDE001")
        session.commit()

        numbers = iter(["EVCOLLIDE001", "EVCOLLIDE001", "EVFRESH00001"])
        service = build_service(session, settings, ticket_no_factory=lambda: next(numbers))
        result = service.submit_signup(
            event_id=event.id,
            member=applicant.id,
            answers=answer_models(questions),
            edited_profile=None,
            idempotency_key=None,
        )
        assert result["status"] == "confirmed"
        ticket = session.get(Ticket, uuid.UUID(result["ticket_id"]))
        assert ticket.ticket_no == "EVFRESH00001"


def test_three_collisions_abort_the_whole_signup(settings, session_factory):
    with session_factory() as session:
        event = seed_event(session, capacity=5)
        questions = seed_questions(session, event)
        holder = seed_member(session, name="占号会员乙")
        applicant = seed_member(session, name="取号会员乙")
        event_id, applicant_id = event.id, applicant.id
        session.commit()
        _seed_taken_ticket(session, event, holder, "EVCOLLIDE002")
        session.commit()

        service = build_service(
            session, settings, ticket_no_factory=lambda: "EVCOLLIDE002"
        )
        with pytest.raises(DomainError) as excinfo:
            service.submit_signup(
                event_id=event.id,
                member=applicant.id,
                answers=answer_models(questions),
                edited_profile=None,
                idempotency_key=None,
            )
        assert excinfo.value.code == "TICKET_NO_EXHAUSTED"
        assert excinfo.value.status_code == 503

    with session_factory() as session:
        rows = session.scalar(
            select(func.count())
            .select_from(Signup)
            .where(Signup.event_id == event_id, Signup.member_id == applicant_id)
        )
    assert rows == 0
