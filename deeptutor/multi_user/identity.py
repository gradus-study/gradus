# Modified by the Gradus project, 2026.
"""Canonical identity store for the authenticated multi-user service."""

from __future__ import annotations

from contextlib import ExitStack, contextmanager
from copy import deepcopy
from datetime import datetime, timezone
from enum import Enum
import json
import logging
from pathlib import Path
import secrets
import threading
from typing import Any, Iterator
from uuid import uuid4

from pydantic import ValidationError

from deeptutor.core.errors import AccessError
from deeptutor.services.file_io import PathLock, atomic_write_text
from deeptutor.utils.secret_files import write_secret_text

from .about_me import saved_about_me
from .display_name import DisplayNameField
from .models import VALID_ROLES, Role, normalize_role
from .paths import SYSTEM_ROOT

logger = logging.getLogger(__name__)


class AboutMeReplaceResult(str, Enum):
    """Outcome of a compare-and-replace of one account's saved 关于我."""

    SAVED = "saved"
    ACCOUNT_MISSING = "account_missing"
    CHANGED = "changed"


# Serialises writes to USERS_FILE between threads so a concurrent burst of
# account creations cannot all see ``not users`` and each promote themselves to
# admin. Enter it through :func:`_users_write`, which adds the cross-worker lock.
_USERS_WRITE_LOCK = threading.Lock()
_users_write_holder = threading.local()

AUTH_DIR = SYSTEM_ROOT / "auth"
USERS_FILE = AUTH_DIR / "users.json"
SECRET_FILE = AUTH_DIR / "auth_secret"
_BOOTSTRAP_RETIRED_KEY = "$bootstrap_admin_retired"
_retirement_logged: set[Path] = set()


class UserStoreUnavailable(AccessError):
    """The account store cannot be read or written, so no account may be judged absent.

    HTTP adapters answer 503 through the ``AccessError`` handler. It is
    deliberately neither ``OSError``, ``ValueError`` nor ``Unauthenticated``:
    callers translate those into "not signed in".
    """

    def __init__(self) -> None:
        super().__init__(status_code=503, detail="Account store is unavailable")


@contextmanager
def _users_write() -> Iterator[None]:
    """Hold the account store across one read-modify-write; re-entrant per thread."""
    if getattr(_users_write_holder, "held", False):
        yield
        return
    with _USERS_WRITE_LOCK, ExitStack() as stack:
        try:
            stack.enter_context(PathLock(USERS_FILE).locked())
        except OSError as exc:
            logger.error("Account store %s cannot be locked: %s", USERS_FILE, exc)
            raise UserStoreUnavailable from exc
        _users_write_holder.held = True
        try:
            yield
        finally:
            _users_write_holder.held = False


def new_user_id() -> str:
    return f"u_{uuid4().hex}"


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _copy_saved_about_me(source: dict[str, Any], record: dict[str, Any]) -> None:
    """Preserve valid stored text without letting corrupt optional data block accounts."""
    if "about_me" not in source:
        return
    try:
        record["about_me"] = saved_about_me(source["about_me"])
    except ValidationError as exc:
        reasons = sorted({error["type"] for error in exc.errors(include_input=False)})
        logger.warning("Discarding invalid about_me account_id=%s reason=%s", record["id"], reasons)


def _canonical_record(
    username: str,
    value: Any,
    *,
    default_role: Role = "user",
) -> dict[str, Any] | None:
    if isinstance(value, str):
        return {
            "id": new_user_id(),
            "hash": value,
            "role": default_role,
            "created_at": utc_now(),
            "disabled": False,
            "avatar": "",
            "must_change_password": False,
        }
    if not isinstance(value, dict):
        return None
    hashed = str(value.get("hash") or value.get("password_hash") or "")
    if not hashed:
        return None
    role = normalize_role(str(value.get("role") or default_role), default_role)
    record = {
        "id": str(value.get("id") or new_user_id()),
        "hash": hashed,
        "role": role,
        "created_at": str(value.get("created_at") or utc_now()),
        "disabled": bool(value.get("disabled", False)),
        "avatar": str(value.get("avatar") or ""),
        "must_change_password": bool(value.get("must_change_password", False)),
    }
    if "session_generation" in value:
        record["session_generation"] = value["session_generation"]
    _copy_saved_about_me(value, record)
    DisplayNameField.copy_into(value, record)
    return record


