"""Lease renewal independent of the application's event loop."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
import logging
import math
import os
import threading
import time

from .protocol import RuntimeCoordinator
from .types import LeaderLease, TurnLease

logger = logging.getLogger(__name__)


class LeaseHeartbeat:
    """One owned lease, renewed until stopped or ownership cannot be proved."""

    def __init__(
        self,
        coordinator: RuntimeCoordinator,
        lease: TurnLease | LeaderLease,
        interval: float,
        on_lost: Callable[[], None],
    ) -> None:
        self.lease = lease
        self.lost = threading.Event()
        self._stop = threading.Event()
        self._loop = asyncio.get_running_loop()
        self._coordinator = coordinator
        self._interval = max(0.01, float(interval))
        try:
            max_stall = float(os.environ.get("GRADUS_LEASE_MAX_LOOP_STALL_SECONDS", "120"))
        except ValueError:
            max_stall = float("nan")
        if not math.isfinite(max_stall) or max_stall <= 0:
            logger.warning("Invalid GRADUS_LEASE_MAX_LOOP_STALL_SECONDS; using 120 seconds")
            max_stall = 120.0
        self._max_loop_stall_seconds = max_stall
        self._probe_interval = min(1.0, self._interval, max_stall / 4)
        self._progress_lock = threading.Lock()
        self._last_loop_progress = time.monotonic()
        self._probe: asyncio.TimerHandle | None = None
        self._on_lost = on_lost
        self._thread = threading.Thread(target=self._run, name="lease-heartbeat", daemon=True)

    def start(self) -> None:
        self._record_loop_progress()
        self._thread.start()

    def _record_loop_progress(self) -> None:
        if self._stop.is_set() or self.lost.is_set():
            return
        with self._progress_lock:
            self._last_loop_progress = time.monotonic()
        self._probe = self._loop.call_later(self._probe_interval, self._record_loop_progress)

    async def close(self) -> None:
        # Join before release: an in-flight renewal must not outlive its owner.
        self._stop.set()
        if self._probe is not None:
            self._probe.cancel()
        await asyncio.to_thread(self._thread.join)

    def _run(self) -> None:
        try:
            # Redis clients belong to this thread; loop-bound clients/locks must
            # never be driven with asyncio.run() from a different event loop.
            with self._coordinator.lease_renewal(self.lease) as renew:
                while not self._stop.wait(min(self._interval, self._max_loop_stall_seconds / 4)):
                    with self._progress_lock:
                        stalled_for = time.monotonic() - self._last_loop_progress
                    if stalled_for > self._max_loop_stall_seconds:
                        logger.warning(
                            "Lease heartbeat stopped renewing: event loop made no progress "
                            "for %.3fs (stall budget %.3fs)",
                            stalled_for,
                            self._max_loop_stall_seconds,
                        )
                        break
                    renewed = renew()
                    if renewed is None:
                        break
                    self.lease = renewed
                else:
                    return
        except Exception:
            # Client exceptions can contain connection credentials. Ownership
            # loss is enough for recovery; do not log the exception payload.
            logger.warning("Lease heartbeat could not prove ownership")
        if not self._stop.is_set():
            self.lost.set()
            try:
                self._loop.call_soon_threadsafe(self._notify_lost)
            except RuntimeError:
                pass  # The application loop has already closed.

    def _notify_lost(self) -> None:
        if not self._stop.is_set():
            self._on_lost()
