"""Account-bound selection of existing backend readers, without opening stores."""

from __future__ import annotations

from contextlib import contextmanager
from pathlib import Path

from deeptutor.services.workspace.context import WorkspaceScope

from .port_adapters import AsyncSessionReader
from .sqlite_reader import SQLiteSessionReader


class AccountSessionReaderFactory:
    """Capture account authorization; workspace IDs still resolve through its catalog."""

    def __init__(self, account=None):
        from deeptutor.access.account import capture_user_context
        from deeptutor.multi_user.paths import get_account_path_service

        self._user_context = capture_user_context()
        self._account = account or get_account_path_service()
        self._injected_account = account is not None

    @contextmanager
    def _scope(self, workspace):
        from deeptutor.services.workspace.context import workspace_context

        with self._user_context(), workspace_context(workspace):
            yield

    def _resolve(self, workspace_id):
        from deeptutor.services.workspace.context import resolve_workspace_scope

        if self._injected_account:
            if not workspace_id:
                root = getattr(self._account, "workspace_root", Path("."))
                return WorkspaceScope("", root, root)
            from deeptutor.services.workspace import get_content_workspace_service
            from deeptutor.services.workspace.models import WorkspaceError

            binding = next(
                (
                    row
                    for row in get_content_workspace_service().registered_bindings()
                    if row.workspace_id == workspace_id
                ),
                None,
            )
            if binding is None:
                raise WorkspaceError(f"Workspace is not registered: {workspace_id}")
            return WorkspaceScope(workspace_id, self._account.workspace_root, binding.root)
        with self._user_context():
            return resolve_workspace_scope(workspace_id)

    def _reader(self, workspace):
        from deeptutor.services.workspace.context import WorkspacePathService

        with self._scope(workspace):
            paths = (
                WorkspacePathService(self._account, workspace)
                if workspace.workspace_id else self._account
            )
            return SQLiteSessionReader(paths.get_chat_history_db())

    def sync_reader(self, workspace_id):
        workspace = self._resolve(workspace_id)
        reader = self._reader(workspace)
        factory = self

        class ScopedReader:
            def __getattr__(self, name):
                method = getattr(reader, name)

                def read(*args, **kwargs):
                    with factory._scope(workspace):
                        return method(*args, **kwargs)

                return read

        return ScopedReader()

    def reader(self, workspace_id):
        return AsyncSessionReader(self.sync_reader(workspace_id))

    def reset_scope(self, workspace_id):
        from .sqlite_store import _instances
        from .turn_runtime import _runtime_instances

        workspace = self._resolve(workspace_id)
        with self._scope(workspace):
            from deeptutor.services.workspace.context import WorkspacePathService

            from .scope import current_owner_id, store_scope

            owner = current_owner_id()
            paths = WorkspacePathService(self._account, workspace) if workspace.workspace_id else self._account
            db_path = paths.get_chat_history_db()
            stores = [(key, store) for key, store in _instances.items()
                      if store.db_path == db_path]
            scope_keys = {store_scope(store).cache_key for _, store in stores}
            runtimes = [(key, runtime) for key, runtime in _runtime_instances.items()
                        if key in scope_keys or (
                            getattr(runtime.store, "db_path", None) == db_path
                            and store_scope(runtime.store).owner_id == owner)]
            if any(runtime._executions for _, runtime in runtimes):
                raise RuntimeError("Cannot reset session scope with active executions")
            # Check existing storage even when no writer is cached.
            reader = self._reader(workspace)
            offset = 0
            while page := reader.list_sessions(limit=1000, offset=offset,
                                               include_deleted=True, include_imported=True):
                if any(reader.list_active_turns(row["id"]) for row in page):
                    raise RuntimeError("Cannot reset session scope with active turns")
                offset += len(page)
            for key, _ in stores:
                del _instances[key]
            for key, _ in runtimes:
                del _runtime_instances[key]
