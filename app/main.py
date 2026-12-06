"""Application factory.

Run with: uvicorn app.main:create_app --factory
The factory keeps import side effects out, so tests can build an app with a test engine.
"""
from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Any, Callable

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from sqlalchemy.engine import Engine

from app.api.mini_signups import router as mini_signups_router
from app.config import Settings
from app.db import build_engine, build_session_factory
from app.errors import AnswerValidationError, DomainError
from app.events import InProcessEventBus
from app.idempotency import IdempotencyStore, build_idempotency_store
from app.services.signup_service import generate_ticket_no

logger = logging.getLogger(__name__)


def create_app(
    *,
    settings: Settings | None = None,
    engine: Engine | None = None,
    idempotency: IdempotencyStore | None = None,
    event_bus: InProcessEventBus | None = None,
    ticket_no_factory: Callable[[], str] | None = None,
    now: Callable[[], datetime] | None = None,
) -> FastAPI:
    settings = settings or Settings.from_env()
    engine = engine or build_engine(settings)

    app = FastAPI(
        title="Member space mini-program signup API",
        version="1.0.0",
        description="Event signup submission with capacity locking, waitlist, review gate and tickets.",
    )
    app.state.settings = settings
    app.state.engine = engine
    app.state.session_factory = build_session_factory(engine)
    app.state.idempotency = idempotency or build_idempotency_store(settings)
    app.state.event_bus = event_bus or InProcessEventBus()
    app.state.ticket_no_factory = ticket_no_factory or generate_ticket_no
    app.state.now = now or (lambda: datetime.now(timezone.utc))

    app.include_router(mini_signups_router)

    @app.exception_handler(DomainError)
    async def _domain_error_handler(request: Request, exc: DomainError) -> JSONResponse:
        body: dict[str, Any] = {"code": exc.code, "message": exc.message}
        if exc.details:
            body["details"] = exc.details
        return JSONResponse(status_code=exc.status_code, content=body)

    @app.exception_handler(AnswerValidationError)
    async def _answer_error_handler(
        request: Request, exc: AnswerValidationError
    ) -> JSONResponse:
        return JSONResponse(
            status_code=422,
            content={
                "code": "INVALID_ANSWERS",
                "message": "answers do not match the published form",
                "question_ids": exc.question_ids,
                "errors": exc.errors,
            },
        )

    @app.get("/healthz", tags=["ops"])
    def healthz() -> dict[str, str]:
        return {"status": "ok"}

    return app
