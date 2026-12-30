"""Synthetic ``deeptutor.mastery_snapshot.v4`` builders for tests (no learner data).

Every builder returns a payload that validates against the published v4 schema, so a test never exercises a
shape the producer cannot send.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

SCHEMA = "deeptutor.mastery_snapshot.v4"
EXAMPLES = Path(__file__).resolve().parents[3] / "contracts" / "examples" / SCHEMA


def example(name: str) -> dict[str, Any]:
    """One published example: ``first_point``, ``mid_course``, ``off_cursor`` or ``unavailable``."""
    return json.loads((EXAMPLES / f"snapshot.{name}.json").read_text(encoding="utf-8"))


def mastery(level: float | None = None, status: str | None = None) -> dict[str, Any]:
    if status is None:
        status = "unassessed" if level is None else "mastered" if level >= 0.8 else "partial"
    mapped = {"untested": "unassessed", "learning": "partial"}
    return {"status": mapped.get(status, status)}


def turn(
    n: int = 0,
    *,
    relation: str = "teach",
    coverage: str = "partial",
    session: str = "s-syn",
    learner_said: str = "Synthetic learner sentence.",
    taught: str = "Synthetic taught sentence.",
) -> dict[str, Any]:
    return {
        "turn_id": f"t-{n}",
        "session_id": session,
        "at": 2000000000 + n,
        "relation": relation,
        "coverage": coverage,
        "learner_said": learner_said,
        "taught": taught,
    }


def prerequisite(
    kp_id: str,
    name: str,
    *,
    state: str = "explained",
    level: float | None = None,
    status: str | None = None,
    objective: str | None = None,
) -> dict[str, Any]:
    return {
        "kp_id": kp_id,
        "name": name,
        "learning_objective": objective,
        "explanation_state": state,
        "mastery": mastery(level, status),
    }


def current(
    kp_id: str,
    name: str,
    *,
    state: str = "in_progress",
    level: float | None = None,
    status: str | None = None,
    objective: str | None = None,
    recent_turns: Any = (),
) -> dict[str, Any]:
    return {
        **prerequisite(kp_id, name, state=state, level=level, status=status, objective=objective),
        "conditions": [],
        "recent_turns": list(recent_turns),
    }


def previous(
    kp_id: str, name: str, *, objective: str | None = None, last_turn: Any = None
) -> dict[str, Any]:
    return {
        "kp_id": kp_id,
        "name": name,
        "learning_objective": objective,
        "mastery": {"status": "unassessed"},
        "last_turn": last_turn,
    }


def snapshot(
    current_point: dict[str, Any] | None = None,
    prerequisites: Any = (),
    previous_point: dict[str, Any] | None = None,
    **extra: Any,
) -> dict[str, Any]:
    """A ready snapshot; ``extra`` sets optional v4 envelope keys such as notation and review_due."""
    out = {
        "schema": SCHEMA,
        "path_id": "p-syn",
        "status": "ready",
        "path_revision": 1,
        "module_id": "m-syn" if current_point else None,
        "module_title": "合成模块" if current_point else None,
        "current": current_point,
        "prerequisites": list(prerequisites),
        "previous": previous_point,
    }
    out.update(extra)
    return out


def unavailable() -> dict[str, Any]:
    return {"schema": SCHEMA, "path_id": "p-syn", "status": "unavailable"}


def metadata(snap: dict[str, Any] | None, **deeptutor: Any) -> dict[str, Any]:
    return {"deeptutor": {**deeptutor, "mastery_snapshot": snap}}
