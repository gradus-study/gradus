"""The turn's snapshot knowledge points and its one ``turn_focus`` event.

``dialogue_focus`` decides what the event says; this module freezes the points it may name and
hands the event to the learning-event relay at most once.
"""

from __future__ import annotations

from collections.abc import Mapping
import logging
from typing import Any

from .snapshot_view import MasterySnapshotView
from .turn_focus_reporting import focus_candidates

log = logging.getLogger("teaching_manifold")


class TurnFocus:
    """The points and the event of one turn (``self._p`` = the Pipe facade)."""

    def __init__(self, owner: Any) -> None:
        self._p = owner
        self.view = MasterySnapshotView()
        self.candidates: dict[str, dict[str, Any]] = {}
        self._emitted = False

    def begin_turn(self, metadata: Any) -> None:
        """Collect this turn's real candidates: the snapshot v3 points (prerequisites, previous, current).

        No ready snapshot means no candidates, and so no event.
        """
        self.view = MasterySnapshotView.from_metadata(metadata)
        self.candidates = focus_candidates(self.view)
        self._emitted = False

    async def emit_data(self, emitter: Any, data: Mapping[str, Any]) -> bool:
        """Buffer an already validated event; at most one per turn."""
        if self._emitted or not emitter or not getattr(self._p.valves, "emit_learning_events", True):
            self._log("info", "focus_suppressed:" + (
                "duplicate_report" if self._emitted else "emitter_unavailable" if not emitter else "valve_off"))
            return False
        self._emitted = True
        try:
            await emitter({"type": "learning_event", "data": data})
        except Exception as exc:  # noqa: BLE001 - a failed event must not affect the turn
            self._log("warning", "turn_focus_emit_failed", err=type(exc).__name__)
            self._log("info", "focus_suppressed:emit_failed")
            return False
        self._log("info", "turn_focus", points=len(data["payload"]["points"]),
                  navigation=data["payload"]["navigation"], kp=data["kp_id"] is not None)
        return True

    def _log(self, level: str, code: str, **kv: Any) -> None:
        try:
            self._p._log(level, code, **kv)
        except Exception:  # noqa: BLE001 - logging must not break the turn
            log.warning("turn_focus log failed: %s", code)


__all__ = ["TurnFocus"]