def _read_json(path: Path) -> dict[str, Any]:
    """Read one JSON object; only a missing file counts as empty."""
    try:
        loaded = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except (OSError, ValueError, RecursionError) as exc:
        logger.error("Account store %s cannot be read: %s", path, exc)
        raise UserStoreUnavailable from exc
    if not isinstance(loaded, dict):
        logger.error("Account store %s does not hold a JSON object", path)
        raise UserStoreUnavailable
    return loaded


class UserRegistryCache:
    """File-identity-keyed cache for the canonical on-disk user registry."""

    _lock = threading.Lock()
    _entry: (
        tuple[
            Path,
            int,
            int,
            int,
            int,
            dict[str, dict[str, Any]],
            dict[str, tuple[str, dict[str, Any]]],
            bool,
        ]
        | None
    ) = None

    @classmethod
    def stat_key(cls) -> tuple[Path, int, int, int, int] | None:
        try:
            stat = USERS_FILE.stat()
        except OSError:
            return None
        return (USERS_FILE, stat.st_dev, stat.st_ino, stat.st_mtime_ns, stat.st_size)

    @classmethod
    def get(cls) -> dict[str, dict[str, Any]] | None:
        key = cls.stat_key()
        if key is None:
            return None
        with cls._lock:
            if cls._entry is not None and cls._entry[:5] == key:
                return deepcopy(cls._entry[5])
        return None

    @classmethod
    def get_by_id(
        cls, user_id: str, *, env_username: str = ""
    ) -> tuple[bool, tuple[str, dict[str, Any]] | None, bool]:
        """Return (cache_hit, user_tuple_or_none, env_username_in_store) without full deepcopy."""
        key = cls.stat_key()
        if key is None:
            return False, None, False
        with cls._lock:
            if cls._entry is None or cls._entry[:5] != key:
                return False, None, False
            hit = cls._entry[6].get(user_id)
            in_store = bool(env_username and env_username in cls._entry[5])
            if hit is None:
                return True, None, in_store
            return True, (hit[0], deepcopy(hit[1])), in_store

    @classmethod
    def bootstrap_retired(cls) -> bool | None:
        key = cls.stat_key()
        with cls._lock:
            if cls._entry is not None and cls._entry[:5] == key:
                return cls._entry[7]
        return None

    @classmethod
    def put(
        cls,
        users: dict[str, dict[str, Any]],
        *,
        expected_key: tuple[Path, int, int, int, int] | None = None,
        bootstrap_retired: bool = False,
    ) -> None:
        copied = deepcopy(users)
        by_id = {
            str(record.get("id") or ""): (username, record)
            for username, record in copied.items()
            if str(record.get("id") or "")
        }
        with cls._lock:
            key = cls.stat_key()
            if key is None:
                return
            if expected_key is not None and key != expected_key:
                return
            cls._entry = (key[0], key[1], key[2], key[3], key[4], copied, by_id, bootstrap_retired)

    @classmethod
    def invalidate(cls) -> None:
        with cls._lock:
            cls._entry = None


def _write_users(users: dict[str, dict[str, Any]], *, retire_bootstrap: bool | None = None) -> None:
    payload: dict[str, Any] = dict(users)
    if retire_bootstrap is None:
        retire_bootstrap = UserRegistryCache.bootstrap_retired()
        if retire_bootstrap is None:
            retire_bootstrap = bool(_read_json(USERS_FILE).get(_BOOTSTRAP_RETIRED_KEY))
    if retire_bootstrap:
        payload[_BOOTSTRAP_RETIRED_KEY] = True
    text = json.dumps(payload, indent=2, ensure_ascii=False)
    try:
        USERS_FILE.parent.mkdir(parents=True, exist_ok=True)
        atomic_write_text(USERS_FILE, text, keep_mode=True)
    except OSError as exc:
        # Reading an old record also writes it back; a bare OSError would be
        # taken for "not signed in" there.
        logger.error("Account store %s cannot be written: %s", USERS_FILE, exc)
        raise UserStoreUnavailable from exc
    UserRegistryCache.invalidate()


