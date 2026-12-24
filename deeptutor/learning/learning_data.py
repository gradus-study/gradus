"""Teaching-data writes, supersede cascades, re-keying and read projections.

``LearningDataStore`` owns every write to the teaching-data tables. Writes take ``BEGIN IMMEDIATE`` on the learner's
``mastery.sqlite3`` (the same discipline as ``CourseStore``), one transaction per turn. The cascade helpers take
an open connection so ``CourseStore.commit_turn``, ``correct`` and ``resolve`` run them inside their own
transaction.

Nothing here writes ``QuizAttempt`` or ``LearningEvidence``: teaching events and
``tm_attempt_meta`` are side records of what DT already graded, never the source of mastery. There is one
projection over ``mastery_paths``: a freshly ingested ``turn_focus`` event advances the course cursor and the
taught marks (``deeptutor.learning.turn_focus``) inside the same transaction as the event insert. Mastery θ
still changes only through grading; no other ``mastery_*`` state is touched.
"""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

import asyncio
from collections.abc import Iterable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, field
import json
import logging
import sqlite3
from typing import TYPE_CHECKING, Any

from deeptutor.learning.learning_data_vocabulary import LearningDataVocabulary
from deeptutor.learning.learning_ingest import (
    IngestRequest,
    NotationWrite,
)
from deeptutor.learning.notation import NotationDefinition
from deeptutor.learning.turn_focus import apply_turn_focus as apply_turn_focus

if TYPE_CHECKING:
    from deeptutor.learning.application import LearningApplication

logger = logging.getLogger(__name__)

if TYPE_CHECKING:
    from deeptutor.learning.book_exercise import ExerciseHistory


@dataclass(slots=True)
class TurnKeys:
    """Keys of one turn, from its ``tm_turn_records`` row (or the context's course block without one)."""

    session_id: str
    turn_id: str
    binding_id: str = ""
    course_id: str = ""
    path_id: str = ""
    recorded: bool = False
    status: str = ""


@dataclass(slots=True)
class DtEvent:
    """One DT-produced event. ``key`` makes the write idempotent within its turn."""

    event_type: str
    key: str
    payload: dict[str, Any] = field(default_factory=dict)
    kp_id: str = ""
    task_id: str = ""
    supersede_keep: bool = False


@dataclass(slots=True)
class AttemptRecord:
    """One graded card answer (one leaf of a group card) as ``tm_attempt_meta`` stores it."""

    question_id: str
    interaction_id: str
    kp_id: str
    result: str
    independent_hint: bool | None = None
    question_snapshot: dict[str, Any] | None = None
    exercise_id: str = ""


@dataclass(slots=True)
class IngestResult:
    status: str
    events_count: int = 0
    rejected_count: int = 0
    error: str = ""


