"""Pipe ``practice_request`` callbacks mapped to wire events.

The Pipe emits at most one practice request per turn through its event
emitter. This relay is the service boundary for it: it accepts one, refuses a
second, and refuses any payload that carries an answer, key or explanation,
so an answer can never reach DeepTutor on the practice channel.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from .contracts import PRACTICE_ANSWER_KEYS, carries_practice_answer
from .schemas import StreamEvent


class PracticeRelayError(ValueError):
    """The Pipe produced a practice request that must not leave the service."""


class PracticeEventRelay:
    """Per-turn validator for ``practice_request`` emitter events."""

    EVENT_TYPE = "practice_request"
    ANSWER_KEYS = PRACTICE_ANSWER_KEYS

    def __init__(self) -> None:
        self.sent = 0

    def map(self, event: Mapping[str, Any]) -> StreamEvent | None:
        """Wire event for a practice request, ``None`` for any other event type."""
        if event.get("type") != self.EVENT_TYPE:
            return None
        data = event.get("data")
        if not isinstance(data, Mapping):
            raise PracticeRelayError("practice_request data must be an object")
        if self.sent:
            raise PracticeRelayError("more than one practice_request in a turn")
        if self._carries_answer(data):
            raise PracticeRelayError("practice_request must not carry an answer")
        self.sent += 1
        return StreamEvent(type=self.EVENT_TYPE, data=dict(data))

    @classmethod
    def _carries_answer(cls, value: Any) -> bool:
        return carries_practice_answer(value)
