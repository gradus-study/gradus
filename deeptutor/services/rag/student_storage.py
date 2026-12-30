# MIT-licensed project file (not derived from DeepTutor sources).
"""Where every student's data lies, found without opening an account or changing anything.

Entering an account creates its missing directories and skips what it cannot read. A cleanup that
deletes what it does not find, and a preview that must change nothing, use this module instead.
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass
import os
from pathlib import Path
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
    """Read-only enumeration of the account's default storage."""
    yield "", account.paths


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
