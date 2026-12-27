# MIT-licensed project file (not derived from DeepTutor sources).
"""What a deleted account leaves on the disk.

Credentials go before the account does. Everything else stays for ``KEPT_FOR``, so that a mistake
can be undone, and is then removed. Whenever anything does not match, the data stays and the log
says why. The log and the errors name ids only: paths and library names may name a person.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Iterable, Sequence
from contextvars import Context
from datetime import datetime, timedelta, timezone
import json
import logging
import os
from pathlib import Path
import re
import shutil

from deeptutor.services.file_io import atomic_write_json, shared_path_lock
from deeptutor.services.path_service import PathService

from . import paths
from .models import LOCAL_ADMIN_ID

logger = logging.getLogger(__name__)

KEPT_FOR = timedelta(days=30)
CONFIRMED_AFTER = timedelta(hours=20)
CHECK_EVERY_SECONDS = 24 * 3600

_ID = re.compile(r"[A-Za-z0-9_-]+")

Cleaner = Callable[[str, Sequence[Path]], int]
"""Removes what another store holds of an account. It gets the id and the places the account's folders
had, and returns how many records went. Called again after a failure."""


class _Refused(Exception):
    """The data must stay; the text is safe to log."""


class DataBeingRemoved(ValueError):
    """An account cannot come back while its data is being removed."""


# --- the record of deletions; every caller holds the account store's lock -----------------------


def _record_file() -> Path:
    return paths.SYSTEM_ROOT / "auth" / "deleted_accounts.json"


def _read() -> dict[str, dict]:
    """Raises if the file is damaged: rewriting it would lose the dates of the others."""
    try:
        stored = json.loads(_record_file().read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    if not isinstance(stored, dict) or not all(isinstance(row, dict) for row in stored.values()):
        raise ValueError("The record of deleted accounts is damaged")
    return stored


def _write(stored: dict[str, dict]) -> None:
    atomic_write_json(_record_file(), stored, durable=True)


def remember(user_id: str) -> None:
    """Note that the account is deleted now. Call it in the same step that removes the account."""
    stored = _read()
    stored[user_id] = {"deleted_at": datetime.now(timezone.utc).isoformat()}
    _write(stored)


def require_restorable(user_id: str) -> None:
    if _read().get(user_id, {}).get("removing"):
        raise DataBeingRemoved("The data of this account is already being removed")


# --- credentials --------------------------------------------------------------------------------


def remove_credentials(user_id: str) -> None:
    """Remove every credential of the account; safe to repeat."""
    from deeptutor.services.mcp.user_config import USER_MCP_DIRNAME

    from .application_sessions import forget_id_tokens
    from .device_credentials import delete_device_credentials_for_user

    forget_id_tokens(user_id)
    delete_device_credentials_for_user(user_id)
    # Administrators share the storage of LOCAL_ADMIN_ID, which outlives each of them.
    if user_id in {"", LOCAL_ADMIN_ID}:
        return
    if not _ID.fullmatch(user_id):
        raise _Refused("the id does not name one folder")
    secrets = paths.SYSTEM_ROOT / paths.USER_SECRETS_DIRNAME / user_id
    if secrets.is_symlink():
        secrets.unlink()
    elif secrets.exists():
        shutil.rmtree(secrets)
    for name in (f"{user_id}.json", f"{user_id}.json.tmp"):
        (paths.SYSTEM_ROOT / USER_MCP_DIRNAME / name).unlink(missing_ok=True)
    _remove_library_keys(user_id)


def _remove_library_keys(user_id: str) -> None:
    """Keys to services outside, kept in the list of connected libraries."""
    from deeptutor.services.workspace.knowledge import library_roots

    everyone = paths.USERS_ROOT.resolve()
    home = everyone / user_id
    if not home.is_dir() or home.is_symlink():
        return
    for root in library_roots(PathService(workspace_root=home), user_id).values():
        config = root / "kb_config.json"
        if not config.is_file():
            continue
        place = config.resolve()
        # A link anywhere on the way may lead to the keys of somebody else: another account, the
        # administrators, a folder somebody chose. Only what still lies in the home is surely ours.
        foreign = not place.is_relative_to(home) and (
            place != config or place.is_relative_to(everyone)
        )
        if config.is_symlink() or foreign:
            logger.warning(
                "Library keys behind a link or in a foreign folder left alone user_id=%s", user_id
            )
            continue
        with shared_path_lock(config):
            stored = json.loads(config.read_text(encoding="utf-8"))
            keyed = [e for e in _entries(stored).values() if isinstance(e, dict) and "api_key" in e]
            for entry in keyed:
                del entry["api_key"]
            if keyed:
                atomic_write_json(config, stored, durable=True)


def _entries(stored: object) -> dict:
    entries = stored.get("knowledge_bases") if isinstance(stored, dict) else None
    if not isinstance(entries, dict):
        raise ValueError("The list of libraries is damaged")
    return entries


# --- everything else, once the time is up --------------------------------------------------------


def remove_expired(cleaners: Iterable[Cleaner] = (), *, now: datetime | None = None) -> None:
    """Remove the data of every account whose time has been up since an earlier check.

    An account deleted before deletions were recorded has no date and is left alone.
    """
    from .identity import _users_write

    now = now or datetime.now(timezone.utc)
    cleaners = tuple(cleaners)
    try:
        with _users_write():
            recorded = list(_read())
    except Exception as exc:
        logger.error("Data of deleted accounts was not checked: %s", type(exc).__name__)
        return
    for user_id in recorded:
        try:
            _remove_if_expired(user_id, cleaners, now)
        except Exception as exc:
            reason = str(exc) if isinstance(exc, _Refused) else type(exc).__name__
            logger.warning("Data of deleted account kept user_id=%s reason=%s", user_id, reason)


def _still_deleted(user_id: str) -> bool:
    from .identity import load_users

    users = load_users()
    if not users:
        # There is always an administrator, so the store itself is missing.
        raise _Refused("there is no account at all")
    return all(record["id"] != user_id for record in users.values())


def _remove_if_expired(user_id: str, cleaners: Sequence[Cleaner], now: datetime) -> None:
    from .identity import _users_write

    with _users_write():
        stored = _read()
        if not _still_deleted(user_id):
            del stored[user_id]
            _write(stored)
            logger.info("Deleted account is back, its data stays user_id=%s", user_id)
            return
        try:
            due = _confirmed_due(stored, user_id, now)
        finally:
            # A turn that was still running may have saved a renewed credential meanwhile.
            remove_credentials(user_id)
    if not due:
        return
    if user_id == LOCAL_ADMIN_ID or not _ID.fullmatch(user_id):
        raise _Refused("the id does not name one folder")

    row = stored[user_id]
    places = _own_places(user_id)
    folders = [folder for folder in places if _is_there(folder)]
    kept, lists = _shared_libraries(user_id, folders)
    with _users_write():
        stored = _read()
        # The account may have come back while Casdoor was asked. From here on it cannot.
        if not _still_deleted(user_id) or stored.get(user_id) != row:
            raise _Refused("the account changed meanwhile")
        stored[user_id]["removing"] = True
        _write(stored)

    files = sum(_remove(folder, kept) for folder in folders)
    for config, names in lists.items():
        _shorten_list(config, names)
    records = sum(clean(user_id, places) for clean in cleaners)
    logger.info(
        "Data of deleted account removed user_id=%s files=%d records=%d shared_libraries_kept=%d",
        user_id,
        files,
        records,
        sum(map(len, lists.values())),
    )
    if not kept:
        with _users_write():
            stored = _read()
            stored.pop(user_id, None)
            _write(stored)


def _confirmed_due(stored: dict[str, dict], user_id: str, now: datetime) -> bool:
    """Whether the time is up and already was at a check ``CONFIRMED_AFTER`` ago.

    A clock that is ahead for a while then costs nobody their data. The time between the checks
    counts, not their number: every start of the application checks at once.
    """
    row = stored[user_id]
    if row.get("removing"):
        return True
    since = None
    try:
        if _expired(row, now):
            since = _due_since(row, now)
    finally:
        if since != row.get("due_since"):
            row.pop("due_since", None)
            if since is not None:
                row["due_since"] = since
            _write(stored)
    return since is not None and now - datetime.fromisoformat(since) >= CONFIRMED_AFTER


def _due_since(row: dict, now: datetime) -> str | None:
    """The mark of the first check that found the time up; None if it cannot be right."""
    if row.get("due_since") is None:
        return now.isoformat()
    try:
        return row["due_since"] if datetime.fromisoformat(row["due_since"]) <= now else None
    except (TypeError, ValueError):
        return None


def _expired(row: dict, now: datetime) -> bool:
    try:
        deleted_at = datetime.fromisoformat(row["deleted_at"])
    except (KeyError, TypeError, ValueError):
        raise _Refused("the date of the deletion is unreadable") from None
    if deleted_at.tzinfo is None:
        raise _Refused("the date of the deletion has no time zone")
    if deleted_at > now:
        raise _Refused("the clock is behind the deletion")
    return now - deleted_at >= KEPT_FOR


def _own_places(user_id: str) -> list[Path]:
    """Where only this account's data lies, the folder with its register last."""
    from deeptutor.services.workspace.ownership import account_folders

    home = paths.USERS_ROOT.resolve() / user_id
    _is_there(home)
    shared, elsewhere = account_folders(home, user_id)
    if elsewhere:
        # With the register gone, another account could claim the folder and read it.
        raise _Refused("it has a workspace in a folder outside its own")
    return [*shared, home]


