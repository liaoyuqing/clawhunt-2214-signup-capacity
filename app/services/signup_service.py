"""Signup domain service: capacity locking, waitlist, review gate, tickets, idempotency.

Lock protocol (identical on every write path):
1. `SELECT ... FOR UPDATE` on the events row, so all signup writes for one event are
   serialised and the capacity/waitlist arithmetic reads a stable snapshot.
2. Only then touch `signups` rows (insert, or lock the row being confirmed/cancelled).
Locking events before signups gives one global order and removes deadlock cycles.
"""
from __future__ import annotations

import hashlib
import logging
import secrets
import time
import uuid
from datetime import datetime, timezone
from typing import Any, Callable

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.config import Settings
from app.errors import AnswerValidationError, DomainError
from app.events import InProcessEventBus
from app.idempotency import IdempotencyStore
from app.models import Event, EventFormQuestion, Member, Signup, Ticket

logger = logging.getLogger(__name__)

ACTIVE_STATUSES = ("confirmed", "waitlisted", "pending_review")
TICKET_ALPHABET = "23456789ABCDEFGHJKLMNPQRSTUVWXYZ"
DEFAULT_ANSWER_MAX_LENGTH = 500
PROFILE_FIELDS = (("name", "name"), ("company", "company"), ("title", "job_title"))


def generate_ticket_no() -> str:
    """12-char ticket number over an unambiguous alphabet (no 0/O, 1/I)."""
    body = "".join(secrets.choice(TICKET_ALPHABET) for _ in range(10))
    return f"EV{body}"


def _is_empty(value: Any) -> bool:
    if value is None:
        return True
    if isinstance(value, str):
        return value.strip() == ""
    if isinstance(value, list):
        return len(value) == 0
    return False


