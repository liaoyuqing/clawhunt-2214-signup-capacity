"""In-process domain event bus stub.

Integration point: `signup.created` carries {signup_id, event_id, status} and is the
payload the subscription-message service will consume. When the shared bus lands, swap
`InProcessEventBus.publish` for an outbox insert committed with the signup (preferred)
or a broker publish after commit; the service layer is the only caller.
"""
from __future__ import annotations

import logging
import threading
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Callable

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class DomainEvent:
    name: str
    payload: dict[str, Any]
    occurred_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))


class InProcessEventBus:
    """Records events and fans them out to subscribers; process-local, no durability."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._events: list[DomainEvent] = []
        self._subscribers: dict[str, list[Callable[[DomainEvent], None]]] = defaultdict(list)

    def subscribe(self, name: str, handler: Callable[[DomainEvent], None]) -> None:
        with self._lock:
            self._subscribers[name].append(handler)

    def publish(self, name: str, payload: dict[str, Any]) -> DomainEvent:
        event = DomainEvent(name=name, payload=dict(payload))
        with self._lock:
            self._events.append(event)
            handlers = list(self._subscribers.get(name, ()))
        for handler in handlers:
            try:
                handler(event)
            except Exception:  # a subscriber must not break the write path
                logger.exception("event handler failed for %s", name)
        return event

    def published(self, name: str | None = None) -> list[DomainEvent]:
        with self._lock:
            events = list(self._events)
        if name is None:
            return events
        return [e for e in events if e.name == name]

    def clear(self) -> None:
        with self._lock:
            self._events.clear()
