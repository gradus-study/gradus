"""Clocks for the incremental queue.

The queue only ever calls ``clock.now()``; production uses :class:`SystemClock`,
tests use a simulated clock.
"""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

import time


class SystemClock:
    """Wall clock (seconds since the epoch)."""

    def now(self) -> float:
        return time.time()


class SimClock:
    """Manually advanced clock for tests and simulations."""

    def __init__(self, start: float = 0.0) -> None:
        self._t = float(start)

    def now(self) -> float:
        return self._t

    def set(self, t: float) -> None:
        self._t = float(t)

    def advance(self, dt: float) -> float:
        self._t += float(dt)
        return self._t