def load_users(  # nosec B107 - empty defaults mean "no env fallback supplied".
    env_username: str = "",
    env_password_hash: str = "",
) -> dict[str, dict[str, Any]]:
    """Load canonical users without creating accounts as a read side effect.

    Raises:
        UserStoreUnavailable: The store exists but is unreadable or corrupt.
    """
    canonical = UserRegistryCache.get()
    if canonical is not None:
        return canonical
    key = UserRegistryCache.stat_key()
    canonical, retired, changed = _load_user_registry()
    if changed:
        # Older records are upgraded in place. If another account write landed
        # before this one took the lock, start again from what it published.
        with _users_write():
            if key is None or UserRegistryCache.stat_key() != key:
                canonical, retired, changed = _load_user_registry()
            if changed:
                _write_users(canonical, retire_bootstrap=retired)
                UserRegistryCache.put(canonical, bootstrap_retired=retired)
    return canonical


def _load_user_registry() -> tuple[dict[str, dict[str, Any]], bool, bool]:
    """Read ``(accounts, bootstrap retired, stored form needs an upgrade)``."""
    expected_key = UserRegistryCache.stat_key()
    stored = _read_json(USERS_FILE)
    retired = bool(stored.get(_BOOTSTRAP_RETIRED_KEY))
    canonical = {}
    changed = False
    for index, (username, value) in enumerate(stored.items()):
        if username == _BOOTSTRAP_RETIRED_KEY:
            continue
        role: Role = "admin" if index == 0 else "user"
        if isinstance(value, dict):
            role = normalize_role(str(value.get("role") or ""), role)  # type: ignore[assignment]
        record = _canonical_record(str(username), value, default_role=role)
        if record is None:
            # Skipping it would erase the account with the next write.
            logger.error("Account store %s: record %d is invalid", USERS_FILE, index)
            raise UserStoreUnavailable
        canonical[str(username)] = record
        changed = changed or record != value

    if not changed and expected_key is not None:
        UserRegistryCache.put(canonical, expected_key=expected_key, bootstrap_retired=retired)
    return canonical, retired, changed


class UsernameConflict(ValueError):
    """Raised when creating an account whose login name is already taken.

    Login names compare case-insensitively, so a different spelling of an existing
    identifier (including the bootstrap admin) is a conflict, never an update.
    """


def save_user(
    username: str,
    hashed_password: str,
    role: Role = "user",
    create_only: bool = False,
    user_id: str = "",
) -> dict[str, Any]:
    """Create or update the record of *username* and return it.

    A new record gets *user_id* when the login provider has already assigned one, since the
    two must match for the account to sign in; an existing record keeps its id. The first
    account in an empty store is always an administrator.

    Raises:
        UsernameConflict: The name is taken by another spelling, or at all with *create_only*.
        DataBeingRemoved: *user_id* is a deleted account whose data is no longer complete.
        UserStoreUnavailable: The store cannot be read or written.
    """
    USERS_FILE.parent.mkdir(parents=True, exist_ok=True)
    # Read-modify-write must be atomic so concurrent first-time registrations
    # cannot each see an empty store and each promote themselves to admin.
    with _users_write():
        users = load_users()
        # Identifiers are stored lower-case. Only the exact existing key may be
        # updated; a different spelling of a taken name is refused so a create can
        # never overwrite another account. ``create_only`` also refuses the exact key.
        folded = username.strip().lower()
        taken = [k for k in users if k and str(k).lower() == folded]
        if create_only and taken:
            raise UsernameConflict("Username already taken")
        if taken and username not in taken:
            raise UsernameConflict("Username already taken")
        if not taken:
            username = folded
        created = username not in users
        if created and user_id:
            from .deleted_accounts import require_restorable

            require_restorable(user_id)
        # A configured bootstrap admin counts as an existing account, so the
        # first account an operator creates from /admin/users is not silently
        # promoted — that endpoint documents role="user" (#849). Re-saving the
        # bootstrap admin's own username adopts it into the store instead, and
        # must keep the admin role.
        existing = users.get(username) or {}
        effective_role: Role = role if users else "admin"
        record = {
            "id": str(existing.get("id") or user_id or new_user_id()),
            "hash": hashed_password,
            "role": effective_role,
            "created_at": str(existing.get("created_at") or utc_now()),
            "disabled": bool(existing.get("disabled", False)),
            "avatar": str(existing.get("avatar") or ""),
        }
        if "session_generation" in existing:
            record["session_generation"] = existing["session_generation"]
        _copy_saved_about_me(existing, record)
        DisplayNameField.copy_into(existing, record)
        users[username] = record
        _write_users(users)
    if created:
        from deeptutor.access.account import AccountEvent, _emit

        _emit(AccountEvent.created, str(record.get("id") or ""), utc_now())
    return record