def _is_there(folder: Path) -> bool:
    """Whether there is a folder at this place; refuses anything that leads elsewhere."""
    if not os.path.lexists(folder):
        return False
    if folder.resolve() != folder or not folder.is_dir():
        raise _Refused("its folder is a link or not a folder")
    # A file system that ignores case would hand over the folder of another id.
    if folder.name not in os.listdir(folder.parent):
        raise _Refused("its folder has another name")
    return True


def _shared_libraries(
    user_id: str, folders: Sequence[Path]
) -> tuple[frozenset[Path], dict[Path, set[str]]]:
    """What must stay because others may use it: paths, and library names by list of libraries."""
    from deeptutor.access.library import libraries_shared_by
    from deeptutor.services.workspace.knowledge import library_roots, parse_kb_id

    shared = libraries_shared_by(user_id)
    kept: set[Path] = set()
    lists: dict[Path, set[str]] = {}
    if not shared:
        return frozenset(), lists
    account = PathService(workspace_root=paths.USERS_ROOT.resolve() / user_id)
    roots = library_roots(account, user_id)
    for reference in shared:
        workspace_id, name = parse_kb_id(reference) or ("", "")
        root = roots.get(workspace_id)
        if root is None or name in {"", ".", ".."} or Path(name).name != name:
            raise _Refused("a library shared with others cannot be located")
        root = root.resolve()
        library, config = root / name, root / "kb_config.json"
        entries = _entries(json.loads(config.read_text("utf-8"))) if config.exists() else {}
        entry = entries.get(name)
        if entry is None and not os.path.lexists(library):
            continue  # The permission outlived the library.
        if (
            library.is_symlink()
            or not library.is_dir()
            or (isinstance(entry, dict) and entry.get("path", name) != name)
            or not any(library.is_relative_to(folder) for folder in folders)
        ):
            raise _Refused("a library shared with others is not an ordinary folder of its own")
        kept |= {library, config}
        lists.setdefault(config, set()).add(name)
        if workspace_id:
            # The next check finds the workspace through it.
            catalog = account.get_runtime_state_dir() / "workspaces.sqlite3"
            kept |= {catalog.with_name(catalog.name + end) for end in ("", "-wal", "-shm")}
    return frozenset(kept), lists


