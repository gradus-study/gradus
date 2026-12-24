"""Credential expiry/auth state and the OCR key store.

The registry file holds, per credential NAME: the expiry date, the last auth failure time,
whether the credential needs replacing and the last UTC day a warning was logged.  It
never accepts, stores or returns a secret value.

Location in production: ``<settings_dir>/ocr_credentials.json`` (next to
``ocr_engines.json``); ``DEEPTUTOR_OCR_CREDENTIALS_FILE`` overrides it.

``OcrSecretStore`` is the separate, write-only home of the key VALUES written from the admin
panel: ``<settings_dir>/ocr_secrets.json`` (``DEEPTUTOR_OCR_SECRETS_FILE`` overrides it).  It
uses the same protection as the provider keys in ``model_catalog.json`` and the document
parsing token in ``document_parsing.json``: plain JSON under the private settings directory
(0700), replaced atomically as a 0600 file.  No API returns or logs a value; the cloud engines
read the store first and fall back to the process environment when nothing is stored.
"""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

from contextlib import contextmanager, suppress
from datetime import date, datetime, timezone
import fcntl
import json
import logging
import os
from pathlib import Path
import threading
from typing import Any, ClassVar, Iterator, Protocol
import uuid

from deeptutor.services.file_io import PathLock

logger = logging.getLogger(__name__)

EXPIRING_DAYS = 7
ALLOWED_NAMES: tuple[str, ...] = ("MINERU_API_KEY", "PADDLE_OCR_TOKEN")
ENV_FILE = "DEEPTUTOR_OCR_CREDENTIALS_FILE"
FILE_NAME = "ocr_credentials.json"
SCHEMA = "ocr_credentials"
VERSION = 1
SECRETS_ENV_FILE = "DEEPTUTOR_OCR_SECRETS_FILE"
SECRETS_FILE_NAME = "ocr_secrets.json"
SECRETS_SCHEMA = "ocr_secrets"
SECRETS_VERSION = 1

#: Every ``state`` a credential row can carry.  ``unknown`` is the admin route's answer when
#: the key was written but the registry could not be updated: the key is in effect, the status
#: row describes no known expiry and must not be read as ``ok``.
STATES: tuple[str, ...] = ("ok", "expiring", "expired", "needs_replacement", "unknown")
SOURCES: tuple[str, ...] = ("settings", "env", "missing")


class _Clock(Protocol):
    def now(self) -> float: ...


def default_path() -> Path:
    override = os.environ.get(ENV_FILE)
    if override:
        return Path(override)
    from deeptutor.services.config.runtime_settings import _global_settings_dir

    return _global_settings_dir() / FILE_NAME


def _check_name(name: Any) -> str:
    if not isinstance(name, str) or name not in ALLOWED_NAMES:
        # Never echo the value: a caller may have passed a secret by mistake.
        raise ValueError(f"unknown credential name (allowed: {', '.join(ALLOWED_NAMES)})")
    return name


def _parse_date(value: date | str) -> date:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if isinstance(value, str):
        try:
            return date.fromisoformat(value.strip())
        except ValueError:
            pass
    raise ValueError("expiry must be a date or an ISO date string (YYYY-MM-DD)")


