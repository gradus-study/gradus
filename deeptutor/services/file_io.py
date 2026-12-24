# Modified by the Gradus project, 2026.
"""Small, dependency-free helpers for durable service files."""

from __future__ import annotations

from contextlib import contextmanager
import errno
import json
import logging
import os
from pathlib import Path
import shutil
import stat
import tempfile
import threading
import time
from typing import Any, Callable, Iterator, TypeVar
import uuid

logger = logging.getLogger(__name__)

T = TypeVar("T")


class PathLock:
    """Exclusive cross-process lock on ``<path>.lock``, next to the file it protects.

    A read-modify-write of a shared JSON file must hold this lock across both halves, or a
    second worker's write between them is dropped when the first worker publishes its stale
    copy.  ``fcntl.flock`` excludes other processes and other file descriptors of this
    process, which is what the settings stores need; ``fcntl`` is imported on entry because
    Windows has no such module and must still import this one.
    """

    def __init__(self, path: Path) -> None:
        path = Path(path)
        self._path = path.with_name(path.name + ".lock")

    @property
    def path(self) -> Path:
        """The lock file (``<protected file>.lock``)."""
        return self._path

    @contextmanager
    def locked(self) -> Iterator[None]:
        """Hold the lock for the body; blocks until every other holder releases it.

        Uses ``fcntl.flock`` where available, else ``msvcrt.locking`` (Windows).
        Without either, the body runs unlocked across processes; callers that
        need thread exclusion use :func:`shared_path_lock`, which adds it.
        """
        try:
            import fcntl
        except ImportError:
            fcntl = None
        msvcrt = None
        if fcntl is None:
            try:
                import msvcrt
            except ImportError:
                msvcrt = None

        self._path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(self._path, os.O_RDWR | os.O_CREAT, 0o600)
        try:
            if fcntl is not None:
                fcntl.flock(fd, fcntl.LOCK_EX)
            elif msvcrt is not None:
                _msvcrt_lock(msvcrt, fd)
            try:
                yield
            finally:
                if fcntl is not None:
                    fcntl.flock(fd, fcntl.LOCK_UN)
                elif msvcrt is not None:
                    os.lseek(fd, 0, os.SEEK_SET)
                    msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
        finally:
            os.close(fd)


def _msvcrt_lock(msvcrt: Any, fd: int) -> None:
    """Block until byte 0 of *fd* is locked; ``LK_LOCK`` gives up after ~10 s."""
    while True:
        os.lseek(fd, 0, os.SEEK_SET)
        try:
            msvcrt.locking(fd, msvcrt.LK_LOCK, 1)
            return
        except OSError:
            continue


_PATH_THREAD_LOCKS: dict[str, threading.RLock] = {}
_PATH_THREAD_LOCKS_GUARD = threading.Lock()
_held_path_locks = threading.local()


@contextmanager
def shared_path_lock(path: Path) -> Iterator[None]:
    """Hold one lock on *path* against other threads and other processes.

    Threads of this process queue on a per-path ``RLock``; the first holder in a
    thread also takes the ``PathLock`` file lock, and nested use in the same
    thread re-enters instead of deadlocking on its own file lock.
    """
    key = str(Path(path).resolve())
    with _PATH_THREAD_LOCKS_GUARD:
        thread_lock = _PATH_THREAD_LOCKS.setdefault(key, threading.RLock())
    with thread_lock:
        depths = getattr(_held_path_locks, "depths", None)
        if depths is None:
            depths = _held_path_locks.depths = {}
        depth = depths.get(key, 0)
        depths[key] = depth + 1
        try:
            if depth:
                yield
            else:
                with PathLock(Path(key)).locked():
                    yield
        finally:
            if depth:
                depths[key] = depth
            else:
                depths.pop(key, None)


# fsync failures weaken the durability promise but do not corrupt the write:
# the replacement below still publishes complete content. Warn about them,
# rate-limited, so a failing disk fills the log once per interval instead of
# once per write.
_FSYNC_WARNING_INTERVAL_SECONDS = 60.0
_last_fsync_warning_at: float | None = None
_fsync_warning_lock = threading.Lock()


