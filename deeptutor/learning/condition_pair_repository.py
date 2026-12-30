"""Directed, versioned condition decisions; no model calls or lifecycle hooks."""

from __future__ import annotations

import json
import math
import sqlite3
from typing import Literal

from pydantic import BaseModel, ConfigDict

from deeptutor.learning.condition_store import ConditionRecordStore
from deeptutor.learning.turn_record_repository import Identifier


class ConditionRef(BaseModel):
    """One condition in one course's current outline, not a global concept."""

    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)

    course_id: Identifier
    path_id: Identifier
    kp_id: Identifier
    conditions_version: Identifier
    condition_id: Identifier


class RelatedCondition(BaseModel):
    """A reference only: never evidence for the target's mastery."""

    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)

    target: ConditionRef
    reference: ConditionRef
    course_name: str
    knowledge_point_name: str
    condition_text: str
    attainment: Literal["met_independently", "met_with_help", "not_met"]
    evidence_count: int
    last_date: str
    is_reference_only: Literal[True] = True


class ConditionPairRepository:
    """Borrow a connection; the caller owns scope, scheduling and transactions.

    All methods are synchronous: async callers must run the entire connection
    scope in a worker thread. Nothing here schedules work or backfills history.
    """

    def __init__(self, connection: sqlite3.Connection) -> None:
        self._connection = connection

    @staticmethod
    def _identity(ref: ConditionRef) -> tuple[str, ...]:
        return (
            ref.course_id,
            ref.path_id,
            ref.kp_id,
            ref.conditions_version,
            ref.condition_id,
        )

    def has_decision(self, *, user_id: str, target: ConditionRef, reference: ConditionRef) -> bool:
        """Include negative decisions; both first-event triggers share this key."""
        return (
            self._connection.execute(
                """SELECT 1 FROM condition_pairs WHERE user_id=?
               AND target_course_id=? AND target_path_id=? AND target_kp_id=?
               AND target_version=? AND target_condition_id=?
               AND reference_course_id=? AND reference_path_id=? AND reference_kp_id=?
               AND reference_version=? AND reference_condition_id=?""",
                (user_id, *self._identity(target), *self._identity(reference)),
            ).fetchone()
            is not None
        )

    def save_decision(
        self,
        *,
        user_id: str,
        target: ConditionRef,
        reference: ConditionRef,
        is_similar: bool,
        now: float,
    ) -> bool:
        """Insert a first decision, including 'not similar'; never overwrite.

        False means stale, unauthorized, unsupported, same-course, or replayed.
        Revalidate after the future JEV call, inside the caller's transaction.
        Failed judgements must not call this method. The shared unique key
        deduplicates racing successful saves; scheduling/model-call coalescing
        belongs to the future background caller.
        """
        if not self._connection.in_transaction:
            raise RuntimeError("condition pair writes require a caller-owned transaction")
        if not user_id.strip() or type(is_similar) is not bool or not math.isfinite(now):
            raise ValueError("nonempty user, boolean decision and finite time required")
        if (
            target.course_id == reference.course_id
            or self._definition(user_id, target) is None
            or self._definition(user_id, reference) is None
            or not self._evidence(user_id, reference)
        ):
            return False
        return (
            self._connection.execute(
                """INSERT INTO condition_pairs VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)
               ON CONFLICT DO NOTHING""",
                (
                    user_id,
                    *self._identity(target),
                    *self._identity(reference),
                    int(is_similar),
                    now,
                ),
            ).rowcount
            == 1
        )

    def list_related(
        self,
        *,
        user_id: str,
        course_id: str,
        path_id: str,
        kp_id: str,
        limit: int | None = 3,
    ) -> list[RelatedCondition]:
        """Read saved references, capped at three unless the caller defers the cap.

        Use no cap when owner-side source validation must precede truncation.
        Kept mastery states and self-reports are not live evidence. The query
        deliberately does not generate candidates or run similarity judgement.
        """
        rows = self._connection.execute(
            """SELECT * FROM condition_pairs WHERE user_id=? AND target_course_id=?
               AND target_path_id=? AND target_kp_id=? AND is_similar=1
               ORDER BY decided_at DESC, target_condition_id, reference_course_id,
                        reference_path_id, reference_kp_id, reference_version,
                        reference_condition_id""",
            (user_id, course_id, path_id, kp_id),
        )
        result = []
        seen: set[ConditionRef] = set()
        for row in rows:
            target = self._ref(row, "target")
            reference = self._ref(row, "reference")
            if reference in seen:
                continue
            definition = self._definition(user_id, reference)
            if self._definition(user_id, target) is None or definition is None:
                continue
            evidence = self._evidence(user_id, reference)
            if not evidence:
                continue
            seen.add(reference)
            latest = ConditionRecordStore._latest_by_condition(evidence)[reference.condition_id]
            result.append(
                RelatedCondition(
                    target=target,
                    reference=reference,
                    course_name=definition[0],
                    knowledge_point_name=definition[1],
                    condition_text=definition[2],
                    attainment=ConditionRecordStore._attainment(latest),
                    evidence_count=len(evidence),
                    last_date=max(item["turn_date"] for item in evidence),
                )
            )
            if limit is not None and len(result) >= limit:
                break
        return result

    def prune_invalid(self, *, user_id: str, path_id: str | None = None) -> int:
        """Physically discard stale decisions, including negative ones.

        Call after the source mutation in the same write transaction. A pair
        survives while its reference has any live evidence, irrespective of
        which conversation originally caused the similarity judgement.
        """
        if not self._connection.in_transaction:
            raise RuntimeError("condition pair cleanup requires a caller-owned transaction")
        rows = self._connection.execute(
            """SELECT * FROM condition_pairs WHERE user_id=?
               AND (? IS NULL OR target_path_id=? OR reference_path_id=?)""",
            (user_id, path_id, path_id, path_id),
        ).fetchall()
        removed = 0
        for row in rows:
            target = self._ref(row, "target")
            reference = self._ref(row, "reference")
            if (
                self._definition(user_id, target) is not None
                and self._definition(user_id, reference) is not None
                and self._evidence(user_id, reference)
            ):
                continue
            removed += self._connection.execute(
                """DELETE FROM condition_pairs WHERE user_id=?
                   AND target_course_id=? AND target_path_id=? AND target_kp_id=?
                   AND target_version=? AND target_condition_id=?
                   AND reference_course_id=? AND reference_path_id=? AND reference_kp_id=?
                   AND reference_version=? AND reference_condition_id=?""",
                (user_id, *self._identity(target), *self._identity(reference)),
            ).rowcount
        return removed

    @staticmethod
    def _ref(row: sqlite3.Row, prefix: str) -> ConditionRef:
        return ConditionRef(
            course_id=row[f"{prefix}_course_id"],
            path_id=row[f"{prefix}_path_id"],
            kp_id=row[f"{prefix}_kp_id"],
            conditions_version=row[f"{prefix}_version"],
            condition_id=row[f"{prefix}_condition_id"],
        )

    def _definition(self, user_id: str, ref: ConditionRef) -> tuple[str, str, str] | None:
        row = self._connection.execute(
            """SELECT c.canonical_name,p.state_json FROM tm_courses c
               JOIN mastery_paths p ON p.path_id=c.path_id
               WHERE c.user_id=? AND c.course_id=? AND c.path_id=?""",
            (user_id, ref.course_id, ref.path_id),
        ).fetchone()
        if row is None:
            return None
        for module in json.loads(row["state_json"]).get("modules", []):
            for point in module.get("knowledge_points", []):
                if (
                    point["id"] == ref.kp_id
                    and point.get("objective_conditions_status") == "ok"
                    and point.get("objective_conditions_version") == ref.conditions_version
                ):
                    for number, text in enumerate(point.get("objective_conditions", []), 1):
                        if str(number) == ref.condition_id:
                            return row["canonical_name"], point["name"], text
        return None

    def _evidence(self, user_id: str, ref: ConditionRef) -> list[sqlite3.Row]:
        # EXISTS avoids multiplying condition rows when a turn has several entries.
        # The learning-record join also disambiguates colliding point ids in courses.
        return self._connection.execute(
            """SELECT e.* FROM condition_records e
               WHERE e.user_id=? AND e.workspace_id=''
                 AND e.knowledge_point_id=? AND e.conditions_version=?
                 AND e.condition_number=?
                 AND EXISTS (SELECT 1 FROM point_learning_records r
                     WHERE r.user_id=e.user_id AND r.workspace_id=e.workspace_id
                       AND r.course_id=? AND r.path_id=? AND r.kp_id=e.knowledge_point_id
                       AND r.session_id=e.session_id AND r.turn_id=e.turn_id)
               ORDER BY e.turn_at,e.id""",
            (
                user_id,
                ref.kp_id,
                ref.conditions_version,
                ref.condition_id,
                ref.course_id,
                ref.path_id,
            ),
        ).fetchall()
