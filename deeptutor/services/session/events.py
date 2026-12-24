"""Session-owned durable notifications bound to an explicit account/workspace."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from contextlib import AbstractContextManager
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


@dataclass(frozen=True, slots=True)
class DeletionCursor:
    sequence: int


@dataclass(frozen=True, slots=True)
class DeletedSessionPage:
    items: tuple[SessionDeleted, ...]
    next_cursor: DeletionCursor | None


class SessionDeletionOutbox(Protocol):
    """SQLite deletion delivery; batches are bounded to 1..1000 detached values."""

    @property
    def scope(self) -> SessionScope: ...

    def deletion(self, payload: SessionDeleted) -> AbstractContextManager[None]:
        """Bind enqueue and owner deletion to one transaction; deliver after commit."""
        ...

    def pending(self, *, subscriber_id: str, limit: int = 100) -> tuple[SessionDeleted, ...]: ...

    def acknowledge(self, *, event_id: str, subscriber_id: str) -> None: ...

    def set_consumer_enabled(self, *, subscriber_id: str, enabled: bool) -> None:
        """Reconcile before re-enabling; disabled consumers never block retention."""
        ...

    def deleted_sessions(
        self, *, cursor: DeletionCursor | None = None, limit: int = 100
    ) -> DeletedSessionPage: ...

    def missing_sessions(self, session_ids: Sequence[str]) -> tuple[str, ...]:
        """Return absent IDs even after tombstone expiry; recycled sessions remain present."""
        ...

    def prune(self, *, before: str, limit: int = 100) -> int:
        """Prune expired rows only when all enabled consumers acknowledged them."""
        ...
