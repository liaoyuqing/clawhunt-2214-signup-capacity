"""Request/response schemas for the mini-program signup endpoint."""
from __future__ import annotations

import uuid
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, StrictStr


class AnswerIn(BaseModel):
    """One answer; `value` is a string for text/single-choice and a list for multi-choice."""

    model_config = ConfigDict(extra="forbid")

    question_id: uuid.UUID
    value: StrictStr | list[StrictStr] | None = None


class EditedProfileIn(BaseModel):
    """Fields the member changed on the signup page. Contact fields are rejected outright."""

    model_config = ConfigDict(extra="forbid")

    name: str | None = Field(default=None, max_length=50)
    company: str | None = Field(default=None, max_length=50)
    title: str | None = Field(default=None, max_length=50)


class SignupCreateIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    answers: list[AnswerIn] = Field(default_factory=list, max_length=50)
    edited_profile: EditedProfileIn | None = None


class SignupOut(BaseModel):
    signup_id: uuid.UUID
    status: Literal["confirmed", "waitlisted", "pending_review"]
    waitlist_seq: int | None = None
    ticket_id: uuid.UUID | None = None


class ErrorOut(BaseModel):
    code: str
    message: str
    details: dict[str, Any] = Field(default_factory=dict)
