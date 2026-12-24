"""Academic deletion consumer; scored evidence and cross-session assets survive.

Cleanup uses the existing detach operation. A receipt follows successful
cleanup, so retries after a lost acknowledgement do no additional work.
Partially completed detach operations are safe to repeat by session ID.
"""

from __future__ import annotations

from collections.abc import Callable

from deeptutor.learning.storage import LearningStore
from deeptutor.services.session.events import SessionDeleted, SessionScope


class AcademicSessionCleanup:
    """A consumer bound to an explicitly authorized learning store and scope."""

    def __init__(self, scope: SessionScope, store: Callable[[], LearningStore]) -> None:
        self.scope = scope
        self._store = store

    def __call__(self, event: SessionDeleted) -> None:
        """Detach once per event; propagate failure so the outbox withholds its ack."""
        if (event.user_id, event.workspace_id) != (self.scope.user_id, self.scope.workspace_id):
            raise ValueError("Foreign academic deletion scope")
        self._store().apply_session_deletion(event)

    def references(self, after: str, limit: int) -> tuple[str, ...]:
        """Page only removable session references; retained scored evidence is excluded."""
        return self._store().session_cleanup_references(after=after, limit=limit)
