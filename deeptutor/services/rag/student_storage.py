# MIT-licensed project file (not derived from DeepTutor sources).
"""Where every student's data lies, found without opening an account or changing anything.

Entering an account creates its missing directories and skips what it cannot read. A cleanup that
deletes what it does not find, and a preview that must change nothing, use this module instead.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import closing
from dataclasses import dataclass
import json
import os
from pathlib import Path
import sqlite3
import stat

from deeptutor.services.path_service import PathService


class StorageUnreadable(OSError):
    """Something is there but cannot be read, so nothing may be concluded from it."""


@dataclass(frozen=True, slots=True)
class AccountStorage:
    owner_id: str
    paths: PathService


def is_directory(path: Path) -> bool:
    """False only if there is nothing at ``path``; raises OSError when that is not certain."""
    try:
        return stat.S_ISDIR(os.stat(path).st_mode)
    except FileNotFoundError:
        if path.is_symlink():
            raise StorageUnreadable("A link leads nowhere") from None
        return False


def account_storages() -> list[AccountStorage]:
    """The administrators' shared storage and every student's that exists on the disk.

    The list of accounts is not consulted. Deleting an account leaves its directory, which looks
    the same as an account missing from a damaged list, so both are included.
    """
    from deeptutor.multi_user import paths
    from deeptutor.multi_user.paths import admin_scope, scope_for_user

    scopes = [admin_scope()]
    try:
        if is_directory(paths.USERS_ROOT):
            for name in sorted(os.listdir(paths.USERS_ROOT)):
                if not name.startswith(".") and is_directory(paths.USERS_ROOT / name):
                    scopes.append(scope_for_user(name, is_admin=False))
    except OSError as exc:
        raise StorageUnreadable("The directory of all accounts cannot be read") from exc
    return [
        AccountStorage(scope.user_id, PathService(workspace_root=scope.root)) for scope in scopes
    ]


def workspace_storages(account: AccountStorage) -> Iterator[tuple[str, PathService]]:
    """The account's default storage; registered folders are no longer data scopes."""
    yield "", account.paths


def cleanup_workspace_storages(account: AccountStorage) -> Iterator[tuple[str, PathService]]:
    """Read-only storage enumeration for cleanup of pre-retirement data.

    Normal product access has one account scope.  Cleanup still has to inspect
    registered folders left by an older deployment before deciding that an OCR
    result is unused; otherwise a result referenced only there could be deleted.
    """
    yield "", account.paths
    from deeptutor.services.workspace import WorkspaceError
    from deeptutor.services.workspace.context import WorkspacePathService, WorkspaceScope

    catalog = account.paths.get_runtime_state_dir() / "workspaces.sqlite3"
    who = f"account {account.owner_id}"
    try:
        if not is_directory(catalog.parent) or not catalog.exists():
            return
        with closing(sqlite3.connect(f"{catalog.as_uri()}?mode=ro", uri=True)) as db:
            rows = [json.loads(row[0]) for row in db.execute("SELECT payload FROM workspaces")]
    except (OSError, sqlite3.Error, ValueError) as exc:
        raise StorageUnreadable(f"The list of workspaces of {who} cannot be read") from exc
    for row in rows:
        if row.get("owner_id") != account.owner_id or row.get("kind") != "workspace":
            continue
        workspace_id = row.get("workspace_id")
        root_value = row.get("path")
        if not isinstance(workspace_id, str) or not isinstance(root_value, str):
            raise StorageUnreadable(f"The list of workspaces of {who} is invalid")
        which = f"workspace {workspace_id} of {who}"
        try:
            root = Path(root_value).expanduser().resolve()
            if not is_directory(root):
                raise StorageUnreadable(f"The folder of {which} is missing")
            scope = WorkspaceScope(workspace_id, account.paths.workspace_root, root)
            yield workspace_id, WorkspacePathService(account.paths, scope)
        except WorkspaceError as exc:
            raise StorageUnreadable(f"The folder of {which} cannot be used") from exc
        except StorageUnreadable:
            raise
        except OSError as exc:
            raise StorageUnreadable(f"The folder of {which} cannot be read") from exc


def cleanup_library_directories() -> dict[Path, str]:
    """Every library, including references from pre-retirement workspaces."""
    found = {}
    for account in account_storages():
        for workspace_id, paths in cleanup_workspace_storages(account):
            place = f"account {account.owner_id}"
            if workspace_id:
                place = f"workspace {workspace_id} of {place}"
            root = paths.get_knowledge_bases_root()
            try:
                if not is_directory(root):
                    continue
                for name in sorted(os.listdir(root)):
                    if not name.startswith((".", "__")) and is_directory(root / name):
                        found[root / name] = place
            except OSError as exc:
                raise StorageUnreadable(f"The libraries of {place} cannot be read") from exc
    return found


def library_directories() -> dict[Path, str]:
    """Every library of every account, with words for whose it is.

    Raises OSError if any place for libraries is unreadable.
    """
    found = {}
    for account in account_storages():
        for workspace_id, paths in workspace_storages(account):
            place = f"account {account.owner_id}"
            if workspace_id:
                place = f"workspace {workspace_id} of {place}"
            root = paths.get_knowledge_bases_root()
            try:
                if not is_directory(root):
                    continue  # No library was ever created there.
                for name in sorted(os.listdir(root)):
                    if not name.startswith((".", "__")) and is_directory(root / name):
                        found[root / name] = place
            except OSError as exc:
                raise StorageUnreadable(f"The libraries of {place} cannot be read") from exc
    return found
