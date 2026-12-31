"""Scope-bound learning traits with normalized evidence and deterministic confidence."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
import hashlib
import json
import os
import sqlite3
from typing import Annotated, Any, Literal, Self
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

from deeptutor.learning.db import LearningDatabase
from deeptutor.learning.teaching_repository import TeachingRepository
from deeptutor.services.session.events import SessionScope

TraitKind = Literal[
    "anchor_contrast",
    "worked_cases",
    "entry_concreteness",
    "why_kind",
    "explicitness",
    "knowledge_structure",
    "help_after_attempt",
    "justification",
]
NonemptyText = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]

# Long-lived operational configuration for summary batch size.
TRAIT_SUMMARY_TURNS = int(os.environ.get("DEEPTUTOR_TRAIT_SUMMARY_TURNS", "10"))
TRAIT_SUMMARY_MAX_FAILURES = 3


@dataclass(frozen=True)
class TraitSummaryBatch:
    """One conversation's pending source turns, in chronological order."""

    session_id: str
    turns: tuple[dict[str, Any], ...]


class TraitPendingTurns:
    """Persist summary work for one student, regardless of workspace."""

    def __init__(self, database: LearningDatabase, *, user_id: str) -> None:
        self._database = database
        self._user_id = user_id

    def enqueue_in(
        self, conn: sqlite3.Connection, *, session_id: str, turn_id: str, turn_at: float
    ) -> bool:
        """Record a teaching turn in its caller's transaction; replays return false."""
        return bool(
            conn.execute(
                """INSERT OR IGNORE INTO learning_trait_pending_turns
               (user_id,session_id,turn_id,turn_at) VALUES (?,?,?,?)""",
                (self._user_id, session_id, turn_id, turn_at),
            ).rowcount
        )

    def batches(self, session_id: str, *, threshold: int) -> list[TraitSummaryBatch]:
        """Flush other conversations first, otherwise return a full current batch."""
        if threshold < 1:
            raise ValueError("Summary threshold must be positive")
        with self._database.connect() as conn:
            rows = conn.execute(
                """SELECT * FROM learning_trait_pending_turns
                   WHERE user_id=? AND status='pending' AND failures<?
                   ORDER BY turn_at,id""",
                (self._user_id, TRAIT_SUMMARY_MAX_FAILURES),
            ).fetchall()
        grouped: dict[str, list[dict[str, Any]]] = {}
        for row in rows:
            grouped.setdefault(row["session_id"], []).append(dict(row))
        others = [
            TraitSummaryBatch(key, tuple(turns))
            for key, turns in grouped.items()
            if key != session_id
        ]
        if others:
            return others
        turns = grouped.get(session_id, [])
        if len(turns) >= threshold:
            return [TraitSummaryBatch(session_id, tuple(turns))]
        return []

    def finish(self, batch: TraitSummaryBatch, *, success: bool) -> None:
        """Complete only the selected rows, or keep them pending and count a failure."""
        with self._database.transaction() as conn:
            conn.executemany(
                """UPDATE learning_trait_pending_turns
                   SET status=?,failures=failures+?
                   WHERE id=? AND user_id=? AND session_id=? AND status='pending'""",
                [
                    (
                        "done" if success else "pending",
                        int(not success),
                        turn["id"],
                        self._user_id,
                        batch.session_id,
                    )
                    for turn in batch.turns
                ],
            )


class TraitEvidenceInput(BaseModel):
    """Support facts supplied by the caller; quotes must identify a listed source turn."""

    model_config = ConfigDict(extra="forbid")

    role: Literal["support_stuck", "support_worked", "counterexample"]
    source: Literal["conversation", "prefill"]
    session_id: NonemptyText
    turn_ids: list[NonemptyText] = Field(min_length=1)
    hint_level: Literal["none", "partial", "route_given", "full_derivation", "missing"]
    paths_offered: int = Field(ge=0, strict=True)
    same_problem: bool
    occurred_at: float = Field(allow_inf_nan=False)
    learner_quote: str | None = Field(default=None, max_length=200)
    quote_turn_id: NonemptyText | None = None
    note: NonemptyText

    @model_validator(mode="after")
    def validate_quote(self) -> Self:
        if self.learner_quote is not None:
            if "\n" in self.learner_quote or "\r" in self.learner_quote:
                raise ValueError("learner_quote must not contain newlines")
            if self.quote_turn_id is None:
                raise ValueError("learner_quote requires quote_turn_id")
        if self.quote_turn_id is not None and self.quote_turn_id not in self.turn_ids:
            raise ValueError("quote_turn_id must belong to turn_ids")
        return self


