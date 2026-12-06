"""SQLAlchemy 2 models for mini-program event signups.

Every business table carries the platform-wide columns: id (UUID), org_id, site_id,
created_at, created_by, updated_at, deleted_at (soft delete). Money is not modelled here.
"""
from __future__ import annotations

import uuid
from datetime import datetime, timezone

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID as PGUUID
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class Base(DeclarativeBase):
    pass


class OrgScopedMixin:
    org_id: Mapped[uuid.UUID] = mapped_column(PGUUID(as_uuid=True), nullable=False, index=True)
    site_id: Mapped[uuid.UUID | None] = mapped_column(PGUUID(as_uuid=True), nullable=True, index=True)


class TimestampMixin:
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)
    created_by: Mapped[uuid.UUID | None] = mapped_column(PGUUID(as_uuid=True), nullable=True)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow, onupdate=utcnow
    )
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class Member(Base, OrgScopedMixin, TimestampMixin):
    """Read-only mirror of the S2-IAM member directory (stub until that order lands).

    Contact columns exist here on purpose: the signup snapshot must never copy them,
    and the AC5 test seeds them to prove they are excluded.
    """

    __tablename__ = "members"

    id: Mapped[uuid.UUID] = mapped_column(PGUUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    name: Mapped[str | None] = mapped_column(String(50), nullable=True)
    company: Mapped[str | None] = mapped_column(String(50), nullable=True)
    job_title: Mapped[str | None] = mapped_column(String(50), nullable=True)
    phone: Mapped[str | None] = mapped_column(String(32), nullable=True)
    email: Mapped[str | None] = mapped_column(String(120), nullable=True)
    wechat: Mapped[str | None] = mapped_column(String(64), nullable=True)


class Event(Base, OrgScopedMixin, TimestampMixin):
    __tablename__ = "events"

    id: Mapped[uuid.UUID] = mapped_column(PGUUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    mode: Mapped[str] = mapped_column(String(20), nullable=False, default="open")
    capacity: Mapped[int] = mapped_column(Integer, nullable=False)
    waitlist_enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    signup_enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    signup_open_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    signup_close_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    start_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    end_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="published")

    __table_args__ = (
        CheckConstraint("capacity >= 0", name="ck_events_capacity_non_negative"),
        CheckConstraint("mode IN ('open', 'closed_door')", name="ck_events_mode"),
        CheckConstraint("status IN ('published', 'ended', 'cancelled')", name="ck_events_status"),
        Index("ix_events_org_start_at", "org_id", "start_at"),
    )


class EventFormQuestion(Base, OrgScopedMixin, TimestampMixin):
    """One published form question; answers are validated against this row."""

    __tablename__ = "event_form_questions"

    id: Mapped[uuid.UUID] = mapped_column(PGUUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    event_id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("events.id", ondelete="CASCADE"), nullable=False
    )
    code: Mapped[str] = mapped_column(String(64), nullable=False)
    label: Mapped[str] = mapped_column(String(200), nullable=False)
    kind: Mapped[str] = mapped_column(String(20), nullable=False, default="text")
    required: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    options: Mapped[list | None] = mapped_column(JSONB, nullable=True)
    max_length: Mapped[int | None] = mapped_column(Integer, nullable=True)
    is_contact: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    sort_order: Mapped[int] = mapped_column(Integer, nullable=False, default=0)

    __table_args__ = (
        UniqueConstraint("event_id", "code", name="uq_event_form_questions_event_code"),
        CheckConstraint("kind IN ('text', 'single_choice', 'multi_choice')", name="ck_event_form_questions_kind"),
    )


class Signup(Base, OrgScopedMixin, TimestampMixin):
    __tablename__ = "signups"

    id: Mapped[uuid.UUID] = mapped_column(PGUUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    event_id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("events.id", ondelete="RESTRICT"), nullable=False
    )
    member_id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("members.id", ondelete="RESTRICT"), nullable=False
    )
    status: Mapped[str] = mapped_column(String(20), nullable=False)
    waitlist_seq: Mapped[int | None] = mapped_column(Integer, nullable=True)
    form_snapshot: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    edited_profile: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    reviewed_by: Mapped[uuid.UUID | None] = mapped_column(PGUUID(as_uuid=True), nullable=True)

    __table_args__ = (
        CheckConstraint(
            "status IN ('confirmed', 'waitlisted', 'pending_review', 'cancelled')",
            name="ck_signups_status",
        ),
        CheckConstraint(
            "(status <> 'waitlisted') OR (waitlist_seq IS NOT NULL)",
            name="ck_signups_waitlist_seq_required",
        ),
        # Backstop for duplicate active signups: protects against racing writers that
        # never took the event row lock (for example an admin import).
        Index(
            "uq_signups_active_member",
            "event_id",
            "member_id",
            unique=True,
            postgresql_where=text("status IN ('confirmed', 'waitlisted', 'pending_review') AND deleted_at IS NULL"),
        ),
        Index(
            "uq_signups_waitlist_seq",
            "event_id",
            "waitlist_seq",
            unique=True,
            postgresql_where=text("status = 'waitlisted' AND deleted_at IS NULL"),
        ),
        Index("ix_signups_event_status", "event_id", "status"),
        Index("ix_signups_member", "member_id"),
    )


class Ticket(Base, OrgScopedMixin, TimestampMixin):
    """Electronic ticket issued in the same transaction as a confirmed signup."""

    __tablename__ = "tickets"

    id: Mapped[uuid.UUID] = mapped_column(PGUUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    signup_id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("signups.id", ondelete="CASCADE"), nullable=False
    )
    event_id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("events.id", ondelete="RESTRICT"), nullable=False
    )
    ticket_no: Mapped[str] = mapped_column(String(32), nullable=False)
    issued_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)

    __table_args__ = (
        UniqueConstraint("signup_id", name="uq_tickets_signup_id"),
        UniqueConstraint("ticket_no", name="uq_tickets_ticket_no"),
        Index("ix_tickets_event", "event_id"),
    )
