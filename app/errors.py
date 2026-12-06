"""Domain errors mapped to stable HTTP problem bodies."""
from __future__ import annotations

from typing import Any


class DomainError(Exception):
    """A business rule rejected the request; carries the machine-readable `code`."""

    def __init__(self, status_code: int, code: str, message: str, details: dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.message = message
        self.details = details or {}


class AnswerValidationError(Exception):
    """Answer payload does not match the published form; 422 lists every offending question id."""

    def __init__(self, errors: list[dict[str, str]]) -> None:
        super().__init__("invalid answers")
        self.errors = errors

    @property
    def question_ids(self) -> list[str]:
        seen: list[str] = []
        for item in self.errors:
            question_id = item["question_id"]
            if question_id not in seen:
                seen.append(question_id)
        return seen
