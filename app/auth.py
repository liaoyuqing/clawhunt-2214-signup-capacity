"""Stub for the S2-IAM identity dependency.

The real order will replace `read_mini_member` with the S2-IAM token verification
dependency. Until then the mini-program gateway is expected to forward the member
identity in the `X-Member-Id` / `X-Org-Id` / `X-Site-Id` headers; missing identity is
reported as 409 NEED_AUTH by the signup service, exactly as the order requires.
"""
from __future__ import annotations

import uuid
from dataclasses import dataclass

from starlette.requests import Request


@dataclass(frozen=True)
class MiniMember:
    member_id: uuid.UUID
    org_id: uuid.UUID | None = None
    site_id: uuid.UUID | None = None


def _uuid_header(request: Request, name: str) -> uuid.UUID | None:
    raw = (request.headers.get(name) or "").strip()
    if not raw:
        return None
    try:
        return uuid.UUID(raw)
    except ValueError:
        return None


def read_mini_member(request: Request) -> MiniMember | None:
    member_id = _uuid_header(request, "X-Member-Id")
    if member_id is None:
        return None
    return MiniMember(
        member_id=member_id,
        org_id=_uuid_header(request, "X-Org-Id"),
        site_id=_uuid_header(request, "X-Site-Id"),
    )
