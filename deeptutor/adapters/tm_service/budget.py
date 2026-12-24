"""Cumulative timing budget for waits on the upstream tm-service."""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

import asyncio
from collections.abc import Awaitable
import time
from typing import TypeVar

_T = TypeVar("_T")


class UpstreamWaitBudget:
    """Consume a fixed budget only while an upstream await is pending."""

    def __init__(self, total_seconds: float) -> None:
        self._remaining_seconds = max(0.0, float(total_seconds))

    @property
    def remaining_seconds(self) -> float:
        return self._remaining_seconds

    async def await_upstream(self, awaitable: Awaitable[_T]) -> _T:
        if self._remaining_seconds <= 0:
            close = getattr(awaitable, "close", None)
            if callable(close):
                close()
            raise TimeoutError

        started = time.monotonic()
        try:
            async with asyncio.timeout(self._remaining_seconds):
                return await awaitable
        finally:
            elapsed = time.monotonic() - started
            self._remaining_seconds = max(0.0, self._remaining_seconds - elapsed)


__all__ = ["UpstreamWaitBudget"]
