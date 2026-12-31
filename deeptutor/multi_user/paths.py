# Modified by the Gradus project, 2026.
"""Path resolution for admin-local and per-user workspaces.

Everything lives under ``<runtime-home>/data`` so a deployment has exactly
one tree to mount and back up:

* ``data/user``           — the admin workspace (admin scope root is ``data/``)
* ``data/users/<uid>``    — one workspace per non-admin user
* ``data/system``         — deployment state: accounts, grants, audit, and the
  per-owner secrets of :func:`get_owner_secrets_dir`. Never mounted into the
  sandbox runner.

"""

from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
import logging
import os
from pathlib import Path
import stat
from typing import Iterator

from deeptutor.runtime.home import get_runtime_home
from deeptutor.services.path_service import PathService
from deeptutor.services.session.workspace_models import WorkspaceError

from .models import LOCAL_ADMIN_ID, CurrentUser, UserScope

logger = logging.getLogger(__name__)

PROJECT_ROOT = get_runtime_home()
ADMIN_WORKSPACE_ROOT = PROJECT_ROOT / "data"
USERS_ROOT = ADMIN_WORKSPACE_ROOT / "users"
SYSTEM_ROOT = ADMIN_WORKSPACE_ROOT / "system"
USER_SECRETS_DIRNAME = "user-secrets"

_path_services: dict[str, PathService] = {}


@dataclass(frozen=True, slots=True)
class WorkspaceScope:
    workspace_id: str
    account_root: Path
    content_root: Path
    archived: bool = False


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


def admin_scope() -> UserScope:
    return UserScope(kind="admin", user_id=LOCAL_ADMIN_ID, root=ADMIN_WORKSPACE_ROOT.resolve())


def scope_for_user(user_id: str, *, is_admin: bool) -> UserScope:
    if is_admin:
        return admin_scope()
    return UserScope(kind="user", user_id=user_id, root=(USERS_ROOT / user_id).resolve())


def ensure_scope_workspace(scope: UserScope) -> Path:
    """Create the workspace tree for *scope* at its own root.

    Resolving from ``scope.root`` (instead of recomputing ``USERS_ROOT /
    user_id``) keeps this correct for synthetic scopes whose root lives
    elsewhere.
    For regular users both paths are identical.
    """
    root = scope.root.resolve()
    PathService(workspace_root=root).ensure_all_directories()
    (root / "knowledge_bases").mkdir(parents=True, exist_ok=True)
    return root


def ensure_system_dirs() -> None:
    for child in ("auth", "audit", "indexes"):
        (SYSTEM_ROOT / child).mkdir(parents=True, exist_ok=True)
    # Per-owner secrets (see ``get_owner_secrets_dir``). Declared here, and its
    # mode set once at startup, so the per-request path only has to create the
    # one owner directory below it.
    secrets_root = SYSTEM_ROOT / USER_SECRETS_DIRNAME
    secrets_root.mkdir(parents=True, exist_ok=True)
    os.chmod(secrets_root, stat.S_IRWXU)


def get_path_service_for_scope(scope: UserScope) -> PathService:
    key = scope.cache_key
    service = _path_services.get(key)
    if service is None:
        service = PathService(workspace_root=scope.root)
        _path_services[key] = service
    return service


def get_admin_path_service() -> PathService:
    return get_path_service_for_scope(admin_scope())


def get_account_path_service() -> PathService:
    from deeptutor.access.account import get_current_user

    user = get_current_user()
    if user.scope.kind == "user":
        ensure_scope_workspace(user.scope)
    return get_path_service_for_scope(user.scope)


def get_current_path_service() -> PathService:
    from deeptutor.multi_user.paths import scoped_path_service

    return scoped_path_service(get_account_path_service())


