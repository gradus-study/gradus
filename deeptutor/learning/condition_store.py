"""Condition-level mastery records and the deterministic mastery calculator."""

from __future__ import annotations

from dataclasses import dataclass
import json
import sqlite3
from typing import Any, Iterable

from deeptutor.learning.db import LearningDatabase
from deeptutor.services.session.events import SessionScope

MASTERY_LEVELS = ("unassessed", "not_mastered", "partially_mastered", "mastered")


@dataclass(frozen=True)
class ConditionRecord:
    knowledge_point_id: str
    conditions_version: str
    condition_number: str
    condition_text: str
    result: str
    independent: str | None
    learner_quote: str
    evidence_description: str
    session_id: str
    turn_id: str
    turn_date: str
    turn_at: float
    assessed_at: float
    next_check: str
    misconception: str | None = None


@dataclass(frozen=True)
class SelfReport:
    knowledge_point_id: str
    condition_number: str | None
    learner_quote: str
    session_id: str
    turn_id: str
    reported_at: float


@dataclass(frozen=True)
class MasteryState:
    knowledge_point_id: str
    conditions_version: str
    mastery: str
    updated_at: float


class ConditionRecordStore:
    """Scope-bound public entry point for condition evidence and mastery."""

    def __init__(
        self,
        database: LearningDatabase,
        *,
        scope: SessionScope,
    ) -> None:
        self._database = database
        self._scope = scope

    def replace_turn(
        self,
        records: Iterable[ConditionRecord],
        *,
        conditions: Iterable[str] = (),
        now: float | None = None,
    ) -> MasteryState:
        """Replace one judgment and synthesize the point's mastery.

        ``records`` must contain the model's evidence for one point, one
        conversation turn, and one conditions version.  A condition without
        evidence is intentionally omitted.
        """
        rows = list(records)
        if not rows:
            raise ValueError("A judgment must contain at least one condition record")
        self._validate_records(rows)
        first = rows[0]
        current_time = first.assessed_at if now is None else float(now)
        with self._database.transaction() as conn:
            conn.execute(
                """
                DELETE FROM condition_records
                WHERE user_id=? AND workspace_id=? AND knowledge_point_id=?
                  AND session_id=? AND turn_id=?
                """,
                (*self._identity(), first.knowledge_point_id, first.session_id, first.turn_id),
            )
            conn.executemany(
                """
                INSERT INTO condition_records (
                    user_id,workspace_id,knowledge_point_id,conditions_version,
                    condition_number,condition_text,result,independent,learner_quote,
                    evidence_description,session_id,turn_id,turn_date,turn_at,assessed_at,
                    next_check,misconception
                ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                """,
                [
                    (
                        *self._identity(),
                        row.knowledge_point_id,
                        row.conditions_version,
                        row.condition_number,
                        row.condition_text,
                        row.result,
                        row.independent,
                        row.learner_quote,
                        row.evidence_description,
                        row.session_id,
                        row.turn_id,
                        row.turn_date,
                        row.turn_at,
                        row.assessed_at,
                        row.next_check,
                        row.misconception,
                    )
                    for row in rows
                ],
            )
            state = self._synthesize(
                conn,
                first.knowledge_point_id,
                first.conditions_version,
                set(conditions) | {row.condition_number for row in rows},
                first.session_id,
                first.turn_id,
                current_time,
            )
        return state

    def add_self_report(self, report: SelfReport) -> None:
        """Store a student's claim without using it as mastery evidence."""
        with self._database.transaction() as conn:
            conn.execute(
                """
                INSERT INTO student_condition_self_reports (
                    user_id,workspace_id,knowledge_point_id,condition_number,
                    learner_quote,session_id,turn_id,reported_at
                ) VALUES (?,?,?,?,?,?,?,?)
                """,
                (
                    *self._identity(),
                    report.knowledge_point_id,
                    report.condition_number,
                    report.learner_quote,
                    report.session_id,
                    report.turn_id,
                    report.reported_at,
                ),
            )

    def read_self_reports(self, knowledge_point_id: str) -> list[dict[str, Any]]:
        """Read only this student's self-reports for one knowledge point."""
        with self._database.connect() as conn:
            return [
                dict(row)
                for row in conn.execute(
                    """
                    SELECT * FROM student_condition_self_reports
                    WHERE user_id=? AND workspace_id=? AND knowledge_point_id=?
                    ORDER BY reported_at,id
                    """,
                    (*self._identity(), knowledge_point_id),
                )
            ]

    def read_mastery(
        self,
        knowledge_point_id: str,
        conditions_version: str,
        *,
        conditions: Iterable[str] = (),
    ) -> MasteryState:
        with self._database.connect() as conn:
            row = conn.execute(
                """
                SELECT mastery,updated_at FROM condition_mastery_states
                WHERE user_id=? AND workspace_id=? AND knowledge_point_id=?
                  AND conditions_version=?
                """,
                (*self._identity(), knowledge_point_id, conditions_version),
            ).fetchone()
            if row is not None:
                return MasteryState(
                    knowledge_point_id, conditions_version, row["mastery"], row["updated_at"]
                )
            return MasteryState(knowledge_point_id, conditions_version, "unassessed", 0.0)

    def evidence_summary(
        self, knowledge_point_id: str, conditions_version: str
    ) -> dict[str, dict[str, Any]]:
        """Return evidence counts and dates grouped by condition number."""
        with self._database.connect() as conn:
            rows = conn.execute(
                """
                SELECT condition_number,turn_date FROM condition_records
                WHERE user_id=? AND workspace_id=? AND knowledge_point_id=?
                  AND conditions_version=?
                ORDER BY condition_number,turn_date
                """,
                (*self._identity(), knowledge_point_id, conditions_version),
            ).fetchall()
        summary: dict[str, dict[str, Any]] = {}
        for row in rows:
            item = summary.setdefault(row["condition_number"], {"count": 0, "dates": []})
            item["count"] += 1
            if row["turn_date"] not in item["dates"]:
                item["dates"].append(row["turn_date"])
        return summary

    @staticmethod
    def delete_turns_in(
        connection: sqlite3.Connection,
        *,
        user_id: str,
        workspace_id: str,
        session_id: str,
        turn_ids: Iterable[str],
    ) -> None:
        """Delete condition evidence and self-reports inside an existing transaction."""
        ids = tuple(str(turn_id) for turn_id in turn_ids)
        if not ids:
            return
        marks = ",".join("?" for _ in ids)
        params = (user_id, workspace_id, session_id, *ids)
        for table in ("condition_records", "student_condition_self_reports"):
            connection.execute(
                f"DELETE FROM {table} WHERE user_id=? AND workspace_id=? "
                f"AND session_id=? AND turn_id IN ({marks})",
                params,
            )

    @staticmethod
    def delete_session_in(
        connection: sqlite3.Connection, *, user_id: str, workspace_id: str, session_id: str
    ) -> None:
        """Delete condition evidence and self-reports inside an existing transaction."""
        params = (user_id, workspace_id, session_id)
        for table in ("condition_records", "student_condition_self_reports"):
            connection.execute(
                f"DELETE FROM {table} WHERE user_id=? AND workspace_id=? AND session_id=?",
                params,
            )

    def delete_turns(self, session_id: str, turn_ids: Iterable[str]) -> None:
        ids = tuple(str(turn_id) for turn_id in turn_ids)
        if not ids:
            return
        with self._database.transaction() as conn:
            self.delete_turns_in(
                conn,
                user_id=self._scope.user_id,
                workspace_id=self._scope.workspace_id,
                session_id=session_id,
                turn_ids=ids,
            )

    def delete_session(self, session_id: str) -> None:
        with self._database.transaction() as conn:
            self.delete_session_in(
                conn,
                user_id=self._scope.user_id,
                workspace_id=self._scope.workspace_id,
                session_id=session_id,
            )

    def _identity(self) -> tuple[str, str]:
        return self._scope.user_id, self._scope.workspace_id

    def _validate_records(self, rows: list[ConditionRecord]) -> None:
        first = rows[0]
        for row in rows:
            if (row.knowledge_point_id, row.conditions_version, row.session_id, row.turn_id) != (
                first.knowledge_point_id,
                first.conditions_version,
                first.session_id,
                first.turn_id,
            ):
                raise ValueError("A replacement must contain one point, version, session, and turn")
            if row.result not in {"met", "not_met"}:
                raise ValueError("result must be met or not_met")
            if row.result == "met" and row.independent not in {"independent", "prompted"}:
                raise ValueError("met records must say independent or prompted")
            if row.result == "not_met" and row.independent is not None:
                raise ValueError("not_met records cannot be independent")
            if not row.condition_number or not row.condition_text:
                raise ValueError("condition number and text are required")

    def _synthesize(
        self,
        conn: sqlite3.Connection,
        point: str,
        version: str,
        conditions: set[str],
        session_id: str,
        turn_id: str,
        updated_at: float,
    ) -> MasteryState:
        records = conn.execute(
            """
            SELECT * FROM condition_records
            WHERE user_id=? AND workspace_id=? AND knowledge_point_id=?
              AND conditions_version=?
            ORDER BY turn_at,id
            """,
            (*self._identity(), point, version),
        ).fetchall()
        current_by_condition: dict[str, sqlite3.Row] = {}
        for row in records:
            number = row["condition_number"]
            if (
                number in current_by_condition
                and current_by_condition[number]["session_id"] == row["session_id"]
                and current_by_condition[number]["turn_id"] == row["turn_id"]
            ):
                previous = current_by_condition[number]
                if row["result"] == "met" and previous["result"] != "met":
                    current_by_condition[number] = row
                elif row["result"] == previous["result"] == "met" and (
                    row["independent"] == "independent" and previous["independent"] != "independent"
                ):
                    current_by_condition[number] = row
            else:
                current_by_condition[number] = row
        raw = self._raw_mastery(current_by_condition, conditions, records)
        not_met_this_turn = any(
            row["session_id"] == session_id
            and row["turn_id"] == turn_id
            and row["result"] == "not_met"
            for row in records
        )
        existing = conn.execute(
            """
            SELECT mastery,synthesis_json FROM condition_mastery_states
            WHERE user_id=? AND workspace_id=? AND knowledge_point_id=?
              AND conditions_version=?
            """,
            (*self._identity(), point, version),
        ).fetchone()
        old = existing["mastery"] if existing else "unassessed"
        synthesis = json.loads(existing["synthesis_json"]) if existing else {}
        if synthesis.get("session_id") != session_id:
            contradictions = synthesis.get("contradiction_sessions", [])
            synthesis = {
                "session_id": session_id,
                "conversation_start": old,
                "contradiction_sessions": contradictions,
            }
        current = self._combine(old, raw, synthesis, session_id, not_met_this_turn)
        conn.execute(
            """
            INSERT INTO condition_mastery_states (
                user_id,workspace_id,knowledge_point_id,conditions_version,
                mastery,synthesis_json,updated_at
            ) VALUES (?,?,?,?,?,?,?)
            ON CONFLICT(user_id,workspace_id,knowledge_point_id,conditions_version)
            DO UPDATE SET mastery=excluded.mastery,synthesis_json=excluded.synthesis_json,
                updated_at=excluded.updated_at
            """,
            (*self._identity(), point, version, current, json.dumps(synthesis), updated_at),
        )
        return MasteryState(point, version, current, updated_at)

    @staticmethod
    def _raw_mastery(
        records: dict[str, sqlite3.Row],
        conditions: set[str],
        history: Iterable[sqlite3.Row] = (),
    ) -> str:
        if not records:
            return "unassessed"
        if not conditions:
            conditions = set(records)
        if any(number not in records for number in conditions):
            return (
                "not_mastered"
                if not any(row["result"] == "met" for row in records.values())
                else "partially_mastered"
            )
        met = [records[number] for number in conditions if records[number]["result"] == "met"]
        if not met:
            return "not_mastered"
        if len(met) == len(conditions) and all(row["independent"] == "independent" for row in met):
            evidence = [
                row
                for row in history
                if row["condition_number"] in conditions
                and row["result"] == "met"
                and row["independent"] == "independent"
            ]
            conversations = {row["session_id"] for row in evidence}
            dates = {row["turn_date"] for row in evidence}
            if len(conversations) >= 2 or len(dates) >= 2:
                return "mastered"
        return "partially_mastered"

    @staticmethod
    def _combine(
        old: str,
        raw: str,
        synthesis: dict[str, Any],
        session_id: str,
        not_met_this_turn: bool,
    ) -> str:
        old_level, raw_level = MASTERY_LEVELS.index(old), MASTERY_LEVELS.index(raw)
        start = MASTERY_LEVELS.index(synthesis["conversation_start"])
        if raw_level >= old_level:
            synthesis["contradiction_sessions"] = []
            if raw_level > old_level:
                return (
                    raw
                    if synthesis["conversation_start"] == "unassessed"
                    else MASTERY_LEVELS[max(old_level, min(raw_level, start + 1))]
                )
            return old
        if not_met_this_turn:
            sessions = set(synthesis.get("contradiction_sessions", []))
            sessions.add(session_id)
            synthesis["contradiction_sessions"] = sorted(sessions)
            if len(sessions) >= 2 and old_level >= start:
                synthesis["contradiction_sessions"] = []
                return MASTERY_LEVELS[old_level - 1]
        return old
