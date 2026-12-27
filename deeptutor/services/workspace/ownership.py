# MIT-licensed project file (not derived from DeepTutor sources).
"""Keep an ordinary account's workspaces and links out of folders of someone else.

The allowed roots are shared by every account, so lying inside them does not
say whose folder it is. The rule: a folder, with everything below it, belongs
to the account that registered it first. Two registrations take less.

* A common folder belongs to nobody. That is a root the operator opened, any
  folder above one, and the deployment's shared workspace, present or former.
  An ordinary account can no longer register an opened root. An old record of
  one takes only what a workspace keeps in it (``outputs``, ``skills`` and
  ``.deeptutor``), and stops working once someone else registers below it.
* An administrators' registration stops new registrations and links below it,
  but closes no folder a student has already registered or linked there.

A folder below the shared workspace is not private. Everyone who uses the
shared workspace can read all of it, except its internal folders, so
registering a folder there only keeps others from registering it too.

Whatever the registrations say, the server's own data stays closed.
Administrators may choose any folder and are never checked here.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import closing, contextmanager
from functools import cached_property, lru_cache
import json
import logging
import os
from pathlib import Path
import sqlite3
import time
from typing import Any, NamedTuple
import uuid

from deeptutor.access.account import get_current_user, get_current_user_or_none
from deeptutor.services.path_service import PathService

logger = logging.getLogger(__name__)

# One text for a taken folder and for a missing one, so a refusal tells neither
# whose folder it is nor whether it exists.
FOLDER_REFUSED = (
    "This folder cannot be used as a workspace. Choose another folder or contact an administrator."
)
# For the account that registered the folder itself, so it reveals nothing.
OLD_ROOT_CLOSED = (
    "This folder is open to every account and can no longer be used as a workspace. "
    "Your earlier files are still there; ask an administrator to retrieve them."
)
_INTERNAL_DIR = ".deeptutor"
# What a workspace writes into its folder, whatever else lies there.
_WORKSPACE_DIRS = ("outputs", "skills", _INTERNAL_DIR)

# Signing in checks the workspace of every request on the event loop, and with
# many accounts reading all registries takes too long for that. A new
# registration never reads through this, so a few seconds only delay when an
# old overlapping record notices a newer one.
_SNAPSHOT_SECONDS = 5.0

_Stamp = tuple[int, int, int] | None


class _Claim(NamedTuple):
    path: Path
    created_at: str
    admin: bool = False
    # Internal data of a common folder, as opposed to a folder of the account.
    internal: bool = False


# The scope root and the ID of an account.
_Account = tuple[Path, str]


class _Registry(NamedTuple):
    claims: tuple[_Claim, ...] = ()
    # Folders that were the deployment's shared workspace when this account started.
    shared: tuple[Path, ...] = ()


_last_read: dict[Path, _Registry] = {}
_snapshots: dict[Path, tuple[float, dict[Path, _Registry | None]]] = {}


def _stamp(path: Path) -> _Stamp:
    try:
        stat = path.stat()
    except FileNotFoundError:
        return None
    return stat.st_ino, stat.st_mtime_ns, stat.st_size


def shared_content_root(shared: Path, owner_id: str) -> Path:
    """Where one account's own content lies inside the deployment's shared folder."""
    owner = uuid.uuid5(uuid.NAMESPACE_URL, owner_id).hex
    return shared / "outputs" / _INTERNAL_DIR / "chat" / owner


def _shared_folder(row: dict[str, Any], original: str) -> Path | None:
    """The shared folder a built-in workspace was first created in, if any.

    The server alone chooses that first location, so an account cannot declare
    a folder shared. A marker inside the folder could be forged.
    """
    if row.get("kind") not in {"system", "general"}:
        return None
    path = Path(original)
    # <shared>/outputs/.deeptutor/chat/<owner>/workspaces/<id>
    if len(path.parents) < 6:
        return None
    shared = path.parents[5]
    content = shared_content_root(shared, str(row.get("owner_id") or ""))
    return shared if path.parent == content / "workspaces" else None


def _finish_interrupted_write(catalog: Path) -> bool:
    """Let SQLite roll back a write that a stopped process left half done.

    A read-only connection may not do that, so it fails until the account opens
    its registry itself. SQLite locks the file and leaves a writer that is still
    running alone. A file that is no database is not opened for writing.
    """
    with catalog.open("rb") as handle:
        if handle.read(16) != b"SQLite format 3\0":
            return False
    with closing(sqlite3.connect(f"{catalog.as_uri()}?mode=rw", uri=True, timeout=5)) as conn:
        conn.execute("SELECT name FROM sqlite_master").fetchall()
    return True


def _read_registry(catalog: Path, settings: Path) -> _Registry:
    try:
        return _parse_registry(catalog, settings)
    except sqlite3.OperationalError as exc:
        # The low byte is the kind of error: here, the reader would have to write.
        if exc.sqlite_errorcode & 0xFF != sqlite3.SQLITE_READONLY:
            raise
        if not _finish_interrupted_write(catalog):
            raise
    return _parse_registry(catalog, settings)


def _parse_registry(catalog: Path, settings: Path) -> _Registry:
    """Every folder one account registered, with the time it did so."""
    claims: list[tuple[str, str]] = []
    shared: list[Path] = []
    if catalog.exists():
        with closing(sqlite3.connect(f"{catalog.as_uri()}?mode=ro", uri=True, timeout=30)) as conn:
            tables = {name for (name,) in conn.execute("SELECT name FROM sqlite_master")}
            if "workspaces" in tables:
                for (payload,) in conn.execute("SELECT payload FROM workspaces"):
                    row = json.loads(payload)
                    # A move copies the files, so the old folder still holds them.
                    paths = [*row.get("previous_paths", []), row["path"]]
                    claims += [(path, str(row.get("created_at") or "")) for path in paths]
                    if folder := _shared_folder(row, paths[0]):
                        shared.append(folder)
            if "metadata" in tables:
                for (value,) in conn.execute("SELECT value FROM metadata WHERE key = 'root'"):
                    # It carries no time. Sorting last, it stops a new registration
                    # but takes no folder away from an earlier one.
                    claims.append((json.loads(value), "~"))
    if settings.exists():
        # Folders chosen before the catalog existed are recorded only here.
        for row in json.loads(settings.read_text(encoding="utf-8")).get("bindings") or []:
            if row.get("path"):
                claims.append((row["path"], str(row.get("created_at") or "")))
    return _Registry(
        tuple(_Claim(Path(path).expanduser(), created_at) for path, created_at in claims),
        tuple(dict.fromkeys(shared)),
    )


@lru_cache(maxsize=1024)
def _cached_registry(
    catalog: Path, settings: Path, _catalog_stamp: _Stamp, _settings_stamp: _Stamp
) -> _Registry:
    return _read_registry(catalog, settings)


@lru_cache(maxsize=1024)
def _registry_files(account_root: Path) -> tuple[Path, Path]:
    paths = PathService(workspace_root=account_root)
    return (
        paths.get_runtime_state_dir() / "workspaces.sqlite3",
        paths.get_settings_file("content_workspace"),
    )


def _account_registry(account_root: Path, account_id: str, *, fresh: bool) -> _Registry | None:
    """Read one account's registrations; ``None`` when they are not known.

    When they cannot be read, the last ones that could still decide which old
    records stay open. A new registration needs the current ones.
    """
    catalog, settings = _registry_files(account_root)
    try:
        if fresh:
            registry = _read_registry(catalog, settings)
        else:
            registry = _cached_registry(catalog, settings, _stamp(catalog), _stamp(settings))
    except (sqlite3.Error, OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        # The error's own text can quote the path, which may hold a name.
        logger.warning(
            "The workspace registrations of account %s could not be read: %s",
            account_id,
            type(exc).__name__,
        )
        return None if fresh else _last_read.get(account_root)
    _last_read[account_root] = registry
    return registry


def _all_registries(*, fresh: bool) -> dict[Path, _Registry | None]:
    """The registrations of the administrators and of every account."""
    from deeptutor.multi_user import paths

    users_root = paths.USERS_ROOT.resolve()
    saved = _snapshots.get(users_root)
    if not fresh and saved is not None and time.monotonic() - saved[0] < _SNAPSHOT_SECONDS:
        return saved[1]
    admin_root = paths.ADMIN_WORKSPACE_ROOT.resolve()
    registries = {admin_root: _account_registry(admin_root, "administrators", fresh=fresh)}
    if users_root.is_dir():
        for entry in users_root.iterdir():
            if entry.is_dir():
                registries[entry.resolve()] = _account_registry(entry, entry.name, fresh=fresh)
    if not fresh:
        _snapshots[users_root] = (time.monotonic(), registries)
    return registries


def acting_account() -> _Account | None:
    user = get_current_user_or_none()
    return None if user is None else (user.scope.root.resolve(), user.scope.user_id)


def _named_below(path: Path, folder: Path) -> bool:
    """``path.is_relative_to(folder)``, many times faster: it runs once per registration."""
    return path == folder or str(path).startswith(str(folder).rstrip(os.sep) + os.sep)


class ForeignFolders:
    """The folders an ordinary account must stay out of.

    ``fresh`` is for deciding a new registration: it bypasses the caches. When a
    registry is unreadable, only the account's own directories stay open.
    ``opened`` are further roots the operator opened, which an administrators'
    registration does not close. ``recorded_link`` is for a link that exists: a
    registration of administrators closes no more than their internal data.
    """

    def __init__(
        self,
        service: Any,
        account: _Account | None,
        *,
        fresh: bool = False,
        opened: tuple[Path, ...] = (),
        recorded_link: bool = False,
    ) -> None:
        from deeptutor.multi_user import paths

        self._fresh = fresh
        self._opened = opened
        self._recorded_link = recorded_link
        self._identities: dict[Path, tuple[int, int] | None] = {}
        self._lines: dict[Path, set[tuple[int, int] | None]] = {}
        self._account = account
        self._deployment = service._deployment_root()
        self._operator_roots = service._operator_roots()
        self._admin_root = paths.ADMIN_WORKSPACE_ROOT.resolve()
        self._registries = _all_registries(fresh=fresh)
        # Some account's folders are unknown, so no folder can be shown to be free.
        self._unknown = any(registry is None for registry in self._registries.values())
        shared = [folder for known in self._registries.values() if known for folder in known.shared]
        if self._deployment is not None:
            shared.append(self._deployment)
        self._shared = tuple(dict.fromkeys(shared))
        self._common = tuple(dict.fromkeys((*self._operator_roots, *self._shared)))
        self._areas = [paths.USERS_ROOT.resolve(), paths.SYSTEM_ROOT.resolve()]
        self._own = [] if account is None else [account[0]]
        for folder in self._shared:
            # The folder itself is shared by every account on purpose, but each
            # account's own workspaces lie below its internal folders.
            self._areas += [folder / _INTERNAL_DIR, folder / "outputs" / _INTERNAL_DIR]
            if account is not None:
                self._own.append(shared_content_root(folder, account[1]))

    def _identity(self, path: Path) -> tuple[int, int] | None:
        # The picker compares every entry of a folder with the same few parents.
        if path not in self._identities:
            try:
                stat = path.stat()
                self._identities[path] = (stat.st_dev, stat.st_ino)
            except (OSError, ValueError):
                self._identities[path] = None
        return self._identities[path]

    def _within(self, path: Path, folder: Path) -> bool:
        """Whether ``path`` is ``folder`` or lies in it.

        Names alone miss a folder reached through a second mount or, where the
        filesystem ignores case, through another spelling. The device and inode do not.
        """
        if _named_below(path, folder):
            return True
        target = self._identity(folder)
        return target is not None and target in self._line(path)

    def _line(self, path: Path) -> set[tuple[int, int] | None]:
        """The identities of a folder and everything above it."""
        if path not in self._lines:
            self._lines[path] = {self._identity(parent) for parent in (path, *path.parents)}
        return self._lines[path]

    def _same(self, path: Path, folder: Path) -> bool:
        return self._within(path, folder) and self._within(folder, path)

    def is_common(self, path: Path) -> bool:
        """Whether a folder is, or contains, one that is open to every account."""
        return any(self._within(folder, path) for folder in self._common)

    @cached_property
    def _own_claims(self) -> tuple[_Claim, ...]:
        # Read past the snapshot, which may not hold what this account just registered.
        if self._account is None:
            return ()
        registry = _account_registry(*self._account, fresh=self._fresh)
        return registry.claims if registry else ()

    @cached_property
    def _claims(self) -> tuple[_Claim, ...]:
        claims = []
        for root, registry in self._registries.items():
            if registry is None or (self._account is not None and root == self._account[0]):
                continue
            admin = root == self._admin_root
            for claim in registry.claims:
                path = claim.path
                # Most lie in the account's own directory, a closed area already.
                if any(_named_below(path, area) for area in self._areas):
                    continue
                if any(self._same(path, folder) for folder in self._shared):
                    # Its internal folders are closed areas already.
                    continue
                taken: tuple[str, ...] = ()
                if admin and self._recorded_link:
                    taken = (_INTERNAL_DIR,)
                elif self.is_common(path) or (
                    admin and any(self._within(folder, path) for folder in self._opened)
                ):
                    taken = _WORKSPACE_DIRS
                if taken:
                    claims += [_Claim(path / n, claim.created_at, admin, True) for n in taken]
                else:
                    claims.append(_Claim(path, claim.created_at, admin))
        return tuple(claims)

    def registered(self, path: Path) -> bool:
        """Whether this account has already registered exactly this folder."""
        return any(claim.path == path and claim.created_at != "~" for claim in self._own_claims)

    def is_closed_root(self, path: Path) -> bool:
        """Whether this account's old registration of a common folder stopped working."""
        return not self._unknown and self.is_common(path) and self.registered(path)

    def is_unclaimable(self, path: Path) -> bool:
        """Whether registering this folder now would claim a common one."""
        return (
            self.is_common(path) and not self._open_to_account(path) and not self.registered(path)
        )

    def _owned_since(self, path: Path) -> str | None:
        """When this account registered this folder, or one that it lies in.

        The stored text is compared, not the folder it leads to now: a folder
        replaced by a link does not carry its registration to the target.
        """
        times = [
            claim.created_at
            for claim in self._own_claims
            if claim.created_at != "~"
            and _named_below(path, claim.path)
            and (path == claim.path or not self.is_common(claim.path))
        ]
        return min(times, default=None)

    def _is_own(self, path: Path) -> bool:
        return any(self._within(path, own) for own in self._own)

    def _open_to_account(self, path: Path) -> bool:
        return self._is_own(path) or any(
            self._same(path, folder) and (folder == self._deployment or self.registered(path))
            for folder in self._shared
        )

    def _blocking_claims(self, path: Path) -> list[_Claim]:
        since = self._owned_since(path)
        if since is None:
            return list(self._claims)
        common = self.is_common(path)
        blocking = []
        for claim in self._claims:
            if claim.admin and path != claim.path and self._within(path, claim.path):
                if not claim.internal:
                    blocking.append(claim._replace(path=claim.path / _INTERNAL_DIR))
                    continue
            # Registrations from before this check may overlap. The first one
            # keeps working, so a later one can neither read its data nor shut it
            # out. A common folder comes first for nobody.
            if claim.created_at < since or (common and not claim.internal):
                blocking.append(claim)
        return blocking

    def holds(self, path: Path) -> bool:
        """Whether a resolved folder is, or lies in, another account's folder."""
        return not self._open_to_account(path) and self._holds(path)

    def _holds(self, path: Path) -> bool:
        if self._unknown or any(self._within(path, area) for area in self._areas):
            return True
        if self._within(path, self._admin_root) and not any(
            root != self._admin_root
            and self._within(root, self._admin_root)
            and self._within(path, root)
            for root in self._operator_roots
        ):
            return True
        return any(self._within(path, claim.path) for claim in self._blocking_claims(path))

    def _contains(self, path: Path) -> bool:
        taken = [
            claim.path
            for claim in self._blocking_claims(path)
            # Administrators who later work below a linked folder do not end the
            # link. Their internal data is refused file by file instead.
            if not (claim.admin and self._recorded_link)
        ]
        return any(self._within(owned, path) for owned in (*self._areas, self._admin_root, *taken))

    def overlaps(self, path: Path) -> bool:
        """Whether using a resolved folder would reach another account's files."""
        return not self._open_to_account(path) and (self._holds(path) or self._contains(path))

    def link_overlaps(self, path: Path) -> bool:
        """The same for a linked folder, which is read whole.

        A workspace in the shared folder skips its internal folders; a sync of
        that folder would copy every account's content out of them.
        """
        return not self._is_own(path) and (self._holds(path) or self._contains(path))