class LearningDataStore:
    """Writes and cascades for the teaching-data tables of one learner store."""

    DT_SCHEMA = LearningDataVocabulary.ENVELOPE_SCHEMA

    @property
    def _application(self) -> LearningApplication:
        return self._application_for(self._learning.scope)

    def _application_for(self, scope: Any) -> LearningApplication:
        from deeptutor.learning.application import LearningApplication

        app = LearningApplication(self._learning._db, learning_store=self._learning, scope=scope)
        app._ingest_attempt = self._ingest_once
        return app

    @staticmethod
    def _request_scope(request: IngestRequest) -> Any:
        """An ingest carries its owner; it never depends on the ambient account."""
        from deeptutor.services.session.events import SessionScope

        return SessionScope(request.user_id, request.workspace_id)

    def __init__(self, learning_store: Any = None) -> None:
        if learning_store is None:
            from deeptutor.learning.storage import LearningStore

            learning_store = LearningStore()
        self._learning = learning_store

    @classmethod
    def ingest_default(cls, request: IngestRequest) -> IngestResult:
        """Ingest into the current user's default store (called from a worker thread)."""
        return cls().ingest(request)

    # ---- connections --------------------------------------------------------------------------

    @contextmanager
    def _write(self) -> Iterator[sqlite3.Connection]:
        with self._application._write() as value:
            yield value

    @contextmanager
    def _read(self) -> Iterator[sqlite3.Connection]:
        with self._application._read() as value:
            yield value

    # ---- turn keys ----------------------------------------------------------------------------

    @staticmethod
    def turn_keys(
        conn: sqlite3.Connection,
        session_id: str,
        turn_id: str,
        *,
        fallback_binding_id: str = "",
        fallback_path_id: str = "",
        fallback_course_id: str = "",
    ) -> TurnKeys:
        from deeptutor.learning.application import LearningApplication

        return LearningApplication.turn_keys(
            conn,
            session_id,
            turn_id,
            fallback_binding_id=fallback_binding_id,
            fallback_path_id=fallback_path_id,
            fallback_course_id=fallback_course_id,
        )

    @staticmethod
    def outline_kp_ids(conn: sqlite3.Connection, path_id: str) -> frozenset[str] | None:
        from deeptutor.learning.application import LearningApplication

        return LearningApplication.outline_kp_ids(conn, path_id)

    # ---- in-stream ingest ---------------------------------------------------------

    def ingest(self, request: IngestRequest) -> IngestResult:
        """Write one turn's batch: retried once, then recorded as ``failed`` (never raises on write errors)."""
        return self._application_for(self._request_scope(request)).ingest(request)

    def _ingest_once(self, request: IngestRequest) -> IngestResult:
        return self._application_for(self._request_scope(request))._ingest_once(request)

    @staticmethod
    def _tm_rows(conn: sqlite3.Connection, turn_id: str) -> int:
        from deeptutor.learning.application import LearningApplication

        return LearningApplication._tm_rows(conn, turn_id)

    # ---- notation side-write -------------------------------------------------

    def _write_notation(
        self, conn: sqlite3.Connection, keys: TurnKeys, writes: list[NotationWrite], *, now: float
    ) -> int:
        return self._application._write_notation(conn, keys, writes, now=now)

    @staticmethod
    def _upsert_notation(
        conn: sqlite3.Connection,
        keys: TurnKeys,
        definition: NotationDefinition,
        *,
        seq: int,
        now: float,
    ) -> None:
        from deeptutor.learning.application import LearningApplication

        return LearningApplication._upsert_notation(conn, keys, definition, seq=seq, now=now)

    @classmethod
    def void_notation_of_turns(
        cls, conn: sqlite3.Connection, turn_ids: Iterable[str], *, reason: str = "superseded"
    ) -> int:
        from deeptutor.learning.application import LearningApplication

        return LearningApplication.void_notation_of_turns(conn, turn_ids, reason=reason)

    @classmethod
    def _mark_turn(
        cls,
        conn: sqlite3.Connection,
        turn_id: str,
        *,
        status: str,
        error: str,
        rejected: int,
        events: int | None = None,
    ) -> None:
        from deeptutor.learning.application import LearningApplication

        return LearningApplication._mark_turn(
            conn, turn_id, status=status, error=error, rejected=rejected, events=events
        )

    # ---- DT-produced events -------------------------------------------------------

    def record_dt_events(
        self,
        *,
        session_id: str,
        turn_id: str,
        events: list[DtEvent],
        user_id: str,
        workspace_id: str,
        fallback: Mapping[str, Any] | None = None,
        supersession: Mapping[str, Any] | None = None,
    ) -> int:
        """Insert DT-produced events of one turn in one transaction. Returns the number of new rows."""
        return self._application.record_dt_events(
            session_id=session_id,
            turn_id=turn_id,
            events=events,
            user_id=user_id,
            workspace_id=workspace_id,
            fallback=fallback,
            supersession=supersession,
        )

    def record_attempts(
        self,
        *,
        session_id: str,
        turn_id: str,
        path_id: str,
        attempts: list[AttemptRecord],
        user_id: str,
        workspace_id: str,
        fallback: Mapping[str, Any] | None = None,
        supersession: Mapping[str, Any] | None = None,
    ) -> int:
        """``tm_attempt_meta`` rows and ``attempt_graded`` events for graded card answers (best-effort caller).

        ``attempts`` are the graded leaves of one interaction. ``attempt_index`` counts the attempts on the
        same path and knowledge point *before* this interaction (the grade already appended this
        interaction's own attempts to ``quiz_attempts``) plus the leaf's ordinal among this interaction's leaves
        on that knowledge point.
        """
        return self._application.record_attempts(
            session_id=session_id,
            turn_id=turn_id,
            path_id=path_id,
            attempts=attempts,
            user_id=user_id,
            workspace_id=workspace_id,
            fallback=fallback,
            supersession=supersession,
        )

    def record_exercise_skips(
        self,
        *,
        path_id: str,
        session_id: str,
        turn_id: str,
        skipped: list[AttemptRecord],
    ) -> int:
        """``tm_attempt_meta`` rows for bank cards the learner skipped (best-effort caller).

        A skipped card counts as seen: ``seen_exercise_ids`` reads these rows, so the item is not served again as
        a new card. The row carries ``exercise_id`` but no grade, independence or attempt index, and no
        ``attempt_graded`` event is written (a skip is not an attempt). It needs no course record, so a native
        mastery session is covered as well. Consumers counting attempts in ``tm_attempt_meta`` must filter
        ``attempt_index IS NOT NULL``: skip rows are not attempts. ``skipped`` entries without an ``exercise_id`` are ignored.
        """
        return self._application.record_exercise_skips(
            path_id=path_id, session_id=session_id, turn_id=turn_id, skipped=skipped
        )

    def _apply_supersession_refs(
        self, conn: sqlite3.Connection, keys: TurnKeys, supersession: Mapping[str, Any] | None
    ) -> None:
        return self._application._apply_supersession_refs(conn, keys, supersession)

    @classmethod
    def apply_supersession(
        cls,
        conn: sqlite3.Connection,
        *,
        session_id: str,
        turn_id: str,
        user_id: str,
        workspace_id: str,
        message_ids: Iterable[str] = (),
        change_event_id: str = "",
        superseded_turn_id: str = "",
        abandoned_message_ids: Iterable[str] = (),
        abandoned_turn_ids: Iterable[str] = (),
    ) -> list[str]:
        """(re)apply a turn's supersession in the current transaction; idempotent.

        The regenerated turn and the turns of an abandoned edit branch become ``superseded`` by ``turn_id`` if
        their record is still ``active``, and their AI-derived events are voided. Returns the affected turns.
        """
        from deeptutor.learning.application import LearningApplication

        return LearningApplication.apply_supersession(
            conn,
            user_id=user_id, workspace_id=workspace_id,
            message_ids=message_ids, change_event_id=change_event_id,
            session_id=session_id,
            turn_id=turn_id,
            superseded_turn_id=superseded_turn_id,
            abandoned_message_ids=abandoned_message_ids,
            abandoned_turn_ids=abandoned_turn_ids,
        )

    #: ``voided_by_turn_id`` of a deleted turn: no turn replaced it. The void reason stays ``superseded``
    #: (the stored vocabulary has no ``deleted``; a CHECK change would rebuild ``tm_events``).
    DELETED_BY = "deleted"

    @classmethod
    def void_deleted_turns(
        cls, conn: sqlite3.Connection, *, session_id: str, turn_ids: Iterable[str],
        user_id: str, workspace_id: str, message_ids: Iterable[str] = (),
        change_event_id: str = "",
    ) -> list[str]:
        """The student deleted these turns: their AI-derived events are voided and the course is rebuilt.

        Reuses the supersession cascade (records ``superseded``, events voided, dependents flagged), then
        re-derives the taught marks and cursor from the turns that remain valid. Idempotent.
        """
        from deeptutor.learning.application import LearningApplication

        return LearningApplication.void_deleted_turns(
            conn, session_id=session_id, turn_ids=turn_ids,
            user_id=user_id, workspace_id=workspace_id,
            message_ids=message_ids, change_event_id=change_event_id,
        )

    def delete_turns(self, *, session_id: str, turn_ids: Iterable[str]) -> list[str]:
        """:meth:`void_deleted_turns` in its own transaction (the delete route's entry)."""
        return self._application.delete_turns(session_id=session_id, turn_ids=turn_ids)

    @classmethod
    def void_failed_turn(
        cls, conn: sqlite3.Connection, *, turn_id: str, status: str,
        user_id: str, workspace_id: str,
    ) -> int:
        from deeptutor.learning.application import LearningApplication

        return LearningApplication.void_failed_turn(
            conn, turn_id=turn_id, status=status, user_id=user_id,
            workspace_id=workspace_id,
        )

    @classmethod
    def materialize_session_voids(cls, conn: sqlite3.Connection, session_id: str) -> int:
        from deeptutor.learning.application import LearningApplication

        return LearningApplication.materialize_session_voids(conn, session_id)

    def _keys_with_fallback(
        self,
        conn: sqlite3.Connection,
        session_id: str,
        turn_id: str,
        fallback: Mapping[str, Any] | None,
    ) -> TurnKeys:
        return self._application._keys_with_fallback(conn, session_id, turn_id, fallback)

    def _insert_dt_event(
        self,
        conn: sqlite3.Connection,
        keys: TurnKeys,
        event: DtEvent,
        *,
        user_id: str,
        workspace_id: str,
    ) -> int:
        return self._application._insert_dt_event(
            conn, keys, event, user_id=user_id, workspace_id=workspace_id
        )

    @staticmethod
    def _attempt_counts(conn: sqlite3.Connection, path_id: str) -> dict[str, int]:
        from deeptutor.learning.application import LearningApplication

        return LearningApplication._attempt_counts(conn, path_id)

    # ---- answer exposures ------------------------------------------------------

    EXPOSURE_KINDS = LearningDataVocabulary.EXPOSURE_KINDS

    @classmethod
    def exposures_of(cls, row: Mapping[str, Any]) -> list[tuple[str, str, str, str]]:
        from deeptutor.learning.application import LearningApplication

        return LearningApplication.exposures_of(row)

    @classmethod
    def record_answer_exposures(
        cls,
        conn: sqlite3.Connection,
        request: IngestRequest,
        keys: TurnKeys,
        rows: Iterable[Mapping[str, Any]],
    ) -> int:
        from deeptutor.learning.application import LearningApplication

        return LearningApplication.record_answer_exposures(conn, request, keys, rows)

    @staticmethod
    def _exposure_rows(conn: sqlite3.Connection, kind: str, user_id: str) -> list[sqlite3.Row]:
        from deeptutor.learning.application import LearningApplication

        return LearningApplication._exposure_rows(conn, kind, user_id)

    @classmethod
    def answer_shown_exercise_ids(cls, conn: sqlite3.Connection, *, user_id: str = "") -> set[str]:
        from deeptutor.learning.application import LearningApplication

        return LearningApplication.answer_shown_exercise_ids(conn, user_id=user_id)

    @classmethod
    def answers_seen_chapters(
        cls, conn: sqlite3.Connection, *, user_id: str = ""
    ) -> set[tuple[str, str]]:
        from deeptutor.learning.application import LearningApplication

        return LearningApplication.answers_seen_chapters(conn, user_id=user_id)

    @classmethod
    def skipped_exercise_ids(cls, conn: sqlite3.Connection, *, path_id: str) -> set[str]:
        from deeptutor.learning.application import LearningApplication

        return LearningApplication.skipped_exercise_ids(conn, path_id=path_id)

    @classmethod
    def exercise_history(
        cls, conn: sqlite3.Connection, *, user_id: str = "", path_id: str = ""
    ) -> ExerciseHistory:
        from deeptutor.learning.application import LearningApplication
        from deeptutor.learning.book_exercise import ExerciseHistory

        return ExerciseHistory(
            **LearningApplication.exercise_history(conn, user_id=user_id, path_id=path_id)
        )

    @classmethod
    def read_exercise_history(
        cls,
        learning_store: Any,
        *,
        user_id: str = "",
        path_id: str = "",
    ) -> ExerciseHistory:
        """``exercise_history`` for a learner store, opening the read connection here (never in a picker)."""
        from deeptutor.learning.application import LearningApplication
        from deeptutor.learning.book_exercise import ExerciseHistory

        return ExerciseHistory(
            **LearningApplication.read_exercise_history(
                learning_store, user_id=user_id, path_id=path_id
            )
        )

    @staticmethod
    def _hinted(conn: sqlite3.Connection, session_id: str, kp_id: str) -> bool:
        from deeptutor.learning.application import LearningApplication

        return LearningApplication._hinted(conn, session_id, kp_id)

    # ---- supersede cascade -----------------------------------------------

    @classmethod
    def supersede_turns(
        cls, conn: sqlite3.Connection, *, session_id: str, turn_ids: Iterable[str], by_turn_id: str
    ) -> int:
        from deeptutor.learning.application import LearningApplication

        return LearningApplication.supersede_turns(
            conn, session_id=session_id, turn_ids=turn_ids, by_turn_id=by_turn_id
        )

    @staticmethod
    def flag_dependents(conn: sqlite3.Connection, refs: list[str]) -> None:
        from deeptutor.learning.application import LearningApplication

        return LearningApplication.flag_dependents(conn, refs)

    # ---- binding back-fill and re-keying ------------------------

    @staticmethod
    def backfill_binding(
        conn: sqlite3.Connection, *, binding_id: str, course_id: str, path_id: str
    ) -> None:
        from deeptutor.learning.application import LearningApplication

        return LearningApplication.backfill_binding(
            conn, binding_id=binding_id, course_id=course_id, path_id=path_id
        )

    @staticmethod
    def adopt_unbound(
        conn: sqlite3.Connection, *, session_id: str, binding_id: str, course_id: str, path_id: str
    ) -> None:
        from deeptutor.learning.application import LearningApplication

        return LearningApplication.adopt_unbound(
            conn, session_id=session_id, binding_id=binding_id, course_id=course_id, path_id=path_id
        )

    @classmethod
    def rekey_binding(cls, conn: sqlite3.Connection, *, binding_id: str, course_id: str) -> None:
        """Correct: the binding's rows move to the new course; ``path_id`` and mastery evidence stay.

        Misconceptions follow their evidence: a row whose evidence cites this binding's events moves, without recompute
        of status or counts, and is flagged ``needs_recompute``; a row the new course already has for the same
        ``(kp_id, error_code)`` absorbs the evidence instead of a new row being created.
        """
        from deeptutor.learning.application import LearningApplication

        return LearningApplication.rekey_binding(conn, binding_id=binding_id, course_id=course_id)

    @staticmethod
    def _rekey_misconceptions(conn: sqlite3.Connection, course_id: str) -> None:
        from deeptutor.learning.application import LearningApplication

        return LearningApplication._rekey_misconceptions(conn, course_id)


