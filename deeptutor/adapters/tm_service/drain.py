"""Bounded drain for protocol events received after a valid done event."""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterable
from typing import Any

from .errors import TmServiceError

POST_DONE_DRAIN_SECONDS = 1.0


class PostDoneDrain:
    """Count and discard post-done events without changing turn success.

    Event types listed in ``rejected_types`` are counted separately: a
    ``practice_request`` after ``done`` breaks the turn contract,
    so the caller turns that count into a protocol error.
    """

    def __init__(self, rejected_types: frozenset[str] = frozenset()) -> None:
        self.rejected_types = rejected_types
        self.rejected = 0
        self.rejected_seen: set[str] = set()

    async def drain(self, events: AsyncIterable[dict[str, Any]]) -> int:
        count = 0
        try:
            async with asyncio.timeout(POST_DONE_DRAIN_SECONDS):
                async for event in events:
                    count += 1
                    if isinstance(event, dict) and event.get("type") in self.rejected_types:
                        self.rejected += 1
                        self.rejected_seen.add(event["type"])
        except (TimeoutError, TmServiceError):
            pass
        return count


__all__ = ["POST_DONE_DRAIN_SECONDS", "PostDoneDrain"]
