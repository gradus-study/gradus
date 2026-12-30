# MIT-licensed project file (not derived from DeepTutor sources).
"""The points (要点) of a teaching turn, taken from tm-service's ``turn_points`` event.

They are stored with the answer for the planner of later turns and never shown to the student, so nothing here
goes into the turn's own event stream. Only the tutor understands them: this side checks the format name and the
size. Contract: ``contracts/CONTRACTS.md``, schema ``tm.stream_event.v10``.
"""

from __future__ import annotations

from collections.abc import Mapping
import json
import logging
import re
from typing import Any

logger = logging.getLogger(__name__)

EVENT_TYPE = "turn_points"
#: The event data as compact UTF-8 JSON.
MAX_BYTES = 32 * 1024
_FORMAT = re.compile(r"tm\.turn_points\.v[1-9][0-9]*")


class TurnPoints:
    """The points of one turn; a bad event is dropped and never fails the turn."""

    def __init__(self) -> None:
        self._seen = False
        #: What to store with the answer; ``None`` when the tutor sent nothing usable.
        self.record: dict[str, Any] | None = None

    def accept(self, data: Any) -> None:
        """Keep the turn's first event."""
        if self._seen:
            logger.warning("tm-service sent more than one turn_points event; extra ignored")
            return
        self._seen = True
        name = data.get("schema") if isinstance(data, Mapping) else None
        if not isinstance(name, str) or not _FORMAT.fullmatch(name):
            logger.warning("tm-service turn_points event dropped: no format name")
            return
        try:
            # The next request repeats them, and JSON without NaN is all it can carry.
            text = json.dumps(data, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
            size = len(text.encode("utf-8"))
        except (TypeError, ValueError):
            logger.warning("tm-service turn_points event dropped: not valid JSON")
            return
        if size > MAX_BYTES:
            logger.warning("tm-service turn_points event dropped: %d bytes", size)
            return
        self.record = json.loads(text)


__all__ = ["EVENT_TYPE", "MAX_BYTES", "TurnPoints"]
