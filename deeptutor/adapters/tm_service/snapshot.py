"""Read-only slim mastery snapshot sent to tm-service on every mastery turn.

The academic context owns the learner's record: tm-service never writes it and reads it each
turn only through this snapshot, attached as ``metadata.deeptutor.mastery_snapshot``. The snapshot follows
``deeptutor.mastery_snapshot.v4``: it carries facts, never teaching tiers or thresholds, and
no question text, answer key or explanation.

The view is derived from the knowledge-point learning record:

* ``current``: the point at the cursor (derived from turn facts), its learning objective, explanation state,
  measured mastery and its last five explanation turns, oldest first;
* ``prerequisites``: at most eight of the current point's prerequisite points, with the same point facts;
* ``previous``: the point taught before the current one (the latest explanation turn on another point),
  with that turn.

Older outlines have no learning objectives and often no prerequisites; their view carries
``learning_objective: null`` and an empty ``prerequisites`` list, as the contract allows. They are not
regenerated. A path whose outline is ``replan_required`` still yields no snapshot (the learner is asked to
re-plan it first). ``notation`` is best-effort: the live symbols and terms of the bound course, most
recently used first, at most 60; it is omitted when there is no bound course or the query fails.
"""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

from collections.abc import Callable, Mapping
import json
import logging
import sqlite3
from typing import Any

from deeptutor.adapters.tm_service.learning_draft_contract import (
    MASTERY_SNAPSHOT_V4,
    MasterySnapshotV4,
)
from deeptutor.learning.outline_graph import OutlineGraph

logger = logging.getLogger(__name__)

#: Stored teaching states (``PointTeachingState``) on the contract's explanation-state vocabulary.
_EXPLANATION_STATE = {
    "untaught": "not_started",
    "in_progress": "in_progress",
    "taught": "explained",
    "taught_qa": "explained_qa_only",
}