class LearningDataReader:
    """Read projections of the teaching events (learning profile, audits).

    Archived courses are included. Rows whose conversation was deleted keep their session id and are
    labelled through ``tm_deleted_sessions``.
    """

    DELETED_LABEL = "来自已删除对话"
    MAX_ROWS = 1000

    def __init__(self, learning_store: Any = None) -> None:
        if learning_store is None:
            from deeptutor.learning.storage import LearningStore

            learning_store = LearningStore()
        self._learning = learning_store

    def events(
        self,
        *,
        course_id: str | None = None,
        session_id: str | None = None,
        turn_id: str | None = None,
        effective: bool = True,
        limit: int = 500,
    ) -> list[dict[str, Any]]:
        clauses: list[str] = []
        params: list[Any] = []
        for column, value in (
            ("course_id", course_id),
            ("session_id", session_id),
            ("turn_id", turn_id),
        ):
            if value is not None:
                clauses.append(f"e.{column} = ?")
                params.append(str(value))
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        source = "tm_events_effective" if effective else "tm_events"
        params.append(max(1, min(int(limit), self.MAX_ROWS)))
        rows = self._learning._application.teaching_events_with_deleted_sessions(
            source, where, tuple(params)
        )
        projected: list[dict[str, Any]] = []
        for row in rows:
            item = dict(row)
            deleted = bool(item.pop("session_deleted", 0))
            item["session_deleted"] = deleted
            item["provenance_label"] = self.DELETED_LABEL if deleted else ""
            try:
                item["payload"] = json.loads(item.get("payload_json") or "{}")
            except (TypeError, ValueError):
                item["payload"] = {}
            projected.append(item)
        return projected


