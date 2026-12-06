"""signup core tables: events, form questions, signups, tickets

Revision ID: 0001_signup_core
Revises:
Create Date: 2026-12-06
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0001_signup_core"
down_revision = None
branch_labels = None
depends_on = None

UUID = postgresql.UUID(as_uuid=True)
TZ = sa.DateTime(timezone=True)


def upgrade() -> None:
    op.create_table(
        "members",
        sa.Column("id", UUID, primary_key=True),
        sa.Column("org_id", UUID, nullable=False),
        sa.Column("site_id", UUID, nullable=True),
        sa.Column("name", sa.String(50), nullable=True),
        sa.Column("company", sa.String(50), nullable=True),
        sa.Column("job_title", sa.String(50), nullable=True),
        sa.Column("phone", sa.String(32), nullable=True),
        sa.Column("email", sa.String(120), nullable=True),
        sa.Column("wechat", sa.String(64), nullable=True),
        sa.Column("created_at", TZ, nullable=False),
        sa.Column("created_by", UUID, nullable=True),
        sa.Column("updated_at", TZ, nullable=False),
        sa.Column("deleted_at", TZ, nullable=True),
    )
    op.create_index("ix_members_org_id", "members", ["org_id"])
    op.create_index("ix_members_site_id", "members", ["site_id"])

    op.create_table(
        "events",
        sa.Column("id", UUID, primary_key=True),
        sa.Column("org_id", UUID, nullable=False),
        sa.Column("site_id", UUID, nullable=True),
        sa.Column("title", sa.String(200), nullable=False),
        sa.Column("mode", sa.String(20), nullable=False),
        sa.Column("capacity", sa.Integer(), nullable=False),
        sa.Column("waitlist_enabled", sa.Boolean(), nullable=False),
        sa.Column("signup_enabled", sa.Boolean(), nullable=False),
        sa.Column("signup_open_at", TZ, nullable=True),
        sa.Column("signup_close_at", TZ, nullable=True),
        sa.Column("start_at", TZ, nullable=True),
        sa.Column("end_at", TZ, nullable=False),
        sa.Column("status", sa.String(20), nullable=False),
        sa.Column("created_at", TZ, nullable=False),
        sa.Column("created_by", UUID, nullable=True),
        sa.Column("updated_at", TZ, nullable=False),
        sa.Column("deleted_at", TZ, nullable=True),
        sa.CheckConstraint("capacity >= 0", name="ck_events_capacity_non_negative"),
        sa.CheckConstraint("mode IN ('open', 'closed_door')", name="ck_events_mode"),
        sa.CheckConstraint("status IN ('published', 'ended', 'cancelled')", name="ck_events_status"),
    )
    op.create_index("ix_events_org_id", "events", ["org_id"])
    op.create_index("ix_events_site_id", "events", ["site_id"])
    op.create_index("ix_events_org_start_at", "events", ["org_id", "start_at"])

    op.create_table(
        "event_form_questions",
        sa.Column("id", UUID, primary_key=True),
        sa.Column("org_id", UUID, nullable=False),
        sa.Column("site_id", UUID, nullable=True),
        sa.Column("event_id", UUID, sa.ForeignKey("events.id", ondelete="CASCADE"), nullable=False),
        sa.Column("code", sa.String(64), nullable=False),
        sa.Column("label", sa.String(200), nullable=False),
        sa.Column("kind", sa.String(20), nullable=False),
        sa.Column("required", sa.Boolean(), nullable=False),
        sa.Column("options", postgresql.JSONB(), nullable=True),
        sa.Column("max_length", sa.Integer(), nullable=True),
        sa.Column("is_contact", sa.Boolean(), nullable=False),
        sa.Column("sort_order", sa.Integer(), nullable=False),
        sa.Column("created_at", TZ, nullable=False),
        sa.Column("created_by", UUID, nullable=True),
        sa.Column("updated_at", TZ, nullable=False),
        sa.Column("deleted_at", TZ, nullable=True),
        sa.UniqueConstraint("event_id", "code", name="uq_event_form_questions_event_code"),
        sa.CheckConstraint(
            "kind IN ('text', 'single_choice', 'multi_choice')",
            name="ck_event_form_questions_kind",
        ),
    )
    op.create_index("ix_event_form_questions_org_id", "event_form_questions", ["org_id"])
    op.create_index("ix_event_form_questions_site_id", "event_form_questions", ["site_id"])

    op.create_table(
        "signups",
        sa.Column("id", UUID, primary_key=True),
        sa.Column("org_id", UUID, nullable=False),
        sa.Column("site_id", UUID, nullable=True),
        sa.Column("event_id", UUID, sa.ForeignKey("events.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("member_id", UUID, sa.ForeignKey("members.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("status", sa.String(20), nullable=False),
        sa.Column("waitlist_seq", sa.Integer(), nullable=True),
        sa.Column("form_snapshot", postgresql.JSONB(), nullable=False),
        sa.Column("edited_profile", postgresql.JSONB(), nullable=True),
        sa.Column("reviewed_at", TZ, nullable=True),
        sa.Column("reviewed_by", UUID, nullable=True),
        sa.Column("created_at", TZ, nullable=False),
        sa.Column("created_by", UUID, nullable=True),
        sa.Column("updated_at", TZ, nullable=False),
        sa.Column("deleted_at", TZ, nullable=True),
        sa.CheckConstraint(
            "status IN ('confirmed', 'waitlisted', 'pending_review', 'cancelled')",
            name="ck_signups_status",
        ),
        sa.CheckConstraint(
            "(status <> 'waitlisted') OR (waitlist_seq IS NOT NULL)",
            name="ck_signups_waitlist_seq_required",
        ),
    )
    op.create_index("ix_signups_org_id", "signups", ["org_id"])
    op.create_index("ix_signups_site_id", "signups", ["site_id"])
    op.create_index("ix_signups_event_status", "signups", ["event_id", "status"])
    op.create_index("ix_signups_member", "signups", ["member_id"])
    op.create_index(
        "uq_signups_active_member",
        "signups",
        ["event_id", "member_id"],
        unique=True,
        postgresql_where=sa.text(
            "status IN ('confirmed', 'waitlisted', 'pending_review') AND deleted_at IS NULL"
        ),
    )
    op.create_index(
        "uq_signups_waitlist_seq",
        "signups",
        ["event_id", "waitlist_seq"],
        unique=True,
        postgresql_where=sa.text("status = 'waitlisted' AND deleted_at IS NULL"),
    )

    op.create_table(
        "tickets",
        sa.Column("id", UUID, primary_key=True),
        sa.Column("org_id", UUID, nullable=False),
        sa.Column("site_id", UUID, nullable=True),
        sa.Column("signup_id", UUID, sa.ForeignKey("signups.id", ondelete="CASCADE"), nullable=False),
        sa.Column("event_id", UUID, sa.ForeignKey("events.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("ticket_no", sa.String(32), nullable=False),
        sa.Column("issued_at", TZ, nullable=False),
        sa.Column("created_at", TZ, nullable=False),
        sa.Column("created_by", UUID, nullable=True),
        sa.Column("updated_at", TZ, nullable=False),
        sa.Column("deleted_at", TZ, nullable=True),
        sa.UniqueConstraint("signup_id", name="uq_tickets_signup_id"),
        sa.UniqueConstraint("ticket_no", name="uq_tickets_ticket_no"),
    )
    op.create_index("ix_tickets_org_id", "tickets", ["org_id"])
    op.create_index("ix_tickets_site_id", "tickets", ["site_id"])
    op.create_index("ix_tickets_event", "tickets", ["event_id"])


def downgrade() -> None:
    op.drop_table("tickets")
    op.drop_table("signups")
    op.drop_table("event_form_questions")
    op.drop_table("events")
    op.drop_table("members")