def list_user_info(  # nosec B107 - empty defaults mean "no env fallback supplied".
    env_username: str = "",
    env_password_hash: str = "",
) -> list[dict[str, Any]]:
    return [
        {
            "id": record.get("id", ""),
            "username": username,
            "role": record.get("role", "user"),
            "created_at": record.get("created_at", ""),
            "disabled": bool(record.get("disabled", False)),
            "avatar": str(record.get("avatar") or ""),
            "must_change_password": bool(record.get("must_change_password", False)),
            "display_name": DisplayNameField.read(record),
        }
        for username, record in load_users(env_username, env_password_hash).items()
    ]


def get_user(username: str) -> dict[str, Any] | None:
    return load_users().get(username)


def get_user_by_id(user_id: str) -> tuple[str, dict[str, Any]] | None:
    """Resolve only a stored account by its immutable id."""
    hit, found, _ = UserRegistryCache.get_by_id(user_id)
    if hit:
        return found
    for username, record in load_users().items():
        if str(record.get("id") or "") == user_id:
            return username, record
    return None


def _session_generation(record: dict[str, Any]) -> int:
    from deeptutor.access.account import Unauthenticated

    generation = record.get("session_generation", 0)
    if type(generation) is not int or generation < 0:
        raise Unauthenticated("Invalid account session generation")
    return generation


def get_session_generation(user_id: str) -> int:
    from deeptutor.access.account import Unauthenticated

    stored = get_user_by_id(user_id)
    if stored is None or stored[1].get("disabled", False):
        raise Unauthenticated("Unknown or disabled account")
    return _session_generation(stored[1])


def get_about_me(username: str) -> dict[str, str] | None:
    """Return the saved 关于我, or None when the account does not exist."""
    record = get_user(username)
    if record is None:
        return None
    return saved_about_me(record.get("about_me"))


def set_about_me(username: str, about_me: dict[str, str]) -> dict[str, str] | None:
    """Atomically replace an account's 关于我 and publish its change after saving."""
    value = saved_about_me(about_me)
    with _users_write():
        users = load_users()
        record = users.get(username)
        if record is None:
            return None
        record["about_me"] = value
        _write_users(users)
    from deeptutor.access.account import AccountEvent, emit_account_event

    emit_account_event(AccountEvent.about_me_changed, str(record["id"]), utc_now())
    return value


def replace_about_me_if_unchanged(
    username: str, expected: dict[str, str], new: dict[str, str]
) -> AboutMeReplaceResult:
    """Replace 关于我 only while its normalized saved value still matches ``expected``."""
    expected_value = saved_about_me(expected)
    new_value = saved_about_me(new)
    with _users_write():
        users = load_users()
        record = users.get(username)
        if record is None:
            return AboutMeReplaceResult.ACCOUNT_MISSING
        if saved_about_me(record.get("about_me")) != expected_value:
            return AboutMeReplaceResult.CHANGED
        record["about_me"] = new_value
        _write_users(users)
    from deeptutor.access.account import AccountEvent, emit_account_event

    emit_account_event(AccountEvent.about_me_changed, str(record["id"]), utc_now())
    return AboutMeReplaceResult.SAVED


