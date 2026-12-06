"""Seed helpers and a small HTTP client wrapper shared by tests and scripts."""
from __future__ import annotations

import uuid
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from typing import Any, Iterable

import httpx

from app.idempotency import InMemoryIdempotencyStore
from app.models import Event, EventFormQuestion, Member
from app.schemas import AnswerIn
from app.services.signup_service import SignupService

ORG_ID = uuid.UUID("11111111-1111-1111-1111-111111111111")
SITE_ID = uuid.UUID("22222222-2222-2222-2222-222222222222")

DEFAULT_FORM: list[dict[str, Any]] = [
    {"code": "name_card", "kind": "text", "required": True, "max_length": 20},
    {"code": "industry", "kind": "single_choice", "required": True, "options": ["科技", "金融", "制造"]},
    {"code": "interests", "kind": "multi_choice", "required": False, "options": ["参会", "路演"]},
    {"code": "backup_mobile", "kind": "text", "required": False, "is_contact": True},
]


def seed_member(
    session,
    *,
    name: str = "测试会员",
    company: str = "示例企业",
    job_title: str = "产品经理",
    with_contact: bool = True,
) -> Member:
    member = Member(
        org_id=ORG_ID,
        site_id=SITE_ID,
        name=name,
        company=company,
        job_title=job_title,
        phone="00000000000" if with_contact else None,
        email="member@example.invalid" if with_contact else None,
        wechat="wx_demo_member" if with_contact else None,
    )
    session.add(member)
    session.flush()
    return member


def seed_event(
    session,
    *,
    capacity: int = 10,
    mode: str = "open",
    waitlist_enabled: bool = True,
    signup_enabled: bool = True,
    status: str = "published",
    signup_open_hours: float = -1,
    signup_close_hours: float = 1,
    end_hours: float = 48,
    title: str = "示例活动",
) -> Event:
    now = datetime.now(timezone.utc)
    event = Event(
        org_id=ORG_ID,
        site_id=SITE_ID,
        title=title,
        mode=mode,
        capacity=capacity,
        waitlist_enabled=waitlist_enabled,
        signup_enabled=signup_enabled,
        signup_open_at=now + timedelta(hours=signup_open_hours),
        signup_close_at=now + timedelta(hours=signup_close_hours),
        start_at=now + timedelta(hours=24),
        end_at=now + timedelta(hours=end_hours),
        status=status,
    )
    session.add(event)
    session.flush()
    return event


def seed_questions(
    session, event: Event, specs: Iterable[dict[str, Any]] = DEFAULT_FORM
) -> list[EventFormQuestion]:
    questions: list[EventFormQuestion] = []
    for index, spec in enumerate(specs):
        question = EventFormQuestion(
            event_id=event.id,
            org_id=ORG_ID,
            site_id=SITE_ID,
            code=spec["code"],
            label=spec.get("label", spec["code"]),
            kind=spec.get("kind", "text"),
            required=spec.get("required", True),
            options=spec.get("options"),
            max_length=spec.get("max_length"),
            is_contact=spec.get("is_contact", False),
            sort_order=index,
        )
        session.add(question)
        questions.append(question)
    session.flush()
    return questions


def default_answers(questions: list[EventFormQuestion]) -> list[dict[str, Any]]:
    values = {"name_card": "名片", "industry": "科技", "interests": ["参会"], "backup_mobile": "00000000000"}
    return [
        {"question_id": str(question.id), "value": values.get(question.code, "示例")}
        for question in questions
    ]


def answer_models(questions: list[EventFormQuestion]) -> list[AnswerIn]:
    return [AnswerIn(**item) for item in default_answers(questions)]


def build_service(
    session,
    settings,
    *,
    event_bus=None,
    ticket_no_factory=None,
) -> SignupService:
    return SignupService(
        session=session,
        settings=settings,
        idempotency=InMemoryIdempotencyStore(),
        event_bus=event_bus,
        ticket_no_factory=ticket_no_factory,
    )


def auth_headers(member_id: uuid.UUID | None) -> dict[str, str]:
    if member_id is None:
        return {}
    return {"X-Member-Id": str(member_id), "X-Org-Id": str(ORG_ID), "X-Site-Id": str(SITE_ID)}


@asynccontextmanager
async def mini_client(app, timeout: float = 120.0):
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(
        transport=transport, base_url="http://signup.test", timeout=timeout
    ) as client:
        yield client


async def post_signup(
    client: httpx.AsyncClient,
    event_id,
    *,
    member_id: uuid.UUID | None,
    answers: list[dict[str, Any]] | None = None,
    edited_profile: dict[str, Any] | None = None,
    idempotency_key: str | None = None,
):
    headers = auth_headers(member_id)
    if idempotency_key is not None:
        headers["Idempotency-Key"] = idempotency_key
    payload: dict[str, Any] = {"answers": answers or []}
    if edited_profile is not None:
        payload["edited_profile"] = edited_profile
    return await client.post(f"/api/mini/events/{event_id}/signups", json=payload, headers=headers)
