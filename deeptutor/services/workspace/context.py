# Modified by the Gradus project, 2026.
"""Default account content scope, preserving the existing data paths."""

from __future__ import annotations

from contextlib import closing, contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
import json
from pathlib import Path
import sqlite3
from typing import Iterator

from deeptutor.services.path_service import PathService
from deeptutor.services.workspace.models import WorkspaceError


@dataclass(frozen=True, slots=True)
class WorkspaceScope:
    workspace_id: str
    account_root: Path
    content_root: Path
    archived: bool = False


def shared_admin_workspace_scopes() -> tuple[WorkspaceScope, ...]:
    """Offline migration scopes for the shared admin storage owner; no account is inferred."""
    from deeptutor.multi_user.models import LOCAL_ADMIN_ID
    from deeptutor.multi_user.paths import get_admin_path_service

    paths = get_admin_path_service()
    scopes = [WorkspaceScope("", paths.workspace_root, paths.get_workspace_dir())]
    catalog = paths.get_runtime_state_dir() / "workspaces.sqlite3"
    if not catalog.exists():
        return tuple(scopes)
    with closing(sqlite3.connect(f"{catalog.as_uri()}?mode=ro", uri=True)) as conn:
        rows = [json.loads(row[0]) for row in conn.execute(
            "SELECT payload FROM workspaces ORDER BY rowid"
        )]
    for row in rows:
        if row.get("owner_id") != LOCAL_ADMIN_ID or row.get("kind") != "workspace":
            continue
        root = Path(row["path"]).expanduser().resolve()
        if not root.is_dir():
            raise WorkspaceError(f"Workspace {row['workspace_id']!r} is unavailable")
        scopes.append(WorkspaceScope(row["workspace_id"], paths.workspace_root, root,
                                     bool(row.get("archived"))))
    return tuple(scopes)


_scope: ContextVar[WorkspaceScope | None] = ContextVar("content_workspace_scope", default=None)


def get_workspace_scope() -> WorkspaceScope | None:
    return _scope.get()


@contextmanager
def account_workspace_context(account_root: Path):
    """Changing authenticated users drops an inherited content scope."""
    current = _scope.get()
    token = _scope.set(None) if current and current.account_root != account_root.resolve() else None
    try:
        yield
    finally:
        if token is not None:
            _scope.reset(token)


def current_workspace_id() -> str:
    scope = _scope.get()
    return scope.workspace_id if scope else ""


def workspace_url(url: str) -> str:
    """Return a local resource URL without retired workspace selectors."""
    from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

    parts = urlsplit(url)
    if parts.scheme or parts.netloc:
        return url
    query = [
        (key, value)
        for key, value in parse_qsl(parts.query, keep_blank_values=True)
        if key not in {"dt_workspace", "workspace"}
    ]
    return urlunsplit(parts._replace(query=urlencode(query)))


def resolve_workspace_scope(workspace_id: str | None = None) -> WorkspaceScope:
    from deeptutor.multi_user.paths import get_account_path_service

    base = get_account_path_service()
    workspace_id = str(workspace_id or "").strip()
    if workspace_id:
        raise WorkspaceError("Explicit content workspaces are no longer supported.")
    return WorkspaceScope("", base.workspace_root, base.get_workspace_dir())


def install_workspace_scope(workspace_id: str | None = None) -> WorkspaceScope:
    scope = resolve_workspace_scope(workspace_id)
    _scope.set(scope)
    return scope


@contextmanager
def workspace_context(workspace_id: str | WorkspaceScope | None = None) -> Iterator[WorkspaceScope]:
    if isinstance(workspace_id, WorkspaceScope):
        if workspace_id.workspace_id:
            raise WorkspaceError("Explicit content workspaces are no longer supported.")
        scope = workspace_id
    else:
        scope = resolve_workspace_scope(workspace_id)
    token = _scope.set(scope)
    try:
        yield scope
    finally:
        _scope.reset(token)


class WorkspacePathService(PathService):
    """Data paths are workspace-local; credentials and catalog stay global."""

    def __init__(self, account: PathService, scope: WorkspaceScope):
        private_root = scope.content_root / ".deeptutor" / "data"
        # Refuse redirected private stores before PathService resolves them.
        for candidate in (
            scope.content_root / ".deeptutor",
            private_root,
            private_root / "user",
            private_root / "user" / "workspace",
        ):
            if candidate.is_symlink():
                raise WorkspaceError("Workspace data directories cannot be symbolic links.")
        super().__init__(private_root)
        self.account = account
        self.scope = scope

    @property
    def project_root(self) -> Path:
        return self.account.project_root

    def get_settings_dir(self) -> Path:
        return self.account.get_settings_dir()

    def get_runtime_state_dir(self) -> Path:
        # Coordination/configuration state is account-owned. Individual
        # feature stores and session DBs use the private workspace data tree.
        return self.account.get_runtime_state_dir()

def scoped_path_service(account: PathService) -> PathService:
    scope = _scope.get()
    if scope is None or not scope.workspace_id:
        return account
    if account.workspace_root != scope.account_root:
        # Nested explicit user contexts must not inherit the parent's data
        # scope. Never silently route a mismatched identity to another root.
        raise WorkspaceError("The workspace belongs to a different account context.")
    raise WorkspaceError("Explicit content workspaces are no longer supported.")
