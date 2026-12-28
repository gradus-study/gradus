# MIT-licensed project file (not derived from DeepTutor sources).
"""Time for tests whose verdict must not depend on how busy the machine is."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from contextlib import contextmanager
import threading
import time
from typing import Any

from deeptutor.runtime.coordination.memory import MemoryCoordinator
from deeptutor.runtime.coordination.types import LeaderLease, TurnLease

#: Ends a test that hangs. It never decides a healthy test, however slow the machine is.
HANG_GUARD_S = 30.0


class HeldAsyncioTimers:
    """Let a test fire a selected timeout only once the competing work is ready."""

    def __init__(self, monkeypatch: Any, seconds: float) -> None:
        loop = asyncio.get_running_loop()
        call_at = loop.call_at
        self.pending: asyncio.Queue[asyncio.TimerHandle] = asyncio.Queue()

        def held(when, callback, *args, context=None):
            if abs(when - loop.time() - seconds) > 0.01:
                return call_at(when, callback, *args, context=context)
            handle = asyncio.TimerHandle(when, callback, args, loop, context=context)
            self.pending.put_nowait(handle)
            return handle

        monkeypatch.setattr(loop, "call_at", held)

    async def next(self) -> asyncio.TimerHandle:
        """Return the next active timer, ignoring waits that already completed."""
        while True:
            timer = await self.pending.get()
            if not timer.cancelled():
                return timer

    @staticmethod
    def fire(timer: asyncio.TimerHandle) -> None:
        """Run the timer callback at its boundary, without waiting for wall time."""
        assert not timer.cancelled()
        timer._run()
        timer.cancel()


async def eventually(condition: Callable[[], bool]) -> None:
    """Yield to the loop until ``condition`` holds."""

    async def poll() -> None:
        while not condition():
            await asyncio.sleep(0.005)  # noqa: TID251 -- generic polling helper has no event source

    await asyncio.wait_for(poll(), HANG_GUARD_S)


class ManualClock:
    """A monotonic clock that moves only when told to, or when code under test sleeps on it."""

    def __init__(self) -> None:
        self._now = 1000.0
        self._lock = threading.Lock()
        self._timers: list[_ManualTimer] = []

    def monotonic(self) -> float:
        return self._now

    def advance(self, seconds: float) -> None:
        """Move time, then fire the timers that came due on the calling thread."""
        with self._lock:
            self._now += seconds
            due = [timer for timer in self._timers if timer.due <= self._now]
            self._timers = [timer for timer in self._timers if timer.due > self._now]
        for timer in due:
            timer.function()

    sleep = advance

    def install(self, monkeypatch: Any, module: Any) -> None:
        """Replace the ``time`` and ``threading.Timer`` that ``module`` sees, and nothing else."""
        clock = self

        class Threading:
            Timer = staticmethod(lambda interval, function: _ManualTimer(clock, interval, function))

            def __getattr__(self, name: str) -> Any:
                return getattr(threading, name)

        monkeypatch.setattr(module, "time", self)
        monkeypatch.setattr(module, "threading", Threading())


class _ManualTimer:
    daemon = False

    def __init__(self, clock: ManualClock, interval: float, function: Callable[[], None]) -> None:
        self._clock = clock
        self.due = clock.monotonic() + interval
        self.function = function

    def start(self) -> None:
        with self._clock._lock:
            self._clock._timers.append(self)

    def cancel(self) -> None:
        with self._clock._lock:
            if self in self._clock._timers:
                self._clock._timers.remove(self)


class ObservedCoordinator(MemoryCoordinator):
    """Leases on a manual clock, renewed by the production heartbeat thread in real time.

    A lease expires only when a test advances the clock, so a heartbeat thread that the
    machine schedules late cannot lose one.
    """

    def __init__(self, *, lease_ttl_seconds: float = 0.15) -> None:
        super().__init__(lease_ttl_seconds=lease_ttl_seconds)
        self.now = 100.0
        self.renewed = threading.Event()
        self.renewal_threads: list[threading.Thread] = []

    def _expires_at(self) -> float:
        return self.now + self.lease_ttl_seconds

    def _active(self, lease: TurnLease | LeaderLease | None) -> bool:
        return lease is not None and lease.expires_at > self.now

    def advance(self, seconds: float) -> None:
        with self._lock:
            self.now += seconds

    def expire_leases(self) -> None:
        self.advance(self.lease_ttl_seconds + 0.02)

    def wait_until_renewed(self, turn_id: str | None = None) -> None:
        """Block until the lease of ``turn_id`` (default: the leader's) is renewed as of now.

        It blocks the event loop on purpose: only a renewal thread can satisfy it.
        """
        while True:
            with self._lock:
                lease = self._leader if turn_id is None else self._turn_leases[turn_id]
                assert self._active(lease), "The lease expired before it was renewed"
                if lease.expires_at >= self._expires_at():
                    return
            assert self.renewed.wait(HANG_GUARD_S), "The heartbeat stopped renewing"
            self.renewed.clear()

    @contextmanager
    def lease_renewal(self, lease):
        self.renewal_threads.append(threading.current_thread())
        with super().lease_renewal(lease) as renew:

            def observed():
                result = renew()
                self.renewed.set()
                return result

            yield observed


def assert_scales_linearly(
    run: Callable[[str], Any], build: Callable[[int], str], size: int, *, rounds: int = 5
) -> None:
    """Fail when ``run`` grows clearly faster than its input between ``size / 8`` and ``size``.

    Eight times the input costs about 8 times as much when linear and 64 times when
    quadratic; the limit sits between them. CPU time of this thread ignores the time other
    processes hold the core, and the best of several rounds drops the disturbed ones.
    """
    small, large = build(size // 8), build(size)
    best_small = best_large = float("inf")
    for _ in range(rounds):
        # The short run is brief: repeat it so that the clock resolves it.
        best_small = min(best_small, *(_cpu_seconds(run, small) for _ in range(4)))
        best_large = min(best_large, _cpu_seconds(run, large))
        if best_large < 24 * best_small:
            return
    raise AssertionError(
        f"8x the input took {best_large / best_small:.0f}x the time "
        f"({best_small:.6f}s -> {best_large:.6f}s)"
    )


def _cpu_seconds(run: Callable[[str], Any], content: str) -> float:
    start = time.thread_time()
    run(content)
    return time.thread_time() - start
