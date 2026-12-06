"""AC5: no phone/email/wechat keys anywhere in the signup response or snapshot.

The scanner has a negative control so the test fails loudly if the detector ever
stops detecting.
"""
from __future__ import annotations

import json
from typing import Any

import pytest
from sqlalchemy import select

from app.models import Member, Signup
from tests.support import default_answers, mini_client, post_signup, seed_event, seed_member, seed_questions

pytestmark = pytest.mark.anyio

BANNED = ("phone", "email", "wechat")


def find_forbidden_keys(payload: Any, path: str = "$") -> list[str]:
    hits: list[str] = []
    if isinstance(payload, dict):
        for key, value in payload.items():
            normalized = str(key).lower()
            if any(banned in normalized for banned in BANNED):
                hits.append(f"{path}.{key}")
            hits.extend(find_forbidden_keys(value, f"{path}.{key}"))
    elif isinstance(payload, list):
        for index, item in enumerate(payload):
            hits.extend(find_forbidden_keys(item, f"{path}[{index}]"))
    elif isinstance(payload, str):
        return hits
    return hits


def test_scanner_detects_injected_contact_keys():
    planted = {"data": {"items": [{"wechat": "wx_demo"}], "owner": {"email": "x@example.invalid"}}}
    hits = find_forbidden_keys(planted)
    assert len(hits) == 2
    assert any("wechat" in hit for hit in hits)
    assert any("email" in hit for hit in hits)
    assert find_forbidden_keys({"signup_id": "abc", "status": "confirmed"}) == []


async def _collect_responses(session_factory, app) -> list[dict[str, Any]]:
    bodies: list[dict[str, Any]] = []

    with session_factory() as session:
        open_event = seed_event(session, capacity=1, waitlist_enabled=True, title="公开活动")
        open_questions = seed_questions(session, open_event)
        first = seed_member(session, name="公开一号", with_contact=True)
        second = seed_member(session, name="公开二号", with_contact=True)
        closed_event = seed_event(session, capacity=5, mode="closed_door", title="闭门会")
        closed_questions = seed_questions(session, closed_event)
        applicant = seed_member(session, name="闭门申请人", with_contact=True)
        payloads = [
            (open_event.id, first.id, default_answers(open_questions)),
            (open_event.id, second.id, default_answers(open_questions)),
            (closed_event.id, applicant.id, default_answers(closed_questions)),
        ]
        session.commit()

    async with mini_client(app) as client:
        for event_id, member_id, answers in payloads:
            response = await post_signup(
                client,
                event_id,
                member_id=member_id,
                answers=answers,
                edited_profile={"name": "改名会员", "company": "示例企业", "title": "负责人"},
            )
            assert response.status_code == 201
            bodies.append(response.json())
    return bodies


async def test_response_bodies_never_expose_contact_keys(app, session_factory):
    bodies = await _collect_responses(session_factory, app)
    statuses = {body["status"] for body in bodies}
    assert statuses == {"confirmed", "waitlisted", "pending_review"}
    for body in bodies:
        hits = find_forbidden_keys(body)
        assert hits == [], hits


async def test_stored_snapshot_excludes_contact_and_contact_answers(app, session_factory):
    with session_factory() as session:
        event = seed_event(session, capacity=5)
        questions = seed_questions(session, event)
        member = seed_member(session, name="快照会员", with_contact=True)
        answers = default_answers(questions)
        event_id, member_id = event.id, member.id
        session.commit()

    async with mini_client(app) as client:
        response = await post_signup(
            client,
            event_id,
            member_id=member_id,
            answers=answers,
            edited_profile={"name": "改名会员", "company": "改名企业", "title": "改名职位"},
        )
    assert response.status_code == 201

    with session_factory() as session:
        stored = session.scalars(
            select(Signup).where(Signup.event_id == event_id, Signup.deleted_at.is_(None))
        ).all()
        member_row = session.get(Member, member_id)
    assert len(stored) == 1
    snapshot = stored[0].form_snapshot
    assert find_forbidden_keys(snapshot) == []
    assert set(snapshot["profile_prefill"]) <= {"name", "company", "title"}
    assert set(snapshot["profile_edited"]) == {"name", "company", "title"}

    answered_codes = {row["code"] for row in snapshot["answers"]}
    assert "backup_mobile" not in answered_codes
    assert {"name_card", "industry"} <= answered_codes
    # The directory row really does carry contact data, so the exclusion above is meaningful.
    assert member_row.phone and member_row.email and member_row.wechat
    dumped = json.dumps(snapshot, ensure_ascii=False).lower()
    assert "00000000000" not in dumped
