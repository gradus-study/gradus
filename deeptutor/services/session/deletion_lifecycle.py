"""Composition and maintenance of scoped session-deletion consumers.

Entry-specific routing preserves purge-only task links. SQLite keeps permanent
ID/routing reservations after outbox retention,
so re-enable reconciliation cannot turn an ordinary delete into a purge.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime, timedelta, timezone
import logging
import threading
import time
from typing import Any, TypeVar

from deeptutor.services.session.deletion_outbox import SessionDeletionRegistry
from deeptutor.services.session.events import SessionDeleted, SessionEvent, SessionScope

logger = logging.getLogger(__name__)
_Result = TypeVar("_Result")


class SessionDeletionLifecycle:
    """Consumers constructed in one authorized scope, safe on context-free workers."""

    def __init__(self, store: Any) -> None:
        from deeptutor.access.account import capture_user_context, current_principal
        from deeptutor.multi_user.paths import get_account_path_service
        from deeptutor.services.workspace.context import (
            WorkspaceScope,
            get_workspace_scope,
        )

        self._user_context = capture_user_context()
        account = get_account_path_service()
        self.workspace = get_workspace_scope() or WorkspaceScope(
            "", account.workspace_root, account.get_workspace_dir()
        )
        self.scope = SessionScope(current_principal().user_id, self.workspace.workspace_id)
        self.outbox = getattr(store, "deletions", None)
        if self.outbox is not None and self.outbox.scope != self.scope:
            raise ValueError("Deletion lifecycle belongs to another scope")
        self.registry = self.outbox.registry if self.outbox else SessionDeletionRegistry(self.scope)
        self._lock = threading.RLock()
        self._enabled: dict[str, Callable[[], bool]] = {}

        academic = None

        def academic_consumer():
            nonlocal academic
            if academic is None:
                from deeptutor.learning.service import session_deletion_consumer

                academic = session_deletion_consumer(self.scope)
            return academic

        self._subscribe(
            "academic",
            lambda event: academic_consumer()(event),
            lambda after, limit: academic_consumer().references(after, limit),
            module="mastery",
        )
        self._subscribe("attachments", self._attachments, self._attachment_references)
        evidence = None

        def evidence_consumer():
            # Resolved lazily: the evidence package belongs to the optional knowledge module.
            nonlocal evidence
            if evidence is None:
                from deeptutor.services.rag import session_deletion_consumer

                evidence = session_deletion_consumer(self.scope)
            return evidence

        self._subscribe(
            "attachment-parses",
            lambda event: evidence_consumer()(event),
            lambda after, limit: evidence_consumer().references(after, limit),
            module="knowledge",
        )
        self._subscribe(
            "task-board",
            self._tasks,
            self._task_references,
            operations=("delete", "sidebar", "purge"),
        )

    def _scoped(self, callback: Callable[..., _Result]) -> Callable[..., _Result]:
        def call(*args: Any, **kwargs: Any) -> _Result:
            from deeptutor.services.workspace.context import workspace_context

            with self._user_context(), workspace_context(self.workspace):
                return callback(*args, **kwargs)

        return call

    def _subscribe(
        self,
        subscriber_id: str,
        handler: Callable[[SessionDeleted], None],
        references: Callable[[str, int], tuple[str, ...]],
        *,
        module: str = "",
        operations: tuple[str, ...] = (),
    ) -> None:
        def enabled() -> bool:
            from deeptutor.modules.catalog import module_enabled

            return not module or module_enabled(module)

        self._enabled[subscriber_id] = enabled
        self.registry.subscribe(
            SessionEvent.deleted,
            self._scoped(handler),
            subscriber_id=subscriber_id,
            references=self._scoped(references),
            operations=operations,
        )

    def maintain(self, *, reconcile: bool = False) -> None:
        """Recover pending events; reconcile daily or explicitly, and before re-enable."""
        if self.outbox is None:
            return
        with self._lock:
            for subscriber_id, enabled in self._enabled.items():
                try:
                    active = enabled()
                    self.outbox.set_consumer_enabled(subscriber_id=subscriber_id, enabled=active)
                    last = self.outbox.reconciled_at(subscriber_id=subscriber_id)
                    if active and (reconcile or last is None or time.time() - last >= 86400):
                        self.outbox.reconcile(subscriber_id=subscriber_id)
                except Exception:
                    logger.exception("Deletion reconciliation failed: %s", subscriber_id)
            self.outbox.deliver_pending()
            cutoff = datetime.now(timezone.utc) - timedelta(days=30)
            self.outbox.prune(before=cutoff.isoformat())

    def deliver(self) -> None:
        """Deliver after a committed deletion without scanning consumer references."""
        if self.outbox is None:
            return
        with self._lock:
            for subscriber_id, enabled in self._enabled.items():
                self.outbox.set_consumer_enabled(
                    subscriber_id=subscriber_id, enabled=enabled(), reconcile=False
                )
            self.outbox.deliver_pending()

    def _attachments(self, event: SessionDeleted) -> None:
        from deeptutor.services.storage.attachment_store import get_attachment_store

        get_attachment_store().delete_session_sync(event.session_id)

    def _attachment_references(self, after: str, limit: int) -> tuple[str, ...]:
        from deeptutor.services.storage.attachment_store import get_attachment_store

        return get_attachment_store().session_references(after=after, limit=limit)

    def _tasks(self, event: SessionDeleted) -> None:
        from deeptutor.services.mcp import delete_loaded_tools
        from deeptutor.services.task_board import get_task_board_store

        get_task_board_store(migrate_legacy=False).remove_session(
            event.workspace_id, event.session_id
        )
        delete_loaded_tools(event.session_id)

    def _task_references(self, after: str, limit: int) -> tuple[str, ...]:
        from deeptutor.services.task_board import get_task_board_store

        return get_task_board_store(migrate_legacy=False).session_references(
            self.scope.workspace_id, after=after, limit=limit
        )


def compose_session_deletions(store: Any) -> SessionDeletionLifecycle:
    """Attach consumers once; backend construction alone does not open academic stores."""
    with store.deletion_composition_lock:
        return _compose_session_deletions(store)


def _compose_session_deletions(store: Any) -> SessionDeletionLifecycle:
    from deeptutor.access.account import current_principal
    from deeptutor.services.workspace.context import current_workspace_id

    lifecycle = getattr(store, "deletion_lifecycle", None)
    if lifecycle is None:
        lifecycle = SessionDeletionLifecycle(store)
        store.deletion_lifecycle = lifecycle
        if lifecycle.outbox is not None:
            lifecycle.outbox.before_delivery = lifecycle.deliver
    if lifecycle.scope != SessionScope(current_principal().user_id, current_workspace_id()):
        raise ValueError("Deletion lifecycle belongs to another scope")
    return lifecycle
