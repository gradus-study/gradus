"""Composition of scoped turn hooks for CLI, SDK and HTTP runtime entry points."""

from __future__ import annotations

import threading
from typing import Any

from deeptutor.services.session.deletion_outbox import SessionDeletionRegistry
from deeptutor.services.session.events import SessionScope
from deeptutor.services.session.turn_changes import TurnChangeLifecycle


def compose_turn_changes(store: Any) -> TurnChangeLifecycle:
    """Capture authorization once; workers never resolve an ambient academic scope."""
    with store.deletion_composition_lock:
        from deeptutor.access.account import capture_user_context, current_principal
        from deeptutor.multi_user.paths import get_account_path_service
        from deeptutor.services.workspace.context import (
            WorkspaceScope,
            get_workspace_scope,
            workspace_context,
        )

        user_context = capture_user_context()
        account = get_account_path_service()
        workspace = get_workspace_scope() or WorkspaceScope(
            "", account.workspace_root, account.get_workspace_dir()
        )
        scope = SessionScope(current_principal().user_id, workspace.workspace_id)
        existing = getattr(store, "turn_change_lifecycle", None)
        if existing is not None:
            if existing.scope != scope:
                raise ValueError("Foreign turn lifecycle scope")
            return existing
        journal = getattr(store, "turn_voids", None)
        if journal is not None and journal.scope != scope:
            raise ValueError("Foreign turn outbox scope")
        registry = (
            store.deletions.registry
            if getattr(store, "deletions", None)
            else SessionDeletionRegistry(scope)
        )
        hooks = None
        hooks_lock = threading.Lock()

        def academic():
            nonlocal hooks
            if hooks is None:
                with hooks_lock:
                    if hooks is None:
                        from deeptutor.modules.catalog import module_enabled

                        if not module_enabled("mastery"):
                            return None
                        from deeptutor.learning.service import academic_turn_hooks

                        with user_context(), workspace_context(workspace):
                            from .port_adapters import AsyncSessionReader, captured_scope
                            from .sqlite_reader import SQLiteSessionReader

                            reader = SQLiteSessionReader(store.db_path)
                            hooks = academic_turn_hooks(
                                scope, registry,
                                sessions=AsyncSessionReader(reader, captured_scope()),
                                runtime=getattr(store, "turn_runtime_control", None),
                            )
            return hooks

        lifecycle = TurnChangeLifecycle(store, academic, scope)
        def refresh_runtime():
            if hooks is not None and getattr(hooks, "execution", None) is not None:
                hooks.execution.runtime = getattr(store, "turn_runtime_control", None)

        lifecycle.refresh_runtime = refresh_runtime
        store.turn_change_lifecycle = lifecycle
        return lifecycle
