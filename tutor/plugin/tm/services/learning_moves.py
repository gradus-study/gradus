"""Learning events from planner-selected moves."""

from __future__ import annotations

import logging
from typing import Any, Dict, List, Optional

from .moves import MOVES

log = logging.getLogger("teaching_manifold")


class LearningMoveEmitter:
    """Decides and emits the move events of one turn (``self._p`` = the Pipe facade)."""

    def __init__(self, owner: Any) -> None:
        self._p = owner
    def begin_turn(self, metadata: Any) -> None:
        """Retain the turn hook for callers; learning events need no snapshot-derived label."""

    # ---- events ------------------------------------------------------------------------------------------

    def event_data(self, move: object, source: str) -> Optional[Dict[str, Any]]:
        """Emit the planner-selected move with the existing event fields."""
        move = str(move or "")
        if move not in MOVES:
            return None
        data: Dict[str, Any] = {"move": move, "phase": MOVES[move]}
        data["event_type"] = "move_executed"
        data["payload"] = {"kind": move, "source": source}
        return data

    async def emit(self, emitter: Any, move: object, source: str) -> None:
        """Emit the turn's events unless the valve is off; never raises (a failed event must not affect the turn)."""
        if not (emitter and getattr(self._p.valves, "emit_learning_events", True)):
            return
        events: List[Dict[str, Any]] = []
        try:
            data = self.event_data(move, source)
            if data is None:
                self._p._log("info", "learning_event_skip", reason="no_planned_move")
            else:
                events.append(data)
        except Exception as e:  # noqa: BLE001
            log.warning("learning_event build failed (ignored): %s: %s", type(e).__name__, e)
        for data in events:
            try:
                await emitter({"type": "learning_event", "data": data})
            except Exception as e:  # noqa: BLE001
                log.warning("learning_event emit failed (ignored): %s: %s", type(e).__name__, e)
