# MIT-licensed project file (not derived from DeepTutor sources).
"""The points (要点) of a turn, sent once as ``turn_points`` and returned with later requests.

The app stores them with the reply and never shows them. Both directions pass through here, so the format is
checked in one place. The logs carry only counts and sizes, because points repeat what the student said.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Mapping
from typing import Any, List, Optional

from pydantic import ValidationError

from .schemas import TURN_POINTS_MAX_BYTES, StreamEvent, TurnPointsData, TurnRequest

log = logging.getLogger("tm_service.turn_points")


def _wire(model: TurnPointsData) -> dict[str, Any]:
    return model.model_dump(by_alias=True)


class TurnPointsRelay:
    """Validates the pipe's ``turn_points`` event and holds it until the turn has succeeded."""

    EVENT_TYPE = "turn_points"

    def __init__(self) -> None:
        self._data: Optional[dict[str, Any]] = None

    def handles(self, event: Mapping[str, Any]) -> bool:
        return event.get("type") == self.EVENT_TYPE

    def add(self, event: Mapping[str, Any]) -> bool:
        """Keep the first event; ``False`` (logged) when it was dropped."""
        if self._data is not None:
            log.warning("turn_points dropped: more than one in a turn")
            return False
        try:
            data = _wire(TurnPointsData.model_validate(event.get("data")))
            size = len(json.dumps(data, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode("utf-8"))
        except (TypeError, ValueError) as exc:   # a ValidationError is a ValueError; the other cases cannot be sent
            log.warning("turn_points dropped: %s", type(exc).__name__)
            return False
        if size > TURN_POINTS_MAX_BYTES:
            log.warning("turn_points dropped: %d bytes", size)
            return False
        self._data = data
        return True

    def flush(self) -> List[StreamEvent]:
        """The one ``turn_points`` event, or nothing."""
        if self._data is None:
            return []
        data, self._data = self._data, None
        return [StreamEvent(type=self.EVENT_TYPE, data=data)]


def readable_earlier_turns(turn: TurnRequest) -> List[dict[str, Any]]:
    """The request's ``earlier_turns`` whose points this tutor can read, oldest first.

    Stored points outlive the version that wrote them. One that cannot be read is left out, and the planner then
    has the turn's own text.
    """
    readable = []
    for item in turn.earlier_turns:
        try:
            points = _wire(TurnPointsData.model_validate(item.points))
        except ValidationError:
            continue
        readable.append({**item.model_dump(), "points": points})
    unread = len(turn.earlier_turns) - len(readable)
    if unread:
        log.warning("earlier turn points not readable: %d of %d", unread, len(turn.earlier_turns))
    return readable