class SignupService:
    def __init__(
        self,
        session: Session,
        settings: Settings,
        idempotency: IdempotencyStore,
        event_bus: InProcessEventBus | None = None,
        ticket_no_factory: Callable[[], str] | None = None,
        now: Callable[[], datetime] | None = None,
    ) -> None:
        self.session = session
        self.settings = settings
        self.idempotency = idempotency
        self.event_bus = event_bus
        self.ticket_no_factory = ticket_no_factory or generate_ticket_no
        self._now = now or (lambda: datetime.now(timezone.utc))

    # ------------------------------------------------------------------ public
    def submit_signup(
        self,
        *,
        event_id: uuid.UUID,
        member: uuid.UUID | None,
        answers: list[Any],
        edited_profile: dict[str, Any] | None,
        idempotency_key: str | None,
    ) -> dict[str, Any]:
        """Create a signup inside one transaction and return the public response shape."""
        if member is None:
            raise DomainError(409, "NEED_AUTH", "member identity is required")

        key = (idempotency_key or "").strip() or None
        cache_key = self._cache_key(event_id, member, key) if key else None
        if cache_key is not None:
            cached = self.idempotency.get(cache_key)
            if cached is not None:
                return self._with_replay_marker(cached, replay=True)
            if not self.idempotency.claim(f"{cache_key}:lock"):
                cached = self._await_cached(cache_key)
                if cached is not None:
                    return self._with_replay_marker(cached, replay=True)
                raise DomainError(
                    409,
                    "IDEMPOTENCY_IN_PROGRESS",
                    "a request with this Idempotency-Key is still being processed",
                )

        try:
            payload = self._submit_in_transaction(
                event_id=event_id,
                member_id=member,
                answers=answers,
                edited_profile=edited_profile or {},
            )
            self.session.commit()
            if cache_key is not None:
                try:
                    self.idempotency.save(
                        cache_key, payload, self.settings.idempotency_ttl_seconds
                    )
                except Exception:  # storing the replay must not fail the committed signup
                    logger.exception("failed to persist idempotency result")
        except Exception:
            self.session.rollback()
            raise
        finally:
            if cache_key is not None:
                self.idempotency.release(f"{cache_key}:lock")

        self._publish_created(payload, event_id)
        return self._with_replay_marker(payload, replay=False)

    def confirm_signup(
        self, signup_id: uuid.UUID, reviewed_by: uuid.UUID | None = None
    ) -> dict[str, Any]:
        """Workbench approval for a closed-door signup; falls back to the waitlist."""
        try:
            payload = self._confirm_in_transaction(signup_id, reviewed_by)
            self.session.commit()
        except Exception:
            self.session.rollback()
            raise
        return payload

    def cancel_signup(
        self, signup_id: uuid.UUID, *, cancelled_by: uuid.UUID | None = None
    ) -> dict[str, Any]:
        """Cancel a signup and promote the first waitlisted member when a slot frees."""
        try:
            payload = self._cancel_in_transaction(signup_id, cancelled_by)
            self.session.commit()
        except Exception:
            self.session.rollback()
            raise
        return payload

    # ------------------------------------------------------------- transaction
    def _submit_in_transaction(
        self,
        *,
        event_id: uuid.UUID,
        member_id: uuid.UUID,
        answers: list[Any],
        edited_profile: dict[str, Any],
    ) -> dict[str, Any]:
        now = self._now()
        event = self._lock_event(event_id)
        member = self.session.get(Member, member_id)
        if member is None or member.deleted_at is not None:
            raise DomainError(409, "NEED_AUTH", "member is not active in the identity directory")
        self._reject_unless_open(event, now)

        existing = self.session.execute(
            select(Signup.id).where(
                Signup.event_id == event.id,
                Signup.member_id == member_id,
                Signup.status.in_(ACTIVE_STATUSES),
                Signup.deleted_at.is_(None),
            )
        ).first()
        if existing is not None:
            raise DomainError(409, "ALREADY_SIGNED", "this member already has an active signup")

        questions = self._load_questions(event.id)
        answer_rows = self._validate_answers(questions, answers)
        snapshot = self._build_snapshot(member, edited_profile, answer_rows, now)

        ticket: Ticket | None = None
        waitlist_seq: int | None = None
        if event.mode == "closed_door":
            status = "pending_review"
        else:
            confirmed = self._confirmed_count(event.id)
            if confirmed < event.capacity:
                status = "confirmed"
            elif event.waitlist_enabled:
                status = "waitlisted"
                waitlist_seq = self._next_waitlist_seq(event.id)
            else:
                raise DomainError(
                    409,
                    "FULL",
                    "event is full and the waitlist is disabled",
                    {"capacity": event.capacity, "confirmed": confirmed},
                )

        signup = Signup(
            event_id=event.id,
            member_id=member_id,
            org_id=event.org_id,
            site_id=event.site_id,
            status=status,
            waitlist_seq=waitlist_seq,
            form_snapshot=snapshot,
            edited_profile=snapshot["profile_edited"],
            created_by=member_id,
        )
        self.session.add(signup)
        self._flush_signup(signup)

        if status == "confirmed":
            ticket = self._issue_ticket(signup, event, now, member_id)

        return self._payload(signup, ticket)

    def _confirm_in_transaction(
        self, signup_id: uuid.UUID, reviewed_by: uuid.UUID | None
    ) -> dict[str, Any]:
        now = self._now()
        signup = self.session.get(Signup, signup_id)
        if signup is None or signup.deleted_at is not None:
            raise DomainError(404, "SIGNUP_NOT_FOUND", "signup does not exist")
        event = self._lock_event(signup.event_id)
        signup = self._lock_signup(signup_id)
        if signup.status != "pending_review":
            raise DomainError(
                409,
                "SIGNUP_NOT_PENDING_REVIEW",
                f"signup is {signup.status}, only pending_review can be confirmed",
            )

        confirmed = self._confirmed_count(event.id)
        waitlist_seq: int | None = None
        ticket: Ticket | None = None
        if confirmed < event.capacity:
            signup.status = "confirmed"
            signup.waitlist_seq = None
            signup.reviewed_at = now
            signup.reviewed_by = reviewed_by
            ticket = self._issue_ticket(signup, event, now, reviewed_by or signup.member_id)
        elif event.waitlist_enabled:
            signup.status = "waitlisted"
            waitlist_seq = self._next_waitlist_seq(event.id)
            signup.waitlist_seq = waitlist_seq
            signup.reviewed_at = now
            signup.reviewed_by = reviewed_by
        else:
            raise DomainError(
                409,
                "FULL",
                "event is full and the waitlist is disabled; signup stays pending_review",
                {"capacity": event.capacity, "confirmed": confirmed},
            )
        self.session.flush()
        return self._payload(signup, ticket)

    def _cancel_in_transaction(
        self, signup_id: uuid.UUID, cancelled_by: uuid.UUID | None
    ) -> dict[str, Any]:
        now = self._now()
        signup = self.session.get(Signup, signup_id)
        if signup is None or signup.deleted_at is not None:
            raise DomainError(404, "SIGNUP_NOT_FOUND", "signup does not exist")
        event = self._lock_event(signup.event_id)
        signup = self._lock_signup(signup_id)
        if signup.status == "cancelled":
            raise DomainError(409, "SIGNUP_NOT_ACTIVE", "signup is already cancelled")
        was_confirmed = signup.status == "confirmed"
        signup.status = "cancelled"
        signup.waitlist_seq = None
        signup.updated_at = now
        self.session.flush()

        promoted: dict[str, Any] | None = None
        if was_confirmed and self._confirmed_count(event.id) < event.capacity:
            candidate = self.session.execute(
                select(Signup)
                .where(
                    Signup.event_id == event.id,
                    Signup.status == "waitlisted",
                    Signup.deleted_at.is_(None),
                )
                .order_by(Signup.waitlist_seq.asc())
                .with_for_update()
            ).scalars().first()
            if candidate is not None:
                candidate.status = "confirmed"
                candidate.waitlist_seq = None
                candidate.updated_at = now
                self.session.flush()
                ticket = self._issue_ticket(candidate, event, now, cancelled_by)
                promoted = self._payload(candidate, ticket)
        return {"cancelled_signup_id": str(signup.id), "promoted": promoted}

    # ----------------------------------------------------------------- helpers
    def _lock_event(self, event_id: uuid.UUID) -> Event:
        event = self.session.execute(
            select(Event)
            .where(Event.id == event_id, Event.deleted_at.is_(None))
            .with_for_update()
        ).scalar_one_or_none()
        if event is None:
            raise DomainError(404, "EVENT_NOT_FOUND", "event does not exist")
        return event

    def _lock_signup(self, signup_id: uuid.UUID) -> Signup:
        signup = self.session.execute(
            select(Signup).where(Signup.id == signup_id).with_for_update()
        ).scalar_one_or_none()
        if signup is None:
            raise DomainError(404, "SIGNUP_NOT_FOUND", "signup does not exist")
        return signup

    @staticmethod
    def _reject_unless_open(event: Event, now: datetime) -> None:
        if event.status != "published" or event.end_at <= now:
            raise DomainError(409, "EVENT_ENDED", "event has ended or is not published")
        if not event.signup_enabled:
            raise DomainError(409, "SIGNUP_CLOSED", "signup is disabled for this event")
        if event.signup_open_at is not None and now < event.signup_open_at:
            raise DomainError(409, "SIGNUP_CLOSED", "signup window has not opened")
        if event.signup_close_at is not None and now >= event.signup_close_at:
            raise DomainError(409, "SIGNUP_CLOSED", "signup window has closed")

    def _load_questions(self, event_id: uuid.UUID) -> list[EventFormQuestion]:
        return list(
            self.session.execute(
                select(EventFormQuestion)
                .where(
                    EventFormQuestion.event_id == event_id,
                    EventFormQuestion.deleted_at.is_(None),
                )
                .order_by(EventFormQuestion.sort_order.asc(), EventFormQuestion.code.asc())
            ).scalars()
        )

    def _validate_answers(
        self, questions: list[EventFormQuestion], answers: list[Any]
    ) -> list[dict[str, Any]]:
        by_id = {q.id: q for q in questions}
        submitted: dict[uuid.UUID, Any] = {}
        errors: list[dict[str, str]] = []
        for answer in answers:
            question = by_id.get(answer.question_id)
            if question is None:
                errors.append(
                    {
                        "question_id": str(answer.question_id),
                        "code": "UNKNOWN_QUESTION",
                        "message": "question is not part of this event form",
                    }
                )
                continue
            if answer.question_id in submitted:
                errors.append(
                    {
                        "question_id": str(answer.question_id),
                        "code": "DUPLICATE_ANSWER",
                        "message": "question answered more than once",
                    }
                )
                continue
            submitted[answer.question_id] = answer.value

        rows: list[dict[str, Any]] = []
        for question in questions:
            value = submitted.get(question.id)
            if _is_empty(value):
                if question.required:
                    errors.append(
                        {
                            "question_id": str(question.id),
                            "code": "REQUIRED",
                            "message": f"question {question.code} is required",
                        }
                    )
                continue
            error = self._validate_one(question, value)
            if error is not None:
                errors.append(error)
                continue
            if not question.is_contact:
                rows.append(
                    {"question_id": str(question.id), "code": question.code, "value": value}
                )

        if errors:
            raise AnswerValidationError(errors)
        return rows

    @staticmethod
    def _validate_one(question: EventFormQuestion, value: Any) -> dict[str, str] | None:
        kinds = question.kind
        options = list(question.options or [])
        if kinds == "text":
            if not isinstance(value, str):
                return {
                    "question_id": str(question.id),
                    "code": "INVALID_TYPE",
                    "message": "text question expects a string",
                }
            limit = question.max_length or DEFAULT_ANSWER_MAX_LENGTH
            if len(value) > limit:
                return {
                    "question_id": str(question.id),
                    "code": "TOO_LONG",
                    "message": f"answer exceeds {limit} characters",
                }
            return None
        if kinds == "single_choice":
            if not isinstance(value, str):
                return {
                    "question_id": str(question.id),
                    "code": "INVALID_TYPE",
                    "message": "single choice expects one string option",
                }
            if value not in options:
                return {
                    "question_id": str(question.id),
                    "code": "INVALID_OPTION",
                    "message": "value is not one of the published options",
                }
            return None
        if kinds == "multi_choice":
            if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
                return {
                    "question_id": str(question.id),
                    "code": "INVALID_TYPE",
                    "message": "multi choice expects a list of strings",
                }
            if len(set(value)) != len(value):
                return {
                    "question_id": str(question.id),
                    "code": "DUPLICATE_OPTION",
                    "message": "the same option is selected twice",
                }
            unknown = [v for v in value if v not in options]
            if unknown:
                return {
                    "question_id": str(question.id),
                    "code": "INVALID_OPTION",
                    "message": "value is not one of the published options",
                }
            return None
        return {
            "question_id": str(question.id),
            "code": "UNSUPPORTED_QUESTION",
            "message": f"unsupported question kind {kinds}",
        }

    @staticmethod
    def _build_snapshot(
        member: Member,
        edited_profile: dict[str, Any],
        answer_rows: list[dict[str, Any]],
        now: datetime,
    ) -> dict[str, Any]:
        """Allow-list snapshot: only name/company/title plus non-contact answers."""
        prefill: dict[str, str] = {}
        edited: dict[str, str] = {}
        for public_name, attribute in PROFILE_FIELDS:
            stored = getattr(member, attribute, None)
            if stored:
                prefill[public_name] = stored
            raw = edited_profile.get(public_name)
            if isinstance(raw, str) and raw.strip():
                edited[public_name] = raw.strip()
        return {
            "profile_prefill": prefill,
            "profile_edited": edited,
            "answers": answer_rows,
            "captured_at": now.isoformat(),
        }

    def _confirmed_count(self, event_id: uuid.UUID) -> int:
        return int(
            self.session.execute(
                select(func.count())
                .select_from(Signup)
                .where(
                    Signup.event_id == event_id,
                    Signup.status == "confirmed",
                    Signup.deleted_at.is_(None),
                )
            ).scalar_one()
        )

    def _next_waitlist_seq(self, event_id: uuid.UUID) -> int:
        current_max = self.session.execute(
            select(func.coalesce(func.max(Signup.waitlist_seq), 0)).where(
                Signup.event_id == event_id,
                Signup.status == "waitlisted",
                Signup.deleted_at.is_(None),
            )
        ).scalar_one()
        return int(current_max) + 1

    def _flush_signup(self, signup: Signup) -> None:
        try:
            self.session.flush()
        except IntegrityError as exc:
            error = self._map_integrity_error(exc)
            if error is None:
                raise
            raise error from exc

    @staticmethod
    def _map_integrity_error(exc: IntegrityError) -> DomainError | None:
        diagnostics = getattr(exc.orig, "diag", None)
        constraint = getattr(diagnostics, "constraint_name", None) if diagnostics else None
        if constraint == "uq_signups_active_member":
            return DomainError(
                409,
                "ALREADY_SIGNED",
                "a concurrent request created an active signup for this member",
            )
        if constraint == "uq_signups_waitlist_seq":
            return DomainError(
                409,
                "WAITLIST_CONFLICT",
                "waitlist position was taken by a concurrent writer; retry the request",
            )
        return None

    def _issue_ticket(
        self, signup: Signup, event: Event, now: datetime, created_by: uuid.UUID | None
    ) -> Ticket:
        last_error: IntegrityError | None = None
        attempts = max(1, self.settings.ticket_collision_retries)
        for _ in range(attempts):
            ticket = Ticket(
                signup_id=signup.id,
                event_id=event.id,
                org_id=event.org_id,
                site_id=event.site_id,
                ticket_no=self.ticket_no_factory(),
                issued_at=now,
                created_by=created_by,
            )
            try:
                with self.session.begin_nested():
                    self.session.add(ticket)
                    self.session.flush()
                return ticket
            except IntegrityError as exc:
                last_error = exc
                if ticket in self.session:
                    self.session.expunge(ticket)
        raise DomainError(
            503,
            "TICKET_NO_EXHAUSTED",
            f"ticket number collided {attempts} times",
            {"last_error": type(last_error).__name__ if last_error else ""},
        )

    @staticmethod
    def _payload(signup: Signup, ticket: Ticket | None) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "signup_id": str(signup.id),
            "status": signup.status,
            "waitlist_seq": signup.waitlist_seq,
        }
        if ticket is not None:
            payload["ticket_id"] = str(ticket.id)
        return payload

    @staticmethod
    def _with_replay_marker(payload: dict[str, Any], *, replay: bool) -> dict[str, Any]:
        result = dict(payload)
        result["_replay"] = replay
        return result

    def _cache_key(self, event_id: uuid.UUID, member_id: uuid.UUID, key: str) -> str:
        digest = hashlib.sha256(key.encode("utf-8")).hexdigest()[:32]
        return f"idem:{event_id}:{member_id}:{digest}"

    def _await_cached(self, cache_key: str) -> dict[str, Any] | None:
        deadline = time.monotonic() + self.settings.idempotency_wait_seconds
        while time.monotonic() < deadline:
            time.sleep(0.1)
            cached = self.idempotency.get(cache_key)
            if cached is not None:
                return cached
        return None

    def _publish_created(self, payload: dict[str, Any], event_id: uuid.UUID) -> None:
        if self.event_bus is None:
            return
        try:
            self.event_bus.publish(
                "signup.created",
                {
                    "signup_id": payload["signup_id"],
                    "event_id": str(event_id),
                    "status": payload["status"],
                },
            )
        except Exception:
            logger.exception("failed to publish signup.created")
