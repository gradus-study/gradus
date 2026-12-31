"""Account-bound selection of existing backend readers, without opening stores."""

from __future__ import annotations

from contextlib import contextmanager
from pathlib import Path

from deeptutor.multi_user.paths import WorkspaceScope

from .port_adapters import AsyncSessionReader
from .sqlite_reader import SQLiteSessionReader


class AccountSessionReaderFactory:
    """Capture account authorization; workspace IDs still resolve through its catalog."""

    def __init__(self, account=None, *, source_verification=False):
        from deeptutor.access.account import capture_user_context
        from deeptutor.multi_user.paths import get_account_path_service

        self._user_context = capture_user_context()
        self._account = account or get_account_path_service()
        self._injected_account = account is not None
        self._source_verification = source_verification

    @contextmanager
    def _scope(self, workspace):
        from deeptutor.multi_user.paths import workspace_context

        with self._user_context(), workspace_context(workspace):
            yield

    def _resolve(self, workspace_id):
        from deeptutor.multi_user.paths import resolve_workspace_scope

        if workspace_id:
            from deeptutor.services.session.workspace_models import WorkspaceError

            raise WorkspaceError("Explicit content workspaces are no longer supported.")
        if self._injected_account:
            root = getattr(self._account, "workspace_root", Path("."))
            return WorkspaceScope("", root, root)
        with self._user_context():
            return resolve_workspace_scope(workspace_id)

    def _reader(self, workspace):
        from deeptutor.multi_user.paths import WorkspacePathService

        with self._scope(workspace):
            paths = (
                WorkspacePathService(self._account, workspace)
                if workspace.workspace_id
                else self._account
            )
            return SQLiteSessionReader(
                paths.get_chat_history_db(), source_verification=self._source_verification
            )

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
