"""Deterministic time for tests whose subject is a deadline, a stall window or a heartbeat.

Two tools, neither of which waits for the wall clock:

``run_virtual(coro)`` replaces ``asyncio.run`` for code that only awaits timers and in-memory
fakes. When every task is waiting, the loop jumps straight to the next timer, so ``asyncio.sleep``,
``asyncio.timeout_at``, ``loop.time()`` and ``time.monotonic()`` agree on one clock and a busy
machine cannot make a 0.02 s window expire early. It refuses threads and I/O waits: a jump would
overtake them, and those tests need events instead.

``ManualClock`` replaces the ``time`` name of one module for code that runs in threads. It moves
only when the test calls ``advance``.
"""

from __future__ import annotations

import asyncio
from collections.abc import Coroutine
import selectors
import threading
import time
from types import ModuleType
from typing import Any, TypeVar
from unittest import mock

import pytest

T = TypeVar("T")

#: Bound for waits that end at once unless the product is broken; never a latency assertion.
HANG_GUARD_S = 30.0
#: Loop turns without a clock step after which a run counts as spinning.
_MAX_IDLE_TURNS = 100_000


class _JumpSelector(selectors.DefaultSelector):
    """Report ready file descriptors, otherwise move the loop's clock instead of sleeping."""

    loop: _VirtualLoop
    idle_turns = 0

    def select(self, timeout: float | None = None) -> list[Any]:
        ready = super().select(0)
        self.idle_turns += 1
        if self.idle_turns > _MAX_IDLE_TURNS:
            raise RuntimeError("virtual time: the code spins without ever waiting for a timer")
        if ready or (timeout is not None and timeout <= 0):
            return ready
        if timeout is None:
            raise RuntimeError("virtual time: every task is waiting and no timer is scheduled")
        # Real timers fire late, never early; without the nanosecond, rounding could stop short.
        self.loop.now += timeout + 1e-9
        self.idle_turns = 0
        return []


class _VirtualLoop(asyncio.SelectorEventLoop):
    def __init__(self) -> None:
        self.now = 1000.0  # like the real clock, never falsy
        selector = _JumpSelector()
        selector.loop = self
        super().__init__(selector)

    def time(self) -> float:
        return self.now

    def run_in_executor(self, executor: Any, func: Any, *args: Any) -> Any:
        raise RuntimeError("virtual time cannot wait for a thread; use events in this test")


def run_virtual(main: Coroutine[Any, Any, T]) -> T:
    """Run ``main`` like ``asyncio.run``, with timers firing in order but without waiting."""
    with asyncio.Runner(loop_factory=_VirtualLoop) as runner:
        loop = runner.get_loop()
        with mock.patch.object(time, "monotonic", loop.time):
            return runner.run(main)


class ManualClock:
    """A monotonic clock that stands still until ``advance``."""

    def __init__(self) -> None:
        self.now = 1000.0
        self._lock = threading.Lock()

    def monotonic(self) -> float:
        with self._lock:
            return self.now

    def advance(self, seconds: float) -> None:
        with self._lock:
            self.now += seconds

    def install(self, monkeypatch: pytest.MonkeyPatch, *modules: ModuleType) -> ManualClock:
        for module in modules:
            monkeypatch.setattr(module, "time", self)
        return self
