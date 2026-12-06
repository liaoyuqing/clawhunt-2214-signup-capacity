"""AC4: answer validation returns 422 and names the offending question id."""
from __future__ import annotations

import uuid

import pytest
from sqlalchemy import func, select

from app.models import Signup
from tests.support import default_answers, mini_client, post_signup, seed_event, seed_member, seed_questions

pytestmark = pytest.mark.anyio


async def test_missing_required_answer_is_422_with_question_id(app, session_factory):
    with session_factory() as session:
        event = seed_event(session, capacity=5)
        questions = seed_questions(session, event)
        answers = default_answers(questions)
        member = seed_member(session, name="缺答案会员")
        event_id, member_id = event.id, member.id
        name_card = next(question for question in questions if question.code == "name_card")
        industry = next(question for question in questions if question.code == "industry")
        session.commit()

    incomplete = [item for item in answers if item["question_id"] != str(name_card.id)]
    async with mini_client(app) as client:
        response = await post_signup(client, event_id, member_id=member_id, answers=incomplete)

    assert response.status_code == 422
    body = response.json()
    assert body["code"] == "INVALID_ANSWERS"
    missing = [error for error in body["errors"] if error["code"] == "REQUIRED"]
    assert missing and missing[0]["question_id"] == str(name_card.id)
    assert str(name_card.id) in body["question_ids"]
    assert str(industry.id) not in body["question_ids"]

    with session_factory() as session:
        rows = session.scalar(select(func.count()).select_from(Signup).where(Signup.event_id == event_id))
    assert rows == 0


async def test_option_outside_the_published_list_is_422_with_question_id(app, session_factory):
    with session_factory() as session:
        event = seed_event(session, capacity=5)
        questions = seed_questions(session, event)
        answers = default_answers(questions)
        member = seed_member(session, name="选项错误会员")
        industry = next(question for question in questions if question.code == "industry")
        event_id, member_id = event.id, member.id
        session.commit()

    for answer in answers:
        if answer["question_id"] == str(industry.id):
            answer["value"] = "农业"
    async with mini_client(app) as client:
        response = await post_signup(client, event_id, member_id=member_id, answers=answers)

    assert response.status_code == 422
    errors = response.json()["errors"]
    assert [error["code"] for error in errors] == ["INVALID_OPTION"]
    assert errors[0]["question_id"] == str(industry.id)


async def test_answer_over_the_length_limit_is_422_with_question_id(app, session_factory):
    with session_factory() as session:
        event = seed_event(session, capacity=5)
        questions = seed_questions(session, event)
        answers = default_answers(questions)
        member = seed_member(session, name="超长答案会员")
        name_card = next(question for question in questions if question.code == "name_card")
        event_id, member_id = event.id, member.id
        session.commit()

    for answer in answers:
        if answer["question_id"] == str(name_card.id):
            answer["value"] = "长" * 21
    async with mini_client(app) as client:
        response = await post_signup(client, event_id, member_id=member_id, answers=answers)

    assert response.status_code == 422
    errors = response.json()["errors"]
    assert [error["code"] for error in errors] == ["TOO_LONG"]
    assert errors[0]["question_id"] == str(name_card.id)


async def test_unknown_question_id_is_rejected(app, session_factory):
    with session_factory() as session:
        event = seed_event(session, capacity=5)
        questions = seed_questions(session, event)
        answers = default_answers(questions)
        member = seed_member(session, name="未知题目会员")
        event_id, member_id = event.id, member.id
        session.commit()

    stranger = uuid.uuid4()
    answers.append({"question_id": str(stranger), "value": "任意"})
    async with mini_client(app) as client:
        response = await post_signup(client, event_id, member_id=member_id, answers=answers)

    assert response.status_code == 422
    errors = response.json()["errors"]
    assert errors[0]["code"] == "UNKNOWN_QUESTION"
    assert errors[0]["question_id"] == str(stranger)


async def test_profile_field_longer_than_fifty_characters_is_rejected(app, session_factory):
    with session_factory() as session:
        event = seed_event(session, capacity=5)
        questions = seed_questions(session, event)
        answers = default_answers(questions)
        member = seed_member(session, name="超长资料会员")
        event_id, member_id = event.id, member.id
        session.commit()

    async with mini_client(app) as client:
        response = await post_signup(
            client,
            event_id,
            member_id=member_id,
            answers=answers,
            edited_profile={"name": "名" * 51},
        )
    assert response.status_code == 422


async def test_contact_field_in_edited_profile_is_refused(app, session_factory):
    with session_factory() as session:
        event = seed_event(session, capacity=5)
        questions = seed_questions(session, event)
        answers = default_answers(questions)
        member = seed_member(session, name="夹带联系会员")
        event_id, member_id = event.id, member.id
        session.commit()

    async with mini_client(app) as client:
        response = await post_signup(
            client,
            event_id,
            member_id=member_id,
            answers=answers,
            edited_profile={"name": "张三", "phone": "00000000000"},
        )
    assert response.status_code == 422
    assert "phone" in response.text
