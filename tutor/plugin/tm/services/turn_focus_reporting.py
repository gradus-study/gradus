"""Turn-local point candidates and the conservative focus emission boundary."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
import json
import re
from typing import Any

from .academic_contracts import CODE_PATTERN, MAX_PAYLOAD_BYTES, TurnFocusPoint


def focus_candidates(view: Any) -> dict[str, dict[str, Any]]:
    """Freeze the snapshot v4 points (prerequisites, previous, current); ambiguous ids disable reporting."""
    if not view.active:
        return {}
    rows, seen = [], set()
    for point in view.points():
        pid = point.get("id")
        if not isinstance(pid, str) or not re.fullmatch(CODE_PATTERN, pid) or pid in seen:
            return {}
        seen.add(pid)
        rows.append({"id": pid, "name": point.get("name") or pid,
                     "objective": point.get("learning_objective"), "current": point.get("role") == "current",
                     "conditions": point.get("conditions", []) if point.get("role") == "current" else []})
    return {f"kp_{i}": row for i, row in enumerate(rows)}


def payload_size(points: Sequence[Mapping[str, Any]], navigation: str) -> int:
    return len(json.dumps({"points": list(points), "navigation": navigation},
                          ensure_ascii=False, separators=(",", ":")).encode("utf-8"))


def focus_event(points: Sequence[Mapping[str, Any]], action: str, *,
                candidate_ids: frozenset[str]) -> dict[str, Any] | None:
    """The event for these points and this navigation, or ``None`` when any part is invalid."""
    try:
        rows = [TurnFocusPoint.model_validate(p).model_dump() for p in points]
        ids = [p["kp_id"] for p in rows]
        if len(rows) > 4 or len(ids) != len(set(ids)) or not set(ids) <= candidate_ids:
            return None
        action = action if rows else "none"
        if action == "off_syllabus" or payload_size(rows, action) > MAX_PAYLOAD_BYTES:
            return None
        selected = next((p for p in rows if p["relation"] == "teach"), rows[0] if rows else None)
        return {"event_type": "turn_focus", "kp_id": selected["kp_id"] if selected else None,
                "payload": {"points": rows, "navigation": action}}
    except (ValueError, TypeError, UnicodeError):
        return None
