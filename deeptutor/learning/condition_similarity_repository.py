"""Capture first-event candidates, never scan old records for backfill."""

from __future__ import annotations

import json
import sqlite3
from typing import Literal

from deeptutor.learning.condition_pair_repository import ConditionPairRepository, ConditionRef


class ConditionSimilarityRepository:
    """Borrow the caller's connection; all writes require its transaction."""

    def __init__(self, connection: sqlite3.Connection) -> None:
        self._connection = connection
        self._pairs = ConditionPairRepository(connection)

    def enqueue(
        self,
        *,
        user_id: str,
        path_id: str,
        kp_id: str,
        version: str,
        kind: Literal["written", "evidence"],
        numbers: set[str] | None = None,
    ) -> None:
        """Freeze candidates at a genuine first event, including negative evidence."""
        if not self._connection.in_transaction:
            raise RuntimeError("similarity events require a transaction")
        self.discard_stale(user_id)
        endpoints = self._endpoints(user_id)
        sources = [
            ref
            for ref in endpoints
            if ref.path_id == path_id
            and ref.kp_id == kp_id
            and ref.conditions_version == version
            and (numbers is None or ref.condition_id in numbers)
        ]
        for ref in sources:
            if kind == "evidence" and not self._pairs._evidence(user_id, ref):
                continue
            for other in endpoints:
                target, reference = (ref, other) if kind == "written" else (other, ref)
                if (
                    target.course_id == reference.course_id
                    or not self._pairs._evidence(user_id, reference)
                    or self._pairs.has_decision(user_id=user_id, target=target, reference=reference)
                ):
                    continue
                # Automatic rowids can be reused after deletion of the last candidate.
                # Keep the pointer's incarnation distinct without retaining event history.
                self._connection.execute(
                    """INSERT OR IGNORE INTO condition_similarity_jobs
                       (rowid,user_id,target,reference) VALUES (random(),?,?,?)""",
                    (user_id, target.model_dump_json(), reference.model_dump_json()),
                )

    def pending(self, user_id: str) -> list[tuple[ConditionRef, ConditionRef]]:
        return [
            (
                ConditionRef.model_validate_json(row["target"]),
                ConditionRef.model_validate_json(row["reference"]),
            )
            for row in self._connection.execute(
                """SELECT target,reference FROM condition_similarity_jobs
                   WHERE user_id=? ORDER BY target,reference""",
                (user_id,),
            )
        ]

    def discard_stale(self, user_id: str) -> None:
        """Drop pointers, not decisions, when either definition or source is gone.

        Called before a new judgement writes evidence, so a source reappearing
        under the same version cannot inherit an obsolete queue entry.
        """
        if not self._connection.in_transaction:
            raise RuntimeError("similarity cleanup requires a transaction")
        for target, reference in self.pending(user_id):
            if self.materials(user_id, target, reference) is None:
                self._connection.execute(
                    "DELETE FROM condition_similarity_jobs WHERE user_id=? AND target=? AND reference=?",
                    (user_id, target.model_dump_json(), reference.model_dump_json()),
                )

    def evidenced_numbers(
        self,
        user_id: str,
        path_id: str,
        kp_id: str,
        version: str,
    ) -> set[str]:
        """Do not confuse matching point ids in different courses."""
        return {
            ref.condition_id
            for ref in self._endpoints(user_id)
            if ref.path_id == path_id
            and ref.kp_id == kp_id
            and ref.conditions_version == version
            and self._pairs._evidence(user_id, ref)
        }

    def attempt_state(
        self, user_id: str, target: ConditionRef, reference: ConditionRef
    ) -> tuple[int, int] | None:
        """The completion watermark belongs only to this queue incarnation."""
        row = self._connection.execute(
            """SELECT rowid,finished_at_ns FROM condition_similarity_jobs
               WHERE user_id=? AND target=? AND reference=?""",
            (user_id, target.model_dump_json(), reference.model_dump_json()),
        ).fetchone()
        return (int(row[0]), int(row[1])) if row is not None else None

    def materials(
        self, user_id: str, target: ConditionRef, reference: ConditionRef
    ) -> tuple[tuple[str, str, str], tuple[str, str, str]] | None:
        """Revalidate both definitions and the surviving, course-scoped source."""
        row = self._connection.execute(
            """SELECT 1 FROM condition_similarity_jobs
               WHERE user_id=? AND target=? AND reference=?""",
            (user_id, target.model_dump_json(), reference.model_dump_json()),
        ).fetchone()
        if (
            row is None
            or target.course_id == reference.course_id
            or self._pairs.has_decision(user_id=user_id, target=target, reference=reference)
        ):
            return None
        destination = self._pairs._definition(user_id, target)
        source = self._pairs._definition(user_id, reference)
        if destination is None or source is None or not self._pairs._evidence(user_id, reference):
            return None
        return destination, source

    def finish(
        self,
        user_id: str,
        target: ConditionRef,
        reference: ConditionRef,
        decision: bool | None,
        *,
        generation: int | None,
        now: float,
        finished_at_ns: int | None = None,
    ) -> None:
        """Remove completed or stale pointers; never fabricate a negative decision."""
        if not self._connection.in_transaction:
            raise RuntimeError("similarity results require a transaction")
        state = self.attempt_state(user_id, target, reference)
        if generation is None or state is None or state[0] != generation:
            return
        if finished_at_ns is not None:
            self._connection.execute(
                """UPDATE condition_similarity_jobs SET finished_at_ns=MAX(finished_at_ns,?)
                   WHERE user_id=? AND rowid=?""",
                (finished_at_ns, user_id, generation),
            )
        live = self.materials(user_id, target, reference) is not None
        # An old worker may have read stale material before a new source recreated this key.
        if decision is None and live:
            return
        if decision is not None and live:
            self._pairs.save_decision(
                user_id=user_id,
                target=target,
                reference=reference,
                is_similar=decision,
                now=now,
            )
        self._connection.execute(
            """DELETE FROM condition_similarity_jobs
               WHERE user_id=? AND target=? AND reference=?""",
            (user_id, target.model_dump_json(), reference.model_dump_json()),
        )

    def _endpoints(self, user_id: str) -> list[ConditionRef]:
        result = []
        for row in self._connection.execute(
            """SELECT c.course_id,c.path_id,p.state_json FROM tm_courses c
               JOIN mastery_paths p ON p.path_id=c.path_id WHERE c.user_id=?""",
            (user_id,),
        ):
            for module in json.loads(row["state_json"]).get("modules", []):
                for point in module.get("knowledge_points", []):
                    if point.get("objective_conditions_status") != "ok" or not point.get(
                        "objective_conditions_version"
                    ):
                        continue
                    for number in range(1, len(point.get("objective_conditions", [])) + 1):
                        result.append(
                            ConditionRef(
                                course_id=row["course_id"],
                                path_id=row["path_id"],
                                kp_id=point["id"],
                                conditions_version=point["objective_conditions_version"],
                                condition_id=str(number),
                            )
                        )
        return result