class DtLearningEvents:
    """DT-produced events of one teaching turn, written best-effort after DT's own commit."""

    def __init__(
        self,
        *,
        session_id: str,
        turn_id: str,
        course_block: Mapping[str, Any] | None,
        superseded_turn_id: str = "",
        abandoned: Mapping[str, Any] | None = None,
    ) -> None:
        self._session_id = str(session_id or "")
        self._turn_id = str(turn_id or "")
        self._block = dict(course_block) if isinstance(course_block, Mapping) else None
        refs = abandoned if isinstance(abandoned, Mapping) else {}
        # The writers re-apply the turn-start supersession (idempotent) in their own transaction.
        self._supersession = {
            "superseded_turn_id": str(superseded_turn_id or ""),
            "message_ids": list(refs.get("message_ids") or []),
            "turn_ids": list(refs.get("turn_ids") or []),
        }

    @property
    def active(self) -> bool:
        """Only a teaching turn (a context with a course block) records teaching events."""
        return self._block is not None and bool(self._turn_id)

    @staticmethod
    def _identity() -> tuple[str, str]:
        from deeptutor.access.account import get_current_user
        from deeptutor.services.workspace.context import current_workspace_id

        return str(getattr(get_current_user(), "id", "") or ""), current_workspace_id()

    async def _run(self, label: str, call: Any) -> None:
        try:
            await asyncio.to_thread(call)
        except Exception:  # noqa: BLE001 - teaching data never fails the turn or the grade
            logger.warning("%s for turn %s was not recorded", label, self._turn_id, exc_info=True)

    async def events(self, events: list[DtEvent]) -> None:
        if not self.active or not events:
            return
        user_id, workspace_id = self._identity()
        await self._run(
            "DT learning events",
            lambda: LearningDataStore().record_dt_events(
                session_id=self._session_id,
                turn_id=self._turn_id,
                events=events,
                user_id=user_id,
                workspace_id=workspace_id,
                fallback=self._block,
                supersession=self._supersession,
            ),
        )

    async def card_skipped(self, *, question_id: str) -> None:
        await self.events(
            [
                DtEvent(
                    event_type="card_skipped", key=question_id, payload={"question_id": question_id}
                )
            ]
        )

    async def practice(
        self,
        *,
        knowledge_point_id: str,
        question_type: str,
        difficulty: str,
        practice_only: bool,
        question_id: str = "",
        unavailable_reason: str = "",
    ) -> None:
        """``practice_requested`` for every request, ``practice_unavailable`` when no card was posed."""
        request_payload: dict[str, Any] = {
            "knowledge_point_id": knowledge_point_id,
            "question_type": question_type,
            "difficulty": difficulty,
            "practice_only": practice_only,
        }
        if question_id:
            request_payload["question_id"] = question_id
        events = [
            DtEvent(
                event_type="practice_requested",
                key="request",
                payload=request_payload,
                kp_id=knowledge_point_id,
            )
        ]
        if unavailable_reason:
            events.append(
                DtEvent(
                    event_type="practice_unavailable",
                    key=unavailable_reason,
                    payload={"reason": unavailable_reason},
                    kp_id=knowledge_point_id,
                )
            )
        await self.events(events)

    async def attempt_graded(
        self, *, path_id: str, grade: Mapping[str, Any], interaction_id: str
    ) -> None:
        """``attempt_graded`` and ``tm_attempt_meta`` for a card answer DT graded before the tutor ran."""
        if (
            not self.active
            or not path_id
            or not isinstance(grade, Mapping)
            or grade.get("replayed")
        ):
            return
        user_id, workspace_id = self._identity()

        def _write() -> None:
            from deeptutor.learning.storage import LearningStore

            store = LearningStore()
            attempts = self.attempts_from_grade(store, path_id, grade, interaction_id)
            LearningDataStore(store).record_attempts(
                session_id=self._session_id,
                turn_id=self._turn_id,
                path_id=path_id,
                attempts=attempts,
                user_id=user_id,
                workspace_id=workspace_id,
                fallback=self._block,
                supersession=self._supersession,
            )

        await self._run("attempt_graded", _write)

    @classmethod
    def attempts_from_grade(
        cls, store: Any, path_id: str, grade: Mapping[str, Any], interaction_id: str
    ) -> list[AttemptRecord]:
        """One record per graded question (each leaf of a group card). Answer keys are never copied."""
        interaction_id = str(interaction_id or grade.get("question_id") or "")
        question = None
        try:
            interaction = store.get_interaction(path_id, interaction_id) if interaction_id else None
            question = getattr(interaction, "question", None)
        except Exception:  # noqa: BLE001 - the snapshot is optional
            question = None
        result = grade.get("result")
        leaves: list[Mapping[str, Any]] = []
        if isinstance(result, Mapping) and isinstance(result.get("results"), list):
            leaves = [leaf for leaf in result["results"] if isinstance(leaf, Mapping)]
        if not leaves:
            leaves = [
                {
                    "question_id": grade.get("question_id"),
                    "knowledge_point_id": grade.get("knowledge_point_id"),
                    "result": result.get("result") if isinstance(result, Mapping) else "",
                    "is_correct": grade.get("is_correct"),
                    "independent": result.get("independent")
                    if isinstance(result, Mapping)
                    else None,
                }
            ]
        records: list[AttemptRecord] = []
        for leaf in leaves:
            question_id = str(leaf.get("question_id") or "")
            if not question_id:
                continue
            outcome = str(leaf.get("result") or "")
            if not outcome and isinstance(leaf.get("is_correct"), bool):
                outcome = "correct" if leaf["is_correct"] else "incorrect"
            snapshot, exercise_id = cls._snapshot(question, question_id)
            independent = leaf.get("independent")
            records.append(
                AttemptRecord(
                    question_id=question_id,
                    interaction_id=interaction_id,
                    kp_id=str(
                        leaf.get("knowledge_point_id") or grade.get("knowledge_point_id") or ""
                    ),
                    result=outcome,
                    independent_hint=independent if isinstance(independent, bool) else None,
                    question_snapshot=snapshot,
                    exercise_id=exercise_id,
                )
            )
        return records

    @staticmethod
    def _snapshot(question: Any, question_id: str) -> tuple[dict[str, Any] | None, str]:
        """A live question's text and options; a bank item only by its id."""
        if question is None:
            return None, ""
        target = question
        for leaf in getattr(question, "questions", None) or []:
            if getattr(leaf, "question_id", "") == question_id:
                target = leaf
                break
        provenance = getattr(target, "provenance", None) or {}
        exercise_id = (
            str(provenance.get("exercise_id") or "") if isinstance(provenance, Mapping) else ""
        )
        if exercise_id:
            return None, exercise_id
        options = []
        for option in getattr(target, "options", None) or []:
            options.append(
                {
                    "label": str(getattr(option, "label", "") or ""),
                    "body": str(getattr(option, "body", "") or ""),
                }
            )
        return (
            {
                "question_id": str(getattr(target, "question_id", "") or question_id),
                "knowledge_point_id": str(getattr(target, "knowledge_point_id", "") or ""),
                "question_type": str(getattr(target, "question_type", "") or ""),
                "prompt": str(getattr(target, "prompt", "") or ""),
                "options": options,
            },
            "",
        )


