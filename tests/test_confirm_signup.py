"""Domain function confirm_signup: review approval, capacity fallback and promotion."""
from __future__ import annotations

import uuid

import pytest
from sqlalchemy import func, select

from app.errors import DomainError
from app.models import Signup, Ticket
from tests.support import (
    ORG_ID,
    SITE_ID,
    answer_models,
    build_service,
    seed_event,
    seed_member,
    seed_questions,
)


def _pending(service, event_id, member_id, answers) -> dict:
    created = service.submit_signup(
        event_id=event_id,
        member=member_id,
        answers=answer_models(answers),
        edited_profile=None,
        idempotency_key=None,
    )
    assert created["status"] == "pending_review"
    return created


def test_confirm_with_free_capacity_issues_a_ticket(settings, session_factory):
    with session_factory() as session:
        event = seed_event(session, capacity=3, mode="closed_door")
        questions = seed_questions(session, event)
        member = seed_member(session, name="闭门会员甲")
        session.commit()
        service = build_service(session, settings)
        created = _pending(service, event.id, member.id, questions)

        confirmed = service.confirm_signup(uuid.UUID(created["signup_id"]), reviewed_by=member.id)
        assert confirmed["status"] == "confirmed"
        assert confirmed["waitlist_seq"] is None
        ticket = session.get(Ticket, uuid.UUID(confirmed["ticket_id"]))
        assert ticket is not None and ticket.signup_id == uuid.UUID(created["signup_id"])
        assert session.get(Signup, uuid.UUID(created["signup_id"])).status == "confirmed"


def test_confirm_when_full_falls_back_to_the_waitlist(settings, session_factory):
    with session_factory() as session:
        event = seed_event(session, capacity=1, mode="closed_door", waitlist_enabled=True)
        questions = seed_questions(session, event)
        first = seed_member(session, name="闭门会员乙")
        second = seed_member(session, name="闭门会员丙")
        session.commit()
        service = build_service(session, settings)

        first_pending = _pending(service, event.id, first.id, questions)
        second_pending = _pending(service, event.id, second.id, questions)
        first_result = service.confirm_signup(uuid.UUID(first_pending["signup_id"]))
        second_result = service.confirm_signup(uuid.UUID(second_pending["signup_id"]))

        assert first_result["status"] == "confirmed"
        assert second_result["status"] == "waitlisted"
        assert second_result["waitlist_seq"] == 1
        assert "ticket_id" not in second_result
        waitlisted = session.scalar(
            select(func.count())
            .select_from(Signup)
            .where(Signup.event_id == event.id, Signup.status == "waitlisted")
        )
        assert waitlisted == 1


def test_confirm_when_full_without_waitlist_keeps_pending_review(settings, session_factory):
    with session_factory() as session:
        event = seed_event(session, capacity=1, mode="closed_door", waitlist_enabled=False)
        questions = seed_questions(session, event)
        first = seed_member(session, name="闭门会员丁")
        second = seed_member(session, name="闭门会员戊")
        session.commit()
        service = build_service(session, settings)
        first_pending = _pending(service, event.id, first.id, questions)
        second_pending = _pending(service, event.id, second.id, questions)
        service.confirm_signup(uuid.UUID(first_pending["signup_id"]))

        with pytest.raises(DomainError) as excinfo:
            service.confirm_signup(uuid.UUID(second_pending["signup_id"]))
        assert excinfo.value.code == "FULL"
        assert excinfo.value.status_code == 409

    with session_factory() as session:
        still_pending = session.get(Signup, uuid.UUID(second_pending["signup_id"]))
        assert still_pending.status == "pending_review"


def test_confirm_is_only_valid_from_pending_review(settings, session_factory):
    with session_factory() as session:
        event = seed_event(session, capacity=3, mode="closed_door")
        questions = seed_questions(session, event)
        member = seed_member(session, name="闭门会员己")
        session.commit()
        service = build_service(session, settings)
        created = _pending(service, event.id, member.id, questions)
        service.confirm_signup(uuid.UUID(created["signup_id"]))

        with pytest.raises(DomainError) as excinfo:
            service.confirm_signup(uuid.UUID(created["signup_id"]))
        assert excinfo.value.code == "SIGNUP_NOT_PENDING_REVIEW"


def test_confirm_unknown_signup_is_404(settings, session_factory):
    with session_factory() as session:
        service = build_service(session, settings)
        with pytest.raises(DomainError) as excinfo:
            service.confirm_signup(uuid.uuid4())
        assert excinfo.value.code == "SIGNUP_NOT_FOUND"
        assert excinfo.value.status_code == 404


def test_cancelling_a_confirmed_signup_promotes_the_first_waitlisted(settings, session_factory):
    with session_factory() as session:
        event = seed_event(session, capacity=1)
        held = seed_member(session, name="已确认会员庚")
        queued = seed_member(session, name="候补会员辛")
        cancelled = seed_member(session, name="取消会员壬")
        confirmed = Signup(
            event_id=event.id,
            member_id=held.id,
            org_id=ORG_ID,
            site_id=SITE_ID,
            status="confirmed",
            form_snapshot={},
        )
        waiting = Signup(
            event_id=event.id,
            member_id=queued.id,
            org_id=ORG_ID,
            site_id=SITE_ID,
            status="waitlisted",
            waitlist_seq=1,
            form_snapshot={},
        )
        session.add_all([confirmed, waiting])
        session.commit()
        service = build_service(session, settings)

        result = service.cancel_signup(confirmed.id, cancelled_by=cancelled.id)
        assert result["cancelled_signup_id"] == str(confirmed.id)
        assert result["promoted"]["signup_id"] == str(waiting.id)
        assert result["promoted"]["status"] == "confirmed"
        assert "ticket_id" in result["promoted"]
        promoted = session.get(Signup, waiting.id)
        assert promoted.status == "confirmed" and promoted.waitlist_seq is None
        ticket = session.scalar(select(Ticket).where(Ticket.signup_id == waiting.id))
        assert ticket is not None