class TraitInput(BaseModel):
    """New trait content; confidence and scope are deliberately not caller-controlled."""

    model_config = ConfigDict(extra="forbid")

    kind: TraitKind
    statement: NonemptyText
    situation: NonemptyText
    failure_boundary: NonemptyText
    approach: NonemptyText
    tutor_use: NonemptyText
    alternatives: list[str]
    next_check: NonemptyText
    counterexample_searched: bool
    evidence: list[TraitEvidenceInput] = Field(min_length=1)

    @model_validator(mode="after")
    def support_only(self) -> Self:
        if any(item.role == "counterexample" for item in self.evidence):
            raise ValueError("Trait evidence role must be support_stuck or support_worked")
        return self


class CounterexampleInput(TraitEvidenceInput):
    role: Literal["counterexample"]


class TraitStore:
    """Store learning traits scoped to one user.

    Summary actions pass their batch and opened turns as ``summary_sources``;
    revoked inputs reject the whole action inside its write transaction.
    """

    def __init__(self, database: LearningDatabase, *, scope: SessionScope) -> None:
        self._database = database
        self._user_id = scope.user_id

    def create(
        self,
        draft: TraitInput,
        *,
        now: float,
        summary_sources: Iterable[tuple[str, str]] = (),
        verified_evidence_ids: set[int] | None = None,
    ) -> dict[str, Any]:
        """Save accepted support atomically, or raise ValueError without writing.

        Input model validation reports invalid content and quotes. Following a single
        supplied route is discarded; no remaining support or a removal blacklist match
        rejects the whole trait. The caller supplies the write timestamp.
        """
        evidence = self._accepted_support(draft.evidence)
        with self._database.transaction() as conn:
            self._ensure_sources_live_in(conn, summary_sources)
            self._ensure_dependencies_in(conn, verified_evidence_ids)
            evidence = [
                item for item in evidence if self._evidence_allowed_in(conn, draft.kind, item)
            ]
            if not evidence:
                raise ValueError("Student removed this evidence")
            sessions = {item.session_id for item in evidence}
            for removal in self._removals_in(conn, kind=draft.kind):
                if removal["reason"] == "student_deleted":
                    continue
                old_support = {
                    item["session_id"] for item in removal["sessions"] if item["role"] == "support"
                }
                if sessions <= old_support:
                    raise ValueError("Removed kind requires support from a new conversation")
            trait_id = f"trait-{uuid4().hex}"
            conn.execute(
                """INSERT INTO learning_traits
                   (id,user_id,kind,statement,situation,failure_boundary,
                    approach,tutor_use,alternatives_json,next_check,counterexample_searched,
                    confidence,created_at,updated_at)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,'weak',?,?)""",
                (
                    trait_id,
                    self._user_id,
                    draft.kind,
                    draft.statement,
                    draft.situation,
                    draft.failure_boundary,
                    draft.approach,
                    draft.tutor_use,
                    json.dumps(draft.alternatives),
                    draft.next_check,
                    draft.counterexample_searched,
                    now,
                    now,
                ),
            )
            for item in evidence:
                self._insert_evidence(conn, trait_id, item, excluded=0)
            confidence = self.confidence_in(conn, trait_id)
            conn.execute(
                """UPDATE learning_traits SET confidence=?
                   WHERE id=? AND user_id=?""",
                (confidence, trait_id, self._user_id),
            )
            return self._traits_in(conn, trait_id=trait_id)[0]

    def add_support(
        self,
        trait_id: str,
        evidence: list[TraitEvidenceInput],
        *,
        now: float,
        summary_sources: Iterable[tuple[str, str]] = (),
        verified_evidence_ids: set[int] | None = None,
    ) -> dict[str, Any]:
        """Append support and recompute confidence atomically.

        Only support roles are accepted. Single-route following is discarded just
        as for create; no remaining support, a missing trait or a foreign ID raises
        ValueError without writing. A supplied verified ID set limits old evidence
        and is extended with newly accepted IDs only after commit.
        """
        accepted = self._accepted_support(evidence)
        qualified = None if verified_evidence_ids is None else set(verified_evidence_ids)
        with self._database.transaction() as conn:
            self._ensure_sources_live_in(conn, summary_sources)
            self._ensure_dependencies_in(conn, verified_evidence_ids)
            trait = self._owned_trait_in(conn, trait_id)
            if trait is None:
                raise ValueError("Trait not found")
            accepted = [
                item for item in accepted if self._evidence_allowed_in(conn, trait["kind"], item)
            ]
            if not accepted:
                raise ValueError("Student removed this evidence")
            for item in accepted:
                evidence_id = self._insert_evidence(conn, trait_id, item, excluded=0)
                if qualified is not None:
                    qualified.add(evidence_id)
            confidence = self._confidence_in(
                conn, trait_id, user_id=self._user_id, verified_evidence_ids=qualified
            )
            conn.execute(
                """UPDATE learning_traits SET confidence=?,updated_at=?
                   WHERE id=? AND user_id=?""",
                (confidence, now, trait_id, self._user_id),
            )
            result = self._traits_in(conn, trait_id=trait_id)[0]
        if verified_evidence_ids is not None:
            verified_evidence_ids.update(qualified)
        return result

    def _accepted_support(self, evidence: list[TraitEvidenceInput]) -> list[TraitEvidenceInput]:
        accepted = []
        for item in evidence:
            if item.role not in ("support_stuck", "support_worked"):
                raise ValueError("Trait evidence role must be support_stuck or support_worked")
            if (
                item.role == "support_worked"
                and item.paths_offered == 1
                and item.hint_level in ("route_given", "full_derivation")
            ):
                continue
            accepted.append(item)
        if not accepted:
            raise ValueError("No support evidence remains after removing single-route following")
        return accepted

    def confidence_in(self, conn: sqlite3.Connection, trait_id: str) -> str:
        """Calculate confidence from live scoped evidence in the caller's transaction.

        Missing traits are weak. Unexcluded counterexamples prevent confirmation;
        excluded support does not contribute to confirmation.
        """
        return self._confidence_in(conn, trait_id, user_id=self._user_id)

    @staticmethod
    def _confidence_in(
        conn: sqlite3.Connection,
        trait_id: str,
        *,
        user_id: str,
        verified_evidence_ids: set[int] | None = None,
    ) -> str:
        trait = conn.execute(
            """SELECT counterexample_searched FROM learning_traits
               WHERE id=? AND user_id=?""",
            (trait_id, user_id),
        ).fetchone()
        evidence = conn.execute(
            """SELECT id,role,session_id FROM learning_trait_evidence
               WHERE trait_id=? AND user_id=? AND excluded=0""",
            (trait_id, user_id),
        ).fetchall()
        return TraitStore.evidence_confidence(
            [
                row
                for row in evidence
                if verified_evidence_ids is None or row["id"] in verified_evidence_ids
            ],
            counterexample_searched=bool(trait and trait["counterexample_searched"]),
        )

    @staticmethod
    def evidence_confidence(evidence: Iterable[Any], *, counterexample_searched: bool) -> str:
        """Apply the same confirmation rule to stored or owner-verified evidence."""
        evidence = list(evidence)
        stuck_sessions = {row["session_id"] for row in evidence if row["role"] == "support_stuck"}
        worked_sessions = {row["session_id"] for row in evidence if row["role"] == "support_worked"}
        return (
            "confirmed"
            if counterexample_searched
            and any(stuck != worked for stuck in stuck_sessions for worked in worked_sessions)
            and not any(row["role"] == "counterexample" for row in evidence)
            else "weak"
        )

    @classmethod
    def delete_turns_in(
        cls,
        conn: sqlite3.Connection,
        *,
        user_id: str,
        session_id: str,
        turn_ids: Iterable[str],
    ) -> None:
        """Forget source turns and dangling quotes in the caller's transaction."""
        ids = tuple(dict.fromkeys(turn_ids))
        if not ids:
            return
        marks = ",".join("?" for _ in ids)
        params = (user_id, session_id, *ids)
        conn.execute(
            f"""DELETE FROM learning_trait_pending_turns
                WHERE user_id=? AND session_id=? AND turn_id IN ({marks})""",
            params,
        )
        affected = conn.execute(
            f"""SELECT DISTINCT e.trait_id FROM learning_trait_evidence e
                JOIN learning_trait_evidence_turns t ON t.evidence_id=e.id
                WHERE e.user_id=? AND e.session_id=? AND t.turn_id IN ({marks})""",
            params,
        ).fetchall()
        conn.execute(
            f"""DELETE FROM learning_trait_evidence_turns
                WHERE evidence_id IN (
                    SELECT id FROM learning_trait_evidence WHERE user_id=? AND session_id=?
                ) AND turn_id IN ({marks})""",
            params,
        )
        conn.execute(
            f"""UPDATE learning_trait_evidence SET learner_quote=NULL,quote_turn_id=NULL
                WHERE user_id=? AND session_id=? AND quote_turn_id IN ({marks})""",
            params,
        )
        conn.execute(
            """DELETE FROM learning_trait_evidence
               WHERE user_id=? AND session_id=? AND NOT EXISTS (
                   SELECT 1 FROM learning_trait_evidence_turns
                   WHERE evidence_id=learning_trait_evidence.id
               )""",
            (user_id, session_id),
        )
        cls._refresh_after_deletion_in(conn, affected, user_id=user_id)

    @classmethod
    def delete_session_in(cls, conn: sqlite3.Connection, *, user_id: str, session_id: str) -> None:
        """Forget session evidence and blacklist references in the caller's transaction."""
        conn.execute(
            "DELETE FROM learning_trait_pending_turns WHERE user_id=? AND session_id=?",
            (user_id, session_id),
        )
        affected = conn.execute(
            """SELECT DISTINCT trait_id FROM learning_trait_evidence
               WHERE user_id=? AND session_id=?""",
            (user_id, session_id),
        ).fetchall()
        conn.execute(
            "DELETE FROM learning_trait_evidence WHERE user_id=? AND session_id=?",
            (user_id, session_id),
        )
        cls._refresh_after_deletion_in(conn, affected, user_id=user_id)
        removals = conn.execute(
            """SELECT r.id FROM learning_trait_removals r
               JOIN learning_trait_removal_sessions s ON s.removal_id=r.id
               WHERE r.user_id=? AND s.session_id=?""",
            (user_id, session_id),
        ).fetchall()
        conn.execute(
            """DELETE FROM learning_trait_removal_sessions
               WHERE session_id=? AND removal_id IN (
                   SELECT id FROM learning_trait_removals WHERE user_id=?
               )""",
            (session_id, user_id),
        )
        for removal in removals:
            conn.execute(
                """DELETE FROM learning_trait_removals WHERE id=? AND user_id=?
                   AND NOT EXISTS (
                       SELECT 1 FROM learning_trait_removal_sessions
                       WHERE removal_id=learning_trait_removals.id AND role='support'
                   )""",
                (removal["id"], user_id),
            )

    @classmethod
    def _refresh_after_deletion_in(
        cls, conn: sqlite3.Connection, affected: Iterable[sqlite3.Row], *, user_id: str
    ) -> None:
        for row in affected:
            trait_id = row["trait_id"]
            support = conn.execute(
                """SELECT 1 FROM learning_trait_evidence
                   WHERE trait_id=? AND user_id=? AND role IN ('support_stuck','support_worked')
                   LIMIT 1""",
                (trait_id, user_id),
            ).fetchone()
            if support is None:
                conn.execute(
                    "DELETE FROM learning_traits WHERE id=? AND user_id=?", (trait_id, user_id)
                )
            else:
                confidence = cls._confidence_in(conn, trait_id, user_id=user_id)
                conn.execute(
                    "UPDATE learning_traits SET confidence=? WHERE id=? AND user_id=?",
                    (confidence, trait_id, user_id),
                )
        from deeptutor.learning.turn_record_repository import TurnRecordRepository

        TurnRecordRepository(conn).prune_traits(user_id=user_id)

    def read(self, trait_id: str) -> dict[str, Any] | None:
        """Return one own trait, or None for missing and foreign IDs alike."""
        with self._database.connect() as conn:
            rows = self._traits_in(conn, trait_id=trait_id)
            return rows[0] if rows else None

    def list_traits(self) -> list[dict[str, Any]]:
        """Return all live own traits, weak and confirmed, in creation/ID order.

        Includes full content, evidence and support dates, without a row limit.
        Like read(), this is student-scoped rather than workspace-scoped.
        """
        with self._database.connect() as conn:
            return self._traits_in(conn)

    def list_removals(self) -> list[dict[str, Any]]:
        """Own removed traits, their reasons, dates and source conversations."""
        with self._database.connect() as conn:
            return self._removals_in(conn)

    def delete_by_student(self, trait_id: str, *, now: float) -> bool:
        """Immediately remove an own trait and its issued refs, retaining the blacklist."""
        with self._database.transaction() as conn:
            trait = self._owned_trait_in(conn, trait_id)
            if trait is None:
                return False
            for evidence in conn.execute(
                "SELECT * FROM learning_trait_evidence WHERE trait_id=? AND user_id=?",
                (trait_id, self._user_id),
            ).fetchall():
                self._exclude_evidence_in(conn, trait, evidence)
            self._write_removal_in(conn, trait, "student_deleted", now)
            return True

    def delete_evidence_by_student(self, evidence_id: int, *, now: float) -> bool:
        """Forget one observation, not its transcript or unrelated observations."""
        with self._database.transaction() as conn:
            row = conn.execute(
                "SELECT * FROM learning_trait_evidence WHERE id=? AND user_id=?",
                (evidence_id, self._user_id),
            ).fetchone()
            if row is None:
                return False
            trait = self._owned_trait_in(conn, row["trait_id"])
            self._exclude_evidence_in(conn, trait, row)
            conn.execute(
                "DELETE FROM learning_trait_evidence WHERE id=? AND user_id=?",
                (evidence_id, self._user_id),
            )
            # Keep the existing deletion/confidence semantics; do not touch mastery.
            self._refresh_after_deletion_in(conn, [row], user_id=self._user_id)
            return True

    def _exclude_evidence_in(
        self, conn: sqlite3.Connection, trait: sqlite3.Row, row: sqlite3.Row
    ) -> None:
        turns = conn.execute(
            "SELECT turn_id FROM learning_trait_evidence_turns WHERE evidence_id=?",
            (row["id"],),
        ).fetchall()
        conn.executemany(
            """INSERT OR IGNORE INTO learning_trait_evidence_exclusions
                   (user_id,trait_id,trait_key,session_id,turn_id,role,evidence_key,evidence_id)
                   VALUES (?,?,?,?,?,?,?,?)""",
            [
                (
                    self._user_id,
                    trait["id"],
                    self._trait_key(trait["kind"]),
                    row["session_id"],
                    turn["turn_id"],
                    row["role"],
                    self._observation_key(row["learner_quote"]),
                    row["id"],
                )
                for turn in turns
            ],
        )

    @staticmethod
    def _trait_key(kind: str) -> str:
        return hashlib.sha256(kind.encode()).hexdigest()

    @staticmethod
    def _observation_key(quote: str | None) -> str:
        return hashlib.sha256((quote or "").strip().encode()).hexdigest()

    def _ensure_dependencies_in(
        self, conn: sqlite3.Connection, evidence_ids: set[int] | None
    ) -> None:
        """Student deletions invalidate consumed evidence, not other actions in this batch."""
        if evidence_ids and any(
            conn.execute(
                """SELECT 1 FROM learning_trait_evidence_exclusions
                   WHERE user_id=? AND evidence_id=?""",
                (self._user_id, evidence_id),
            ).fetchone()
            for evidence_id in evidence_ids
        ):
            raise ValueError("Learning trait dependency was removed by student")

    def _evidence_allowed_in(
        self,
        conn: sqlite3.Connection,
        kind: str,
        item: TraitEvidenceInput,
    ) -> bool:
        marks = ",".join("?" for _ in item.turn_ids)
        return (
            conn.execute(
                """SELECT 1 FROM learning_trait_evidence_exclusions
               WHERE user_id=? AND trait_key=? AND session_id=? AND evidence_key=? AND role=?"""
                + f" AND turn_id IN ({marks})",
                (
                    self._user_id,
                    self._trait_key(kind),
                    item.session_id,
                    self._observation_key(item.learner_quote),
                    item.role,
                    *item.turn_ids,
                ),
            ).fetchone()
            is None
        )

    def summary_context(self, *, record_limit: int) -> dict[str, Any]:
        """Read all own traits/removals and a bounded chronological turn index.

        Learning records are only an index, not evidence. Multiple knowledge points
        on the same turn share one index entry. Scope is the student, across workspaces.
        """
        with self._database.connect() as conn:
            traits = self._traits_in(conn)
            removals = [
                dict(row)
                for row in conn.execute(
                    """SELECT kind,statement,situation,reason FROM learning_trait_removals
                       WHERE user_id=? ORDER BY removed_at,id""",
                    (self._user_id,),
                )
            ]
            rows = conn.execute(
                """WITH recent AS (
                       SELECT session_id,turn_id,MAX(occurred_at) AS occurred_at
                       FROM learning_record_index WHERE user_id=?
                       GROUP BY session_id,turn_id
                       ORDER BY occurred_at DESC,session_id,turn_id LIMIT ?
                   )
                   SELECT r.session_id,r.turn_id,r.occurred_at,r.kp_id,r.learner_said,
                          r.taught,r.answer_ref,p.state_json
                   FROM recent
                   JOIN learning_record_index r USING(session_id,turn_id)
                   LEFT JOIN mastery_paths p ON p.path_id=r.path_id
                   WHERE r.user_id=?
                   ORDER BY recent.occurred_at,r.session_id,r.turn_id,r.id""",
                (self._user_id, record_limit, self._user_id),
            ).fetchall()
        index: dict[tuple[str, str], dict[str, Any]] = {}
        for row in rows:
            key = (row["session_id"], row["turn_id"])
            entry = index.setdefault(
                key,
                dict(
                    session_id=key[0],
                    turn_id=key[1],
                    occurred_at=row["occurred_at"],
                    knowledge_points=[],
                    notes=[],
                ),
            )
            state = json.loads(row["state_json"] or "{}")
            names = {
                point["id"]: point["name"]
                for module in state.get("modules", [])
                for point in module.get("knowledge_points", [])
            }
            name = names.get(row["kp_id"], row["kp_id"])
            note = row["taught"] or row["learner_said"] or row["answer_ref"] or ""
            if name not in entry["knowledge_points"]:
                entry["knowledge_points"].append(name)
            if note not in entry["notes"]:
                entry["notes"].append(note)
        return {"traits": traits, "removals": removals, "index": list(index.values())}

    def submit_counterexample(
        self,
        trait_id: str,
        evidence: list[CounterexampleInput],
        *,
        now: float,
        clue: NonemptyText | None = None,
        narrowed_situation: NonemptyText | None = None,
        summary_sources: Iterable[tuple[str, str]] = (),
        verified_evidence_ids: set[int] | None = None,
    ) -> str:
        """Revise using verified old evidence plus new evidence.

        When supplied, the verified ID set is extended only after commit, so later
        actions in this summary can count this batch's newly accepted evidence.
        """
        if not evidence:
            raise ValueError("At least one counterexample is required")
        if (clue is None) != (narrowed_situation is None):
            raise ValueError("clue and narrowed_situation must be provided together")
        if (
            clue is not None
            and narrowed_situation is not None
            and (not clue.strip() or not narrowed_situation.strip())
        ):
            raise ValueError("clue and narrowed_situation must be nonempty")
        qualified = None if verified_evidence_ids is None else set(verified_evidence_ids)
        with self._database.transaction() as conn:
            self._ensure_sources_live_in(conn, summary_sources)
            self._ensure_dependencies_in(conn, verified_evidence_ids)
            trait = self._owned_trait_in(conn, trait_id)
            if trait is None:
                raise ValueError("Trait not found")
            evidence = [
                item for item in evidence if self._evidence_allowed_in(conn, trait["kind"], item)
            ]
            if not evidence:
                raise ValueError("Student removed this evidence")
            excluded = int(clue is not None)
            for item in evidence:
                evidence_id = self._insert_evidence(conn, trait_id, item, excluded=excluded)
                if qualified is not None:
                    qualified.add(evidence_id)
            if clue is not None:
                conn.execute(
                    """UPDATE learning_trait_evidence SET excluded=1
                       WHERE trait_id=? AND user_id=? AND role='counterexample' AND excluded=0""",
                    (trait_id, self._user_id),
                )
                conn.execute(
                    """UPDATE learning_traits SET situation=?,updated_at=?
                       WHERE id=? AND user_id=?""",
                    (narrowed_situation, now, trait_id, self._user_id),
                )
                result = "narrowed"
            else:
                result = self._overturn_if_qualified_in(
                    conn, trait, now, verified_evidence_ids=qualified
                )
                if result != "overturned":
                    result = "downgraded_or_kept"
            if result != "overturned":
                confidence = self._confidence_in(
                    conn, trait_id, user_id=self._user_id, verified_evidence_ids=qualified
                )
                conn.execute(
                    """UPDATE learning_traits SET confidence=?,updated_at=?
                       WHERE id=? AND user_id=?""",
                    (confidence, now, trait_id, self._user_id),
                )
        if verified_evidence_ids is not None:
            verified_evidence_ids.update(qualified)
        return result

    def confirm_alternative(
        self,
        trait_id: str,
        alternative_index: int,
        *,
        now: float,
        summary_sources: Iterable[tuple[str, str]] = (),
        verified_evidence_ids: set[int] | None = None,
    ) -> None:
        """Remove a trait after one of its alternative explanations is confirmed."""
        with self._database.transaction() as conn:
            self._ensure_sources_live_in(conn, summary_sources)
            self._ensure_dependencies_in(conn, verified_evidence_ids)
            trait = self._owned_trait_in(conn, trait_id)
            if trait is None:
                raise ValueError("Trait not found")
            if not 0 <= alternative_index < len(json.loads(trait["alternatives_json"])):
                raise ValueError("Alternative index out of range")
            self._write_removal_in(
                conn,
                trait,
                "alternative_confirmed",
                now,
                verified_evidence_ids=verified_evidence_ids,
            )

    def _owned_trait_in(self, conn: sqlite3.Connection, trait_id: str) -> sqlite3.Row | None:
        return conn.execute(
            "SELECT * FROM learning_traits WHERE id=? AND user_id=?",
            (trait_id, self._user_id),
        ).fetchone()

    def _ensure_sources_live_in(
        self, conn: sqlite3.Connection, sources: Iterable[tuple[str, str]]
    ) -> None:
        """Fence cached model inputs under the same write lock as the resulting action."""
        repository = TeachingRepository(conn)
        if any(
            repository.trait_source_revoked(self._user_id, session_id, turn_id)
            for session_id, turn_id in sources
        ):
            raise ValueError("Learning trait source was revoked")

    def _insert_evidence(
        self, conn: sqlite3.Connection, trait_id: str, item: TraitEvidenceInput, *, excluded: int
    ) -> int:
        self._ensure_sources_live_in(
            conn, ((item.session_id, turn_id) for turn_id in item.turn_ids)
        )
        cursor = conn.execute(
            """INSERT INTO learning_trait_evidence
               (trait_id,user_id,role,source,session_id,hint_level,paths_offered,same_problem,
                occurred_at,learner_quote,quote_turn_id,note,excluded)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (
                trait_id,
                self._user_id,
                item.role,
                item.source,
                item.session_id,
                item.hint_level,
                item.paths_offered,
                item.same_problem,
                item.occurred_at,
                item.learner_quote,
                item.quote_turn_id,
                item.note,
                excluded,
            ),
        )
        conn.executemany(
            "INSERT INTO learning_trait_evidence_turns(evidence_id,turn_id) VALUES (?,?)",
            [(cursor.lastrowid, turn_id) for turn_id in dict.fromkeys(item.turn_ids)],
        )
        return cursor.lastrowid

    def _overturn_if_qualified_in(
        self,
        conn: sqlite3.Connection,
        trait: sqlite3.Row,
        now: float,
        *,
        verified_evidence_ids: set[int] | None = None,
    ) -> str:
        sessions = conn.execute(
            """SELECT id,session_id FROM learning_trait_evidence
               WHERE trait_id=? AND user_id=? AND role='counterexample' AND excluded=0""",
            (trait["id"], self._user_id),
        ).fetchall()
        if (
            len(
                {
                    row["session_id"]
                    for row in sessions
                    if verified_evidence_ids is None or row["id"] in verified_evidence_ids
                }
            )
            < 2
        ):
            return "downgraded_or_kept"
        self._write_removal_in(
            conn, trait, "counterexamples", now, verified_evidence_ids=verified_evidence_ids
        )
        return "overturned"

    def _write_removal_in(
        self,
        conn: sqlite3.Connection,
        trait: sqlite3.Row,
        reason: str,
        now: float,
        *,
        verified_evidence_ids: set[int] | None = None,
    ) -> None:
        evidence = conn.execute(
            """SELECT id,session_id,role FROM learning_trait_evidence
               WHERE trait_id=? AND user_id=? AND excluded=0 AND role IN
                   ('support_stuck','support_worked','counterexample')""",
            (trait["id"], self._user_id),
        ).fetchall()
        removal_id = conn.execute(
            """INSERT INTO learning_trait_removals
               (user_id,trait_id,kind,statement,situation,reason,removed_at)
               VALUES (?,?,?,?,?,?,?)""",
            (
                self._user_id,
                trait["id"],
                trait["kind"],
                trait["statement"],
                trait["situation"],
                reason,
                now,
            ),
        ).lastrowid
        conn.executemany(
            """INSERT INTO learning_trait_removal_sessions(removal_id,session_id,role)
               VALUES (?,?,?)""",
            sorted(
                {
                    (
                        removal_id,
                        item["session_id"],
                        "counterexample" if item["role"] == "counterexample" else "support",
                    )
                    for item in evidence
                    if verified_evidence_ids is None or item["id"] in verified_evidence_ids
                }
            ),
        )
        conn.execute(
            "DELETE FROM learning_traits WHERE id=? AND user_id=?", (trait["id"], self._user_id)
        )
        from deeptutor.learning.turn_record_repository import TurnRecordRepository

        TurnRecordRepository(conn).prune_traits(user_id=self._user_id)

    def _traits_in(
        self, conn: sqlite3.Connection, *, trait_id: str | None = None
    ) -> list[dict[str, Any]]:
        rows = conn.execute(
            """SELECT * FROM learning_traits WHERE user_id=?"""
            + (" AND id=?" if trait_id is not None else "")
            + " ORDER BY created_at,id",
            (self._user_id, *((trait_id,) if trait_id is not None else ())),
        ).fetchall()
        result = []
        for row in rows:
            trait = dict(row)
            trait["alternatives"] = json.loads(trait.pop("alternatives_json"))
            trait["counterexample_searched"] = bool(trait["counterexample_searched"])
            evidence = [
                dict(item)
                for item in conn.execute(
                    """SELECT * FROM learning_trait_evidence
                       WHERE trait_id=? AND user_id=? ORDER BY id""",
                    (row["id"], self._user_id),
                )
            ]
            for item in evidence:
                item["turn_ids"] = [
                    turn["turn_id"]
                    for turn in conn.execute(
                        """SELECT turn_id FROM learning_trait_evidence_turns
                           WHERE evidence_id=? ORDER BY turn_id""",
                        (item["id"],),
                    )
                ]
                item["same_problem"] = bool(item["same_problem"])
                item["excluded"] = bool(item["excluded"])
            trait["evidence"] = evidence
            trait["last_supported_at"] = max(
                (item["occurred_at"] for item in evidence if item["role"] != "counterexample"),
                default=None,
            )
            result.append(trait)
        return result

    def _removals_in(
        self, conn: sqlite3.Connection, *, kind: str | None = None
    ) -> list[dict[str, Any]]:
        rows = conn.execute(
            "SELECT * FROM learning_trait_removals WHERE user_id=?"
            + (" AND kind=?" if kind is not None else "")
            + " ORDER BY removed_at,id",
            (self._user_id, *((kind,) if kind is not None else ())),
        ).fetchall()
        result = []
        for row in rows:
            removal = dict(row)
            removal["sessions"] = [
                dict(item)
                for item in conn.execute(
                    """SELECT session_id,role FROM learning_trait_removal_sessions
                       WHERE removal_id=? ORDER BY session_id,role""",
                    (row["id"],),
                )
            ]
            result.append(removal)
        return result