class AbandonedBranch:
    """Editing an earlier message abandons the turns below it; their events are superseded.

    The new user message hangs under ``parent_message_id``. Every message already below that parent belongs
    to the branch being left; the teaching turns that produced or answered those messages are the abandoned
    ones (matched by ``tm_turn_records.message_id`` and by the user rows' ``turn_id`` metadata).
    """

    @staticmethod
    def below(
        messages: list[Mapping[str, Any]], parent_message_id: Any
    ) -> tuple[set[str], set[str]]:
        """``(message ids, turn ids)`` of every message under ``parent_message_id`` (``None``: all)."""
        children: dict[str, list[Mapping[str, Any]]] = {}
        for message in messages:
            parent = message.get("parent_message_id")
            children.setdefault("" if parent is None else str(parent), []).append(message)
        root = "" if parent_message_id is None else str(parent_message_id)
        message_ids: set[str] = set()
        turn_ids: set[str] = set()
        stack = list(children.get(root, []))
        while stack:
            message = stack.pop()
            message_id = str(message.get("id") or "")
            if not message_id or message_id in message_ids:
                continue
            message_ids.add(message_id)
            metadata = message.get("metadata")
            if isinstance(metadata, Mapping) and metadata.get("turn_id"):
                turn_ids.add(str(metadata["turn_id"]))
            stack.extend(children.get(message_id, []))
        return message_ids, turn_ids


__all__ = [
    "AbandonedBranch",
    "AttemptRecord",
    "DtEvent",
    "DtLearningEvents",
    "IngestResult",
    "LearningDataReader",
    "LearningDataStore",
    "TurnKeys",
]