def set_display_name(username: str, display_name: str | None) -> dict[str, Any] | None:
    """Atomically replace or clear one account's optional display name.

    ``display_name`` is normalised and validated by :class:`DisplayNameField`
    here so callers cannot store an empty or malformed value. Clearing the
    field removes the key instead of writing an empty string.

    Bootstrap account writes preserve the id materialized at startup.
    """
    with _users_write():
        users = load_users()
        record = users.get(username)
        if record is None:
            return None
        if DisplayNameField.apply(record, display_name):
            _write_users(users)
        return deepcopy(record)


def _lifecycle_actor(*, sync_provider: bool) -> str | None:
    if sync_provider:
        from deeptutor.access.provisioning import account_lifecycle_actor

        return account_lifecycle_actor()
    return None


def _finish_disable(user_id: str, actor: str | None) -> None:
    from deeptutor.access.streams import registry

    try:
        if actor is not None:
            from deeptutor.access.provisioning import forbid_account

            forbid_account(user_id, actor=actor)
    finally:
        # Provider failure cannot undo local denial or leave subscriptions alive.
        registry.revoke(user_id=user_id)


def set_disabled(user_id: str, disabled: bool, *, sync_provider: bool = True) -> bool:
    """Disable locally first; enable the provider first. Never restore revoked sessions."""
    actor = _lifecycle_actor(sync_provider=sync_provider)
    with _users_write():
        users = load_users()
        record = next((value for value in users.values() if value.get("id") == user_id), None)
        if record is None:
            return False
        if not disabled and actor is not None:
            from deeptutor.access.provisioning import enable_account

            enable_account(user_id, actor=actor)
        if disabled:
            record["session_generation"] = _session_generation(record) + 1
        record["disabled"] = bool(disabled)
        _write_users(users)
        if disabled:
            from .application_sessions import revoke_user_sessions

            try:
                if actor is None:
                    revoke_user_sessions(user_id)
                else:
                    revoke_user_sessions(user_id, close_streams=False)
            except Exception:
                from deeptutor.access.streams import registry

                registry.revoke(user_id=user_id)
                raise
    if disabled:
        from deeptutor.access.account import AccountEvent, _emit

        _emit(AccountEvent.disabled, user_id, utc_now())
        _finish_disable(user_id, actor)
    return True


@contextmanager
def _repeatable_deletion(user_id: str) -> Iterator[None]:
    from deeptutor.access.provisioning import ProvisioningError

    try:
        yield
    except Exception as exc:
        logger.error("Account deletion stopped user_id=%s reason=%s", user_id, type(exc).__name__)
        raise ProvisioningError(
            "The account is disabled but not deleted; delete it again", category="retry_required"
        ) from None


def delete_user(username: str) -> bool:
    actor = _lifecycle_actor(sync_provider=True)
    with _users_write():
        users = load_users()
        record = users.get(username)
        if record is None:
            return False
        user_id = str(record.get("id") or "")
        record["session_generation"] = _session_generation(record) + 1
        record["disabled"] = True
        _write_users(users)
        from .application_sessions import revoke_user_sessions

        try:
            if actor is None:
                revoke_user_sessions(user_id)
            else:
                revoke_user_sessions(user_id, close_streams=False)
        except Exception:
            from deeptutor.access.streams import registry

            registry.revoke(user_id=user_id)
            raise
    # Keep the disabled record on a provider failure so retry uses the same id.
    _finish_disable(user_id, actor)
    from deeptutor.access import casdoor_grants

    from . import deleted_accounts

    with _repeatable_deletion(user_id):
        deleted_accounts.remove_credentials(user_id)
    # Not an event handler: a failure there is only logged, and the next account
    # of this name would start with these permissions.
    with casdoor_grants.clearing_account(user_id, actor=actor), _users_write():
        users = load_users()
        if users.get(username, {}).get("id") != user_id:
            return False
        with _repeatable_deletion(user_id):
            deleted_accounts.remember(user_id)
        users.pop(username, None)
        _write_users(users, retire_bootstrap=True if user_id == "env-admin" else None)
    from deeptutor.access.account import AccountEvent, _emit

    _emit(AccountEvent.deleted, user_id, utc_now())
    return True


