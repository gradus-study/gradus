"""Learning events from planner-selected moves."""

from __future__ import annotations

import logging
from collections.abc import Mapping
from typing import Any, Dict, List, Optional

from .move_engine import PRODUCTION_MOVES
from .moves import MOVES
from .practice import MasteryDifficulty, MasterySnapshotView

log = logging.getLogger("teaching_manifold")


class LearningMoveEmitter:
    """Decides and emits the move events of one turn (``self._p`` = the Pipe facade)."""

    def __init__(self, owner: Any) -> None:
        self._p = owner
        self._metadata: Any = None                        # request metadata; its mastery snapshot labels the difficulty

    def begin_turn(self, metadata: Any) -> None:
        """Keep this turn's request metadata for the production-move difficulty label."""
        self._metadata = metadata

    # ---- events ------------------------------------------------------------------------------------------

    def event_data(self, move: object, source: str) -> Optional[Dict[str, Any]]:
        """Emit the planner-selected move with the existing event fields."""
        move = str(move or "")
        if move not in MOVES:
            return None
        data: Dict[str, Any] = {"move": move, "phase": MOVES[move]}
        data["event_type"] = "move_executed"
        data["payload"] = {"kind": move, "source": source}
        if data["move"] in PRODUCTION_MOVES:
            difficulty = self._production_difficulty()
            if difficulty:
                data["payload"]["difficulty"] = difficulty
        return data

    def _target_view(self) -> Optional[MasterySnapshotView]:
        """The active snapshot view of the turn, or ``None``."""
        practice = getattr(self._p, "_practice", None)
        view = getattr(practice, "view", None)
        if view is None or not getattr(view, "active", False):
            view = MasterySnapshotView.from_metadata(self._metadata)
        return view if getattr(view, "active", False) else None

    def _target_point(self, view: Optional[MasterySnapshotView] = None) -> Optional[Mapping[str, Any]]:
        """The turn's focus knowledge point: the practice request's id, else the JEV focus.

        No name matching and no lowest-mastery fallback: without a JEV-chosen point the production
        move carries no difficulty label."""
        view = view or self._target_view()
        if view is None:
            return None
        practice = getattr(self._p, "_practice", None)
        request = getattr(practice, "request", None)
        kp_id = request.get("knowledge_point_id") if isinstance(request, Mapping) else None
        point = view.point_by_id(kp_id) if kp_id else None
        if point is not None:
            return point
        focus = getattr(self._p, "_turn_focus", None)
        return focus.point() if focus is not None else None

    def _production_difficulty(self) -> str:
        view = self._target_view()
        if view is None:
            return ""
        point = self._target_point(view)
        if point is None:
            return ""
        try:
            return MasteryDifficulty.target_level(point)
        except Exception:  # noqa: BLE001 - a bad snapshot must never break the event
            return ""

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

    async def emit_planned(self, emitter: Any, contract: Mapping[str, Any]) -> None:
        """Light templates are not planner-selected teaching moves."""
        # Salvaged steps are accepted tool plans too; _planner_ran only governs card progress.
        if not contract.get("_planner_tools") or not contract.get("_plan_steps"):
            return
        moves = contract.get("plan_step_moves") or ()
        if moves:
            await self.emit(emitter, moves[-1], "planner")