class CredentialRegistry:
    def __init__(self, path: Path, *, clock: _Clock) -> None:
        self._path = Path(path)
        self._clock = clock
        self._tlock = threading.RLock()

    # ------------------------------------------------------------------ storage

    @property
    def path(self) -> Path:
        return self._path

    def _today(self) -> date:
        return datetime.fromtimestamp(float(self._clock.now()), tz=timezone.utc).date()

    def _now_iso(self) -> str:
        stamp = datetime.fromtimestamp(float(self._clock.now()), tz=timezone.utc)
        return stamp.replace(microsecond=0).isoformat().replace("+00:00", "Z")

    @contextmanager
    def _locked(self) -> Iterator[dict[str, Any]]:
        with self._tlock:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            fd = os.open(self._path.with_name(self._path.name + ".lock"), os.O_RDWR | os.O_CREAT, 0o600)
            try:
                fcntl.flock(fd, fcntl.LOCK_EX)
                data = self._load()
                yield data
            finally:
                try:
                    fcntl.flock(fd, fcntl.LOCK_UN)
                finally:
                    os.close(fd)

    def _load(self) -> dict[str, Any]:
        if not self._path.is_file():
            return {"schema": SCHEMA, "version": VERSION, "credentials": {}}
        try:
            data = json.loads(self._path.read_text(encoding="utf-8"))
            if data.get("schema") != SCHEMA or data.get("version") != VERSION:
                raise ValueError("unexpected schema/version")
            creds = data.get("credentials")
            if not isinstance(creds, dict):
                raise ValueError("credentials must be an object")
        except (OSError, ValueError, AttributeError) as exc:
            raise RuntimeError(f"credential registry {self._path} is unreadable: {exc}") from exc
        # Unknown names are dropped on load (the file holds names only, never values).
        data["credentials"] = {k: v for k, v in creds.items() if k in ALLOWED_NAMES and isinstance(v, dict)}
        return data

    def _save(self, data: dict[str, Any]) -> None:
        tmp = self._path.with_name(f".{self._path.name}.{os.getpid()}.{uuid.uuid4().hex[:8]}.tmp")
        try:
            with open(tmp, "w", encoding="utf-8") as handle:
                json.dump(data, handle, ensure_ascii=False, indent=2, sort_keys=True)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(tmp, self._path)
        finally:
            try:
                tmp.unlink()
            except OSError:
                pass

    @staticmethod
    def _row(data: dict[str, Any], name: str) -> dict[str, Any]:
        return data["credentials"].setdefault(
            name,
            {"expiry": None, "last_auth_failure": None, "needs_replacement": False, "last_logged_day": None},
        )

    # ------------------------------------------------------------------ writes

    def set_expiry(self, name: str, expiry: date | str | None) -> dict:
        """Set the expiry of *name*; ``None`` clears the date (the key has no known expiry)."""
        name = _check_name(name)
        day = _parse_date(expiry) if expiry is not None else None
        with self._locked() as data:
            self._row(data, name)["expiry"] = day.isoformat() if day is not None else None
            self._save(data)
            return self._status(data, name)

    def record_auth_failure(self, name: str) -> dict:
        name = _check_name(name)
        with self._locked() as data:
            row = self._row(data, name)
            row["last_auth_failure"] = self._now_iso()
            row["needs_replacement"] = True
            self._save(data)
            logger.warning("OCR credential %s failed authentication; it needs replacing", name)
            return self._status(data, name)

    def mark_replaced(self, name: str, *, clear_expiry: bool = False) -> dict:
        """Clear ``needs_replacement``; with ``clear_expiry`` also drop the old key's expiry."""
        name = _check_name(name)
        with self._locked() as data:
            row = self._row(data, name)
            row["needs_replacement"] = False
            row["replaced_at"] = self._now_iso()
            if clear_expiry:
                row["expiry"] = None
            self._save(data)
            return self._status(data, name)

    # ------------------------------------------------------------------ reads

    def _status(self, data: dict[str, Any], name: str) -> dict:
        row = data["credentials"].get(name) or {}
        expiry = row.get("expiry")
        days_left: int | None = None
        if expiry:
            days_left = (date.fromisoformat(expiry) - self._today()).days
        if row.get("needs_replacement"):
            state = "needs_replacement"
        elif days_left is not None and days_left < 0:
            state = "expired"
        elif days_left is not None and days_left <= EXPIRING_DAYS:
            state = "expiring"
        else:
            state = "ok"
        return {
            "name": name,
            "expiry": expiry,
            "days_left": days_left,
            "state": state,
            "last_auth_failure": row.get("last_auth_failure"),
        }

    def status(self, name: str) -> dict:
        name = _check_name(name)
        with self._locked() as data:
            return self._status(data, name)

    def status_all(self) -> list[dict]:
        with self._locked() as data:
            return [self._status(data, name) for name in ALLOWED_NAMES]

    def daily_check(self) -> list[str]:
        """One WARNING per UTC day (deduplicated across restarts) for each credential that is
        ``expiring`` (<= 7 days), ``expired`` or ``needs_replacement`` (with or without an expiry);
        ``ok`` credentials are not logged."""
        messages: list[str] = []
        with self._locked() as data:
            today = self._today().isoformat()
            changed = False
            for name in ALLOWED_NAMES:
                row = data["credentials"].get(name)
                if not row:
                    continue
                if row.get("last_logged_day") == today:
                    continue
                status = self._status(data, name)
                if status["state"] == "ok":
                    continue
                message = (
                    f"OCR credential {name}: state {status['state']}, expiry {status['expiry']}, "
                    f"days left {status['days_left']}"
                )
                logger.warning(message)
                messages.append(message)
                row["last_logged_day"] = today
                changed = True
            if changed:
                self._save(data)
        return messages


