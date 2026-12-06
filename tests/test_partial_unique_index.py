"""The partial unique indexes are a database-level backstop, not just service checks."""
from __future__ import annotations

import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from app.errors import DomainError
from app.models import Signup
from tests.support import ORG_ID, SITE_ID, build_service, seed_event, seed_member


def _signup(event, member, status="confirmed", waitlist_seq=None) -> Signup:
    return Signup(
        event_id=event.id,
        member_id=member.id,
        org_id=ORG_ID,
        site_id=SITE_ID,
        status=status,
        waitlist_seq=waitlist_seq,
        form_snapshot={},
    )


def test_index_definitions_carry_their_predicates(engine):
    with engine.connect() as connection:
        rows = connection.execute(
            text("SELECT indexname, indexdef FROM pg_indexes WHERE tablename = 'signups'")
        ).all()
    definitions = {name: definition for name, definition in rows}
    assert "WHERE" in definitions["uq_signups_active_member"]
    assert "pending_review" in definitions["uq_signups_active_member"]
    assert "WHERE" in definitions["uq_signups_waitlist_seq"]
    assert "waitlisted" in definitions["uq_signups_waitlist_seq"]


def test_second_active_signup_is_blocked_by_the_index(session_factory):
    with session_factory() as session:
        event = seed_event(session, capacity=5)
        member = seed_member(session, name="重复索引会员")
        session.add(_signup(event, member))
        session.commit()

        session.add(_signup(event, member))
        with pytest.raises(IntegrityError) as excinfo:
            session.flush()
        assert excinfo.value.orig.diag.constraint_name == "uq_signups_active_member"
        session.rollback()


def test_service_converts_the_index_error_into_already_signed(settings, session_factory):
    with session_factory() as session:
        event = seed_event(session, capacity=5)
        member = seed_member(session, name="竞态会员")
        session.add(_signup(event, member))
        session.commit()

        duplicate = _signup(event, member)
        session.add(duplicate)
        service = build_service(session, settings)
        with pytest.raises(DomainError) as excinfo:
            service._flush_signup(duplicate)
        assert excinfo.value.code == "ALREADY_SIGNED"
        session.rollback()


def test_waitlist_sequence_is_unique_per_event(session_factory):
    with session_factory() as session:
        event = seed_event(session, capacity=1)
        first = seed_member(session, name="候补一号")
        second = seed_member(session, name="候补二号")
        session.add(_signup(event, first, status="waitlisted", waitlist_seq=1))
        session.commit()

        session.add(_signup(event, second, status="waitlisted", waitlist_seq=1))
        with pytest.raises(IntegrityError) as excinfo:
            session.flush()
        assert excinfo.value.orig.diag.constraint_name == "uq_signups_waitlist_seq"
        session.rollback()