def set_password(username: str, hashed_password: str) -> dict[str, Any] | None:
    """Replace one account's password hash without changing its identity fields."""
    with _users_write():
        users = load_users()
        record = users.get(username)
        if record is None:
            return None
        record["hash"] = hashed_password
        _write_users(users)
        return deepcopy(record)


def set_must_change_password(username: str, required: bool) -> bool:
    """Flag an account as still using an administrator-assigned password.

    Set when an admin provisions the account, cleared once the owner proves
    they know the password and picks a new one.
    """
    with _users_write():
        users = load_users()
        record = users.get(username)
        if record is None:
            return False
        record["must_change_password"] = bool(required)
        _write_users(users)
        return True


def set_avatar(username: str, avatar: str) -> bool:
    """Update the avatar marker for an existing user. Returns True on success."""
    with _users_write():
        users = load_users()
        if username not in users:
            return False
        users[username]["avatar"] = avatar
        _write_users(users)
    return True


# ---------------------------------------------------------------------------
# Avatar image files — stored next to the user store, keyed by user id
# ---------------------------------------------------------------------------

# Extensions are derived from server-side content sniffing, never from the
# uploaded filename, so this list is also the full set of files we may serve.
AVATAR_EXTENSIONS = ("png", "jpg", "webp")


def _avatar_dir() -> Path:
    # Resolved lazily so tests that monkeypatch AUTH_DIR keep avatars isolated.
    return AUTH_DIR / "avatars"


def get_avatar_file(user_id: str) -> Path | None:
    """Return the stored avatar image for ``user_id``, or None."""
    for ext in AVATAR_EXTENSIONS:
        candidate = _avatar_dir() / f"{user_id}.{ext}"
        if candidate.is_file():
            return candidate
    return None


def save_avatar_file(user_id: str, data: bytes, ext: str) -> Path:
    """Atomically persist an avatar image, replacing any previous one."""
    if ext not in AVATAR_EXTENSIONS:
        raise ValueError(f"Unsupported avatar extension: {ext!r}")
    directory = _avatar_dir()
    directory.mkdir(parents=True, exist_ok=True)
    target = directory / f"{user_id}.{ext}"
    tmp = directory / f"{user_id}.{ext}.tmp"
    tmp.write_bytes(data)
    tmp.replace(target)
    # A re-upload may change the extension; drop stale siblings.
    for other in AVATAR_EXTENSIONS:
        if other != ext:
            (directory / f"{user_id}.{other}").unlink(missing_ok=True)
    return target


def delete_avatar_file(user_id: str) -> None:
    for ext in AVATAR_EXTENSIONS:
        (_avatar_dir() / f"{user_id}.{ext}").unlink(missing_ok=True)


def set_role(username: str, role: Role) -> bool:
    if role not in VALID_ROLES:
        raise ValueError(f"role must be one of {sorted(VALID_ROLES)}")
    with _users_write():
        users = load_users()
        if username not in users:
            return False
        users[username]["role"] = role
        _write_users(users)
    return True


def load_or_create_auth_secret() -> str:
    try:
        if SECRET_FILE.exists():
            existing = SECRET_FILE.read_text(encoding="utf-8").strip()
            if existing:
                return existing
        generated = secrets.token_hex(32)
        write_secret_text(SECRET_FILE, generated)
        logger.warning(
            "Auth is enabled and no auth_secret file exists. Generated a stable local secret at %s.",
            SECRET_FILE,
        )
        return generated
    except Exception as exc:
        logger.warning("Failed to load/create auth secret at %s: %s", SECRET_FILE, exc)
        return secrets.token_hex(32)
