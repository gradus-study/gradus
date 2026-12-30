"""Run post-commit condition writes and judgements without holding up teaching replies."""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Coroutine
from concurrent.futures import Future, ThreadPoolExecutor
from contextvars import Context, copy_context
import fcntl
import hashlib
import logging
from pathlib import Path
import threading
from typing import Any

logger = logging.getLogger(__name__)


class ConditionJobs:
    """Keep one worker per student and path, including across backend workers."""

    _shared: ConditionJobs | None = None
    _shared_lock = threading.Lock()

    @classmethod
    def shared(cls) -> ConditionJobs:
        """The process-wide pool every learning write schedules into."""
        with cls._shared_lock:
            if cls._shared is None:
                cls._shared = cls()
            return cls._shared

    def __init__(self) -> None:
        self._pool = ThreadPoolExecutor(max_workers=4, thread_name_prefix="conditions")
        self._lock = threading.Lock()
        self._pending: set[Future] = set()
        self._work: dict[str, tuple[Context, Callable[[], Coroutine[Any, Any, None]]]] = {}

    def submit(
        self,
        root: Path,
        key: str,
        work: Callable[[], Coroutine[Any, Any, None]],
        *,
        coalesce: bool = False,
    ) -> None:
        """Optionally coalesce context-invariant path drains; other busy jobs stay unchanged."""
        directory = root / ".condition-locks"
        directory.mkdir(parents=True, exist_ok=True)
        name = hashlib.sha256(key.encode()).hexdigest()
        gate_path = directory / f"{name}.gate"
        wake_path = directory / f"{name}.wake"
        # The short gate makes checking the wake flag and releasing the lease atomic.
        # Neither the caller nor another pool worker waits for a model call.
        with gate_path.open("a") as gate:
            fcntl.flock(gate, fcntl.LOCK_EX)
            lease = (directory / name).open("a")
            try:
                fcntl.flock(lease, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                lease.close()
                if not coalesce:
                    return
                with self._lock:
                    if name in self._work:
                        self._work[name] = (copy_context(), work)
                wake_path.touch()
                return
            wake_path.unlink(missing_ok=True)
            with self._lock:
                self._work[name] = (copy_context(), work)

        def run() -> None:
            try:
                while True:
                    try:
                        with self._lock:
                            context, callback = self._work[name]
                        context.run(asyncio.run, callback())
                    except Exception:
                        # Background failures must leave the completed teaching turn intact.
                        logger.warning(
                            "Could not write learning objective conditions", exc_info=True
                        )
                    with gate_path.open("a") as gate:
                        fcntl.flock(gate, fcntl.LOCK_EX)
                        if wake_path.exists():
                            wake_path.unlink()
                        else:
                            with self._lock:
                                self._work.pop(name, None)
                            lease.close()
                            return
            finally:
                if not lease.closed:
                    with gate_path.open("a") as gate:
                        fcntl.flock(gate, fcntl.LOCK_EX)
                        with self._lock:
                            self._work.pop(name, None)
                        lease.close()

        try:
            future = self._pool.submit(run)
        except Exception:
            with gate_path.open("a") as gate:
                fcntl.flock(gate, fcntl.LOCK_EX)
                with self._lock:
                    self._work.pop(name, None)
                lease.close()
            raise
        with self._lock:
            self._pending.add(future)
        future.add_done_callback(self._finished)

    def _finished(self, future: Future) -> None:
        with self._lock:
            self._pending.discard(future)