def _resolve_owner() -> tuple[str, PathService]:
    """The owning account's id and its workspace, from one decision.

    Owner-keyed assets are addressed two ways — by directory (a workspace root)
    and by name (a secrets directory) — and the two must never disagree: keying
    a secret by one identity while writing it under another is exactly how one
    account's credentials end up in another's directory. So both come from here,
    and neither is recovered from the other afterwards (a path cannot be
    reversed back into an identity: symlinked roots resolve elsewhere, and a
    "give up and assume admin" fallback fails open onto the most privileged
    account there is).
    """
    from deeptutor.access.account import get_current_user

    user = get_current_user()
    from .models import LOCAL_ADMIN_ID

    # Keep the established shared owner key for verified administrators.
    # The context lookup above revalidates role and account existence.
    if user.is_admin:
        return LOCAL_ADMIN_ID, get_path_service_for_scope(user.scope)
    if user.scope.kind == "user":
        ensure_scope_workspace(user.scope)
        return user.id, get_path_service_for_scope(user.scope)
    return user.id, get_path_service_for_scope(user.scope)


def get_owner_path_service() -> PathService:
    """Resolve the path service of the account owning the current scope."""
    return _resolve_owner()[1]


def owner_secrets_dir(owner_id: str, *, system_root: Path | None = None) -> Path:
    """Secrets directory of a *named* owner, independent of the request scope.

    Needed because not every reader runs inside a request: an MCP connection
    task resolves its own server's credentials long after the turn that created
    it, and must address them by the owner it was opened for rather than by
    whoever happens to be current.
    """
    # SYSTEM_ROOT is read per call so a monkey-patched root (tests) is honored.
    secrets_root = (system_root if system_root is not None else SYSTEM_ROOT) / USER_SECRETS_DIRNAME
    from .models import LOCAL_ADMIN_ID

    if owner_id == LOCAL_ADMIN_ID:
        from deeptutor.access.account import get_current_user

        if not get_current_user().is_admin:
            from deeptutor.access import Unauthenticated

            raise Unauthenticated("Unknown or disabled account.")
        storage_owner = LOCAL_ADMIN_ID
    else:
        from deeptutor.access.account import resolve_user

        user = resolve_user(owner_id)
        storage_owner = LOCAL_ADMIN_ID if user.is_admin else user.id
    owner_dir = secrets_root / storage_owner
    owner_dir.mkdir(parents=True, exist_ok=True)
    # Re-asserted rather than assumed from ``ensure_system_dirs``: this is the
    # only guarantee that holds when a directory was created by something else
    # (an operator, a restore, a caller that skipped startup), and the cost of
    # being wrong is a world-readable refresh token.
    for path in (secrets_root, owner_dir):
        os.chmod(path, stat.S_IRWXU)
    return owner_dir.resolve()


def get_owner_secrets_dir(*, runtime_home: Path | None = None) -> Path:
    """Owner-private directory for secrets the sandbox must never see.

    ``data/system`` is the one branch of the tree the sandbox runner does not
    mount, so credentials that authorize a *person* — OAuth refresh tokens above
    all — belong here rather than inside a workspace subtree that every
    account's ``exec`` shares. The owner is resolved by :func:`_resolve_owner`,
    the same decision :func:`get_owner_path_service` uses, so each turn
    lands on the directory of the human who owns it.

    Laid out like a user root (``private/<asset>/``) so a store written against
    one can be pointed here without changing what it knows about its own files.
    An explicit ``runtime_home`` supports callers such as ``init --home`` that
    switch homes after this module's deployment paths have been initialized.
    """
    return owner_secrets_dir(
        current_owner_id(),
        system_root=runtime_home / "data" / "system" if runtime_home is not None else None,
    )


def current_owner_id() -> str:
    """Id of the account owning the current scope."""
    return _resolve_owner()[0]


@contextmanager
def user_context(user: CurrentUser) -> Iterator[None]:
    from deeptutor.access.account import reset_current_user, set_current_user
    from deeptutor.multi_user.paths import account_workspace_context

    token = set_current_user(user)
    try:
        with account_workspace_context(user.scope.root):
            yield
    finally:
        reset_current_user(token)