def link_reaches_foreign(
    folder: Path,
    *,
    opened: tuple[Path, ...],
    library_store: Path | None = None,
) -> bool:
    """Whether linking a resolved folder would read another account's files.

    ``library_store`` is the store of an existing library, checked on behalf of
    the account it belongs to, whoever is acting on it. Without it the current
    account is making a new link.
    """
    from deeptutor.multi_user import paths
    from deeptutor.services.workspace.service import get_content_workspace_service

    account = acting_account()
    if library_store is not None:
        users_root = paths.USERS_ROOT.resolve()
        if library_store != users_root and library_store.is_relative_to(users_root):
            owner = library_store.relative_to(users_root).parts[0]
            account = users_root / owner, owner
    foreign = ForeignFolders(
        get_content_workspace_service(),
        account,
        fresh=library_store is None,
        opened=opened,
        recorded_link=library_store is not None,
    )
    return foreign.link_overlaps(folder)


def account_folders(account_root: Path, account_id: str) -> tuple[list[Path], list[Path]]:
    """Where a deleted account's own content lies in shared folders, and folders it chose elsewhere.

    Folders it chose are listed while they exist. Raises OSError if its registrations are unknown.
    """
    from deeptutor.services.workspace import get_content_workspace_service

    registry = _account_registry(account_root, account_id, fresh=True)
    if registry is None:
        raise OSError("The workspace registrations cannot be read")
    deployment = get_content_workspace_service()._deployment_root()
    shared = {folder.resolve() for folder in (*registry.shared, deployment) if folder is not None}
    own = [shared_content_root(folder, account_id) for folder in sorted(shared)]
    inside = [account_root.resolve(), *own]
    chosen = {claim.path.resolve() for claim in registry.claims} - shared
    elsewhere = [
        path
        for path in sorted(chosen)
        if path.exists() and not any(_named_below(path, folder) for folder in inside)
    ]
    return own, elsewhere


@contextmanager
def registration_lock() -> Iterator[None]:
    """Let one ordinary account at a time check a folder and register it."""
    if get_current_user().is_admin:
        yield
        return
    from deeptutor.multi_user import paths
    from deeptutor.services.file_io import shared_path_lock

    lock = paths.SYSTEM_ROOT / "indexes" / "workspace-folders"
    lock.parent.mkdir(parents=True, exist_ok=True)
    with shared_path_lock(lock):
        yield
        _snapshots.clear()
