"""Output-text deadlines and timing for one buffered model call."""

from __future__ import annotations

import asyncio
import math
import re
import time
from collections.abc import Awaitable, Callable
from typing import Any

_CJK_RE = re.compile(r"[　-鿿가-힯＀-￯]")
_EVENT_TYPES = frozenset({
    "response.created", "response.in_progress", "response.completed", "response.failed",
    "response.incomplete", "response.output_item.added", "response.output_item.done",
    "response.content_part.added", "response.content_part.done",
    "response.output_text.delta", "response.output_text.done",
    "response.reasoning.delta", "response.reasoning.done",
    "response.reasoning_text.delta", "response.reasoning_text.done",
    "response.reasoning_summary_text.delta", "response.reasoning_summary_text.done",
    "response.reasoning_summary_part.added", "response.reasoning_summary_part.done",
    "response.refusal.delta", "response.refusal.done", "error",
    "chat.delta", "chat.reasoning.delta", "chat.finish", "chat.usage",
})


class StreamTimeout(TimeoutError):
    """A local deadline, distinct from an upstream read timeout."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


class StreamWatchdog:
    """Keep absolute deadlines across connection setup and successive SSE events."""

    def __init__(self, first_token_timeout: float | None = None,
                 stall_timeout: float | None = None, call_timeout: float | None = None,
                 rate_window: float | None = None, min_text_rate: float | None = None) -> None:
        self.started = time.monotonic()
        self.first_timeout = first_token_timeout or 0.0
        self.stall_timeout = stall_timeout or 0.0
        self.call_timeout = call_timeout or 0.0
        self.rate_window = rate_window or 0.0
        self.min_text_rate = min_text_rate or 0.0
        self.first_delta: float | None = None
        self.first_reasoning: float | None = None
        self.last_reasoning: float | None = None
        self.first_text: float | None = None
        self.last_text: float | None = None
        self.last_progress: float | None = None
        self.last_event_type = "none"
        self.last_event_at: float | None = None
        self.finished: float | None = None
        self._text_cjk = 0
        self._text_other = 0
        self._rate_checked = False

    def event(self, event_type: Any) -> None:
        self.last_progress = self.last_event_at = time.monotonic()
        # Unknown upstream values can contain arbitrary text; never log them verbatim.
        self.last_event_type = event_type if isinstance(event_type, str) and event_type in _EVENT_TYPES else "unknown"

    def timeout_log_fields(self) -> dict[str, str | float | None]:
        return {
            "last_event_type": self.last_event_type,
            "seconds_since_last_event": (None if self.last_event_at is None
                                         else time.monotonic() - self.last_event_at),
        }

    def delta(self, *, text: bool | str = False, reasoning: bool = False) -> None:
        now = time.monotonic()
        self.last_progress = now
        if self.first_delta is None:
            self.first_delta = now
        if reasoning:
            # Nonempty reasoning proves the model is working before answer text exists.
            # Keep first_text separate so answer timing and rate estimates stay accurate.
            if self.first_reasoning is None:
                self.first_reasoning = now
            self.last_reasoning = now
        if text:
            if self.first_text is None:
                self.first_text = now
            self.last_text = now
            if isinstance(text, str):
                cjk = len(_CJK_RE.findall(text))
                self._text_cjk += cjk
                self._text_other += len(text) - cjk
            else:
                # Direct callers that only report a boolean still get a conservative
                # one-character estimate; model consumers pass the actual text.
                self._text_other += 1

    @property
    def text_tokens(self) -> int:
        """Match the repository's rough estimate: one CJK char or four other chars."""
        return self._text_cjk + math.ceil(self._text_other / 4)

    def text_rate(self, now: float | None = None) -> float:
        if self.first_text is None:
            return float("inf")
        elapsed = (time.monotonic() if now is None else now) - self.first_text
        if elapsed <= 0:
            return float("inf")
        return self.text_tokens / elapsed

    async def wait(self, operation: Callable[[], Awaitable[Any]]) -> Any:
        if (self.first_text is not None and not self._rate_checked
                and self.rate_window > 0 and self.min_text_rate > 0
                and time.monotonic() >= self.first_text + self.rate_window):
            if self.text_rate() < self.min_text_rate:
                raise StreamTimeout("slow_stream")
            self._rate_checked = True
        deadlines = []
        if self.first_text is None and self.first_timeout > 0:
            # Before answer text, the first-text window slides with each nonempty reasoning
            # delta. Keepalive or metadata events alone must not hold the call open until
            # the total cap, so they move the stall clock but not this one.
            since = self.last_reasoning if self.last_reasoning is not None else self.started
            deadlines.append((since + self.first_timeout, "first_text_timeout"))
        if ((self.first_text is not None or self.first_reasoning is not None)
                and self.last_progress is not None and self.stall_timeout > 0):
            deadlines.append((self.last_progress + self.stall_timeout, "stall"))
        if self.call_timeout > 0:
            deadlines.append((self.started + self.call_timeout, "call_timeout"))
        if not deadlines:
            return await operation()
        deadline, reason = min(deadlines)
        if time.monotonic() >= deadline:
            raise StreamTimeout(reason)
        # timeout_at cancels in this task, preserving usage ContextVars and caller cancellation.
        timer = asyncio.timeout_at(deadline)
        try:
            async with timer:
                return await operation()
        except TimeoutError:
            if timer.expired():
                raise StreamTimeout(reason) from None
            raise

    def finish(self) -> None:
        if self.finished is None:
            self.finished = time.monotonic()

    def log_fields(self) -> dict[str, float | None]:
        return {
            "first_delta_seconds": None if self.first_delta is None else self.first_delta - self.started,
            "first_text_seconds": None if self.first_text is None else self.first_text - self.started,
            "response_seconds": (self.finished if self.finished is not None else time.monotonic()) - self.started,
        }
