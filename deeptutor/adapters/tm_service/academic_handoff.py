# MIT-licensed project file (not derived from DeepTutor sources).
"""Receive a turn that teaching passes on to academic affairs (tm.stream_event.v11)."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from .errors import TmServiceError, sanitize_text

EVENT_TYPE = "handoff"
MAX_REQUEST_CHARS = 800
#: What teaching may report before it passes the turn on. The other stages speak of an explanation.
_STAGES = ("progress_review", "planning", "retrieval")


class AcademicHandoff:
    """Checks the lines of one turn: status lines, then one ``handoff``, then ``done`` as the last.

    JSON Schema cannot express the order, so the receiver has to. A turn without a ``handoff`` is
    not restricted here.
    """

    def __init__(self, *, enabled: bool, token: str) -> None:
        self._enabled = enabled
        self._token = token
        self._explaining = False
        #: What the student wants, in the words of teaching; empty while the turn is not passed on.
        self.request = ""

    def observe(self, event_type: str, data: Mapping[str, Any]) -> None:
        """Take one line before it is processed; raise if it breaks a turn that is passed on."""
        if self.request:
            if event_type != "done":
                raise self.broken("a handoff must be followed by done")
        elif event_type == EVENT_TYPE:
            if self._explaining:
                raise self.broken("a handoff cannot follow parts of an explanation")
            raw = data.get("request")
            request = (
                sanitize_text(raw, secrets=(self._token,), limit=MAX_REQUEST_CHARS)
                if isinstance(raw, str) and len(raw) <= MAX_REQUEST_CHARS
                else ""
            )
            if set(data) != {"request"} or not request:
                raise self.broken("handoff event is malformed")
            if not self._enabled:
                raise TmServiceError(
                    "tm_service_config", "handoff received while TM_SERVICE_ACCEPT_HANDOFF is off"
                )
            self.request = request
        elif event_type != "done" and not (event_type == "status" and data.get("stage") in _STAGES):
            self._explaining = True

    @staticmethod
    def broken(detail: str) -> TmServiceError:
        # Nothing was carried out yet, so the student can simply send the message again.
        return TmServiceError("tm_service_protocol", detail, retryable=True)


__all__ = ["EVENT_TYPE", "MAX_REQUEST_CHARS", "AcademicHandoff"]