def _remove(path: Path, kept: frozenset[Path]) -> int:
    """Remove a tree except what is kept, never following a link; the number of files gone."""
    if path in kept:
        return 0
    if path.is_symlink() or not path.is_dir():
        path.unlink(missing_ok=True)
        return 1
    if any(stays.is_relative_to(path) for stays in kept):
        return sum(_remove(child, kept) for child in list(path.iterdir()))
    files = sum(len(names) for _, _, names in os.walk(path))
    shutil.rmtree(path)
    return files


def _shorten_list(config: Path, names: set[str]) -> None:
    if not config.exists():
        return
    stored = json.loads(config.read_text(encoding="utf-8"))
    entries = _entries(stored)
    if entries.keys() - names:
        stored["knowledge_bases"] = {name: entries[name] for name in entries if name in names}
        atomic_write_json(config, stored, durable=True)


class DeletedAccountCleanup:
    """Checks when the process takes over the background work, then once a day."""

    def __init__(self, cleaners: Iterable[Cleaner] = ()) -> None:
        self._cleaners = tuple(cleaners)
        self._task: asyncio.Task[None] | None = None

    async def start(self) -> None:
        if self._task is None:
            # Without the account or workspace of whoever started it.
            self._task = asyncio.create_task(
                self._run(), name="deleted-account-cleanup", context=Context()
            )

    async def stop(self) -> None:
        task, self._task = self._task, None
        if task is not None:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    async def _run(self) -> None:
        while True:
            await asyncio.to_thread(remove_expired, self._cleaners)
            await asyncio.sleep(CHECK_EVERY_SECONDS)