class OcrSecretStore:
    """Key values entered in the admin panel (write-only).

    The file holds, per credential NAME, the key as typed.  It is deliberately separate from
    the expiry registry above: that registry stays value-free and its readers never need to
    load a secret.  A stored value wins over the environment variable (a deployment may keep
    both; clearing the stored value falls back to the environment).  Values are stripped and
    an empty value removes the name.  Nothing here logs or returns a value except
    :meth:`resolve`, which is called by the cloud engines only.
    """

    _warned: ClassVar[set[str]] = set()
    _warned_lock: ClassVar[threading.Lock] = threading.Lock()

    def __init__(self, path: Path) -> None:
        self._path = Path(path)
        self._tlock = threading.RLock()
        self._flock = PathLock(self._path)

    @classmethod
    def _warn_once(cls, path: Path, reason: str) -> None:
        """One WARNING per file per process: a batch reads the store once per document."""
        key = str(path)
        with cls._warned_lock:
            if key in cls._warned:
                return
            cls._warned.add(key)
        logger.warning("OCR secret store %s %s; using the environment", path, reason)

    # ------------------------------------------------------------------ paths

    @staticmethod
    def _is_settings_directory(path: Path) -> bool:
        """Whether *path* is the runtime settings directory (the only one this store tightens)."""
        try:
            from deeptutor.services.config.runtime_settings import _global_settings_dir

            return Path(path).resolve() == Path(_global_settings_dir()).resolve()
        except Exception:  # noqa: BLE001 - an unresolvable settings dir means "do not chmod"
            return False

    @classmethod
    def _prepare_store_directory(cls, path: Path) -> None:
        """Create the store's parent; tighten its mode only when it is the settings directory.

        ``DEEPTUTOR_OCR_SECRETS_FILE`` may point into a test tree, ``/tmp`` or an operator's own
        folder.  ``chmod 0700`` there would change the permissions of a directory holding files
        this store does not own, so only the settings directory (default layout) is tightened.
        """
        path.mkdir(parents=True, exist_ok=True)
        if cls._is_settings_directory(path):
            with suppress(OSError):
                path.chmod(0o700)

    @classmethod
    def default_path(cls) -> Path:
        override = os.environ.get(SECRETS_ENV_FILE)
        if override:
            return Path(override)
        from deeptutor.services.config.runtime_settings import _global_settings_dir

        return _global_settings_dir() / SECRETS_FILE_NAME

    @classmethod
    def default(cls) -> "OcrSecretStore":
        return cls(cls.default_path())

    # ------------------------------------------------------------------ storage

    @staticmethod
    def _empty() -> dict[str, Any]:
        return {"schema": SECRETS_SCHEMA, "version": SECRETS_VERSION, "credentials": {}}

    def _load(self, *, strict: bool) -> dict[str, Any]:
        """Stored names and values.  A write (:meth:`set`) is strict: an unreadable file must
        never be silently replaced, or the other key would be lost.  Reads fall back to the
        environment, which is also what an OCR call does when the file is damaged."""
        if not self._path.is_file():
            return self._empty()
        try:
            data = json.loads(self._path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            if strict:
                raise RuntimeError(f"OCR secret store {self._path} is unreadable: {exc}") from exc
            self._warn_once(self._path, "is unreadable")
            return self._empty()
        if (
            not isinstance(data, dict)
            or data.get("schema") != SECRETS_SCHEMA
            or data.get("version") != SECRETS_VERSION
            or not isinstance(data.get("credentials"), dict)
        ):
            if strict:
                raise RuntimeError(f"OCR secret store {self._path} has an unexpected schema/version")
            self._warn_once(self._path, "has an unexpected schema")
            return self._empty()
        data["credentials"] = {
            name: value.strip()
            for name, value in data["credentials"].items()
            if name in ALLOWED_NAMES and isinstance(value, str) and value.strip()
        }
        return data

    def _save(self, data: dict[str, Any]) -> None:
        # Not ``file_io.atomic_write_json``: it inherits ``tempfile``'s naming and permission
        # handling and gives the caller no say in either.  This store pins both: ``O_EXCL`` so a
        # pre-planted file or symlink at the temporary name can never receive the key bytes, and
        # ``0600`` at creation (not a later chmod) so the bytes are owner-only from the first
        # write; ``os.replace`` then swaps the finished file in atomically.
        self._prepare_store_directory(self._path.parent)
        tmp = self._path.with_name(f".{self._path.name}.{os.getpid()}.{uuid.uuid4().hex[:8]}.tmp")
        try:
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump(data, handle, ensure_ascii=False, indent=2, sort_keys=True)
                handle.write("\n")
                handle.flush()
                os.fsync(handle.fileno())
            try:
                os.chmod(tmp, 0o600)  # created 0600 above; asserted again for a strict umask
            except OSError:
                pass
            os.replace(tmp, self._path)
        finally:
            try:
                tmp.unlink()
            except OSError:
                pass

    @contextmanager
    def _locked(self) -> Iterator[dict[str, Any]]:
        """Exclusive lock across workers (read-modify-write must not drop the other key)."""
        self._prepare_store_directory(self._path.parent)
        with self._tlock, self._flock.locked():
            yield self._load(strict=True)

    # ------------------------------------------------------------------ reads

    def stored(self, name: str) -> str:
        """The stored value, or ``""``.  Never logged by callers."""
        name = _check_name(name)
        with self._tlock:
            return self._load(strict=False)["credentials"].get(name) or ""

    def source(self, name: str) -> str:
        """``settings`` when a value is stored, else ``env`` or ``missing``."""
        name = _check_name(name)
        if self.stored(name):
            return "settings"
        return "env" if (os.environ.get(name) or "").strip() else "missing"

    def sources(self) -> dict[str, str]:
        with self._tlock:
            stored = self._load(strict=False)["credentials"]
        return {
            name: (
                "settings"
                if stored.get(name)
                else "env"
                if (os.environ.get(name) or "").strip()
                else "missing"
            )
            for name in ALLOWED_NAMES
        }

    def resolve(self, name: str) -> str:
        """The value a cloud engine must use: store first, then the environment."""
        name = _check_name(name)
        return self.stored(name) or (os.environ.get(name) or "").strip()

    @classmethod
    def resolve_default(cls, name: str) -> str:
        return cls.default().resolve(name)

    # ------------------------------------------------------------------ writes

    def set(self, name: str, value: str) -> None:
        """Store *value* for *name* (stripped); ``""`` clears the stored value."""
        name = _check_name(name)
        text = value.strip() if isinstance(value, str) else ""
        with self._locked() as data:
            if text:
                data["credentials"][name] = text
            else:
                data["credentials"].pop(name, None)
            self._save(data)