class MasterySnapshotBuilder:
    """Build the bounded, answer-free slim view of one mastery path."""

    SCHEMA = MASTERY_SNAPSHOT_V4
    MAX_PREREQUISITES = 8
    MAX_RECENT_TURNS = 5
    MAX_REVIEWS = 16
    MAX_NAME = 120
    MAX_NOTATION_ITEMS = 60
    #: Serialized size budget; notation rows are dropped from the end past it.
    MAX_BYTES = 32 * 1024

    def __init__(self, store: Any = None) -> None:
        self._store = store

    @classmethod
    def path_id_for(cls, metadata: Mapping[str, Any]) -> str:
        """The path a mastery turn runs on, or ``""`` when it is not one.

        A turn that carries a course block has a path only when the course is bound: an
        unbound teaching turn gets no snapshot.
        """
        if metadata.get("mastery_mode") is not True:
            return ""
        course = metadata.get("course")
        if isinstance(course, Mapping):
            if course.get("status") != "bound":
                return ""
            return str(course.get("path_id") or "").strip()
        return str(metadata.get("mastery_path_id") or "").strip()

    def build(self, path_id: str) -> dict[str, Any]:
        """Snapshot ``path_id``; an unreadable, empty or ``replan_required`` path yields an explicit status."""
        try:
            return self.build_strict(path_id)
        except Exception:
            logger.warning("mastery snapshot unavailable for path %s", path_id, exc_info=True)
            return self.unavailable(path_id)

    def unavailable(self, path_id: str) -> dict[str, Any]:
        return {"schema": self.SCHEMA, "path_id": path_id, "status": "unavailable"}

    def build_strict(
        self, path_id: str, *, course_id: str = "", session_id: str = ""
    ) -> dict[str, Any]:
        """Like ``build`` but a path that cannot be read, or a snapshot that fails the v4 shape, raises.

        A missing, empty or ``replan_required`` path is a normal ``unavailable`` answer, not an error.
        ``course_id``/``session_id`` scope the ``notation`` field: only the bound course's live items,
        with ``introduced_in_session`` judged against ``session_id``. An empty ``course_id`` omits the field.
        """
        progress = self._learning_store().load(path_id)
        return self._build_loaded(path_id, progress, course_id=course_id, session_id=session_id)

    def build_for_turn(
        self, path_id: str, *, course_id: str = "", session_id: str = ""
    ) -> tuple[bool, dict[str, Any] | None]:
        """Load a path once and return its re-plan status and snapshot for one turn."""
        progress = self._learning_store().load(path_id)
        if progress is not None and progress.replan_required:
            return True, None
        return (
            False,
            self._build_loaded(path_id, progress, course_id=course_id, session_id=session_id),
        )

    def _build_loaded(
        self,
        path_id: str,
        progress: Any,
        *,
        course_id: str,
        session_id: str,
    ) -> dict[str, Any]:
        if (
            progress is None
            or progress.replan_required
            or not OutlineGraph.points(progress.modules)
        ):
            return self.unavailable(path_id)
        snapshot = self.from_progress(progress)
        try:
            notation = self.notation_items(course_id=course_id, session_id=session_id)
        except Exception:  # noqa: BLE001 - notation is best-effort: it must never cost the learner an answer
            logger.warning("notation unavailable for course %s", course_id, exc_info=True)
            notation = []
        if notation:
            snapshot["notation"] = notation
        snapshot = self.bounded(snapshot)
        # The producer's own last check: what leaves here satisfies the v4 shape.
        MasterySnapshotV4.model_validate(snapshot)
        return snapshot

    def notation_items(self, *, course_id: str = "", session_id: str = "") -> list[dict[str, Any]]:
        """Section 3: the live notation of one course, ordered by ``last_used_at`` then first introduction.

        A null ``last_used_at`` sorts after every row that has one; ties break on the first
        introduction time, descending, read from ``tm_turn_records.created_at`` of ``first_turn_id``'s turn.
        """
        if not course_id:
            return []
        from deeptutor.learning.service import LearningService

        rows = LearningService(self._learning_store()).notation_items(
            course_id, self.MAX_NOTATION_ITEMS
        )
        return [self._notation_item(row, session_id) for row in rows]

    @staticmethod
    def _notation_item(row: sqlite3.Row, session_id: str) -> dict[str, Any]:
        """One wire item: the eight ``notation[]`` fields, strings even when empty (the reader handles missing fields)."""
        last_used = row["last_used_at"]
        first_session = str(row["first_session_id"] or "")
        return {
            "kind": str(row["kind"]),
            "norm_key": str(row["norm_key"]),
            "symbol": str(row["symbol"] or ""),
            "meaning": str(row["meaning"] or ""),
            "term_zh": str(row["term_zh"] or ""),
            "term_en": str(row["term_en"] or ""),
            "introduced_in_session": bool(session_id) and first_session == session_id,
            "last_used_at": None if last_used is None else float(last_used),
        }

    def bounded(self, snapshot: dict[str, Any]) -> dict[str, Any]:
        """Drop trailing notation rows until the snapshot fits ``MAX_BYTES``.

        The point facts are bounded by the contract (one current point, eight prerequisites, one previous
        point, five turns of bounded summaries), so notation, ordered most recently used first, is the only
        part that can grow: the trim loses the coldest items first.
        """
        notation = snapshot.get("notation") or []
        while (
            len(json.dumps(snapshot, ensure_ascii=False).encode("utf-8")) > self.MAX_BYTES
            and notation
        ):
            notation.pop()
        return snapshot

    def from_progress(self, progress: Any) -> dict[str, Any]:
        """The ready v4 view of a loaded path whose point records are projected."""
        from deeptutor.learning.objective_conditions import ObjectiveConditions
        from deeptutor.learning.service import LearningService
        from deeptutor.learning.turn_focus import TurnFocusProjection

        # Disabled reads must not open the student-model repositories.
        records = (
            LearningService(self._learning_store()).condition_records
            if ObjectiveConditions.enabled()
            else None
        )
        assessments: dict[tuple[str, str], Any] = {}

        def assessment_for(kp: Any) -> Any:
            if (
                records is None
                or kp.objective_conditions_status != "ok"
                or not kp.objective_conditions_version
            ):
                return None
            key = (kp.id, kp.objective_conditions_version)
            if key not in assessments:
                assessments[key] = records.read_mastery(
                    kp.id, kp.objective_conditions_version, conditions=kp.objective_conditions
                )
            return assessments[key]

        located = {
            kp.id: (module, kp)
            for module in sorted(progress.modules, key=lambda item: item.order)
            for kp in module.knowledge_points
        }
        turns = self._explanation_turns(progress, located)
        states = progress.point_learning_states
        cursor = TurnFocusProjection.derive_cursor(progress)
        current = None
        prerequisites: list[dict[str, Any]] = []
        previous = None
        module_id = module_title = None
        if cursor in located:
            module, kp = located[cursor]
            module_id, module_title = module.id, str(module.name or "")[: self.MAX_NAME]
            current = {
                **self._point(kp, states, assessment_for, current=True),
                "recent_turns": [
                    self._turn(record) for record in turns.get(kp.id, [])[-self.MAX_RECENT_TURNS :]
                ],
            }
            prerequisite_ids = [
                ref for ref in OutlineGraph.requires(kp) if ref in located and ref != kp.id
            ][: self.MAX_PREREQUISITES]
            prerequisites = [
                self._point(located[ref][1], states, assessment_for) for ref in prerequisite_ids
            ]
            previous = self._previous(turns, located, cursor, assessment_for)
        reviews = sorted(progress.review_queue, key=lambda task: task.due_at)
        return {
            "schema": self.SCHEMA,
            "status": "ready",
            "path_id": progress.book_id,
            "path_revision": progress.version,
            "current": current,
            "prerequisites": prerequisites,
            "previous": previous,
            "module_id": module_id,
            "module_title": module_title,
            "review_due": [
                {
                    "knowledge_point_id": task.knowledge_point_id,
                    "due_at": float(task.due_at),
                    "priority": int(task.priority),
                    "reason": str(task.reason or "")[:120],
                }
                for task in reviews[: self.MAX_REVIEWS]
            ],
            "last_attempt": self._last_attempt(progress),
        }

    @staticmethod
    def _explanation_turns(
        progress: Any, located: Mapping[str, Any]
    ) -> dict[str, list[dict[str, Any]]]:
        """Explanation turns per outline point, oldest first, in the order the cursor reads them."""
        records = [
            record
            for record in progress._point_records
            if record.get("entry_type") == "teaching_turn" and record.get("kp_id") in located
        ]
        records.sort(
            key=lambda record: (
                float(record.get("turn_created_at", record["occurred_at"])),
                int(record.get("turn_order") or 0),
                int(record.get("id") or 0),
            )
        )
        turns: dict[str, list[dict[str, Any]]] = {}
        for record in records:
            turns.setdefault(str(record["kp_id"]), []).append(record)
        return turns

    def _previous(
        self,
        turns: Mapping[str, list[dict[str, Any]]],
        located: Mapping[str, Any],
        cursor: str,
        assessment_for: Callable[[Any], Any],
    ) -> dict[str, Any] | None:
        """The point of the latest explanation turn that is not on the current point."""
        latest = max(
            (records[-1] for kp_id, records in turns.items() if kp_id != cursor and records),
            key=lambda record: (
                float(record.get("turn_created_at", record["occurred_at"])),
                int(record.get("turn_order") or 0),
                int(record.get("id") or 0),
            ),
            default=None,
        )
        if latest is None:
            return None
        _module, kp = located[str(latest["kp_id"])]
        return {
            "kp_id": kp.id,
            "name": str(kp.name or "")[: self.MAX_NAME],
            "learning_objective": kp.learning_objective or None,
            "mastery": self._mastery_fact(assessment_for(kp)),
            "last_turn": self._turn(latest),
        }

    def _point(
        self,
        kp: Any,
        states: Mapping[str, str],
        assessment_for: Callable[[Any], Any],
        *,
        current: bool = False,
    ) -> dict[str, Any]:
        assessment = assessment_for(kp)
        point = {
            "kp_id": kp.id,
            "name": str(kp.name or "")[: self.MAX_NAME],
            "learning_objective": kp.learning_objective or None,
            "explanation_state": _EXPLANATION_STATE[states[kp.id]],
            "mastery": self._mastery_fact(assessment),
        }
        if current:
            point["conditions"] = (
                [
                    {
                        "condition_id": view.condition_number,
                        "text": view.condition_text,
                        "attainment": view.attainment,
                        "evidence_count": view.evidence_count,
                        "last_date": view.last_date,
                    }
                    for view in assessment.condition_views
                ]
                if assessment is not None
                else []
            )
        return point

    @staticmethod
    def _mastery_fact(assessment: Any) -> dict[str, Any]:
        """Only the active condition version's persisted mastery is a measurement."""
        if assessment is None:
            return {"status": "unassessed"}
        return {
            "status": "partial"
            if assessment.mastery == "partially_mastered"
            else assessment.mastery
        }

    @staticmethod
    def _turn(record: Mapping[str, Any]) -> dict[str, Any]:
        return {
            "turn_id": str(record["turn_id"]),
            "session_id": str(record["session_id"]),
            "at": float(record["occurred_at"]),
            "relation": str(record["relation"]),
            "coverage": str(record["coverage"]),
            "learner_said": str(record["learner_said"]),
            "taught": str(record["taught"]),
        }

    @staticmethod
    def point_names(snapshot: Mapping[str, Any] | None) -> dict[str, str]:
        """``{kp_id: name}`` of every point a v4 snapshot names (current, prerequisites, previous)."""
        names: dict[str, str] = {}
        if not isinstance(snapshot, Mapping):
            return names
        points = [
            snapshot.get("current"),
            snapshot.get("previous"),
            *(snapshot.get("prerequisites") or []),
        ]
        for point in points:
            if isinstance(point, Mapping) and isinstance(point.get("kp_id"), str):
                names[point["kp_id"]] = str(point.get("name") or "")
        return names

    @staticmethod
    def _last_attempt(progress: Any) -> dict[str, Any] | None:
        for attempt in reversed(progress.quiz_attempts):
            if attempt.voided:
                continue
            return {
                "question_id": attempt.question_id,
                "knowledge_point_id": attempt.knowledge_point_id,
                "is_correct": bool(attempt.is_correct),
                "result": attempt.result or ("correct" if attempt.is_correct else "incorrect"),
                "independent": bool(attempt.independent),
                "timestamp": float(attempt.timestamp),
            }
        return None

    def _learning_store(self) -> Any:
        if self._store is None:
            from deeptutor.learning.storage import LearningStore

            self._store = LearningStore()
        return self._store


__all__ = ["MasterySnapshotBuilder"]
