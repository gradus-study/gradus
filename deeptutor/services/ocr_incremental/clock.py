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