def _sync_to_disk(handle: Any, path: Path) -> None:
    """fsync *handle*, surfacing a failure as a rate-limited warning."""
    global _last_fsync_warning_at
    try:
        os.fsync(handle.fileno())
    except OSError as exc:
        now = time.monotonic()
        with _fsync_warning_lock:
            should_warn = (
                _last_fsync_warning_at is None
                or now - _last_fsync_warning_at >= _FSYNC_WARNING_INTERVAL_SECONDS
            )
            if should_warn:
                _last_fsync_warning_at = now
        if should_warn:
            logger.warning(
                "fsync failed while writing %s; the write succeeded but is not"
                " guaranteed durable on disk (%r)",
                path,
                exc,
            )


def _sync_directory(path: Path) -> None:
    """fsync *path* so a completed rename survives a crash."""
    fd = os.open(path, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _retry_permission_error(operation: Callable[[], T], *, max_retries: int) -> T:
    """Run *operation*, retrying a transient ``PermissionError`` with backoff.

    On Windows a file is occasionally locked by another process (antivirus,
    indexer, or a concurrent reader), which makes opening or replacing it
    raise ``PermissionError``. A short exponential backoff recovers in most
    cases; a lock that outlasts it is re-raised unchanged.
    """
    delay = 0.2
    for attempt in range(max_retries):
        try:
            return operation()
        except PermissionError:
            if attempt == max_retries - 1:
                raise
            time.sleep(delay)
            delay = min(delay * 2, 1.6)
    raise ValueError("max_retries must be at least 1")


def _atomic_replace(src: Path, dst: Path, *, max_retries: int = 5) -> None:
    """Replace *dst* with *src*, retrying on transient ``PermissionError``."""
    _retry_permission_error(lambda: src.replace(dst), max_retries=max_retries)


def read_text(path: Path, *, max_retries: int = 5) -> str:
    """Read a UTF-8 file written by the atomic helpers below.

    Reads use the writers' encoding instead of the locale default, and a
    transient Windows sharing lock gets the same bounded retry as writes.
    ``FileNotFoundError`` and decoding errors propagate immediately.
    """
    path = Path(path)
    return _retry_permission_error(
        lambda: path.read_text(encoding="utf-8"), max_retries=max_retries
    )


def atomic_write_json(path: Path, payload: dict[str, Any], *, durable: bool = False) -> None:
    """Write *payload* as UTF-8 JSON without exposing a partial target file.

    With ``durable=True`` the file and its directory are fsynced and any fsync
    failure is raised; otherwise a failed file fsync is only a warning.
    """
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            "w",
            encoding="utf-8",
            dir=str(path.parent),
            delete=False,
        ) as handle:
            temporary_path = Path(handle.name)
            json.dump(payload, handle, indent=2, ensure_ascii=False)
            handle.write("\n")
            handle.flush()
            if durable:
                os.fsync(handle.fileno())
            else:
                _sync_to_disk(handle, path)
        _atomic_replace(temporary_path, path)
        if durable:
            _sync_directory(path.parent)
    finally:
        if temporary_path is not None:
            temporary_path.unlink(missing_ok=True)


def move_file(source: Path, target: Path) -> None:
    """Rename *source* to *target*, by copy when they are on different disks.

    Either way *target* appears complete or not at all.
    """
    target.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.replace(source, target)
        return
    except OSError as exc:
        if exc.errno != errno.EXDEV:
            raise
    copy = target.with_name(f".{uuid.uuid4().hex}.tmp")
    try:
        shutil.copyfile(source, copy)
        os.replace(copy, target)
    finally:
        copy.unlink(missing_ok=True)
    source.unlink()


def atomic_write_text(path: Path, text: str, *, keep_mode: bool = False) -> None:
    """Write UTF-8 text with a same-directory atomic replacement.

    A new file is readable by its owner only. With ``keep_mode=True`` a file
    that already exists keeps its permission bits instead of being reset.
    """
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            "w",
            encoding="utf-8",
            dir=str(path.parent),
            delete=False,
        ) as handle:
            temporary_path = Path(handle.name)
            handle.write(text)
            handle.flush()
            _sync_to_disk(handle, path)
        if keep_mode and path.exists():
            temporary_path.chmod(stat.S_IMODE(path.stat().st_mode))
        _atomic_replace(temporary_path, path)
    finally:
        if temporary_path is not None:
            temporary_path.unlink(missing_ok=True)


__all__ = [
    "PathLock",
    "atomic_write_json",
    "atomic_write_text",
    "read_text",
    "shared_path_lock",
]
