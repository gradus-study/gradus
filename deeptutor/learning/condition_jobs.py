"""Run post-commit condition writes and judgements without holding up teaching replies."""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Coroutine
from concurrent.futures import Future, ThreadPoolExecutor
from contextvars import copy_context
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

    def submit(self, root: Path, key: str, work: Callable[[], Coroutine[Any, Any, None]]) -> None:
        """Schedule once; an already running writer is left to finish."""
        directory = root / ".condition-locks"
        directory.mkdir(parents=True, exist_ok=True)
        lease = (directory / hashlib.sha256(key.encode()).hexdigest()).open("a")
        try:
            fcntl.flock(lease, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            lease.close()
            return

        def run() -> None:
            try:
                asyncio.run(work())
            except Exception:
                # A failed background write must leave the completed teaching turn intact.
                logger.warning("Could not write learning objective conditions", exc_info=True)
            finally:
                lease.close()

        try:
            future = self._pool.submit(copy_context().run, run)
        except Exception:
            lease.close()
            raise
        with self._lock:
            self._pending.add(future)
        future.add_done_callback(self._finished)

    def _finished(self, future: Future) -> None:
        with self._lock:
            self._pending.discard(future)
