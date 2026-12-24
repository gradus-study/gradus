"""Thread-based event-loop lag detection and stack-only diagnostics."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
import logging
import math
import os
import sys
import threading
import time
import traceback

logger = logging.getLogger(__name__)


class LoopLagWatchdog:
    DUMP_INTERVAL_SECONDS = 60.0

    def __init__(
        self,
        loop: asyncio.AbstractEventLoop,
        *,
        dump_seconds: float | None = None,
        interval_seconds: float = 1.0,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        if dump_seconds is None:
            try:
                dump_seconds = float(os.environ.get("GRADUS_LOOP_LAG_DUMP_SECONDS", "5"))
            except ValueError:
                dump_seconds = float("nan")
        if not math.isfinite(dump_seconds) or dump_seconds <= 0:
            logger.warning("Invalid GRADUS_LOOP_LAG_DUMP_SECONDS; using 5 seconds")
            dump_seconds = 5.0
        self.dump_seconds = dump_seconds
        self._loop = loop
        self._clock = clock
        self._interval = interval_seconds
        self._last_ack = clock()
        self._last_dump = float("-inf")
        self._pending = False
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, name="loop-lag-watchdog", daemon=True)

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._thread.join()

    def _heartbeat(self) -> None:
        with self._lock:
            self._last_ack = self._clock()
            self._pending = False

    def _check(self) -> None:
        now = self._clock()
        with self._lock:
            lag = now - self._last_ack
            post = not self._pending
            self._pending = True
        if post:
            # Keep one callback outstanding during a long stall, rather than
            # growing the loop's ready queue for the duration of an outage.
            self._loop.call_soon_threadsafe(self._heartbeat)
        if lag > self.dump_seconds and now - self._last_dump >= self.DUMP_INTERVAL_SECONDS:
            self._last_dump = now
            stacks = []
            for thread_id, frame in sys._current_frames().items():
                stacks.append(f"Thread {thread_id}:\n{''.join(traceback.format_stack(frame))}")
            # Stack formatting includes locations/source, never locals, request
            # payloads, environment values, or exception messages.
            logger.warning("Event loop lag %.3fs; all thread stacks:\n%s", lag, "\n".join(stacks))

    def _run(self) -> None:
        while not self._stop.wait(self._interval):
            try:
                self._check()
            except RuntimeError:
                return  # The application loop has closed.
