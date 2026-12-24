# MIT-licensed project file (not derived from DeepTutor sources).
"""Whether a task that reads files into a library is still alive, in any process.

The saved library status alone stays "processing" forever when the server stops.
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from contextlib import contextmanager, nullcontext
from datetime import datetime
import fcntl
from pathlib import Path
import time
from typing import Any

_LOCK = ".library-task.lock"
#: The status is written before the task starts and takes the lock.
_STARTING_S = 30.0


class LibraryDeletedError(RuntimeError):
    """The library was deleted while a task for it waited or ran."""


@contextmanager
def working_on(kb_dir: Path) -> Iterator[None]:
    """Held by every such task. The system releases the lock when the process ends."""
    try:
        lock = (kb_dir / _LOCK).open("a")
    except OSError:  # The task itself reports a missing or read-only library.
        lock = None
    with lock or nullcontext():
        if lock is not None:
            fcntl.flock(lock, fcntl.LOCK_SH)
        yield


def has_task(kb_dir: Path) -> bool:
    """Whether such a task runs now; one that is only about to start does not count."""
    return _is_locked(kb_dir / _LOCK)


def _is_locked(path: Path) -> bool:
    for pause in (0.003, 0.01, 0.03, None):
        try:
            with path.open("rb") as lock:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return False
        except FileNotFoundError:
            return False
        except BlockingIOError:
            # Another look holds it for a moment only, a task for longer.
            if pause is not None:
                time.sleep(pause)
    return True


def is_worked_on(kb_dir: Path, entry: Mapping[str, Any]) -> bool:
    """``entry``: the library's record in ``kb_config.json``."""
    # Another task may have finished and written its status meanwhile.
    if has_task(kb_dir):
        return True
    if entry.get("status") not in {"initializing", "processing"}:
        return False
    try:
        written = datetime.fromisoformat(str(entry.get("updated_at")))
        return (datetime.now(written.tzinfo) - written).total_seconds() < _STARTING_S
    except ValueError:
        return False


__all__ = ["LibraryDeletedError", "has_task", "is_worked_on", "working_on"]
