"""POST /api/mini/events/{event_id}/signups — the mini-program signup submission."""
from __future__ import annotations

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Header, Request, Response
from sqlalchemy.exc import IllegalStateChangeError
from sqlalchemy.orm import Session

from app.auth import read_mini_member
from app.errors import DomainError
from app.schemas import SignupCreateIn, SignupOut
from app.services.signup_service import SignupService

router = APIRouter(prefix="/api/mini", tags=["mini-signups"])


def get_session(request: Request):
    """One session per request; the service commits exactly once."""
    session: Session = request.app.state.session_factory()
    try:
        yield session
    finally:
        try:
            session.close()
        except IllegalStateChangeError:
            # A cancelled request can already be unwinding a rollback; closing twice
            # would raise from teardown and mask the original cancellation.
            pass


@router.post(
    "/events/{event_id}/signups",
    status_code=201,
    summary="Submit an event signup",
    responses={
        201: {"model": SignupOut, "description": "Created (or replayed, see Idempotency-Replay)"},
        409: {"description": "ALREADY_SIGNED / SIGNUP_CLOSED / EVENT_ENDED / FULL / NEED_AUTH"},
        422: {"description": "Answer validation failed; errors[].question_id names the question"},
    },
)
def create_signup(
    event_id: uuid.UUID,
    payload: SignupCreateIn,
    request: Request,
    response: Response,
    session: Annotated[Session, Depends(get_session)],
    idempotency_key: Annotated[str | None, Header(alias="Idempotency-Key")] = None,
) -> dict:
    state = request.app.state
    key = (idempotency_key or "").strip() or None
    if key is not None and len(key) > 200:
        raise DomainError(
            400,
            "INVALID_IDEMPOTENCY_KEY",
            "Idempotency-Key must be at most 200 characters",
        )
    member = read_mini_member(request)
    service = SignupService(
        session=session,
        settings=state.settings,
        idempotency=state.idempotency,
        event_bus=state.event_bus,
        ticket_no_factory=state.ticket_no_factory,
        now=state.now,
    )
    result = service.submit_signup(
        event_id=event_id,
        member=member.member_id if member is not None else None,
        answers=payload.answers,
        edited_profile=payload.edited_profile.model_dump() if payload.edited_profile else None,
        idempotency_key=key,
    )
    if result.pop("_replay", False):
        response.status_code = 200
        response.headers["Idempotency-Replay"] = "true"
    return result
