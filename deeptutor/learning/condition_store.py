"""Condition-level mastery records and the deterministic mastery calculator."""

from __future__ import annotations

from collections.abc import Callable
from contextlib import AbstractContextManager
from dataclasses import asdict, dataclass, field, replace
import hashlib
import json
import sqlite3
from typing import Any, Iterable, Mapping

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
class ConditionView:
    """The current, caller-facing state of one objective condition."""

    condition_number: str
    condition_text: str
    attainment: str
    evidence_count: int
    last_date: str | None


@dataclass(frozen=True)
class MasteryState:
    knowledge_point_id: str
    conditions_version: str
    mastery: str
    updated_at: float
    condition_views: tuple[ConditionView, ...] = field(default_factory=tuple)
    self_reports: tuple[SelfReport, ...] = field(default_factory=tuple)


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

    def _ensure_sources_live_in(
        self,
        connection: sqlite3.Connection,
        session_id: str,
        turn_id: str,
        judgement_source: tuple[str, str] | None = None,
    ) -> None:
        """Fence late model output with the revocation receipts in its write transaction."""
        from deeptutor.learning.teaching_repository import TeachingRepository

        repository = TeachingRepository(connection)
        for session, turn in {(session_id, turn_id), judgement_source} - {None}:
            row = repository.point_turn_context(session, turn)
            if repository.point_revoked(
                *self._identity(), session, turn, str(row["message_id"] or "") if row else ""
            ) or (row is not None and row["status"] != "active"):
                raise ValueError("Learning judgement source was revoked")

    def enqueue_in(
        self,
        connection: sqlite3.Connection,
        *,
        path_id: str,
        session_id: str,
        turn_id: str,
        turn_at: float,
        points: dict[str, str | None],
    ) -> None:
        """Append pending work in the teaching record's transaction, without replaying it."""
        connection.execute(
            """INSERT OR IGNORE INTO mastery_judgement_queue
               (user_id,workspace_id,path_id,session_id,turn_id,turn_at,points_json)
               VALUES (?,?,?,?,?,?,?)""",
            (*self._identity(), path_id, session_id, turn_id, turn_at, json.dumps(points)),
        )

    def pending_judgements(self, path_id: str) -> list[dict[str, Any]]:
        """Read pending turns oldest first, including work left by failed calls."""
        with self._database.connect() as conn:
            return [
                dict(row)
                for row in conn.execute(
                    """SELECT * FROM mastery_judgement_queue
                       WHERE user_id=? AND workspace_id=? AND path_id=? AND status='pending'
                       ORDER BY turn_at,id""",
                    (*self._identity(), path_id),
                )
            ]

    def judgement_is_live(self, item: dict[str, Any]) -> bool:
        """Require the original teaching facts for every queued point to still exist."""
        with self._database.connect() as conn:
            points = {
                row[0]
                for row in conn.execute(
                    """SELECT kp_id FROM learning_record_index
                       WHERE user_id=? AND workspace_id=? AND path_id=?
                         AND session_id=? AND turn_id=? AND entry_type='teaching_turn'""",
                    (*self._identity(), item["path_id"], item["session_id"], item["turn_id"]),
                )
            }
            return set(json.loads(item["points_json"])) <= points

    def skip_judgement(self, item: dict[str, Any]) -> None:
        """Retire unavailable work; a deletion must never recreate a queue row."""
        with self._database.transaction() as conn:
            conn.execute(
                """UPDATE mastery_judgement_queue SET status='skipped'
                   WHERE id=? AND user_id=? AND workspace_id=?""",
                (item["id"], *self._identity()),
            )

    def finish_judgement(
        self,
        item: dict[str, Any],
        *,
        outcome: Any = None,
        error: str = "",
        measurements: dict[str, Any],
    ) -> None:
        """Persist one attempt and its calibration, retaining failed work for a later turn."""
        payload = asdict(outcome) if outcome is not None else {}
        points = payload.get("points", ())
        calibration = [
            {"knowledge_point_id": point["knowledge_point_id"], **entry}
            for point in points
            for entry in point["calibration"]
        ]
        metrics = {**measurements, **payload}
        with self._database.transaction() as conn:
            updated = conn.execute(
                """UPDATE mastery_judgement_queue SET status=?,
                   failures=failures+?,last_error=?
                   WHERE id=? AND user_id=? AND workspace_id=? AND status='pending'""",
                (
                    "pending" if error else "judged",
                    int(bool(error)),
                    error,
                    item["id"],
                    *self._identity(),
                ),
            )
            if not updated.rowcount:
                return
            conn.execute(
                """INSERT INTO mastery_judgement_runs
                   (queue_id,user_id,workspace_id,session_id,turn_id,success,error,
                    elapsed_seconds,starting_characters,tool_rounds,revised_earlier_turn,
                    estimated_tokens,usage_source,cost_usd,accepted_entries,rejected_entries,
                    prediction_misses,calibration_json,outcome_json)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    item["id"],
                    *self._identity(),
                    item["session_id"],
                    item["turn_id"],
                    int(not error),
                    error,
                    metrics["elapsed_seconds"],
                    metrics.get("starting_characters", 0),
                    metrics.get("tool_rounds", 0),
                    int(metrics.get("revised_earlier_turn", False)),
                    metrics.get("estimated_tokens", 0),
                    metrics.get("usage_source", "estimated_tokens"),
                    metrics.get("cost_usd"),
                    sum(point["accepted_entries"] for point in points),
                    sum(point["rejected_entries"] for point in points),
                    sum(entry["prediction_missed"] for entry in calibration),
                    json.dumps(calibration, ensure_ascii=False),
                    json.dumps(payload, ensure_ascii=False),
                ),
            )

    def replace_turn(
        self,
        records: Iterable[ConditionRecord],
        *,
        conditions: Iterable[str] = (),
        now: float | None = None,
        knowledge_point_id: str | None = None,
        conditions_version: str | None = None,
        session_id: str | None = None,
        turn_id: str | None = None,
        evidence_transaction: Callable[[], AbstractContextManager[sqlite3.Connection]]
        | None = None,
    ) -> MasteryState:
        """Replace one judgment and synthesize the point's mastery.

        ``records`` must contain the model's evidence for one point, one
        conversation turn, and one conditions version.  A condition without
        evidence is intentionally omitted.  ``evidence_transaction`` lets the
        caller register first-evidence work in this same write transaction.
        """
        rows = [self._normalized_record(row) for row in records]
        if rows:
            self._validate_records(rows)
            first = rows[0]
            point, version = first.knowledge_point_id, first.conditions_version
            target_session, target_turn = first.session_id, first.turn_id
        else:
            if not all((knowledge_point_id, conditions_version, session_id, turn_id)):
                raise ValueError(
                    "A judgment must contain at least one condition record unless its "
                    "point, version, session, and turn are supplied"
                )
            point, version = str(knowledge_point_id), str(conditions_version)
            target_session, target_turn = str(session_id), str(turn_id)
        current_time = rows[0].assessed_at if rows and now is None else float(now or 0.0)
        with (evidence_transaction or self._database.transaction)() as conn:
            self._ensure_sources_live_in(conn, target_session, target_turn)
            allowed = [
                row
                for row in rows
                if self._evidence_allowed_in(
                    conn,
                    point,
                    version,
                    row.condition_number,
                    target_session,
                    target_turn,
                    row.learner_quote,
                )
            ]
            blocked = bool(rows) and not allowed
            partial_replay = len(allowed) != len(rows)
            if blocked:
                return self._preserved_state_in(conn, point, version)
            rows = allowed
            source_identity = (*self._identity(), point, version, target_session, target_turn)
            removed = conn.execute(
                """
                SELECT condition_number FROM condition_records
                WHERE user_id=? AND workspace_id=? AND knowledge_point_id=?
                  AND conditions_version=? AND session_id=? AND turn_id=?
                """,
                source_identity,
            ).fetchall()
            conn.execute(
                """
                DELETE FROM condition_records
                WHERE user_id=? AND workspace_id=? AND knowledge_point_id=?
                  AND conditions_version=? AND session_id=? AND turn_id=?
                  AND (?=0 OR EXISTS (
                    SELECT 1 FROM json_each(?) accepted
                    WHERE json_extract(accepted.value,'$[0]')=condition_records.condition_number
                      AND json_extract(accepted.value,'$[1]')=condition_records.learner_quote))
                """,
                (
                    *source_identity,
                    int(partial_replay),
                    json.dumps([[row.condition_number, row.learner_quote] for row in rows]),
                ),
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
            self._sync_misconceptions_in(conn, point, version, target_session, target_turn)
            state = self._synthesize(
                conn,
                point,
                version,
                set(conditions) | {row.condition_number for row in rows},
                target_session,
                target_turn,
                current_time,
            )
            if {row[0] for row in removed} - {row.condition_number for row in rows}:
                self._prune_replaced_sources(conn, point, target_session, target_turn)
        return state

    def replace_condition(
        self,
        record: ConditionRecord | None,
        *,
        knowledge_point_id: str,
        conditions_version: str,
        condition_number: str,
        session_id: str,
        turn_id: str,
        conditions: Iterable[str],
        now: float,
        judgement_source: tuple[str, str] | None = None,
        evidence_transaction: Callable[[], AbstractContextManager[sqlite3.Connection]]
        | None = None,
    ) -> MasteryState:
        """Replace an earlier condition, sharing its transaction with first-evidence work."""
        if record is not None:
            record = self._normalized_record(record)
            self._validate_records([record])
            if (
                record.knowledge_point_id != knowledge_point_id
                or record.conditions_version != conditions_version
                or record.condition_number != condition_number
                or record.session_id != session_id
                or record.turn_id != turn_id
            ):
                raise ValueError("Condition replacement identity does not match its record")
        with (evidence_transaction or self._database.transaction)() as conn:
            self._ensure_sources_live_in(conn, session_id, turn_id, judgement_source)
            blocked = record is not None and not self._evidence_allowed_in(
                conn,
                knowledge_point_id,
                conditions_version,
                condition_number,
                session_id,
                turn_id,
                record.learner_quote,
            )
            if blocked:
                return self._preserved_state_in(conn, knowledge_point_id, conditions_version)
            removed = conn.execute(
                """
                DELETE FROM condition_records
                WHERE user_id=? AND workspace_id=? AND knowledge_point_id=?
                  AND conditions_version=? AND condition_number=?
                  AND session_id=? AND turn_id=? AND (? IS NULL OR learner_quote=?)
                """,
                (
                    *self._identity(),
                    knowledge_point_id,
                    conditions_version,
                    condition_number,
                    session_id,
                    turn_id,
                    record.learner_quote if record else None,
                    record.learner_quote if record else None,
                ),
            ).rowcount
            if record is not None:
                conn.execute(
                    """
                    INSERT INTO condition_records (
                        user_id,workspace_id,knowledge_point_id,conditions_version,
                        condition_number,condition_text,result,independent,learner_quote,
                        evidence_description,session_id,turn_id,turn_date,turn_at,assessed_at,
                        next_check,misconception
                    ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                    """,
                    (
                        *self._identity(),
                        record.knowledge_point_id,
                        record.conditions_version,
                        record.condition_number,
                        record.condition_text,
                        record.result,
                        record.independent,
                        record.learner_quote,
                        record.evidence_description,
                        record.session_id,
                        record.turn_id,
                        record.turn_date,
                        record.turn_at,
                        record.assessed_at,
                        record.next_check,
                        record.misconception,
                    ),
                )
            self._sync_misconceptions_in(
                conn, knowledge_point_id, conditions_version, session_id, turn_id
            )
            state = self._synthesize(
                conn,
                knowledge_point_id,
                conditions_version,
                set(conditions),
                session_id,
                turn_id,
                float(now),
            )
            if record is None and removed:
                self._prune_replaced_sources(conn, knowledge_point_id, session_id, turn_id)
            return state

    def _evidence_allowed_in(
        self,
        connection: sqlite3.Connection,
        point: str,
        version: str,
        number: str,
        session_id: str,
        turn_id: str,
        quote: str,
    ) -> bool:
        return (
            connection.execute(
                """SELECT 1 FROM condition_evidence_exclusions
               WHERE user_id=? AND workspace_id=? AND knowledge_point_id=?
                 AND conditions_version=? AND condition_number=? AND session_id=? AND turn_id=?
                 AND evidence_key=?""",
                (
                    *self._identity(),
                    point,
                    version,
                    number,
                    session_id,
                    turn_id,
                    self._evidence_key(quote),
                ),
            ).fetchone()
            is None
        )

    @staticmethod
    def _evidence_key(quote: str) -> str:
        return hashlib.sha256(quote.strip().encode()).hexdigest()

    @staticmethod
    def _normalized_record(record: ConditionRecord) -> ConditionRecord:
        return replace(record, misconception=(record.misconception or "").strip() or None)

    def _sync_misconceptions_in(
        self, conn: sqlite3.Connection, point: str, version: str, session: str, turn: str
    ) -> None:
        """Only accepted evidence can create an idea, under that evidence's source."""
        identity = (*self._identity(), point, version, session, turn)
        conn.execute(
            """DELETE FROM condition_misconceptions
               WHERE user_id=? AND workspace_id=? AND knowledge_point_id=?
                 AND conditions_version=? AND session_id=? AND turn_id=?
                 AND NOT EXISTS (
                   SELECT 1 FROM condition_records r
                   WHERE r.user_id=condition_misconceptions.user_id
                     AND r.workspace_id=condition_misconceptions.workspace_id
                     AND r.knowledge_point_id=condition_misconceptions.knowledge_point_id
                     AND r.conditions_version=condition_misconceptions.conditions_version
                     AND r.session_id=condition_misconceptions.session_id
                     AND r.turn_id=condition_misconceptions.turn_id
                     AND r.misconception=condition_misconceptions.text)""",
            identity,
        )
        conn.execute(
            """INSERT INTO condition_misconceptions
               (user_id,workspace_id,knowledge_point_id,conditions_version,text,session_id,turn_id)
               SELECT DISTINCT user_id,workspace_id,knowledge_point_id,conditions_version,
                      misconception,session_id,turn_id FROM condition_records r
               WHERE user_id=? AND workspace_id=? AND knowledge_point_id=?
                 AND conditions_version=? AND session_id=? AND turn_id=?
                 AND result='not_met' AND misconception IS NOT NULL
                 AND NOT EXISTS (SELECT 1 FROM condition_misconceptions m
                   WHERE m.user_id=r.user_id AND m.workspace_id=r.workspace_id
                     AND m.knowledge_point_id=r.knowledge_point_id
                     AND m.conditions_version=r.conditions_version
                     AND m.session_id=r.session_id AND m.turn_id=r.turn_id
                     AND m.text=r.misconception)""",
            identity,
        )

    def _preserved_state_in(
        self, connection: sqlite3.Connection, point: str, version: str
    ) -> MasteryState:
        row = connection.execute(
            """SELECT mastery,updated_at FROM condition_mastery_states
               WHERE user_id=? AND workspace_id=? AND knowledge_point_id=?
                 AND conditions_version=?""",
            (*self._identity(), point, version),
        ).fetchone()
        return MasteryState(
            point,
            version,
            row["mastery"] if row else "unassessed",
            row["updated_at"] if row else 0.0,
        )

    def student_evidence(self, point: str, version: str) -> list[dict[str, Any]]:
        """Stable row identifiers for student removal, with scoped current-version facts."""
        with self._database.connect() as conn:
            return [
                dict(row)
                for row in conn.execute(
                    """SELECT * FROM condition_records
                       WHERE user_id=? AND workspace_id=? AND knowledge_point_id=?
                         AND conditions_version=? ORDER BY turn_at,id""",
                    (*self._identity(), point, version),
                )
            ]

    def student_versions(self, point: str) -> list[str]:
        """Retained versions are facts, never candidates for the current level."""
        with self._database.connect() as conn:
            return [
                row[0]
                for row in conn.execute(
                    """SELECT DISTINCT conditions_version FROM condition_records
                       WHERE user_id=? AND workspace_id=? AND knowledge_point_id=?
                       ORDER BY conditions_version""",
                    (*self._identity(), point),
                )
            ]

    def delete_evidence_by_student(self, evidence_id: int) -> bool:
        """Remove one piece of evidence without changing the transcript or the stored level."""
        with self._database.transaction() as conn:
            row = conn.execute(
                """SELECT * FROM condition_records
                   WHERE id=? AND user_id=? AND workspace_id=?""",
                (evidence_id, *self._identity()),
            ).fetchone()
            if row is None:
                return False
            conn.execute(
                """INSERT OR IGNORE INTO condition_evidence_exclusions
                   (user_id,workspace_id,knowledge_point_id,conditions_version,
                    condition_number,session_id,turn_id,evidence_key) VALUES (?,?,?,?,?,?,?,?)""",
                (
                    *self._identity(),
                    row["knowledge_point_id"],
                    row["conditions_version"],
                    row["condition_number"],
                    row["session_id"],
                    row["turn_id"],
                    self._evidence_key(row["learner_quote"]),
                ),
            )
            conn.execute(
                """DELETE FROM condition_records
                   WHERE user_id=? AND workspace_id=? AND knowledge_point_id=?
                     AND conditions_version=? AND condition_number=?
                     AND session_id=? AND turn_id=?
                     AND COALESCE(trim(learner_quote),'')=COALESCE(trim(?),'')""",
                (
                    *self._identity(),
                    row["knowledge_point_id"],
                    row["conditions_version"],
                    row["condition_number"],
                    row["session_id"],
                    row["turn_id"],
                    row["learner_quote"],
                ),
            )
            conn.execute(
                """DELETE FROM condition_misconceptions
                   WHERE user_id=? AND workspace_id=? AND knowledge_point_id=?
                     AND conditions_version=? AND text=? AND session_id=? AND turn_id=?
                     AND NOT EXISTS (
                         SELECT 1 FROM condition_records AS surviving
                         WHERE surviving.user_id=condition_misconceptions.user_id
                           AND surviving.workspace_id=condition_misconceptions.workspace_id
                           AND surviving.knowledge_point_id=condition_misconceptions.knowledge_point_id
                           AND surviving.conditions_version=condition_misconceptions.conditions_version
                           AND surviving.session_id=condition_misconceptions.session_id
                           AND surviving.turn_id=condition_misconceptions.turn_id
                           AND trim(surviving.misconception)=condition_misconceptions.text
                     )""",
                (
                    *self._identity(),
                    row["knowledge_point_id"],
                    row["conditions_version"],
                    (row["misconception"] or "").strip(),
                    row["session_id"],
                    row["turn_id"],
                ),
            )
            self._prune_replaced_sources(
                conn, row["knowledge_point_id"], row["session_id"], row["turn_id"]
            )
            state = conn.execute(
                """SELECT synthesis_json FROM condition_mastery_states
                   WHERE user_id=? AND workspace_id=? AND knowledge_point_id=?
                     AND conditions_version=?""",
                (*self._identity(), row["knowledge_point_id"], row["conditions_version"]),
            ).fetchone()
            if state:
                synthesis = json.loads(state["synthesis_json"])
                surviving = {
                    r[0]
                    for r in conn.execute(
                        """SELECT DISTINCT session_id FROM condition_records
                           WHERE user_id=? AND workspace_id=? AND knowledge_point_id=?
                             AND conditions_version=? AND result='not_met'""",
                        (*self._identity(), row["knowledge_point_id"], row["conditions_version"]),
                    )
                }
                synthesis["contradiction_sessions"] = [
                    s for s in synthesis.get("contradiction_sessions", []) if s in surviving
                ]
                conn.execute(
                    """UPDATE condition_mastery_states SET synthesis_json=?
                       WHERE user_id=? AND workspace_id=? AND knowledge_point_id=?
                         AND conditions_version=?""",
                    (
                        json.dumps(synthesis),
                        *self._identity(),
                        row["knowledge_point_id"],
                        row["conditions_version"],
                    ),
                )
            return True

    def _prune_replaced_sources(
        self,
        connection: sqlite3.Connection,
        point_id: str,
        session_id: str,
        turn_id: str,
    ) -> None:
        """Prune only paths backed by the changed source, after all replacement writes."""
        # Derived references use default-scope evidence, never a legacy workspace.
        if self._scope.workspace_id:
            return
        from deeptutor.learning.record_cleanup import RecordCleanup

        paths = connection.execute(
            """SELECT DISTINCT path_id FROM point_learning_records
               WHERE user_id=? AND workspace_id=? AND kp_id=?
                 AND session_id=? AND turn_id=?""",
            (*self._identity(), point_id, session_id, turn_id),
        ).fetchall()
        cleanup = RecordCleanup(connection)
        for row in paths:
            cleanup.prune_sources(user_id=self._scope.user_id, path_id=row["path_id"])

    def add_self_report(self, report: SelfReport) -> None:
        """Store a student's claim without using it as mastery evidence."""
        with self._database.transaction() as conn:
            self._ensure_sources_live_in(conn, report.session_id, report.turn_id)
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

    def read_self_reports(
        self, knowledge_point_id: str, *, condition_number: str | None = None
    ) -> list[SelfReport]:
        """Read own student claims without treating them as evidence."""
        query = """
            SELECT knowledge_point_id,condition_number,learner_quote,
                   session_id,turn_id,reported_at
            FROM student_condition_self_reports
            WHERE user_id=? AND workspace_id=? AND knowledge_point_id=?
        """
        params: list[Any] = [*self._identity(), knowledge_point_id]
        if condition_number is not None:
            query += " AND condition_number=?"
            params.append(condition_number)
        query += " ORDER BY reported_at,id"
        with self._database.connect() as conn:
            rows = conn.execute(query, params).fetchall()
        return [SelfReport(**dict(row)) for row in rows]

    def _condition_view(
        self,
        knowledge_point_id: str,
        conditions_version: str,
        conditions: Iterable[str] | Mapping[str, str] = (),
    ) -> list[ConditionView]:
        """Internally project active conditions onto evidence and mastery states.

        ``conditions`` is normally the active objective-condition text list.  A
        mapping or an iterable of ``(number, text)`` pairs may be used when the
        caller already has stable condition numbers.  Missing records are
        explicitly returned as ``no_evidence``; self-reports never participate.
        """
        evidence = self.records(knowledge_point_id, conditions_version)
        summary = self.evidence_summary(knowledge_point_id, conditions_version)
        attainments = self.condition_attainments(evidence)
        definitions = self._condition_definitions(conditions, evidence)
        return [
            ConditionView(
                condition_number=number,
                condition_text=text,
                attainment=attainments.get(number, "no_evidence"),
                evidence_count=summary.get(number, {}).get("count", 0),
                last_date=max(summary[number]["dates"], default=None)
                if number in summary
                else None,
            )
            for number, text in definitions
        ]

    @classmethod
    def condition_attainments(cls, records: Iterable[ConditionRecord]) -> dict[str, str]:
        """Project already-authorized surviving evidence using the shared precedence rules."""
        return {
            number: cls._attainment(record)
            for number, record in cls._latest_by_condition(records).items()
        }

    def read_mastery(
        self,
        knowledge_point_id: str,
        conditions_version: str,
        *,
        conditions: Iterable[str] = (),
    ) -> MasteryState:
        condition_views = tuple(
            self._condition_view(knowledge_point_id, conditions_version, conditions)
        )
        self_reports = tuple(self.read_self_reports(knowledge_point_id))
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
                    knowledge_point_id,
                    conditions_version,
                    row["mastery"],
                    row["updated_at"],
                    condition_views,
                    self_reports,
                )
            return MasteryState(
                knowledge_point_id,
                conditions_version,
                "unassessed",
                0.0,
                condition_views,
                self_reports,
            )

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

    def records(self, knowledge_point_id: str, conditions_version: str) -> list[ConditionRecord]:
        """Read evidence for one point and the active conditions version."""
        with self._database.connect() as conn:
            rows = conn.execute(
                """
                SELECT * FROM condition_records
                WHERE user_id=? AND workspace_id=? AND knowledge_point_id=?
                  AND conditions_version=?
                ORDER BY turn_at,id
                """,
                (*self._identity(), knowledge_point_id, conditions_version),
            ).fetchall()
        return [
            ConditionRecord(**{key: row[key] for key in ConditionRecord.__dataclass_fields__})
            for row in rows
        ]

    def open_misconceptions(
        self, knowledge_point_id: str, conditions_version: str
    ) -> list[dict[str, Any]]:
        with self._database.connect() as conn:
            rows = conn.execute(
                """
                SELECT text,session_id,turn_id FROM condition_misconceptions
                WHERE user_id=? AND workspace_id=? AND knowledge_point_id=?
                  AND conditions_version=? AND corrected_at IS NULL
                ORDER BY id
                """,
                (*self._identity(), knowledge_point_id, conditions_version),
            ).fetchall()
        return [dict(row) for row in rows]

    def record_misconception(
        self,
        *,
        knowledge_point_id: str,
        conditions_version: str,
        text: str,
        session_id: str,
        turn_id: str,
        condition_number: str | None = None,
    ) -> None:
        with self._database.transaction() as conn:
            self._ensure_sources_live_in(conn, session_id, turn_id)
            text = text.strip()
            if condition_number is not None:
                accepted = conn.execute(
                    """SELECT learner_quote FROM condition_records
                       WHERE user_id=? AND workspace_id=? AND knowledge_point_id=?
                         AND conditions_version=? AND condition_number=?
                         AND session_id=? AND turn_id=?""",
                    (
                        *self._identity(),
                        knowledge_point_id,
                        conditions_version,
                        condition_number,
                        session_id,
                        turn_id,
                    ),
                ).fetchall()
                if not accepted:
                    return
            conn.execute(
                """
                INSERT INTO condition_misconceptions(
                    user_id,workspace_id,knowledge_point_id,conditions_version,
                    text,session_id,turn_id
                ) VALUES(?,?,?,?,?,?,?)
                """,
                (
                    *self._identity(),
                    knowledge_point_id,
                    conditions_version,
                    text,
                    session_id,
                    turn_id,
                ),
            )

    def correct_misconception(
        self,
        *,
        knowledge_point_id: str,
        conditions_version: str,
        text: str,
        corrected_at: float,
        corrected_session_id: str,
        corrected_turn_id: str,
    ) -> None:
        with self._database.transaction() as conn:
            self._ensure_sources_live_in(conn, corrected_session_id, corrected_turn_id)
            conn.execute(
                """
                UPDATE condition_misconceptions
                SET corrected_at=?,corrected_session_id=?,corrected_turn_id=?
                WHERE user_id=? AND workspace_id=? AND knowledge_point_id=?
                  AND conditions_version=? AND text=? AND corrected_at IS NULL
                """,
                (
                    corrected_at,
                    corrected_session_id,
                    corrected_turn_id,
                    *self._identity(),
                    knowledge_point_id,
                    conditions_version,
                    text,
                ),
            )

    @staticmethod
    def delete_points_in(
        connection: sqlite3.Connection,
        *,
        user_id: str,
        workspace_id: str,
        point_ids: Iterable[str],
    ) -> None:
        """Forget all condition versions when a temporary point loses its last source."""
        for point_id in point_ids:
            for table in (
                "condition_records",
                "student_condition_self_reports",
                "condition_misconceptions",
                "condition_mastery_states",
            ):
                connection.execute(
                    f"DELETE FROM {table} WHERE user_id=? AND workspace_id=? "
                    "AND knowledge_point_id=?",
                    (user_id, workspace_id, point_id),
                )
        from deeptutor.learning.record_cleanup import RecordCleanup

        RecordCleanup(connection).prune_sources(user_id=user_id)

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
        for table in (
            "mastery_judgement_runs",
            "mastery_judgement_queue",
            "condition_records",
            "student_condition_self_reports",
            "condition_misconceptions",
        ):
            connection.execute(
                f"DELETE FROM {table} WHERE user_id=? AND workspace_id=? "
                f"AND session_id=? AND turn_id IN ({marks})",
                params,
            )
        connection.execute(
            f"""
            UPDATE condition_misconceptions
            SET corrected_at=NULL,corrected_session_id=NULL,corrected_turn_id=NULL
            WHERE user_id=? AND workspace_id=? AND corrected_session_id=?
              AND corrected_turn_id IN ({marks})
            """,
            params,
        )
        from deeptutor.learning.record_cleanup import RecordCleanup
        from deeptutor.learning.turn_record_repository import TurnRecordRepository

        TurnRecordRepository(connection).revoke_turns(
            user_id=user_id, session_id=session_id, turn_ids=ids
        )
        RecordCleanup(connection).prune_sources(user_id=user_id)

    @staticmethod
    def delete_session_in(
        connection: sqlite3.Connection, *, user_id: str, workspace_id: str, session_id: str
    ) -> None:
        """Delete condition evidence and self-reports inside an existing transaction."""
        params = (user_id, workspace_id, session_id)
        for table in (
            "mastery_judgement_runs",
            "mastery_judgement_queue",
            "condition_records",
            "student_condition_self_reports",
            "condition_misconceptions",
        ):
            connection.execute(
                f"DELETE FROM {table} WHERE user_id=? AND workspace_id=? AND session_id=?",
                params,
            )
        connection.execute(
            """
            UPDATE condition_misconceptions
            SET corrected_at=NULL,corrected_session_id=NULL,corrected_turn_id=NULL
            WHERE user_id=? AND workspace_id=? AND corrected_session_id=?
            """,
            params,
        )
        from deeptutor.learning.record_cleanup import RecordCleanup
        from deeptutor.learning.turn_record_repository import TurnRecordRepository

        TurnRecordRepository(connection).revoke_session(user_id=user_id, session_id=session_id)
        RecordCleanup(connection).prune_sources(user_id=user_id)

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
        current_by_condition = self._latest_by_condition(records)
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
    def _latest_by_condition(
        records: Iterable[ConditionRecord | sqlite3.Row],
    ) -> dict[str, ConditionRecord | sqlite3.Row]:
        latest: dict[str, ConditionRecord | sqlite3.Row] = {}
        for row in records:
            number = ConditionRecordStore._value(row, "condition_number")
            previous = latest.get(number)
            if previous is not None and (
                ConditionRecordStore._value(previous, "session_id")
                == ConditionRecordStore._value(row, "session_id")
                and ConditionRecordStore._value(previous, "turn_id")
                == ConditionRecordStore._value(row, "turn_id")
            ):
                row_result = ConditionRecordStore._value(row, "result")
                previous_result = ConditionRecordStore._value(previous, "result")
                if row_result == "met" and previous_result != "met":
                    latest[number] = row
                elif row_result == previous_result == "met" and (
                    ConditionRecordStore._value(row, "independent") == "independent"
                    and ConditionRecordStore._value(previous, "independent") != "independent"
                ):
                    latest[number] = row
            else:
                latest[number] = row
        return latest

    @staticmethod
    def _attainment(record: ConditionRecord | sqlite3.Row | None) -> str:
        if record is None:
            return "no_evidence"
        if ConditionRecordStore._value(record, "result") == "not_met":
            return "not_met"
        return (
            "met_independently"
            if ConditionRecordStore._value(record, "independent") == "independent"
            else "met_with_help"
        )

    @staticmethod
    def _value(record: ConditionRecord | sqlite3.Row, field: str) -> Any:
        if isinstance(record, ConditionRecord):
            return getattr(record, field)
        return record[field]

    @staticmethod
    def _condition_definitions(
        conditions: Iterable[str] | Mapping[str, str],
        records: Iterable[ConditionRecord | sqlite3.Row],
    ) -> list[tuple[str, str]]:
        known_text = {
            ConditionRecordStore._value(row, "condition_number"): ConditionRecordStore._value(
                row, "condition_text"
            )
            for row in records
        }
        if isinstance(conditions, Mapping):
            return [(str(number), str(text)) for number, text in conditions.items()]
        values = list(conditions)
        if values and all(isinstance(value, tuple) and len(value) == 2 for value in values):
            return [(str(number), str(text)) for number, text in values]
        return [
            (
                value if value in known_text else str(index + 1),
                known_text.get(value, value),
            )
            for index, value in enumerate(values)
        ]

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
