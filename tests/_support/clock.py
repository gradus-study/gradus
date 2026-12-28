# MIT-licensed project file (not derived from DeepTutor sources).
"""Test clocks for code that accepts a clock dependency."""

from __future__ import annotations


class SimClock:
    """Manually advanced clock for tests."""

    def __init__(self, start: float = 0.0) -> None:
        self._t = float(start)

    def now(self) -> float:
        return self._t

    def set(self, t: float) -> None:
        self._t = float(t)

    def advance(self, dt: float) -> float:
        self._t += float(dt)
        return self._t
