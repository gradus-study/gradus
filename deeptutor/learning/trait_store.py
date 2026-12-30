"""Scope-bound learning traits with normalized evidence and deterministic confidence."""

from __future__ import annotations

import json
import sqlite3
from typing import Annotated, Any, Literal, Self
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

from deeptutor.learning.db import LearningDatabase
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


class TraitEvidenceInput(BaseModel):
    """Support facts supplied by the caller; quotes must identify a listed source turn."""

    model_config = ConfigDict(extra="forbid")

    role: Literal["support_stuck", "support_worked"]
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


class TraitStore:
    """Store traits for one user/workspace; callers gate automated writes, as for conditions."""

    def __init__(self, database: LearningDatabase, *, scope: SessionScope) -> None:
        self._database = database
        self._scope = scope

    def create(self, draft: TraitInput, *, now: float) -> dict[str, Any]:
        """Save accepted support atomically, or raise ValueError without writing.

        Input model validation reports invalid content and quotes. Following a single
        supplied route is discarded; no remaining support or a removal blacklist match
        rejects the whole trait. The caller supplies the write timestamp.
        """
        evidence = [
            item
            for item in draft.evidence
            if not (
                item.role == "support_worked"
                and item.paths_offered == 1
                and item.hint_level in ("route_given", "full_derivation")
            )
        ]
        if not evidence:
            raise ValueError("No support evidence remains after removing single-route following")
        with self._database.transaction() as conn:
            sessions = {item.session_id for item in evidence}
            for removal in self._removals_in(conn, kind=draft.kind):
                old_support = {
                    item["session_id"] for item in removal["sessions"] if item["role"] == "support"
                }
                if sessions <= old_support:
                    raise ValueError("Removed kind requires support from a new conversation")
            trait_id = f"trait-{uuid4().hex}"
            conn.execute(
                """INSERT INTO learning_traits
                   (id,user_id,workspace_id,kind,statement,situation,failure_boundary,
                    approach,tutor_use,alternatives_json,next_check,counterexample_searched,
                    confidence,created_at,updated_at)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,'weak',?,?)""",
                (
                    trait_id,
                    *self._identity(),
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
                cursor = conn.execute(
                    """INSERT INTO learning_trait_evidence
                       (trait_id,user_id,workspace_id,role,source,session_id,hint_level,
                        paths_offered,same_problem,occurred_at,learner_quote,quote_turn_id,note)
                       VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (
                        trait_id,
                        *self._identity(),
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
                    ),
                )
                conn.executemany(
                    """INSERT INTO learning_trait_evidence_turns(evidence_id,turn_id)
                       VALUES (?,?)""",
                    [(cursor.lastrowid, turn_id) for turn_id in dict.fromkeys(item.turn_ids)],
                )
            confidence = self.confidence_in(conn, trait_id)
            conn.execute(
                """UPDATE learning_traits SET confidence=?
                   WHERE id=? AND user_id=? AND workspace_id=?""",
                (confidence, trait_id, *self._identity()),
            )
            return self._traits_in(conn, trait_id=trait_id)[0]

    def confidence_in(self, conn: sqlite3.Connection, trait_id: str) -> str:
        """Calculate confidence from live scoped evidence in the caller's transaction.

        Missing traits are weak. Unexcluded counterexamples prevent confirmation;
        excluded support does not contribute to confirmation.
        """
        trait = conn.execute(
            """SELECT counterexample_searched FROM learning_traits
               WHERE id=? AND user_id=? AND workspace_id=?""",
            (trait_id, *self._identity()),
        ).fetchone()
        evidence = conn.execute(
            """SELECT role,session_id FROM learning_trait_evidence
               WHERE trait_id=? AND user_id=? AND workspace_id=? AND excluded=0""",
            (trait_id, *self._identity()),
        ).fetchall()
        roles = {row["role"] for row in evidence}
        sessions = {row["session_id"] for row in evidence if row["role"] != "counterexample"}
        return (
            "confirmed"
            if trait is not None
            and trait["counterexample_searched"]
            and {"support_stuck", "support_worked"} <= roles
            and len(sessions) >= 2
            and "counterexample" not in roles
            else "weak"
        )

    def list_traits(self) -> list[dict[str, Any]]:
        """Read all own traits with evidence, turn IDs and latest support timestamp."""
        with self._database.connect() as conn:
            return self._traits_in(conn)

    def read(self, trait_id: str) -> dict[str, Any] | None:
        """Return one own trait, or None for missing and foreign IDs alike."""
        with self._database.connect() as conn:
            rows = self._traits_in(conn, trait_id=trait_id)
            return rows[0] if rows else None

    def list_removals(self) -> list[dict[str, Any]]:
        """Read own removal snapshots, reasons and support/counterexample sessions."""
        with self._database.connect() as conn:
            return self._removals_in(conn)

    def _identity(self) -> tuple[str, str]:
        return self._scope.user_id, self._scope.workspace_id

    def _traits_in(
        self, conn: sqlite3.Connection, *, trait_id: str | None = None
    ) -> list[dict[str, Any]]:
        rows = conn.execute(
            """SELECT * FROM learning_traits WHERE user_id=? AND workspace_id=?"""
            + (" AND id=?" if trait_id is not None else "")
            + " ORDER BY created_at,id",
            (*self._identity(), *((trait_id,) if trait_id is not None else ())),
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
                       WHERE trait_id=? AND user_id=? AND workspace_id=? ORDER BY id""",
                    (row["id"], *self._identity()),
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
            """SELECT * FROM learning_trait_removals WHERE user_id=? AND workspace_id=?"""
            + (" AND kind=?" if kind is not None else "")
            + " ORDER BY removed_at,id",
            (*self._identity(), *((kind,) if kind is not None else ())),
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
