"""Session-owned durable notifications bound to an explicit account/workspace."""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from enum import Enum
from typing import Protocol


class SessionEvent(str, Enum):
    deleted = "deleted"


@dataclass(frozen=True, slots=True)
class SessionScope:
    user_id: str
    workspace_id: str


@dataclass(frozen=True, slots=True)
class SessionDeleted:
    """Permanent deletion identity; session IDs must never be reused."""

    event_id: str
    user_id: str
    workspace_id: str
    session_id: str
    occurred_at: str


@dataclass(frozen=True, slots=True)
class TurnVoided:
    """Captured voided references; retries retain identity and explicit scope."""

    event_id: str
    user_id: str
    workspace_id: str
    session_id: str
    occurred_at: str
    turn_ids: tuple[str, ...]
    message_ids: tuple[str, ...] = ()
    replacement_turn_id: str | None = None


@dataclass(frozen=True, slots=True)
class AbandonedTurnRefs:
    """Session-internal branch references passed directly to grading and ingest."""

    turn_ids: tuple[str, ...] = ()
    message_ids: tuple[str, ...] = ()


SessionEventHandler = Callable[[SessionDeleted], None]


class SessionEventSubscriptions(Protocol):
    """Scoped registrations; dispatch validates scope before calling a consumer."""

    @property
    def scope(self) -> SessionScope: ...

    def subscribe(
        self, event: SessionEvent, handler: SessionEventHandler, *, subscriber_id: str
    ) -> None: ...

    def dispatch(
        self, event: SessionEvent, payload: SessionDeleted, *, subscriber_id: str
    ) -> None:
        """Deliver after the owner commit; acknowledgement belongs to the dispatcher."""
        ...
