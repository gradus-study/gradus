# Modified by the Gradus project, 2026.
from __future__ import annotations

import asyncio
from collections.abc import Iterator
from contextlib import contextmanager
import logging
import posixpath
import re
import time
from typing import TYPE_CHECKING, Any, Literal, Protocol
import uuid

from deeptutor.learning.elo import EloConfig, EloMastery
from deeptutor.learning.grading import classify_error, grade_answer
from deeptutor.learning.models import (
    ErrorRecord,
    InteractionStatus,
    KnowledgePoint,
    LearnerMasteryOverride,
    LearnerProfile,
    LearningEvidence,
    LearningModule,
    LearningProgress,
    LearningStage,
    MasteryInteraction,
    PendingOption,
    PendingQuestion,
    QuizAttempt,
    RetryAttempt,
    TopicMetadata,
    TopicSource,
)
from deeptutor.learning.objective_relations import (
    ObjectiveRelationError,
    RelationRefs,
    resolve_relation_refs,
    validate_objective_relations,
)
from deeptutor.learning.point_learning import PointLearningRecordPage, PointLearningState
from deeptutor.learning.session_cleanup import AcademicSessionCleanup
from deeptutor.learning.storage import LearningStore, LearningTransaction
from deeptutor.services.session.events import SessionEventSubscriptions, SessionScope

if TYPE_CHECKING:
    from pathlib import Path

    from deeptutor.learning.course_models import Course
    from deeptutor.learning.scheduler import SpacedRepetitionScheduler
    from deeptutor.learning.turn_operations import AcademicTurnService


def session_deletion_consumer(scope: SessionScope) -> AcademicSessionCleanup:
    """Bind deletion cleanup to the current explicitly authorized academic scope.

    Raises:
        ValueError: The supplied account/workspace differs from the caller's scope.
    """
    from deeptutor.access.account import current_principal
    from deeptutor.learning import storage
    from deeptutor.services.workspace.context import current_workspace_id

    if scope != SessionScope(current_principal().user_id, current_workspace_id()):
        raise ValueError("Foreign academic deletion scope")
    store = storage.LearningStore()
    return AcademicSessionCleanup(scope, lambda: store)


def academic_turn_hooks(
    scope: SessionScope, registry: SessionEventSubscriptions, *, sessions=None, runtime=None
) -> AcademicTurnService:
    """Construct the academic turn operations for an authorized account/workspace."""
    from deeptutor.access.account import capture_user_context, current_principal
    from deeptutor.learning.turn_operations import AcademicTurnService
    from deeptutor.services.workspace.context import (
        current_workspace_id,
        get_workspace_scope,
        workspace_context,
    )

    if scope != SessionScope(current_principal().user_id, current_workspace_id()):
        raise ValueError("Foreign academic turn scope")
    user_context = capture_user_context()
    workspace = get_workspace_scope()

    def application():
        with user_context(), workspace_context(workspace):
            return LearningStore()._application

    hooks = AcademicTurnService(scope, registry, application)
    from deeptutor.learning.turn_adapter import LearningTurnAdapter
    from deeptutor.services.session.ports import session_reader

    grade, skip = card_execution_tools()
    hooks.execution = LearningTurnAdapter(sessions or session_reader(), runtime, grade, skip)
    return hooks


def card_execution_tools():
    """Compose existing mastery tool operations for academic card execution."""
    from deeptutor.capabilities.mastery.tools import MasteryGradeTool, MasterySkipQuestionTool

    return MasteryGradeTool().execute, MasterySkipQuestionTool().execute


def empty_course_block():
    """Return the existing unbound course wire value for failed admission."""
    from deeptutor.learning.course_models import CourseWireBlock

    return CourseWireBlock.none()


def course_session_metadata(block):
    """Project committed course facts to the existing session metadata event."""
    from deeptutor.learning.course_models import CourseWireBlock

    return CourseWireBlock.session_meta(block)


def abandon_turn_cards(session_id: str, turn_ids: list[str]) -> list[str]:
    """Compatibility cleanup for callers outside durable turn admission."""
    return LearningStore().abandon_session_interactions(session_id, turn_ids)


# Long enough for a course title, short enough that a list row stays a row.
# Matches the cap module and objective names already use.
_MAX_PATH_NAME_LEN = 200
#: One intake answer. Free text, but a paragraph is an answer and a chapter is
#: a paste — and the whole profile is injected into every turn's status.
_MAX_PROFILE_FIELD_LEN = 600
#: The intake fields a caller may set. Named here so the tool schema, the REST
#: layer and this merge cannot drift apart.
_LEARNER_PROFILE_FIELDS: tuple[str, ...] = (
    "prior_knowledge",
    "target_level",
    "time_budget",
    "preferences",
    "teaching_strategy",
    "notes",
)


async def _settle_jobs(jobs) -> None:
    """Cancel unfinished jobs and retrieve every result so no future is left with an unretrieved exception."""
    for job in jobs:
        if not job.done():
            job.cancel()
    await asyncio.gather(*jobs, return_exceptions=True)


def _source_page_key(source: dict) -> tuple | None:
    """Conservative physical-page identity, shared by native visual/lesson refs."""
    ref = source.get("source_ref") or source.get("ref") or source
    if not isinstance(ref, dict):
        return None
    kb = ref.get("kb_ref") or ref.get("kb_name")
    document = ref.get("document_key") or ref.get("source_path")
    digest = ref.get("source_digest") or ref.get("source_hash")
    page = ref.get("page_index")
    if page is None and type(ref.get("page")) is int:
        page = ref["page"] - 1
    if not kb or not document or not digest or type(page) is not int or page < 0:
        return None
    # Crops do not establish that a nearby printed answer was absent.
    document_key = str(document or "").strip().replace("\\", "/")
    if not kb or not document_key or type(page) is not int or page < 0:
        return None
    normalized = posixpath.normpath(document_key).lstrip("/")
    if normalized in {"", "."}:
        return None
    return str(kb), normalized, str(digest or ""), page


def _question_source_pages(question: PendingQuestion) -> set[tuple]:
    sources = question.source_evidence.get("sources", [])
    citations = question.source_evidence.get("assessment_contract", {}).get("citations", [])
    if citations:
        indices = {row.get("index") for row in citations}
        sources = [row for index, row in enumerate(sources) if index in indices]
    return {key for source in sources if (key := _source_page_key(source)) is not None}


def _apply_source_assistance(progress: LearningProgress, question: PendingQuestion) -> None:
    """Attach exposure to this attempt, never to lifelong knowledge of a page.

    Same-turn pre-card display may disclose the question/key. A later receipt
    can assist an already pending question only in its registration session.
    Legacy exposures without native identity are not inferred from history.
    """
    context = question.assistance_context
    session_id, turn_id = context.get("session_id"), context.get("turn_id")
    if not session_id or not turn_id:
        return
    exposed = {
        key
        for source in progress.source_exposures
        if (key := _source_page_key(source)) is not None
        and source.get("session_id") == session_id
        and (source.get("turn_id") == turn_id or source.get("created_at", 0) >= question.created_at)
    }
    pages = _question_source_pages(question)
    # Without a source identity, independence after public source display is
    # unknown. Preserve practice without inventing independent credit.
    if exposed and (not pages or exposed.intersection(pages)):
        question.assistance_used = True


def _apply_answer_shown(tx: Any, question: PendingQuestion, *, user_id: str | None = None) -> None:
    """A bank item whose answer the tutor already showed this learner is never a first independent attempt.

    The ``answer_shown`` exposures live in the same
    per-user store (``tm_answer_exposures``, never voided), read inside the grading transaction. Setting
    ``assistance_used`` makes ``_apply_grade`` record the attempt as not independent, so ``calculate_mastery``
    never counts it. A ``chapter_answers_seen`` exposure does not change grading. ``user_id`` defaults to the
    current user, the identity ingest records (``LearningIngestBuffer.request``), as ``record_attempts`` does.
    """
    if any(
        r["kp_id"] == question.knowledge_point_id
        and r["entry_type"] == "teaching_turn"
        and r["delivered_at"] is not None
        and r["delivered_at"] > question.created_at
        for r in tx.progress._point_records
    ):
        question.assistance_used = True
    exercise_id = str(question.provenance.get("exercise_id") or "")
    if not exercise_id or question.assistance_used:
        return
    from deeptutor.learning.learning_data import LearningDataStore

    if user_id is None:
        from deeptutor.access.account import get_current_user

        user_id = str(getattr(get_current_user(), "id", "") or "")
    if exercise_id in LearningDataStore.answer_shown_exercise_ids(tx._conn, user_id=user_id):
        question.assistance_used = True


def _question_independent(question: PendingQuestion) -> bool:
    # Practice-only questions are answered and fed back, never credited.
    return not (question.assistance_used or question.provenance.get("practice_only"))


def _objective_fingerprint(kp: KnowledgePoint) -> tuple[str, str]:
    return (str(kp.name or "").strip().casefold(), kp.type.value)


def _unique_fingerprint_map(
    points: list[KnowledgePoint],
) -> dict[tuple[str, str], KnowledgePoint]:
    counts: dict[tuple[str, str], int] = {}
    for kp in points:
        fingerprint = _objective_fingerprint(kp)
        counts[fingerprint] = counts.get(fingerprint, 0) + 1
    return {
        _objective_fingerprint(kp): kp for kp in points if counts[_objective_fingerprint(kp)] == 1
    }


def _reserved_objective_ids(progress: LearningProgress) -> set[str]:
    ids = {kp.id for module in progress.modules for kp in module.knowledge_points}
    ids.update(progress.mastery_levels)
    ids.update(progress.knowledge_types)
    ids.update(progress.qualitative_mastery)
    ids.update(progress.repetition_states)
    ids.update(progress.learner_mastery_overrides)
    ids.update(progress.feynman_retries)
    ids.update(progress.feynman_explanations)
    ids.update(progress.deferred_objectives)
    ids.update(r["kp_id"] for r in progress._point_records)
    ids.update(attempt.knowledge_point_id for attempt in progress.quiz_attempts)
    ids.update(record.knowledge_point_id for record in progress.error_records)
    ids.update(task.knowledge_point_id for task in progress.review_queue)
    ids.update(event.knowledge_point_id for event in progress.learning_evidence)
    ids.discard("")
    return ids


def _new_objective_id(module_id: str, reserved: set[str]) -> str:
    prefix = f"{module_id}_kp"
    while True:
        candidate = f"{prefix}_{uuid.uuid4().hex[:12]}"
        if candidate not in reserved:
            reserved.add(candidate)
            return candidate


_QUIZ_EVIDENCE_TYPES = ("quiz", "review")
_QUIZ_EVIDENCE_WINDOW = 2.0


def _quiz_evidence_matches_attempt(event: LearningEvidence, attempt: QuizAttempt) -> bool:
    if (
        event.knowledge_point_id != attempt.knowledge_point_id
        or event.assessment_type not in _QUIZ_EVIDENCE_TYPES
    ):
        return False
    if event.question_id:
        return event.question_id == attempt.question_id
    # Legacy evidence predates question linkage. Keep its narrow timestamp
    # match so old paths remain repairable without risking newer linked rows.
    return abs(event.timestamp - attempt.timestamp) <= _QUIZ_EVIDENCE_WINDOW


def _drop_quiz_evidence_for_attempts(
    progress: LearningProgress, attempts: list[QuizAttempt]
) -> None:
    if not attempts:
        return
    unmatched = list(attempts)
    kept: list[LearningEvidence] = []
    for event in progress.learning_evidence:
        match_index = next(
            (
                index
                for index, attempt in enumerate(unmatched)
                if _quiz_evidence_matches_attempt(event, attempt)
            ),
            None,
        )
        if match_index is not None:
            unmatched.pop(match_index)
            continue
        kept.append(event)
    leftover_by_kp: dict[str, int] = {}
    for attempt in unmatched:
        leftover_by_kp[attempt.knowledge_point_id] = (
            leftover_by_kp.get(attempt.knowledge_point_id, 0) + 1
        )
    if leftover_by_kp:
        rebuilt: list[LearningEvidence] = []
        for event in reversed(kept):
            leftover = leftover_by_kp.get(event.knowledge_point_id, 0)
            if leftover and not event.question_id and event.assessment_type in _QUIZ_EVIDENCE_TYPES:
                leftover_by_kp[event.knowledge_point_id] = leftover - 1
                continue
            rebuilt.append(event)
        kept = list(reversed(rebuilt))
    progress.learning_evidence = kept


def _update_quiz_evidence_for_attempts(
    progress: LearningProgress, attempts: list[QuizAttempt]
) -> None:
    if not attempts:
        return
    unmatched = list(attempts)
    for event in progress.learning_evidence:
        match_index = next(
            (
                index
                for index, attempt in enumerate(unmatched)
                if _quiz_evidence_matches_attempt(event, attempt)
            ),
            None,
        )
        if match_index is None:
            continue
        attempt = unmatched.pop(match_index)
        event.result = attempt.result or ("correct" if attempt.is_correct else "incorrect")
        # A repaired partial attempt keeps the grader's fraction; older rows
        # that only recorded ``partial`` keep the legacy 0.5 credit.
        event.quality = (
            float(attempt.mastery_estimate or 0.0)
            if event.result == "partial" and 0.0 < float(attempt.mastery_estimate or 0.0) <= 1.0
            else {"correct": 1.0, "partial": 0.5, "incorrect": 0.0}[event.result]
        )
        if event.hints_used and attempt.is_correct:
            event.quality = min(event.quality, 0.6)


def _assign_learner_identities(
    progress: LearningProgress, modules: list[LearningModule]
) -> dict[str, list[str] | str]:
    """Identity for a learner's direct outline edit.

    The learner edits the nodes they see, so an existing id they send back keeps naming that node
    when it is renamed or moved (progress and objective relations refer to it). A changed knowledge
    type is a different objective and gets a new id; a node without a known id is new.
    """
    old_by_id = {kp.id: kp for module in progress.modules for kp in module.knowledge_points}
    reserved = _reserved_objective_ids(progress)
    preserved: list[str] = []
    minted: list[str] = []
    used: set[str] = set()
    for module in modules:
        for kp in module.knowledge_points:
            old = old_by_id.get(kp.id)
            if old is not None and kp.id not in used and old.type == kp.type:
                preserved.append(kp.id)
            else:
                kp.id = _new_objective_id(module.id, reserved)
                minted.append(kp.id)
            used.add(kp.id)
            reserved.add(kp.id)
            kp.module_id = module.id
    new_ids = {kp.id for module in modules for kp in module.knowledge_points}
    return {
        "mode": "learner",
        "preserved": preserved,
        "minted": minted,
        "dropped": sorted(set(old_by_id) - new_ids),
    }


def assign_objective_identities(
    progress: LearningProgress,
    modules: list[LearningModule],
    *,
    identity_mode: str,
) -> dict[str, list[str] | str]:
    """Rewrite *modules* in place so IDs never inherit unrelated evidence.

    ``semantic`` (full replace) preserves an ID only when ``(name, type)`` is
    unique in both maps. ``explicit`` (targeted revise / topic edits) keeps
    caller-supplied IDs unless the same ID now names different content.
    """
    if identity_mode == "learner":
        return _assign_learner_identities(progress, modules)
    mode = "semantic" if identity_mode == "semantic" else "explicit"
    old_points = [kp for module in progress.modules for kp in module.knowledge_points]
    old_by_id = {kp.id: kp for kp in old_points}
    old_ids = set(old_by_id)
    reserved = _reserved_objective_ids(progress)
    preserved: list[str] = []
    minted: list[str] = []
    used_old_ids: set[str] = set()

    if mode == "semantic" and old_points:
        old_unique = _unique_fingerprint_map(old_points)
        new_unique = _unique_fingerprint_map(
            [kp for module in modules for kp in module.knowledge_points]
        )
        for module in modules:
            for kp in module.knowledge_points:
                fingerprint = _objective_fingerprint(kp)
                matched = None
                if fingerprint in new_unique and fingerprint in old_unique:
                    candidate = old_unique[fingerprint]
                    if candidate.id not in used_old_ids:
                        matched = candidate
                if matched is not None:
                    kp.id = matched.id
                    used_old_ids.add(matched.id)
                    preserved.append(kp.id)
                elif kp.id not in reserved:
                    reserved.add(kp.id)
                    minted.append(kp.id)
                else:
                    kp.id = _new_objective_id(module.id, reserved)
                    minted.append(kp.id)
                kp.module_id = module.id
    else:
        for module in modules:
            for kp in module.knowledge_points:
                old = old_by_id.get(kp.id)
                if old is not None and _objective_fingerprint(old) == _objective_fingerprint(kp):
                    preserved.append(kp.id)
                    reserved.add(kp.id)
                elif kp.id in reserved:
                    kp.id = _new_objective_id(module.id, reserved)
                    minted.append(kp.id)
                else:
                    reserved.add(kp.id)
                    minted.append(kp.id)
                kp.module_id = module.id

    new_ids = {kp.id for module in modules for kp in module.knowledge_points}
    return {
        "mode": mode,
        "preserved": preserved,
        "minted": minted,
        "dropped": sorted(old_ids - new_ids),
    }


class MasteryInteractionError(RuntimeError):
    """Base error for invalid durable question lifecycle transitions."""


class NoPendingInteractionError(MasteryInteractionError):
    """Raised when grading or resuming without an outstanding question."""


class ForeignSessionInteractionError(MasteryInteractionError):
    """Raised when a chat answers a card that was posed in another chat."""

    def __init__(self, interaction_id: str, owner_session_id: str) -> None:
        self.interaction_id = interaction_id
        self.owner_session_id = owner_session_id
        super().__init__(
            f"Question {interaction_id!r} belongs to another conversation and cannot be "
            "answered here; ask for a new question"
        )


class StaleInteractionError(MasteryInteractionError):
    """Raised when a caller submits an answer for a superseded question."""

    def __init__(self, submitted_id: str, current_id: str) -> None:
        self.submitted_id = submitted_id
        self.current_id = current_id
        super().__init__(
            f"Question {submitted_id!r} is no longer pending; answer {current_id!r} instead"
        )


class AcademicImportProbe(Protocol):
    def alias_matches(self, key: str) -> list[dict[str, Any]]: ...

    def active_courses_with_aliases(self) -> list[dict[str, Any]]: ...

    def imported_path_state(
        self, path_id: str, event_type: str
    ) -> tuple[dict[str, Any] | None, list[dict[str, Any]]]: ...


class LearningService:
    @staticmethod
    def reset_scope(user_id: str, workspace_id: str) -> None:
        """Invalidate only this account's academic schema cache after writers quiesce."""
        from deeptutor.access.account import current_principal
        from deeptutor.learning.db import _initialized_db_paths, _schema_lock
        from deeptutor.services.path_service import get_path_service
        from deeptutor.services.workspace.context import workspace_context

        if current_principal().user_id != user_id:
            raise ValueError("Foreign academic cache scope")
        with workspace_context(workspace_id):
            path = (
                get_path_service().get_workspace_dir() / "learning" / "mastery" / "mastery.sqlite3"
            ).resolve()
        with _schema_lock:
            _initialized_db_paths.discard(path)

    def __init__(self, store: LearningStore | None = None) -> None:
        self._store = store or LearningStore()
        self._elo = EloMastery()

    @property
    def _point_scope(self) -> tuple[str, str]:
        return self._store.scope.user_id, self._store.scope.workspace_id

    @classmethod
    def for_point_learning_reads(cls) -> LearningService:
        from deeptutor.services.path_service import get_path_service

        store = LearningStore(
            get_path_service().get_workspace_dir() / "learning" / "mastery", initialize=False
        )
        return cls(store)

    def read_point_learning_states(
        self, course_id: str, kp_ids: list[str]
    ) -> dict[str, PointLearningState]:
        from deeptutor.learning.point_learning import PointLearningState

        if (
            not isinstance(kp_ids, list)
            or len(kp_ids) > 100
            or any(not isinstance(k, str) for k in kp_ids)
        ):
            raise ValueError("Use at most 100 exact point IDs")
        progress, _ = self._store._application.read_point_records(
            course_id, kp_ids, user_id=self._point_scope[0], workspace_id=self._point_scope[1]
        )
        states = progress.point_learning_states
        return {
            kp: PointLearningState(
                course_id,
                kp,
                progress.version,
                state := states[kp],
                state in ("taught", "taught_qa"),
            )
            for kp in kp_ids
        }

    def all_courses(self) -> list[Course]:
        """Every course of the student, archived ones included."""
        return self._store._application.list_courses(status="")

    def conversation_course_id(self, session_id: str, path_id: str = "") -> str:
        """The course a conversation is bound to, else the one of ``path_id``, else ``""``.

        Reading only: a conversation without a course stays without one.
        """
        application = self._store._application
        binding = application.open_binding(session_id) if session_id else None
        if binding is not None and binding.course_id:
            return str(binding.course_id)
        course = application.course_for_path(path_id) if path_id else None
        return course.course_id if course is not None else ""

    def read_course_record(self, course_id: str) -> tuple[LearningProgress, list[dict[str, Any]]]:
        """The outline and every point entry of a course from one read, oldest first.

        Entries whose point a later outline dropped are included. Raises
        ``PointLearningUnavailable`` when the record cannot be read.
        """
        return self._store._application.read_point_records(
            course_id, [], user_id=self._point_scope[0], workspace_id=self._point_scope[1]
        )

    def read_point_learning_record(
        self, course_id: str, kp_id: str, *, before: str | None = None, limit: int = 20
    ) -> PointLearningRecordPage:
        import base64
        import json

        from deeptutor.learning.point_learning import (
            PointLearningPageExpired,
            PointLearningRecordPage,
        )

        if type(limit) is not int or not 1 <= limit <= 100:
            raise ValueError("limit must be an integer in 1..100")
        progress, records = self._store._application.read_point_records(
            course_id, [kp_id], user_id=self._point_scope[0], workspace_id=self._point_scope[1]
        )
        rows = [r for r in records if r["kp_id"] == kp_id]
        state = progress.point_learning_states[kp_id]
        identity = [*self._point_scope, course_id, kp_id, progress.version]
        if before is not None:
            try:
                token = json.loads(base64.urlsafe_b64decode(before))
                if token[:5] != identity or len(token) != 7:
                    raise ValueError()
                rows = [r for r in rows if (r["occurred_at"], r["id"]) < tuple(token[5:])]
            except (ValueError, TypeError) as exc:
                raise PointLearningPageExpired("Refresh the point learning record") from exc
        page = rows[-limit:]
        token = None
        if len(rows) > limit:
            token = base64.urlsafe_b64encode(
                json.dumps([*identity, page[0]["occurred_at"], page[0]["id"]]).encode()
            ).decode()
        return PointLearningRecordPage(
            course_id,
            kp_id,
            progress.version,
            state,
            state in ("taught", "taught_qa"),
            tuple(page),
            token,
        )

    #: Graded answer results that ``dt.learning_record.v1`` can state; other answers are not listed.
    _RECORD_RESULTS = frozenset({"correct", "incorrect", "partial"})

    def turn_point_learning_record(
        self, session_id: str, turn_id: str, kp_id: str, *, limit: int = 20
    ) -> list[dict[str, Any]]:
        """知识点学习记录 of ``kp_id`` in the course of one recorded turn, newest first.

        Entries are ``explanation_turn`` (the tutor's reported turn facts) and ``attempt`` (a graded
        answer: question id, result and whether it was scored). An attempt is scored when the answer
        was independent and final, the grader did not mark it uncounted, and it was not voided. Raises
        ``PointLearningUnavailable`` when the turn has no course or the point is not in its outline;
        reading writes nothing.
        """
        from deeptutor.learning.point_learning import PointLearningUnavailable

        if type(limit) is not int or not 1 <= limit <= 50:
            raise ValueError("limit must be an integer in 1..50")
        course_id = self._store._application.turn_course_id(session_id, turn_id)
        if not course_id:
            raise PointLearningUnavailable("Turn has no course")
        entries: list[dict[str, Any]] = []
        before = None
        with self._store._application.point_record_pages(
            course_id,
            kp_id,
            user_id=self._point_scope[0],
            workspace_id=self._point_scope[1],
        ) as (progress, read_page):
            while len(entries) < limit:
                records = read_page(before, limit)
                if not records:
                    break
                for record in records:
                    entry = self._record_entry(progress.book_id, record)
                    if entry is not None:
                        entries.append(entry)
                        if len(entries) >= limit:
                            break
                last = records[-1]
                before = (float(last["occurred_at"]), int(last["id"]))
                if len(records) < limit:
                    break
        return entries

    def _record_entry(self, path_id: str, record: dict[str, Any]) -> dict[str, Any] | None:
        base = {
            "turn_id": str(record["turn_id"]),
            "session_id": str(record["session_id"]),
            "at": float(record["occurred_at"]),
        }
        if record["entry_type"] == "teaching_turn":
            return {
                "kind": "explanation_turn",
                **base,
                "relation": str(record["relation"]),
                "coverage": str(record["coverage"]),
                "learner_said": str(record["learner_said"]),
                "taught": str(record["taught"]),
            }
        if record["entry_type"] != "answer":
            return None
        interaction = self._store.get_interaction(path_id, str(record["answer_ref"] or ""))
        if interaction is None:
            return None
        result = interaction.result or {}
        verdict = result.get("result")
        if verdict not in self._RECORD_RESULTS:
            is_correct = result.get("is_correct")
            verdict = None if is_correct is None else ("correct" if is_correct else "incorrect")
        if verdict is None:
            return None
        return {
            "kind": "attempt",
            **base,
            "question_id": interaction.question.question_id,
            "result": verdict,
            # A voided attempt (invalid question or key) stays listed as a fact but never counts.
            "scored": not result.get("voided")
            and bool(result.get("independent"))
            and result.get("final", True) is not False
            and result.get("counted", True) is not False,
        }

    @classmethod
    def for_database(cls, path: Path, *, scope: SessionScope | None = None) -> LearningService:
        from deeptutor.learning.db import LearningDatabase

        store = LearningStore(path.parent, initialize=False, scope=scope)
        store._database = LearningDatabase.for_path(path)
        return cls(store)

    def session_map(self) -> tuple[list[dict[str, Any]], dict[str, str]]:
        return self._store._application.session_map()

    @staticmethod
    def session_map_on_connection(connection: Any) -> tuple[list[dict[str, Any]], dict[str, str]]:
        """Compatibility for the existing connection-bound sidebar projection."""
        from deeptutor.learning.course_repository import CourseRepository

        return CourseRepository(connection).session_map()

    def evidence_timestamps(self, start: float, end: float) -> list[float]:
        return self._store._application.evidence_timestamps(start, end)

    def notation_items(self, course_id: str, limit: int) -> list[dict[str, Any]]:
        return self._store._application.notation_items(course_id, limit)

    def seen_exercises(
        self, *, path_id: str = "", user_id: str = ""
    ) -> tuple[set[str], set[tuple[str, str]]]:
        return self._store._application.seen_exercises(path_id=path_id, user_id=user_id)

    def dependency_references(self) -> tuple[set[str], list[tuple[str, str]]]:
        return self._store._application.dependency_references()

    def alias_matches(
        self, key: str, *, discipline: str | None = None, read_only: bool = False
    ) -> list[dict[str, Any]]:
        return self._store._application.alias_matches(
            key, discipline=discipline, read_only=read_only
        )

    def has_alias(self, key: str, *, discipline: str, read_only: bool = False) -> bool:
        return self._store._application.has_alias(key, discipline=discipline, read_only=read_only)

    @contextmanager
    def import_probe(self) -> Iterator[AcademicImportProbe]:
        """Keep import reads on one connection, opened before the caller handles SQL errors."""
        with self._store._application.import_probe() as probe:
            yield probe

    def active_courses_with_aliases(self) -> list[dict[str, Any]]:
        return self._store._application.active_courses_with_aliases()

    def imported_path_state(
        self, path_id: str, event_type: str
    ) -> tuple[dict[str, Any] | None, list[dict[str, Any]]]:
        return self._store._application.imported_path_state(path_id, event_type)

    def rebind_workspace_urls(self, target_id: str) -> None:
        self._store._application.rebind_workspace_urls(target_id)

    @property
    def store(self) -> LearningStore:
        """Expose the persistence boundary for read-only interaction queries."""
        return self._store

    def get_or_create(self, book_id: str) -> LearningProgress:
        # The store serializes creation under BEGIN IMMEDIATE, so two callers
        # cannot both manufacture revision 1 and race to overwrite one another.
        with self._store.transaction(book_id, create=True) as tx:
            return tx.progress

    def init_modules(self, progress: LearningProgress, modules: list[LearningModule]) -> None:
        """Initialize the runnable module set (replace semantics)."""
        self.replace_modules(progress, modules)

    @staticmethod
    def _resolve_final_relations(
        applied: list[LearningModule],
        submitted: list[LearningModule],
        relation_refs: dict[str, RelationRefs],
        source_aliases: dict[str, str],
        sources: list[TopicSource],
        *,
        existing_modules: list[LearningModule] | None = None,
    ) -> None:
        """Resolve request references after durable objective IDs have been assigned."""
        aliases = {
            point.id: point.id
            for module in existing_modules or []
            for point in module.knowledge_points
        }
        final_refs: dict[str, RelationRefs] = {}
        for submitted_module, final_module in zip(submitted, applied, strict=True):
            for submitted_point, final_point in zip(
                submitted_module.knowledge_points, final_module.knowledge_points, strict=True
            ):
                # An append request may reuse a provisional ID that already belongs
                # to an existing objective. Its client_ref disambiguates the new one.
                if submitted_point.id not in aliases:
                    aliases[submitted_point.id] = final_point.id
                aliases[final_point.id] = final_point.id
                specs = relation_refs.get(submitted_point.id)
                if specs is not None:
                    final_refs[final_point.id] = specs

        for final_id, specs in final_refs.items():
            alias = specs.client_ref.strip()
            if not alias:
                continue
            if alias in aliases and aliases[alias] != final_id:
                raise ObjectiveRelationError(f"Objective reference {alias!r} is ambiguous")
            aliases[alias] = final_id

        resolve_relation_refs(
            applied,
            final_refs,
            prerequisite_aliases=aliases,
            source_aliases=source_aliases,
            sources=sources,
        )

    def replace_modules(self, progress: LearningProgress, modules: list[LearningModule]) -> None:
        """Replace all modules and clean stale KP state."""
        new_kp_ids = {kp.id for m in modules for kp in m.knowledge_points}

        # Clean stale KP state
        for key in list(progress.mastery_levels.keys()):
            if key not in new_kp_ids:
                del progress.mastery_levels[key]
        for key in list(progress.theta_seed.keys()):
            if key not in new_kp_ids:
                del progress.theta_seed[key]
        for key in list(progress.mastery_theta.keys()):
            if key not in new_kp_ids:
                del progress.mastery_theta[key]
        for key in list(progress.knowledge_types.keys()):
            if key not in new_kp_ids:
                del progress.knowledge_types[key]
        for key in list(progress.qualitative_mastery.keys()):
            if key not in new_kp_ids:
                del progress.qualitative_mastery[key]
        for key in list(progress.repetition_states.keys()):
            if key not in new_kp_ids:
                del progress.repetition_states[key]
        for key in list(progress.learner_mastery_overrides.keys()):
            if key not in new_kp_ids:
                del progress.learner_mastery_overrides[key]
        for key in list(progress.deferred_objectives.keys()):
            if key not in new_kp_ids:
                del progress.deferred_objectives[key]
        progress.error_records = [
            r for r in progress.error_records if r.knowledge_point_id in new_kp_ids
        ]
        progress.quiz_attempts = [
            attempt
            for attempt in progress.quiz_attempts
            if attempt.knowledge_point_id in new_kp_ids
        ]
        progress.learning_evidence = [
            event for event in progress.learning_evidence if event.knowledge_point_id in new_kp_ids
        ]
        progress.feynman_retries = {
            k: v for k, v in progress.feynman_retries.items() if k in new_kp_ids
        }
        progress.feynman_explanations = {
            k: v for k, v in progress.feynman_explanations.items() if k in new_kp_ids
        }
        progress.review_queue = [
            t for t in progress.review_queue if t.knowledge_point_id in new_kp_ids
        ]
        # Clear global stage failure records — different modules should not share failure counts
        progress.stage_failure_counts = {}
        progress.stage_failure_notes = {}

        # Set new modules
        progress.modules = list(modules)
        for mod in modules:
            for kp in mod.knowledge_points:
                progress.knowledge_types[kp.id] = kp.type

    def advance_stage(self, progress: LearningProgress, next_stage: LearningStage) -> None:
        progress.current_stage = next_stage
        progress.updated_at = time.time()

    def navigate_objective(
        self,
        book_id: str,
        kp_id: str,
        *,
        navigation: str = "jump",
        session_id: str,
        turn_id: str,
    ) -> LearningProgress:
        """Record a next/jump fact on the student's current course turn."""

        def navigate(tx):
            self._store._application.record_point_navigation(
                tx,
                kp_id=kp_id,
                navigation=navigation,
                session_id=session_id,
                turn_id=turn_id,
            )

        progress, _ = self._store.mutate(book_id, navigate)
        return progress

    def switch_module(
        self,
        progress: LearningProgress,
        module_id: str,
        *,
        session_id: str = "",
        turn_id: str = "",
    ) -> bool:
        """Select a module's first point through a navigation fact on the current turn."""
        module = next((m for m in progress.modules if m.id == module_id), None)
        if module is None or not module.knowledge_points:
            return False
        updated = self.navigate_objective(
            progress.book_id,
            module.knowledge_points[0].id,
            session_id=session_id,
            turn_id=turn_id,
        )
        progress._point_records = updated._point_records
        progress.version = updated.version
        from deeptutor.learning.turn_focus import TurnFocusProjection

        TurnFocusProjection.project_cursor(progress)
        return True

    def record_quiz_attempt(self, progress: LearningProgress, attempt: QuizAttempt) -> None:
        if not attempt.is_correct and attempt.error_type is not None:
            # Find existing error record for this question + knowledge point.
            existing = None
            for rec in progress.error_records:
                if (
                    rec.question_id == attempt.question_id
                    and rec.knowledge_point_id == attempt.knowledge_point_id
                ):
                    existing = rec
                    break

            if existing is not None:
                existing.retry_history.append(
                    RetryAttempt(
                        timestamp=time.time(),
                        is_correct=False,
                        attempt_number=len(existing.retry_history) + 1,
                    )
                )
                existing.status = "retrying"
            else:
                record = ErrorRecord(
                    id=uuid.uuid4().hex,
                    question_id=attempt.question_id,
                    knowledge_point_id=attempt.knowledge_point_id,
                    module_id=attempt.module_id,
                    error_type=attempt.error_type,
                    self_attribution=attempt.self_attribution,
                    status="active",
                )
                progress.error_records.append(record)

        elif attempt.is_correct:
            # Graduate any active error record for this question + knowledge point.
            for rec in progress.error_records:
                if (
                    rec.question_id == attempt.question_id
                    and rec.knowledge_point_id == attempt.knowledge_point_id
                    and rec.status in ("active", "retrying")
                ):
                    rec.retry_history.append(
                        RetryAttempt(
                            timestamp=time.time(),
                            is_correct=True,
                            attempt_number=len(rec.retry_history) + 1,
                        )
                    )
                    rec.status = "graduated"
                    break

        progress.quiz_attempts.append(attempt)
        progress.updated_at = time.time()

    def calculate_mastery(self, progress: LearningProgress, kp_id: str) -> float:
        """Elo mastery 0..1 for *kp_id* from its counted attempts.

        ``θ = seed + Σ elo_delta`` over counted attempts in append order. The
        seed is written into ``theta_seed`` the first time the objective is
        touched, so later recalculation cannot re-map legacy mastery. The 0..1
        display value is the piecewise-linear projection of θ, which is what
        ``policy.py``, the snapshot and the tutor thresholds keep reading.
        """
        theta = self._theta_for(progress, kp_id)
        progress.mastery_theta[kp_id] = theta
        return self._elo.theta_to_level01(theta)

    def update_mastery(self, progress: LearningProgress, kp_id: str, level: float) -> None:
        progress.mastery_levels[kp_id] = level
        progress.updated_at = time.time()

    def current_theta(self, progress: LearningProgress, kp_id: str) -> float | None:
        """The learner's current θ for *kp_id*, or ``None`` while the objective has no seed.

        Read-only: unlike ``calculate_mastery`` it never seeds or writes, so callers that only need the rating
        (picking a target difficulty) leave the aggregate untouched.
        """
        if progress.theta_seed.get(kp_id) is None:
            return None
        return self._theta_for(progress, kp_id)

    def _theta_for(self, progress: LearningProgress, kp_id: str) -> float:
        """Current θ, seeding legacy mastery exactly once per objective."""
        seed = progress.theta_seed.get(kp_id)
        if seed is None:
            independent = [
                attempt
                for attempt in progress.quiz_attempts
                if attempt.knowledge_point_id == kp_id
                and not attempt.voided
                and attempt.independent
            ]
            legacy_level = progress.mastery_levels.get(kp_id)
            from deeptutor.learning.policy import QUALITATIVE_TYPES

            if kp_id in progress.qualitative_mastery and (
                progress.knowledge_types.get(kp_id) in QUALITATIVE_TYPES
            ):
                # A legacy qualitative pass wrote mastery_levels 1.0 without any
                # graded evidence; it must not seed θ. Use independent quiz
                # accuracy only (θ0 when there is none).
                legacy_level = (
                    sum(1 for attempt in independent if attempt.is_correct) / len(independent)
                    if independent
                    else None
                )
            seed = self._elo.legacy_theta(legacy_level, bool(independent))
            progress.theta_seed[kp_id] = seed
        return float(seed) + sum(
            delta
            for attempt in self.counted_attempts(progress.quiz_attempts, kp_id)
            if (delta := attempt.elo_delta) is not None
        )

    @classmethod
    def counted_attempts(cls, attempts: list[QuizAttempt], kp_id: str) -> list[QuizAttempt]:
        """Attempts that may move θ: first independent, confident, non-voided per question.

        The single definition of a scored attempt; the mastery snapshot reads it too.

        The first attempt on a question claims it, assisted, low-confidence or
        later voided, so a retry can never count in its place. A question is
        claimed under both its ``question_id`` and its ``exercise_id`` (when
        known); either one seen earlier makes a later attempt a retry.
        """
        seen_questions: set[str] = set()
        counted: list[QuizAttempt] = []
        for attempt in attempts:
            if attempt.knowledge_point_id != kp_id:
                continue
            keys = cls._question_keys(attempt.question_id, attempt.exercise_id)
            if keys & seen_questions:
                seen_questions |= keys
                continue
            seen_questions |= keys
            if attempt.voided or not attempt.independent:
                continue
            if attempt.ai_graded and (
                attempt.grade_confidence is None
                or attempt.grade_confidence < EloConfig.MIN_GRADE_CONFIDENCE
            ):
                continue
            counted.append(attempt)
        return counted

    @staticmethod
    def _question_keys(question_id: str, exercise_id: str | None) -> set[str]:
        return {key for key in (question_id, exercise_id) if key}

    @staticmethod
    def _score_fraction_from_verdict(verdict: dict[str, Any] | None) -> float | None:
        """The observed score fraction: JEV raw ``s`` when present, else result."""
        if not verdict:
            return None
        judge = verdict.get("judge")
        raw = verdict.get("s")
        if not isinstance(raw, (int, float)) or isinstance(raw, bool):
            raw = judge.get("s") if isinstance(judge, dict) else None
        if isinstance(raw, (int, float)) and not isinstance(raw, bool):
            return max(0.0, min(1.0, float(raw)))
        return {"correct": 1.0, "partial": 0.5, "incorrect": 0.0}.get(
            str(verdict.get("result") or ""), 0.0
        )

    @staticmethod
    def _is_ai_graded(question: PendingQuestion, verdict: dict[str, Any] | None) -> bool:
        """Whether this receipt came from a model/JEV judge rather than a deterministic key.

        Choice keys and exact fill-in answers are deterministic. Everything the
        semantic or JEV judge decides — essay, proof, open answer, a fill-in that
        fell through to the judge — carries grading noise.
        """
        if not verdict or not verdict.get("final", True):
            return False
        if isinstance(verdict.get("ai_graded"), bool):
            # A routed grader states outright whether a model decided it.
            return bool(verdict["ai_graded"])
        judge = verdict.get("judge")
        if isinstance(judge, dict) and judge.get("engine") == "jev":
            return True
        if question.question_type == "choice":
            return False
        from deeptutor.learning import semantic_assessment

        if semantic_assessment.is_fill_blank_leaf(question):
            # The exact fill-in verdict is deterministic: confidence 1, no judge.
            return not (not judge and verdict.get("confidence") == 1.0)
        return True

    def regrade_attempt(
        self,
        progress: LearningProgress,
        kp_id: str,
        attempt_index: int,
        *,
        score_fraction: float,
        ai_graded: bool | None = None,
        grade_confidence: float | None = None,
        rationale: str | None = None,
    ) -> float:
        """Re-score one stored attempt and return the recomputed θ.

        Only this attempt's delta changes. Later attempts keep the deltas they
        were recorded with, exactly as the ticket requires: a correction does
        not rewrite history that the learner has not been shown.
        """
        attempts = [
            attempt for attempt in progress.quiz_attempts if attempt.knowledge_point_id == kp_id
        ]
        if attempt_index < 0:
            attempt_index += len(attempts)
        if not 0 <= attempt_index < len(attempts):
            raise IndexError("attempt_index out of range")
        attempt = attempts[attempt_index]
        if attempt.theta_before is None:
            raise ValueError("This attempt has no stored theta_before and cannot be re-graded")
        attempt.score_fraction = max(0.0, min(1.0, float(score_fraction)))
        if ai_graded is not None:
            attempt.ai_graded = bool(ai_graded)
        if grade_confidence is not None:
            attempt.grade_confidence = float(grade_confidence)
        if rationale is not None:
            attempt.grade_rationale = str(rationale)
        self._refresh_attempt_delta(progress, kp_id, attempt)
        theta = self._theta_for(progress, kp_id)
        progress.mastery_theta[kp_id] = theta
        progress.mastery_levels[kp_id] = self._elo.theta_to_level01(theta)
        progress.updated_at = time.time()
        return theta

    def _refresh_attempt_delta(
        self,
        progress: LearningProgress,
        kp_id: str,
        attempt: QuizAttempt,
        *,
        score_fraction: float | None = None,
    ) -> None:
        """Recompute one attempt's delta from its stored ``theta_before``.

        Later attempts keep the deltas they were recorded with. An attempt
        that has no ``theta_before`` (a pre-Elo row) or that is not counted
        (voided, assisted, retried, low-confidence) carries no delta.
        """
        if score_fraction is not None:
            attempt.score_fraction = max(0.0, min(1.0, float(score_fraction)))
        counted = self.counted_attempts(progress.quiz_attempts, kp_id)
        index = next((position for position, item in enumerate(counted) if item is attempt), None)
        if index is None or attempt.theta_before is None:
            attempt.elo_delta = None
            return
        if attempt.elo_k is None:
            attempt.elo_k = self._elo.k_for(index)
        attempt.elo_delta = self._elo.delta(
            attempt.theta_before,
            self._elo.difficulty_level(attempt.difficulty_level),
            attempt.score_fraction if attempt.score_fraction is not None else 0.0,
            index,
            bool(attempt.ai_graded),
            k=attempt.elo_k,
        )

    def grade_and_record(
        self,
        progress: LearningProgress,
        *,
        question_id: str,
        knowledge_point_id: str,
        module_id: str,
        user_answer: str,
        expected_answer: str,
        question_type: str = "short",
        self_attribution: str = "",
        scheduler: SpacedRepetitionScheduler | None = None,
        session_id: str = "",
        turn_id: str = "",
        verdict: dict[str, Any] | None = None,
        difficulty_level: Any = None,
        ai_graded: bool | None = None,
        grade_confidence: float | None = None,
        score_fraction: float | None = None,
        grade_rationale: str = "",
        exercise_id: str = "",
    ) -> bool | None:
        """Grade one answer and fold it through the full post-answer pipeline.

        record attempt -> recompute mastery -> advance the spaced-repetition
        state -> rebuild the review queue -> persist. This is the single source
        of truth for what happens when a student answers, shared by every
        interactive stage. Grading is fail-closed: with no stored expected
        answer the attempt is recorded wrong, never right. A non-blank
        short/open answer without a semantic ``verdict`` receipt is ungraded:
        nothing is recorded and ``None`` is returned.
        """
        if (
            verdict is None
            and question_type != "choice"
            and str(expected_answer or "").strip()
            and str(user_answer or "").strip()
        ):
            return None
        is_correct = self._apply_grade(
            progress,
            question_id=question_id,
            knowledge_point_id=knowledge_point_id,
            module_id=module_id,
            user_answer=user_answer,
            expected_answer=expected_answer,
            question_type=question_type,
            self_attribution=self_attribution,
            scheduler=scheduler,
            session_id=session_id,
            turn_id=turn_id,
            verdict=verdict,
            difficulty_level=difficulty_level,
            ai_graded=ai_graded,
            grade_confidence=grade_confidence,
            score_fraction=score_fraction,
            grade_rationale=grade_rationale,
            exercise_id=exercise_id,
        )
        self.save(progress)
        return is_correct

    def _apply_grade(
        self,
        progress: LearningProgress,
        *,
        question_id: str,
        knowledge_point_id: str,
        module_id: str,
        user_answer: str,
        expected_answer: str,
        question_type: str,
        self_attribution: str = "",
        scheduler: SpacedRepetitionScheduler | None = None,
        session_id: str = "",
        turn_id: str = "",
        assistance_used: bool = False,
        verdict: dict[str, Any] | None = None,
        practice_only: bool = False,
        difficulty_level: Any = None,
        ai_graded: bool | None = None,
        grade_confidence: float | None = None,
        score_fraction: float | None = None,
        grade_rationale: str = "",
        exercise_id: str = "",
    ) -> bool:
        """Mutate one aggregate with a grade without performing I/O."""
        # Without a model verdict only a choice label is deterministic;
        # a short/open answer is never credited by exact or fuzzy matching.
        is_correct = (
            verdict["result"] == "correct"
            if verdict
            else bool(expected_answer)
            and question_type == "choice"
            and grade_answer(user_answer, expected_answer, question_type)
        )
        score = (
            float(verdict["s"])
            if verdict and verdict.get("s") is not None
            else (1.0 if is_correct else 0.0)
        )
        # Capture the active retry before recording this answer graduates it.
        # Past retries on this or another question must not weaken later reviews.
        retrying = any(
            rec.question_id == question_id
            and rec.knowledge_point_id == knowledge_point_id
            and rec.status in ("active", "retrying")
            for rec in progress.error_records
        )
        already_scheduled = knowledge_point_id in progress.repetition_states
        independent = not practice_only and not assistance_used
        level = self._elo.difficulty_level(difficulty_level)
        if score_fraction is not None:
            observed = max(0.0, min(1.0, float(score_fraction)))
        elif verdict is not None and verdict.get("s") is not None:
            # A routed grader reports its own fraction (e.g. rubric points).
            observed = max(0.0, min(1.0, float(verdict["s"])))
        elif verdict is not None:
            observed = self._score_fraction_from_verdict(verdict) or 0.0
        else:
            observed = 1.0 if is_correct else 0.0
        graded_by_ai = (
            bool(ai_graded)
            if ai_graded is not None
            else bool(verdict is not None and question_type != "choice")
        )
        confidence = (
            grade_confidence
            if grade_confidence is not None
            else (verdict.get("confidence") if verdict else None)
        )
        rationale = grade_rationale or (str(verdict.get("feedback") or "") if verdict else "")
        if practice_only:
            # Practice keeps the answer history only. No evidence, mastery,
            # qualitative gate, review schedule or error-record change.
            progress.quiz_attempts.append(
                QuizAttempt(
                    question_id=question_id,
                    knowledge_point_id=knowledge_point_id,
                    module_id=module_id,
                    is_correct=is_correct,
                    result=verdict["result"]
                    if verdict
                    else ("correct" if is_correct else "incorrect"),
                    user_answer=user_answer,
                    self_attribution=self_attribution,
                    mastery_estimate=score,
                    independent=False,
                    difficulty_level=level,
                    score_fraction=observed,
                    ai_graded=graded_by_ai,
                    grade_confidence=confidence,
                    grade_rationale=rationale,
                )
            )
            progress.updated_at = time.time()
            return is_correct
        theta_before: float | None = None
        elo_delta: float | None = None
        elo_k: float | None = None
        if knowledge_point_id:
            theta_before = self._theta_for(progress, knowledge_point_id)
            counted_before = self.counted_attempts(progress.quiz_attempts, knowledge_point_id)
            keys = self._question_keys(question_id, exercise_id)
            retry_seen = any(
                prior.knowledge_point_id == knowledge_point_id
                and bool(self._question_keys(prior.question_id, prior.exercise_id) & keys)
                for prior in progress.quiz_attempts
            )
            confident = not graded_by_ai or (
                confidence is not None and confidence >= EloConfig.MIN_GRADE_CONFIDENCE
            )
            if independent and not retry_seen and confident:
                elo_k = self._elo.k_for(len(counted_before))
                elo_delta = self._elo.delta(
                    theta_before,
                    level,
                    observed,
                    len(counted_before),
                    graded_by_ai,
                    k=elo_k,
                )
        self.record_quiz_attempt(
            progress,
            QuizAttempt(
                question_id=question_id,
                knowledge_point_id=knowledge_point_id,
                module_id=module_id,
                is_correct=is_correct,
                result=verdict["result"] if verdict else ("correct" if is_correct else "incorrect"),
                user_answer=user_answer,
                self_attribution=self_attribution,
                error_type=None
                if is_correct or verdict and verdict["result"] == "partial"
                else classify_error(user_answer),
                mastery_estimate=score,
                independent=independent,
                difficulty_level=level,
                score_fraction=observed,
                ai_graded=graded_by_ai,
                grade_confidence=confidence,
                theta_before=theta_before,
                elo_delta=elo_delta,
                elo_k=elo_k,
                exercise_id=exercise_id or None,
                grade_rationale=rationale,
            ),
        )
        evidence = None
        if knowledge_point_id:
            progress.deferred_objectives.pop(knowledge_point_id, None)
            evidence = self._record_quiz_evidence(
                progress,
                knowledge_point_id,
                question_id=question_id,
                is_correct=is_correct,
                retrying=retrying,
                session_id=session_id,
                turn_id=turn_id,
                assessment_type="review" if already_scheduled else "quiz",
            )
            evidence.hints_used = int(assistance_used)
            if evidence.hints_used and is_correct:
                evidence.quality = min(evidence.quality or 1.0, 0.6)
            if verdict:
                evidence.result = verdict["result"]
                evidence.quality = (
                    float(verdict["s"])
                    if verdict.get("s") is not None
                    else {"correct": 1.0, "partial": 0.5, "incorrect": 0.0}[verdict["result"]]
                )
                evidence.confidence = verdict.get("confidence")
                evidence.learner_answer = user_answer
                evidence.feedback = verdict.get("feedback", "")
                if evidence.hints_used and is_correct:
                    evidence.quality = min(evidence.quality, 0.6)
                # A semantically judged correct retry stays weaker evidence (grading
                # routes every short/open answer through a verdict); choice keeps
                # its existing behaviour.
                if retrying and is_correct and question_type != "choice":
                    evidence.quality = min(evidence.quality, 0.6)
            self.update_mastery(
                progress, knowledge_point_id, self.calculate_mastery(progress, knowledge_point_id)
            )
            kp_type = progress.knowledge_types.get(knowledge_point_id)
            if kp_type is not None and scheduler is not None:
                state = progress.repetition_states.get(
                    knowledge_point_id
                ) or scheduler.get_initial_state(
                    kp_type, desired_retention=progress.desired_retention
                )
                progress.repetition_states[knowledge_point_id] = state
                scheduler.schedule_review(state, kp_type, evidence)
                progress.review_queue = scheduler.build_review_queue(progress)
        return is_correct

    def _record_quiz_evidence(
        self,
        progress: LearningProgress,
        kp_id: str,
        *,
        question_id: str = "",
        is_correct: bool,
        retrying: bool = False,
        session_id: str = "",
        turn_id: str = "",
        assessment_type: Literal["quiz", "qualitative", "review"] = "quiz",
    ) -> LearningEvidence:
        attempt_count = sum(
            1
            for attempt in progress.quiz_attempts
            if attempt.knowledge_point_id == kp_id and not attempt.voided
        )
        evidence = LearningEvidence(
            question_id=question_id,
            knowledge_point_id=kp_id,
            assessment_type=assessment_type,
            result="correct" if is_correct else "incorrect",
            quality=(0.6 if retrying else 1.0) if is_correct else 0.0,
            attempt_count=max(1, attempt_count),
            session_id=session_id,
            turn_id=turn_id,
        )
        progress.learning_evidence.append(evidence)
        return evidence

    # ── Loop-driven tutoring helpers ─────────────────────────────────────

    def set_pending_question(self, progress: LearningProgress, pending: PendingQuestion) -> None:
        """Store the question the tutor just posed so its expected answer can
        be graded deterministically on a later turn (never via the model)."""
        for question in pending.questions or [pending]:
            _apply_source_assistance(progress, question)
        progress.pending_question = pending
        progress.updated_at = time.time()
        self.save(progress)

    def clear_pending_question(self, progress: LearningProgress) -> None:
        progress.pending_question = None
        progress.updated_at = time.time()
        self.save(progress)

    def present_sources(
        self,
        book_id: str,
        sources: list[dict],
        purpose: str,
        *,
        session_id: str = "",
        turn_id: str = "",
    ) -> list[dict]:
        """Authorize explicit page display and persist assistance before delivery.

        Called only by the trusted runtime after exact-source retrieval. Each
        page is resolved with the caller's access before recording exposure.
        Presentation is allowed while a card is open; assistance is tracked
        per source page when grading. A failed delivery may conservatively
        leave a receipt, preventing independent credit for an exposed page.
        """
        from deeptutor.evidence import catalog

        if purpose not in {"teaching", "reveal"} or not 1 <= len(sources) <= 6:
            raise MasteryInteractionError("Presentation needs one to six exact source pages")
        rows = []
        for source in sources:
            try:
                page = catalog.resolve_source_page(source)
            except catalog.MalformedSourceReference as exc:
                raise MasteryInteractionError(
                    "Presentation requires an exact verified source page"
                ) from exc
            except catalog.SourceUnavailable as exc:
                # The resolver's own failure type and learner-facing reason, as before.
                raise ValueError(str(exc)) from exc
            rows.append(
                {
                    "type": "rag",
                    "kb_name": page.knowledge_base,
                    "title": page.title,
                    "source": page.document_key,
                    "page": page.page,
                    "preview_url": page.preview_url,
                    "source_ref": page.source_ref,
                }
            )
        def present(tx):
            known = {
                (_source_page_key(row), row.get("session_id"), row.get("turn_id"))
                for row in tx.progress.source_exposures
            }
            for row in rows:
                key = (_source_page_key(row), session_id, turn_id)
                if key not in known:
                    tx.progress.source_exposures.append(
                        {
                            "source_ref": row["source_ref"],
                            "purpose": purpose,
                            "session_id": session_id,
                            "turn_id": turn_id,
                            "created_at": time.time(),
                        }
                    )
                    known.add(key)
                    tx.touch()
            return rows

        _, authorized = self._store.mutate(book_id, present)
        return authorized

    @staticmethod
    def _interaction_from_legacy_pending(
        progress: LearningProgress,
        *,
        session_id: str = "",
        turn_id: str = "",
    ) -> MasteryInteraction | None:
        pending = progress.pending_question
        if pending is None:
            return None
        return MasteryInteraction(
            interaction_id=pending.question_id,
            path_id=progress.book_id,
            question=pending,
            status=InteractionStatus.REGISTERED,
            session_id=session_id,
            turn_id=turn_id,
        )

    def register_question(
        self,
        book_id: str,
        pending: PendingQuestion | None,
        *,
        pending_action: str = "retain",
        replace_question_id: str = "",
        resume_question_id: str = "",
        session_id: str = "",
        turn_id: str = "",
    ) -> tuple[LearningProgress, MasteryInteraction, bool]:
        """Atomically register one outstanding question.

        Retrying ``mastery_quiz`` while a question is active returns the
        existing interaction instead of overwriting its expected answer.
        """

        if pending_action not in {"retain", "replace", "resume"}:
            raise MasteryInteractionError("pending_action must be retain, replace or resume")
        if pending_action == "resume":
            if pending is not None or replace_question_id or not resume_question_id:
                raise MasteryInteractionError(
                    "Resume needs only the exact pending parent question_id"
                )
        elif pending is None or resume_question_id:
            raise MasteryInteractionError(
                "A new question contract cannot include resume_question_id"
            )

        def register(tx):
            active = tx.active_interaction()
            if active is None:
                active = self._interaction_from_legacy_pending(
                    tx.progress, session_id=session_id, turn_id=turn_id
                )
                if active is not None:
                    persisted = tx.get_interaction(active.interaction_id)
                    if persisted is not None and persisted.status in {
                        InteractionStatus.GRADED,
                        InteractionStatus.ABANDONED,
                    }:
                        # Repair a legacy aggregate whose compatibility field
                        # survived after the durable interaction completed.
                        tx.progress.pending_question = None
                        tx.touch()
                        active = None
                    elif persisted is not None:
                        active = persisted
                    else:
                        tx.put_interaction(active)
            if pending_action == "resume":
                if active is None or active.interaction_id != resume_question_id:
                    raise StaleInteractionError(
                        resume_question_id, active.interaction_id if active else ""
                    )
                if active.status not in {
                    InteractionStatus.REGISTERED,
                    InteractionStatus.AWAITING_INPUT,
                    InteractionStatus.ANSWERED,
                }:
                    raise MasteryInteractionError(
                        "This question is no longer awaiting input; refresh mastery_status"
                    )
                from deeptutor.learning.lesson_evidence import LessonUnavailable

                graded_ids = {
                    result["question_id"]
                    for result in (active.result or {}).get("results", [])
                    if result.get("final", True)
                }
                reviewed_ids = {
                    result["question_id"] for result in (active.result or {}).get("results", [])
                }
                if set(active.answers) - reviewed_ids:
                    raise MasteryInteractionError(
                        "Grade the committed answers before re-presenting the remaining card"
                    )
                known_ids = {
                    kp.id for module in tx.progress.modules for kp in module.knowledge_points
                }
                try:
                    for question in active.question.questions or [active.question]:
                        if question.question_id in graded_ids:
                            continue
                        if question.knowledge_point_id not in known_ids:
                            raise MasteryInteractionError(
                                "The pending objective changed; refresh mastery_status"
                            )
                        from deeptutor.learning.semantic_assessment import validate_question

                        validate_question(self._store, tx.progress, question)
                except LessonUnavailable as exc:
                    raise MasteryInteractionError(str(exc)) from exc
                return active, False
            if active is not None and pending_action == "retain":
                if bool(pending.questions) != bool(active.question.questions):
                    raise MasteryInteractionError(
                        "An incompatible question is already pending; retain it or explicitly "
                        "replace its question_id before creating a group"
                    )
                if pending.questions and self._group_contract(pending) != self._group_contract(
                    active.question
                ):
                    raise MasteryInteractionError(
                        "A different group is already pending; explicitly replace its question_id"
                    )
                return active, False
            if pending_action == "replace" and (
                active is None or active.interaction_id != replace_question_id
            ):
                raise StaleInteractionError(
                    replace_question_id, active.interaction_id if active else ""
                )

            leaves = pending.questions or [pending]
            known_ids = {kp.id for module in tx.progress.modules for kp in module.knowledge_points}
            for question in leaves:
                if question.knowledge_point_id not in known_ids:
                    raise MasteryInteractionError(
                        f"Unknown objective {question.knowledge_point_id!r}; refresh mastery_status"
                    )
            from deeptutor.learning.lesson_evidence import LessonUnavailable, question_snapshot

            try:
                for question in leaves:
                    if (question.provenance or {}).get("source_type") == "book_exercise":
                        # A book exercise is its own source: there is no lesson packet to snapshot, and
                        # requiring one would reject every PDF-backed course.
                        from deeptutor.learning.semantic_assessment import validate_question

                        validate_question(self._store, tx.progress, question)
                    elif question.source_evidence.get("assessment_contract"):
                        from deeptutor.learning.semantic_assessment import validate_question

                        validate_question(self._store, tx.progress, question)
                    else:
                        question.source_evidence = question_snapshot(
                            self._store, tx.progress, question.knowledge_point_id
                        )
                    question.assistance_context = {"session_id": session_id, "turn_id": turn_id}
                    question.created_at = time.time()
                    _apply_source_assistance(tx.progress, question)
            except LessonUnavailable as exc:
                raise MasteryInteractionError(str(exc)) from exc
            if active is not None:
                active.status = InteractionStatus.ABANDONED
                tx.put_interaction(active)
                tx.emit(
                    "interaction.abandoned",
                    {
                        "interaction_id": active.interaction_id,
                        "reason": "explicit_replacement",
                        "replacement_id": pending.question_id,
                    },
                    session_id=session_id,
                    turn_id=turn_id,
                )

            interaction = MasteryInteraction(
                interaction_id=pending.question_id,
                path_id=book_id,
                question=pending,
                status=InteractionStatus.REGISTERED,
                session_id=session_id,
                turn_id=turn_id,
            )
            tx.progress.pending_question = pending
            for question in leaves:
                tx.progress.deferred_objectives.pop(question.knowledge_point_id, None)
            tx.put_interaction(interaction)
            from deeptutor.learning.pending import public_pending_question

            tx.emit(
                "interaction.registered",
                {
                    "interaction_id": interaction.interaction_id,
                    "knowledge_point_id": pending.knowledge_point_id,
                    "question": public_pending_question(pending).to_dict(),
                },
                session_id=session_id,
                turn_id=turn_id,
            )
            return interaction, True

        progress, result = self._store.mutate(book_id, register)
        interaction, created = result
        return progress, interaction, created

    @staticmethod
    def _require_own_session(interaction: MasteryInteraction, session_id: str) -> None:
        """A card follows the conversation that posed it; never adopt it into another."""
        owner = str(interaction.session_id or "")
        if owner and session_id and owner != session_id:
            raise ForeignSessionInteractionError(interaction.interaction_id, owner)

    def mark_question_awaiting(
        self,
        book_id: str,
        *,
        interaction_id: str = "",
        session_id: str = "",
        turn_id: str = "",
    ) -> MasteryInteraction | None:
        """Persist that an interaction card has been presented to the learner."""

        def mark(tx):
            interaction = (
                tx.get_interaction(interaction_id) if interaction_id else tx.active_interaction()
            )
            if interaction is None:
                active = tx.active_interaction()
                if active is not None and interaction_id:
                    raise StaleInteractionError(interaction_id, active.interaction_id)
                interaction = self._interaction_from_legacy_pending(
                    tx.progress, session_id=session_id, turn_id=turn_id
                )
                if interaction is None:
                    return None
                if interaction_id and interaction.interaction_id != interaction_id:
                    raise StaleInteractionError(interaction_id, interaction.interaction_id)
            self._require_own_session(interaction, session_id)
            if interaction.status == InteractionStatus.REGISTERED:
                interaction.status = InteractionStatus.AWAITING_INPUT
                interaction.session_id = session_id or interaction.session_id
                interaction.turn_id = turn_id or interaction.turn_id
                tx.put_interaction(interaction)
                tx.emit(
                    "interaction.awaiting_input",
                    {"interaction_id": interaction.interaction_id},
                    session_id=interaction.session_id,
                    turn_id=interaction.turn_id,
                )
            return interaction

        _, interaction = self._store.mutate(book_id, mark)
        return interaction

    def record_question_answer(
        self,
        book_id: str,
        answer: str,
        *,
        answers: dict[str, str] | None = None,
        interaction_id: str = "",
        session_id: str = "",
        turn_id: str = "",
    ) -> MasteryInteraction | None:
        """Durably record a reply before the LLM gets another reasoning round."""

        def record(tx):
            interaction = (
                tx.get_interaction(interaction_id) if interaction_id else tx.active_interaction()
            )
            if interaction is None:
                active = tx.active_interaction()
                if active is not None and interaction_id:
                    raise StaleInteractionError(interaction_id, active.interaction_id)
                interaction = self._interaction_from_legacy_pending(
                    tx.progress, session_id=session_id, turn_id=turn_id
                )
            if interaction is None:
                return None
            if interaction_id and interaction.interaction_id != interaction_id:
                raise StaleInteractionError(interaction_id, interaction.interaction_id)
            self._require_own_session(interaction, session_id)
            if interaction.status == InteractionStatus.ABANDONED:
                raise NoPendingInteractionError("The question was abandoned")
            if interaction.question.questions:
                submitted = self._merge_group_answers(interaction, answers)
                if submitted == interaction.answers:
                    return interaction
                interaction.answers = submitted
                complete = len(submitted) == len(interaction.question.questions)
                interaction.status = (
                    InteractionStatus.ANSWERED if complete else InteractionStatus.AWAITING_INPUT
                )
                interaction.session_id = session_id or interaction.session_id
                interaction.turn_id = turn_id or interaction.turn_id
                tx.put_interaction(interaction)
                tx.emit(
                    "interaction.answered" if complete else "interaction.answers_recorded",
                    {"interaction_id": interaction.interaction_id, "complete": complete},
                    session_id=interaction.session_id,
                    turn_id=interaction.turn_id,
                )
                return interaction
            if interaction.status in {
                InteractionStatus.REGISTERED,
                InteractionStatus.AWAITING_INPUT,
            }:
                interaction.status = InteractionStatus.ANSWERED
                interaction.user_answer = str(answer or "")
                interaction.session_id = session_id or interaction.session_id
                interaction.turn_id = turn_id or interaction.turn_id
                tx.put_interaction(interaction)
                tx.emit(
                    "interaction.answered",
                    {"interaction_id": interaction.interaction_id},
                    session_id=interaction.session_id,
                    turn_id=interaction.turn_id,
                )
            elif (
                interaction.status == InteractionStatus.ANSWERED
                and interaction.result.get("final") is False
            ):
                tx.emit(
                    "assessment.revised",
                    {
                        "question_id": interaction.interaction_id,
                        "previous_answer": interaction.user_answer,
                        "previous_result": interaction.result,
                    },
                    session_id=session_id,
                    turn_id=turn_id,
                )
                interaction.user_answer = str(answer or "")
                interaction.session_id = session_id or interaction.session_id
                interaction.turn_id = turn_id or interaction.turn_id
                tx.put_interaction(interaction)
            elif (
                interaction.status == InteractionStatus.ANSWERED
                and interaction.question.question_type == "choice"
            ):
                # Recover from a prior unreadable composer commit (#1004): allow
                # a later readable pick to replace the stalled user_answer.
                from deeptutor.learning.pending import is_readable_choice_answer

                stored = str(interaction.user_answer or "")
                incoming = str(answer or "")
                option_map = interaction.question.choice_map
                if not is_readable_choice_answer(stored, option_map) and is_readable_choice_answer(
                    incoming, option_map
                ):
                    interaction.user_answer = incoming
                    interaction.session_id = session_id or interaction.session_id
                    interaction.turn_id = turn_id or interaction.turn_id
                    tx.put_interaction(interaction)
                    tx.emit(
                        "interaction.answered",
                        {"interaction_id": interaction.interaction_id},
                        session_id=interaction.session_id,
                        turn_id=interaction.turn_id,
                    )
            return interaction

        _, interaction = self._store.mutate(book_id, record)
        return interaction

    def grade_interaction(
        self,
        book_id: str,
        *,
        answer: str,
        question_id: str = "",
        answers: dict[str, str] | None = None,
        answer_for_grading: str | None = None,
        expected_answer: str | None = None,
        resolved_choice_options: dict[str, str] | None = None,
        scheduler: SpacedRepetitionScheduler | None = None,
        session_id: str = "",
        turn_id: str = "",
        _assessment: dict | None = None,
    ) -> tuple[LearningProgress, MasteryInteraction, bool]:
        """Grade and resolve an interaction in one idempotent transaction.

        Returns ``(progress, interaction, replayed)``.  A retry carrying the
        same ``question_id`` returns the stored result and never appends a
        second attempt.
        """

        def grade(tx):
            interaction = tx.get_interaction(question_id) if question_id else None
            if interaction is None and not question_id:
                interaction = tx.active_interaction()
            if interaction is None:
                legacy = self._interaction_from_legacy_pending(
                    tx.progress, session_id=session_id, turn_id=turn_id
                )
                if legacy is not None and (not question_id or legacy.interaction_id == question_id):
                    interaction = legacy
                    tx.put_interaction(interaction)
            if interaction is None:
                active = tx.active_interaction()
                if active is not None and question_id:
                    raise StaleInteractionError(question_id, active.interaction_id)
                raise NoPendingInteractionError("No question is awaiting an answer")
            if question_id and interaction.interaction_id != question_id:
                raise StaleInteractionError(question_id, interaction.interaction_id)
            if interaction.status == InteractionStatus.GRADED:
                if interaction.question.questions and answers is not None:
                    self._merge_group_answers(interaction, answers)
                return interaction, True
            if interaction.status == InteractionStatus.ABANDONED:
                raise NoPendingInteractionError("The question was abandoned")
            self._require_own_session(interaction, session_id)
            if _assessment:
                from deeptutor.learning.lesson_evidence import objective_fingerprint
                from deeptutor.learning.semantic_assessment import fingerprint

                if fingerprint(interaction.model_dump()) != _assessment["state"] or any(
                    objective_fingerprint(tx.progress, key) != value
                    for key, value in _assessment["objectives"].items()
                ):
                    raise MasteryInteractionError(
                        "The question, answer or objective changed during assessment; retry."
                    )
                for question in interaction.question.questions or [interaction.question]:
                    if question.question_id in _assessment.get("sources", {}):
                        question.source_evidence = _assessment["sources"][question.question_id]

            if interaction.question.questions:
                return self._grade_group(
                    tx,
                    interaction,
                    answers=answers,
                    scheduler=scheduler,
                    session_id=session_id,
                    turn_id=turn_id,
                    verdicts=_assessment["verdicts"] if _assessment else None,
                )

            from deeptutor.learning.lesson_evidence import LessonUnavailable

            # A book-exercise answer was graded by the route its own profile
            # selected. Its authority is the exercise's stored key and
            # scoring points, not a lesson-evidence packet — but only when the
            # assessment actually carries that grader's receipt. A book-exercise
            # question graded through the ordinary semantic path still has to
            # pass the same lesson check as every other question.
            assessment_verdicts = (_assessment or {}).get("verdicts") or {}
            grader_receipt = assessment_verdicts.get(interaction.question.question_id)
            graded_by_book_exercise_grader = isinstance(grader_receipt, dict) and bool(
                grader_receipt.get("grade_result")
            )
            if not graded_by_book_exercise_grader:
                try:
                    from deeptutor.learning.semantic_assessment import validate_question

                    validate_question(self._store, tx.progress, interaction.question)
                except LessonUnavailable as exc:
                    raise MasteryInteractionError(str(exc)) from exc

            raw_answer, is_correct, result, diagnosis = self._evaluate_question(
                tx,
                interaction,
                answer=answer,
                answer_for_grading=answer_for_grading,
                expected_answer=expected_answer,
                resolved_choice_options=resolved_choice_options,
                scheduler=scheduler,
                session_id=session_id,
                turn_id=turn_id,
                verdict=(_assessment or {})
                .get("verdicts", {})
                .get(interaction.question.question_id),
            )
            pending = interaction.question
            receipt = (_assessment or {}).get("verdicts", {}).get(pending.question_id, {})
            if (
                tx.progress.pending_question is not None
                and tx.progress.pending_question.question_id == pending.question_id
                and receipt.get("final", True)
            ):
                tx.progress.pending_question = None
            interaction.status = (
                InteractionStatus.GRADED
                if receipt.get("final", True)
                else InteractionStatus.ANSWERED
            )
            interaction.user_answer = raw_answer
            interaction.session_id = session_id or interaction.session_id
            interaction.turn_id = turn_id or interaction.turn_id
            interaction.result = {
                "is_correct": is_correct,
                "knowledge_point_id": pending.knowledge_point_id,
                **receipt,
                "independent": _question_independent(pending),
            }
            tx.put_interaction(interaction)
            tx.emit(
                "practice.ungraded" if is_correct is None else "attempt.recorded",
                {
                    "interaction_id": interaction.interaction_id,
                    "knowledge_point_id": pending.knowledge_point_id,
                    "is_correct": is_correct,
                },
                session_id=interaction.session_id,
                turn_id=interaction.turn_id,
            )
            if is_correct is not None and tx.progress.learning_evidence:
                latest = tx.progress.learning_evidence[-1]
                if latest.knowledge_point_id == pending.knowledge_point_id:
                    tx.emit(
                        "evidence.recorded",
                        {
                            "knowledge_point_id": latest.knowledge_point_id,
                            "assessment_type": latest.assessment_type,
                            "result": latest.result,
                            "quality": latest.quality,
                        },
                        session_id=interaction.session_id,
                        turn_id=interaction.turn_id,
                    )
            tx.emit(
                "interaction.graded",
                dict(interaction.result),
                session_id=interaction.session_id,
                turn_id=interaction.turn_id,
            )
            return interaction, False

        progress, result = self._store.mutate(book_id, grade)
        interaction, replayed = result
        return progress, interaction, replayed

    def grade_book_exercise_interaction(
        self,
        book_id: str,
        *,
        question_id: str,
        answer: str,
        outcome: dict[str, Any],
        scheduler: SpacedRepetitionScheduler | None = None,
        assessment_state: str = "",
        objective_state: str = "",
        session_id: str = "",
        turn_id: str = "",
    ) -> tuple[LearningProgress, MasteryInteraction, bool]:
        """Commit a :class:`deeptutor.learning.grader.GradeOutcome`.

        Book exercises are routed by their own ``grading_profile`` and graded
        outside the transaction. This method fences the answer that was graded
        and then reuses the normal interaction commit, so mastery, spaced
        repetition (the caller's ``scheduler`` is forwarded) and the attempt
        log stay on one path.

        ``QuizAttempt`` does not carry ``s`` / ``ai_graded`` / ``rationale``
        yet; they travel in ``interaction.result`` under the same receipt that
        the card reads. When the attempt model grows those fields this is the
        single place to copy them over.

        ``assessment_state`` / ``objective_state`` are sampled by the caller
        *before* the AI grader runs. Re-reading the fingerprint here would
        miss a repair that happened while grading, because the fresh
        fingerprint would match the freshly repaired contract.
        """
        from deeptutor.learning.lesson_evidence import objective_fingerprint
        from deeptutor.learning.semantic_assessment import fingerprint

        interaction = self._store.get_interaction(book_id, question_id)
        progress = self._store.load(book_id)
        if interaction is None or progress is None:
            raise NoPendingInteractionError("No question is awaiting an answer")
        if interaction.question.questions:
            raise MasteryInteractionError(
                "Book-exercise grading supports one question at a time; grade group leaves individually."
            )
        # The adapter samples these before the AI call and carries them on the
        # outcome. Explicit parameters win so an internal caller can pass them
        # without mutating the outcome shape.
        assessment_state = assessment_state or str(outcome.get("_assessment_state") or "")
        objective_state = objective_state or str(outcome.get("_assessment_objective") or "")
        receipt = self._book_exercise_receipt(outcome)
        knowledge_point_id = interaction.question.knowledge_point_id
        assessment = {
            "state": assessment_state or fingerprint(interaction.model_dump()),
            "objectives": {
                knowledge_point_id: objective_state
                or objective_fingerprint(progress, knowledge_point_id)
            },
            "verdicts": {interaction.question.question_id: receipt},
            "sources": {},
        }
        return self.grade_interaction(
            book_id,
            answer=answer,
            question_id=question_id,
            _assessment=assessment,
            scheduler=scheduler,
            session_id=session_id,
            turn_id=turn_id,
        )

    @staticmethod
    def _book_exercise_receipt(outcome: dict[str, Any]) -> dict[str, Any]:
        raw_result = str(outcome.get("result") or "feedback_only")
        counted = bool(outcome.get("counted"))
        final = counted and raw_result in {"correct", "partial", "incorrect"}
        result = raw_result if final else "ungraded"
        return {
            "result": result,
            "final": final,
            "needs_clarification": not final,
            "is_correct": (result == "correct") if final else None,
            "feedback": "",
            "confidence": float(outcome.get("confidence") or 0.0),
            "s": float(outcome.get("s") or 0.0),
            "ai_graded": bool(outcome.get("ai_graded")),
            "rationale": [dict(entry) for entry in outcome.get("rationale") or []],
            "counted": counted,
            "grade_result": raw_result,
        }

    @staticmethod
    def _group_contract(pending: PendingQuestion) -> list[tuple]:
        # Choice shuffling changes labels, not the answer contract. Ignore new
        # generated ids when a duplicate tool call re-presents the same group.
        return [
            (
                q.knowledge_point_id,
                q.prompt,
                q.question_type,
                tuple(sorted(q.choice_map.values())),
                q.choice_map.get(q.expected_answer, q.expected_answer),
                q.explanation,
                q.difficulty,
            )
            for q in pending.questions
        ]

    @staticmethod
    def _validate_group_answers(pending: PendingQuestion, answers: Any) -> dict[str, str]:
        ids = {question.question_id for question in pending.questions}
        if (
            not isinstance(answers, dict)
            or not answers
            or not set(answers).issubset(ids)
            or any(
                not isinstance(value, str) or not value.strip() or len(value) > 10000
                for value in answers.values()
            )
        ):
            raise MasteryInteractionError(
                "Supply at least one actual answer using its exact group question_id"
            )
        from deeptutor.learning.pending import resolve_choice_submission

        for question in pending.questions:
            if (
                question.question_id in answers
                and question.question_type == "choice"
                and not resolve_choice_submission(
                    answers[question.question_id], question.choice_map
                )
            ):
                raise MasteryInteractionError(
                    "Choose one unambiguous option for each choice question"
                )
        return {key: value.strip() for key, value in answers.items()}

    def _merge_group_answers(self, interaction: MasteryInteraction, answers: Any) -> dict[str, str]:
        submitted = self._validate_group_answers(
            interaction.question, interaction.answers if answers is None else answers
        )
        revisable = {
            row["question_id"]
            for row in interaction.result.get("results", [])
            if row.get("final") is False
        }
        if any(
            key in interaction.answers
            and interaction.answers[key] != value
            and key not in revisable
            for key, value in submitted.items()
        ):
            raise MasteryInteractionError("This group already has a different committed answer")
        return {**interaction.answers, **submitted}

    @staticmethod
    def _group_result(pending: PendingQuestion, results: list[dict]) -> dict:
        values = [result["is_correct"] for result in results]
        graded_ids = {result["question_id"] for result in results if result.get("final", True)}
        remaining = [q.question_id for q in pending.questions if q.question_id not in graded_ids]
        complete = not remaining
        outcomes = {
            row.get("result") or ("correct" if row["is_correct"] else "incorrect")
            for row in results
        }
        return {
            "question_id": pending.question_id,
            "question_type": "group",
            "results": results,
            "complete": complete,
            "final": complete,
            "needs_clarification": any(row.get("needs_clarification", False) for row in results),
            "remaining_question_ids": remaining,
            "is_correct": None if not complete or None in values else all(values),
            "result": "ungraded"
            if not complete
            else next(iter(outcomes))
            if len(outcomes) == 1
            else "mixed",
        }

    def _grade_group(
        self,
        tx,
        interaction: MasteryInteraction,
        *,
        answers,
        scheduler=None,
        session_id="",
        turn_id="",
        verdicts=None,
    ) -> tuple[MasteryInteraction, bool]:
        """Commit new replies once; unanswered siblings remain awaiting input."""
        pending = interaction.question
        submitted = self._merge_group_answers(interaction, answers)
        known_ids = {kp.id for module in tx.progress.modules for kp in module.knowledge_points}
        if any(q.knowledge_point_id not in known_ids for q in pending.questions):
            raise MasteryInteractionError("An objective changed; refresh the question group")
        from deeptutor.learning.lesson_evidence import LessonUnavailable
        from deeptutor.learning.question_card import build_grade_result

        leaves = []
        for question in pending.questions:
            if question.question_id not in submitted:
                continue
            stored = tx.get_interaction(question.question_id)
            if stored is not None and (
                stored.result.get("group_question_id") != pending.question_id
                or stored.question.knowledge_point_id != question.knowledge_point_id
                or stored.user_answer != submitted[question.question_id]
                and stored.result.get("final", True)
            ):
                raise MasteryInteractionError("This child belongs to another interaction or reply")
            if (
                stored is None
                or stored.status != InteractionStatus.GRADED
                or not stored.result.get("final", True)
            ):
                try:
                    from deeptutor.learning.semantic_assessment import validate_question

                    validate_question(self._store, tx.progress, question)
                except LessonUnavailable as exc:
                    raise MasteryInteractionError(str(exc)) from exc
            leaves.append((question, stored))

        results = []
        new_results = False
        for question, stored in leaves:
            if (
                stored is not None
                and stored.status == InteractionStatus.GRADED
                and stored.result.get("final", True)
            ):
                results.append(self._group_leaf_result(stored))
                continue
            new_results = True
            if stored:
                tx.emit(
                    "assessment.revised",
                    {
                        "question_id": question.question_id,
                        "previous_answer": stored.user_answer,
                        "previous_result": stored.result,
                    },
                    session_id=session_id,
                    turn_id=turn_id,
                )
            leaf = MasteryInteraction(
                interaction_id=question.question_id,
                path_id=interaction.path_id,
                question=question,
                status=InteractionStatus.ANSWERED,
                user_answer=submitted[question.question_id],
            )
            raw, correct, result, diagnosis = self._evaluate_question(
                tx,
                leaf,
                answer=submitted[question.question_id],
                scheduler=scheduler,
                session_id=session_id,
                turn_id=turn_id,
                verdict=(verdicts or {}).get(question.question_id),
            )
            result = build_grade_result(
                question_id=question.question_id,
                is_correct=bool(correct),
                learner_answer=raw,
                correct_label=question.expected_answer if correct is not None else "",
                choice_options=question.choice_map,
                explanation=question.explanation if correct is not None else diagnosis,
                result=result,
                final=correct is not None,
                needs_clarification=correct is None,
                feedback=diagnosis,
                independent=_question_independent(question),
            )
            result["is_correct"] = correct
            result.update((verdicts or {}).get(question.question_id, {}))
            result["knowledge_point_id"] = question.knowledge_point_id
            if diagnosis:
                result["diagnosis"] = diagnosis
            results.append(result)
            leaf.session_id = session_id or interaction.session_id
            leaf.turn_id = turn_id or interaction.turn_id
            leaf.status = InteractionStatus.GRADED
            leaf.result = {**result, "group_question_id": pending.question_id}
            tx.put_interaction(leaf)
            tx.emit(
                "practice.ungraded" if correct is None else "attempt.recorded",
                {
                    "interaction_id": interaction.interaction_id,
                    "question_id": question.question_id,
                    "knowledge_point_id": question.knowledge_point_id,
                    "is_correct": correct,
                },
                session_id=session_id,
                turn_id=turn_id,
            )
            if correct is not None or result.get("result") == "partial":
                evidence = tx.progress.learning_evidence[-1]
                tx.emit(
                    "evidence.recorded",
                    {
                        "knowledge_point_id": evidence.knowledge_point_id,
                        "assessment_type": evidence.assessment_type,
                        "result": evidence.result,
                        "quality": evidence.quality,
                    },
                    session_id=session_id,
                    turn_id=turn_id,
                )
        if not new_results:
            return interaction, True
        interaction.result = self._group_result(pending, results)
        complete = interaction.result["complete"]
        interaction.status = (
            InteractionStatus.GRADED
            if complete
            else InteractionStatus.ANSWERED
            if interaction.status == InteractionStatus.ANSWERED
            else InteractionStatus.AWAITING_INPUT
        )
        interaction.answers = submitted
        interaction.session_id = session_id or interaction.session_id
        interaction.turn_id = turn_id or interaction.turn_id
        if complete:
            tx.progress.pending_question = None
        tx.put_interaction(interaction)
        tx.emit(
            "interaction.graded" if complete else "interaction.partially_graded",
            dict(interaction.result),
            session_id=interaction.session_id,
            turn_id=interaction.turn_id,
        )
        return interaction, False

    @staticmethod
    def select_answer_to_grade(interaction: MasteryInteraction, submitted: str) -> str:
        """The one answer a leaf is graded on, shared by every grading entry.

        An ANSWERED interaction already holds the committed reply. On a choice
        card that reply may be unreadable clarifying prose (#1004), so the
        stored answer wins only when readable; otherwise a readable fresh
        submission recovers the gate. The book-exercise adapter and the leaf
        grader both call this, so the receipt and the stored answer agree.
        """
        raw = str(submitted or "")
        if interaction.status != InteractionStatus.ANSWERED:
            return raw
        stored = str(interaction.user_answer or "")
        pending = interaction.question
        if pending.question_type != "choice":
            return stored
        from deeptutor.learning.pending import is_readable_choice_answer

        option_map = pending.choice_map
        if is_readable_choice_answer(stored, option_map):
            return stored
        if is_readable_choice_answer(raw, option_map):
            return raw
        return stored

    def _evaluate_question(
        self,
        tx,
        interaction: MasteryInteraction,
        *,
        answer: str,
        answer_for_grading: str | None = None,
        expected_answer: str | None = None,
        resolved_choice_options: dict[str, str] | None = None,
        scheduler: SpacedRepetitionScheduler | None = None,
        session_id: str = "",
        turn_id: str = "",
        verdict: dict | None = None,
    ) -> tuple[str, bool | None, str, str]:
        """Shared leaf grader: never creates a parent attempt or commits separately."""
        pending = interaction.question
        _apply_source_assistance(tx.progress, pending)
        _apply_answer_shown(tx, pending)
        raw_answer = self.select_answer_to_grade(interaction, answer)
        if interaction.status == InteractionStatus.ANSWERED:
            if pending.question_type == "choice":
                from deeptutor.learning.pending import (
                    has_option_bodies,
                    resolve_choice_submission,
                )

                option_map = pending.choice_map
                if raw_answer != str(interaction.user_answer or ""):
                    # Prior commit was unreadable clarifying text (#1004) -
                    # accept the fresh readable answer and rewrite storage.
                    interaction.user_answer = raw_answer
                if has_option_bodies(option_map):
                    graded_answer = resolve_choice_submission(raw_answer, option_map) or raw_answer
                else:
                    # Legacy questions may need option bodies recovered by
                    # the trusted tool adapter from the original turn.
                    graded_answer = raw_answer if answer_for_grading is None else answer_for_grading
            else:
                graded_answer = raw_answer
        else:
            graded_answer = raw_answer if answer_for_grading is None else answer_for_grading
        authoritative_answer = (
            pending.expected_answer if expected_answer is None else expected_answer
        )
        if pending.question_type == "choice" and resolved_choice_options:
            # Bodies recovered for a legacy question (see the tool
            # adapter): store them in the structured form so nothing has
            # to recover them again.
            pending.options = [
                PendingOption(label=label, body=body)
                for label, body in resolved_choice_options.items()
            ]
            pending.expected_answer = authoritative_answer
            interaction.question = pending
        result = ""
        diagnosis = ""
        is_correct = (
            None
            if verdict and not verdict["final"]
            else self._apply_grade(
                tx.progress,
                question_id=pending.question_id,
                knowledge_point_id=pending.knowledge_point_id,
                module_id=pending.module_id,
                user_answer=graded_answer,
                expected_answer=authoritative_answer,
                question_type=pending.question_type,
                scheduler=scheduler,
                session_id=session_id,
                turn_id=turn_id,
                assistance_used=pending.assistance_used,
                practice_only=bool(pending.provenance.get("practice_only")),
                verdict=verdict,
                difficulty_level=pending.difficulty,
                ai_graded=self._is_ai_graded(pending, verdict),
                exercise_id=str(pending.provenance.get("exercise_id") or ""),
            )
        )
        if verdict:
            is_correct = verdict["is_correct"]
            result = verdict["result"]
            diagnosis = verdict["feedback"]
        return raw_answer, is_correct, result, diagnosis

    def replace_modules_for_path(
        self,
        book_id: str,
        modules: list[LearningModule],
        *,
        append: bool = False,
        name: str = "",
        event_type: str = "path.modules_replaced",
        session_id: str = "",
        turn_id: str = "",
        identity_mode: str = "explicit",
        relation_refs: dict[str, RelationRefs] | None = None,
        source_aliases: dict[str, str] | None = None,
        topic_sources: list[TopicSource] | None = None,
        fresh_identity: bool = False,
    ) -> LearningProgress:
        """Install a module set, optionally naming a path that has no name yet.

        ``name`` is applied only when the path is still unnamed, in the same
        transaction as the modules so a built path is never briefly nameless.
        Replacing the map deliberately does NOT rename: the map is what the
        path teaches, the name is which path it is — deriving one from the
        other is what made a rebuild look like a different course.

        ``identity_mode`` is ``semantic`` for a full outline replace (unique
        ``(name, type)`` mapping) and ``explicit`` for targeted revise / topic
        edits that already carry durable IDs. Position never establishes identity.
        """

        progress, _ = self._store.mutate(
            book_id,
            lambda tx: self._replace_module_set(
                tx,
                modules,
                append=append,
                name=name,
                event_type=event_type,
                session_id=session_id,
                turn_id=turn_id,
                identity_mode=identity_mode,
                relation_refs=relation_refs,
                source_aliases=source_aliases,
                topic_sources=topic_sources,
                fresh_identity=fresh_identity,
            ),
            create=True,
        )
        return progress

    def replace_modules_and_record_version(
        self,
        book_id: str,
        modules: list[LearningModule],
        *,
        author: str,
        summary: str,
        event_type: str = "topic.map_edited",
        identity_mode: str = "learner",
        relation_refs: dict[str, RelationRefs] | None = None,
    ) -> tuple[LearningProgress, int]:
        """Install a module set and append the draft version describing it in ONE transaction,
        so the outline and its history row commit or roll back together. Returns
        the progress and the new version number (0 when the draft did not actually change)."""
        from deeptutor.learning.course_draft import CourseDraft

        def _apply(tx: Any) -> int:
            self._replace_module_set(
                tx,
                modules,
                event_type=event_type,
                identity_mode=identity_mode,
                relation_refs=relation_refs,
            )
            return CourseDraft.record_version_in_tx(tx, author, summary, skip_unchanged=True)

        return self._store.mutate(book_id, _apply)

    def write_first_outline(
        self,
        course_id: str,
        modules: list[LearningModule],
        *,
        read_version: int,
        relation_refs: dict[str, RelationRefs] | None = None,
        session_id: str = "",
        turn_id: str = "",
        check_only: bool = False,
    ) -> None:
        """Save the outline the student confirmed for a course that has none.

        The outline, its version and the confirmation commit together. ``check_only`` makes the
        same checks and writes nothing.

        Raises:
            LearningConflictError: The outline is not the one of ``read_version`` any more.
            ModeNotApplicableError: The course already has an outline.
            ObjectiveRelationError: The prerequisites do not fit together.
        """
        self._store._application.write_first_outline(
            course_id,
            lambda tx: self._replace_module_set(
                tx,
                modules,
                event_type="path.built",
                session_id=session_id,
                turn_id=turn_id,
                identity_mode="semantic",
                relation_refs=relation_refs,
                dry_run=check_only,
            ),
            read_version=read_version,
            check_only=check_only,
        )

    def _replace_module_set(
        self,
        tx,
        modules: list[LearningModule],
        *,
        append: bool = False,
        name: str = "",
        event_type: str = "path.modules_replaced",
        session_id: str = "",
        turn_id: str = "",
        identity_mode: str = "explicit",
        relation_refs: dict[str, RelationRefs] | None = None,
        source_aliases: dict[str, str] | None = None,
        topic_sources: list[TopicSource] | None = None,
        fresh_identity: bool = False,
        dry_run: bool = False,
    ) -> dict[str, Any]:
        """Shared identity, relation and question effects for preview and save."""
        active_interaction_removed = False
        book_id = tx.progress.book_id
        if name.strip() and not tx.progress.name.strip():
            tx.progress.name = name.strip()[:_MAX_PATH_NAME_LEN]
        applied_modules = [module.model_copy(deep=True) for module in modules]
        identity_map: dict[str, list[str] | str] = {
            "mode": "append" if append else ("fresh" if fresh_identity else identity_mode),
            "preserved": [],
            "minted": [],
            "dropped": [],
        }
        if append:
            reserved = _reserved_objective_ids(tx.progress)
            offset = len(tx.progress.modules)
            minted: list[str] = []
            for index, module in enumerate(applied_modules, start=offset):
                module.id = f"{book_id}_m{index}"
                module.order = index
                for kp_index, kp in enumerate(module.knowledge_points):
                    kp.module_id = module.id
                    candidate = f"{module.id}_kp{kp_index}"
                    if candidate in reserved:
                        kp.id = _new_objective_id(module.id, reserved)
                    else:
                        kp.id = candidate
                        reserved.add(candidate)
                    tx.progress.knowledge_types[kp.id] = kp.type
                    minted.append(kp.id)
            identity_map["minted"] = minted
            existing_modules = tx.progress.modules
            self._resolve_final_relations(
                applied_modules,
                modules,
                relation_refs or {},
                source_aliases or {},
                tx.topic_sources() if topic_sources is None else topic_sources,
                existing_modules=existing_modules,
            )
            validate_objective_relations(
                [*existing_modules, *applied_modules],
                tx.topic_sources() if topic_sources is None else topic_sources,
            )
            tx.progress.modules.extend(applied_modules)
        else:
            pending_kp_id = (
                tx.progress.pending_question.knowledge_point_id
                if tx.progress.pending_question is not None
                else ""
            )
            active_interaction = tx.active_interaction()
            active_kp_id = (
                active_interaction.question.knowledge_point_id
                if active_interaction is not None
                else ""
            )

            if fresh_identity:
                reserved = _reserved_objective_ids(tx.progress)
                for module in applied_modules:
                    for kp in module.knowledge_points:
                        kp.id = _new_objective_id(module.id, reserved)
                        kp.module_id = module.id
                identity_map["minted"] = [
                    kp.id for module in applied_modules for kp in module.knowledge_points
                ]
                identity_map["dropped"] = sorted(
                    {kp.id for module in tx.progress.modules for kp in module.knowledge_points}
                )
            else:
                identity_map = assign_objective_identities(
                    tx.progress,
                    applied_modules,
                    identity_mode=identity_mode,
                )
            sources = tx.topic_sources() if topic_sources is None else topic_sources
            self._resolve_final_relations(
                applied_modules,
                modules,
                relation_refs or {},
                source_aliases or {},
                sources,
            )
            validate_objective_relations(applied_modules, sources)
            self.replace_modules(tx.progress, applied_modules)
            objective_locations = {
                kp.id: (module.id, kp_index)
                for module in applied_modules
                for kp_index, kp in enumerate(module.knowledge_points)
            }

            if tx.progress.pending_question is not None:
                pending_leaves = tx.progress.pending_question.questions or [
                    tx.progress.pending_question
                ]
                if pending_kp_id not in objective_locations or any(
                    q.knowledge_point_id not in objective_locations for q in pending_leaves
                ):
                    tx.progress.pending_question = None
                else:
                    tx.progress.pending_question.module_id = objective_locations[pending_kp_id][0]
                    for question in pending_leaves:
                        question.module_id = objective_locations[question.knowledge_point_id][0]

            if active_interaction is not None:
                active_leaves = active_interaction.question.questions or [
                    active_interaction.question
                ]
                active_interaction_removed = active_kp_id not in objective_locations or any(
                    q.knowledge_point_id not in objective_locations for q in active_leaves
                )
                if active_interaction_removed:
                    if not dry_run:
                        tx.abandon_active_interactions()
                else:
                    active_module_id = objective_locations[active_kp_id][0]
                    active_changed = (
                        active_interaction.question.module_id != active_module_id
                        or any(
                            question.module_id
                            != objective_locations[question.knowledge_point_id][0]
                            for question in active_leaves
                        )
                    )
                    active_interaction.question.module_id = active_module_id
                    for question in active_leaves:
                        question.module_id = objective_locations[question.knowledge_point_id][0]
                    if active_changed and not dry_run:
                        tx.put_interaction(active_interaction)
        from deeptutor.learning.turn_focus import TurnFocusProjection

        TurnFocusProjection.project_cursor(tx.progress)
        if not dry_run:
            tx.touch()
            tx.emit(
                event_type,
                {
                    "mode": "append" if append else "replace",
                    "identity_map": identity_map,
                    "module_count": len(applied_modules),
                    "knowledge_point_count": sum(
                        len(module.knowledge_points) for module in applied_modules
                    ),
                },
                session_id=session_id,
                turn_id=turn_id,
            )
        return {
            "identity_map": identity_map,
            "active_interaction_removed": active_interaction_removed,
        }

    def preview_module_revision(
        self,
        book_id: str,
        modules: list[LearningModule],
        *,
        expected_revision: int,
        session_id: str,
        request_id: str = "",
    ) -> tuple[dict[str, Any], LearningProgress]:
        """Run the real replacement engine on a copy, then record the reviewed draft."""
        from deeptutor.learning.outline_revision import exact_diff, state_digest
        from deeptutor.learning.storage import LearningConflictError

        with self._store.transaction(book_id) as tx:
            if tx.base_revision != expected_revision:
                raise LearningConflictError(book_id, expected_revision, tx.base_revision)
            original = tx.progress
            tx.progress = original.model_copy(deep=True)
            try:
                effects = self._replace_module_set(tx, modules, dry_run=True)
                proposed = tx.progress.model_copy(deep=True)
            finally:
                tx.progress = original
            # Save-time bookkeeping is not a curriculum change or progress reset.
            exclude = {"version", "updated_at"}
            changes = exact_diff(
                original.model_dump(mode="json", exclude=exclude),
                proposed.model_dump(mode="json", exclude=exclude),
            )
            if not changes:
                raise ValueError("This plan changes nothing. Leave the current outline in place.")
            payload = {
                "base_revision": expected_revision,
                "request_id": request_id,
                "before_digest": state_digest(original),
                "after_digest": state_digest(proposed),
                "modules": [module.model_dump(mode="json") for module in proposed.modules],
                "changes": changes,
                "effects": effects,
                "before_module_order": [module.id for module in original.modules],
                "proposed_module_order": [module.id for module in proposed.modules],
            }
            preview_id = tx.record_module_preview(payload, session_id=session_id)
        return {
            "preview_id": preview_id,
            "base_revision": expected_revision,
            "changes": changes,
            "effects": effects,
            "before_module_order": payload["before_module_order"],
            "proposed_module_order": payload["proposed_module_order"],
            "module_order_changed": (
                payload["before_module_order"] != payload["proposed_module_order"]
            ),
        }, proposed

    def commit_module_revision(
        self,
        book_id: str,
        preview_id: int,
        *,
        session_id: str,
        turn_id: str = "",
        request_id: str = "",
    ) -> tuple[LearningProgress, dict[str, Any]]:
        """Apply only the persisted draft; stale state rolls back instead of overwriting."""
        from deeptutor.learning.outline_revision import state_digest
        from deeptutor.learning.storage import LearningConflictError

        with self._store.transaction(book_id) as tx:
            draft = tx.module_preview(preview_id, session_id=session_id)
            replayed = draft["committed_revision"] is not None
            if not replayed:
                if draft.get("request_id") and (
                    not request_id or request_id == draft["request_id"]
                ):
                    raise ValueError(
                        "Inspect this preview in a later model round before committing it."
                    )
                expected = int(draft["base_revision"])
                if expected != tx.base_revision:
                    raise LearningConflictError(book_id, expected, tx.base_revision)
                if state_digest(tx.progress) != draft["before_digest"]:
                    raise ValueError(
                        "The outline state changed. Create and review a fresh preview."
                    )
                self._replace_module_set(
                    tx,
                    [LearningModule.model_validate(m) for m in draft["modules"]],
                    session_id=session_id,
                    turn_id=turn_id,
                )
                if state_digest(tx.progress) != draft["after_digest"]:
                    raise ValueError(
                        "The preview no longer matches the engine result. Nothing was saved."
                    )
                tx.emit(
                    "path.modules_revision_committed",
                    {"preview_id": preview_id},
                    session_id=session_id,
                    turn_id=turn_id,
                )
            receipt = {
                "preview_id": preview_id,
                "replayed": replayed,
                "applied_revision": draft["committed_revision"]
                if replayed
                else tx.base_revision + 1,
                "applied_module_order": [module["id"] for module in draft["modules"]],
            }
        return tx.progress, receipt

    def create_topic(
        self,
        book_id: str,
        *,
        name: str,
        modules: list[LearningModule],
        metadata: TopicMetadata,
        sources: list[TopicSource],
        relation_refs: dict[str, RelationRefs] | None = None,
        source_aliases: dict[str, str] | None = None,
    ) -> LearningProgress:
        """Create a confirmed topic, sources, and route in one transaction."""

        if self._store.exists(book_id):
            raise ValueError(f"Mastery topic {book_id!r} already exists")

        def create(tx):
            tx.progress.name = str(name or "").strip()[:_MAX_PATH_NAME_LEN]
            tx.put_topic(metadata, sources)
            applied_modules = [module.model_copy(deep=True) for module in modules]
            self._resolve_final_relations(
                applied_modules,
                modules,
                relation_refs or {},
                source_aliases or {},
                sources,
            )
            validate_objective_relations(applied_modules, sources)
            self.replace_modules(tx.progress, applied_modules)
            tx.touch()
            tx.emit(
                "topic.created",
                {
                    "module_count": len(modules),
                    "knowledge_point_count": sum(
                        len(module.knowledge_points) for module in modules
                    ),
                    "source_count": len(sources),
                },
            )

        progress, _ = self._store.mutate(book_id, create, create=True)
        return progress

    def rename_path(self, book_id: str, name: str) -> LearningProgress:
        """Set (or clear) the learner-facing name of a path.

        Clearing it is meaningful, not a no-op: an empty name hands the path
        back to the derived display name, which is the only way to undo a
        rename without inventing a second "auto" flag.
        """
        cleaned = str(name or "").strip()[:_MAX_PATH_NAME_LEN]

        def rename(tx):
            if tx.progress.name == cleaned:
                return cleaned
            tx.progress.name = cleaned
            tx.touch()
            tx.emit("path.renamed", {"name": cleaned})
            return cleaned

        progress, _ = self._store.mutate(book_id, rename)
        return progress

    def record_learner_profile(
        self,
        book_id: str,
        *,
        fields: dict[str, str],
        session_id: str = "",
        turn_id: str = "",
        teaching_updates: list[dict] | None = None,
        expected_revision: int | None = None,
        learner_message: str = "",
        clear_fields: list[str] | None = None,
        clear_request: str = "",
    ) -> tuple[LearningProgress, list[str]]:
        """Merge intake answers into this goal's learner profile.

        Merge, never replace: intake is not a single moment. The first session
        asks four questions, and months later "我时间变少了" has to be able to
        change one of them without wiping the other three. Only fields the
        caller actually names are touched, so an omitted field keeps whatever
        the learner said about it before.

        Returns the progress and the names of the fields that really changed,
        so the caller can tell the learner what it recorded rather than
        claiming to have recorded everything it was handed.
        """
        cleaned = {
            key: str(value or "").strip()[:_MAX_PROFILE_FIELD_LEN]
            for key, value in fields.items()
            if key in _LEARNER_PROFILE_FIELDS and value is not None and str(value).strip()
        }
        # Optional schema placeholders are not learner-authored deletions.
        # Deletion has its own explicit, quoted, revision-fenced operation.
        if clear_fields is not None and (
            not isinstance(clear_fields, list)
            or any(
                not isinstance(key, str)
                or key not in _LEARNER_PROFILE_FIELDS
                or key == "teaching_strategy"
                for key in clear_fields
            )
        ):
            raise ValueError("clear_fields must name intake text fields")
        if clear_fields:
            if (
                not isinstance(clear_request, str)
                or not clear_request.strip()
                or clear_request not in learner_message
            ):
                raise ValueError(
                    "clear_request must be a literal quote from the current learner message"
                )
            if any(key in cleaned for key in clear_fields):
                raise ValueError("Cannot update and clear the same profile field")
            if type(expected_revision) is not int or expected_revision < 0:
                raise ValueError("clear_fields requires the current path revision")
            cleaned.update({key: "" for key in clear_fields})
        from deeptutor.learning.teaching import apply_teaching_updates, parse_teaching_updates

        updates = (
            parse_teaching_updates(teaching_updates, learner_message)
            if teaching_updates is not None
            else []
        )
        if updates and (type(expected_revision) is not int or expected_revision < 0):
            raise ValueError("teaching_updates requires the current path revision")
        if "teaching_strategy" in cleaned and cleaned["teaching_strategy"] not in {
            "probe_first",
            "teach_first",
        }:
            raise ValueError("teaching_strategy must be probe_first or teach_first")

        def record(tx):
            profile = tx.progress.learner_profile or LearnerProfile()
            teaching_fields = (
                apply_teaching_updates(
                    profile,
                    updates,
                    {kp.id for module in tx.progress.modules for kp in module.knowledge_points},
                    session_id=session_id,
                    turn_id=turn_id,
                )
                if updates
                else {}
            )
            changed = [key for key, value in cleaned.items() if getattr(profile, key) != value]
            changed.extend(teaching_fields)
            if not changed:
                return []
            if (updates or clear_fields) and tx.progress.version != expected_revision:
                from deeptutor.learning.storage import LearningConflictError

                raise LearningConflictError(book_id, expected_revision, tx.progress.version)
            updated = profile.model_copy(
                update={**cleaned, **teaching_fields, "updated_at": time.time()}
            )
            tx.progress.learner_profile = updated
            tx.touch()
            tx.emit(
                "path.learner_profile_recorded",
                {"fields": changed},
                session_id=session_id,
                turn_id=turn_id,
            )
            return changed

        return self._store.mutate(book_id, record, create=not bool(updates or clear_fields))

    def abandon_active_question(self, book_id: str) -> tuple[LearningProgress, bool]:
        """Drop the outstanding question so the path can move on.

        A posed question outranks everything in ``policy.next_objective`` and
        blocks ``register_question`` from posing another, which is what keeps
        the gate honest — but it also means a question the learner can no
        longer answer (its conversation is gone, the card was never shown)
        would stall the path with no way out short of resetting all progress.
        Abandoning is deliberately explicit rather than automatic: an
        unanswered question is normally resumable across turns, so only the
        learner can say this one is not.

        Returns the progress and whether anything was outstanding.
        """

        def abandon(tx):
            interaction = tx.active_interaction()
            abandoned = tx.abandon_active_interactions() > 0
            if tx.progress.pending_question is not None:
                tx.progress.pending_question = None
                abandoned = True
            if not abandoned:
                return False
            tx.touch()
            tx.emit(
                "interaction.abandoned",
                {"interaction_id": interaction.interaction_id if interaction else ""},
            )
            return True

        return self._store.mutate(book_id, abandon)

    def skip_active_question(
        self, book_id: str, *, session_id: str = "", turn_id: str = ""
    ) -> tuple[LearningProgress, bool]:
        """The learner declined the open question: abandon it and count a bank card as seen.

        Every learner-initiated skip (the tool, the card, REST) goes through here. A system cleanup of a card
        that was never shown uses ``abandon_active_question`` instead and records nothing. The skip record is a
        best-effort side write: its failure never fails the skip.
        """
        interaction = self._store.get_active_interaction(book_id)
        progress, skipped = self.abandon_active_question(book_id)
        if skipped and interaction is not None:
            self._record_skipped_exercises(
                book_id, interaction, session_id=session_id, turn_id=turn_id
            )
        return progress, skipped

    def _record_skipped_exercises(
        self, book_id: str, interaction: MasteryInteraction, *, session_id: str, turn_id: str
    ) -> None:
        from deeptutor.learning.learning_data import AttemptRecord, LearningDataStore

        question = interaction.question
        records = [
            AttemptRecord(
                question_id=leaf.question_id,
                interaction_id=interaction.interaction_id,
                kp_id=leaf.knowledge_point_id,
                result="skipped",
                exercise_id=str(leaf.provenance.get("exercise_id") or ""),
            )
            for leaf in question.questions or [question]
        ]
        if not any(record.exercise_id for record in records):
            return
        try:
            LearningDataStore(self._store).record_exercise_skips(
                path_id=book_id, session_id=session_id, turn_id=turn_id, skipped=records
            )
        except Exception:  # noqa: BLE001 - teaching data never fails the skip
            logging.getLogger(__name__).warning(
                "skipped exercise was not recorded for path %s", book_id, exc_info=True
            )

    def reset_path(self, book_id: str) -> LearningProgress:
        def reset(tx):
            progress = tx.progress
            progress.current_stage = LearningStage.DIAGNOSTIC
            progress.mastery_levels = {}
            progress.theta_seed = {}
            progress.mastery_theta = {}
            progress.qualitative_mastery = {}
            progress.quiz_attempts = []
            progress.error_records = []
            progress.learning_evidence = []
            progress.repetition_states = {}
            progress.review_queue = []
            progress.learner_mastery_overrides = {}
            progress.deferred_objectives = {}
            self._store._application.reset_point_records(tx)
            progress.pending_question = None
            progress.feynman_retries = {}
            progress.feynman_explanations = {}
            progress.stage_failure_counts = {}
            progress.stage_failure_notes = {}
            progress.diagnostic = None
            tx.abandon_active_interactions()
            tx.touch()
            tx.emit("path.reset", {})

        progress, _ = self._store.mutate(book_id, reset)
        return progress

    def set_learner_mastery_override(
        self,
        book_id: str,
        kp_id: str,
        *,
        mastered: bool,
        note: str = "",
    ) -> LearningProgress:
        """Set or clear an explicit learner claim without changing evidence."""

        def update(tx):
            from deeptutor.learning.policy import find_knowledge_point

            kp, _, _ = find_knowledge_point(tx.progress, kp_id)
            if kp is None:
                raise MasteryInteractionError(f"Unknown objective {kp_id!r}")
            if mastered:
                tx.progress.learner_mastery_overrides[kp_id] = LearnerMasteryOverride(
                    knowledge_point_id=kp_id,
                    note=str(note or "").strip()[:500],
                )
                tx.progress.deferred_objectives.pop(kp_id, None)
                event_type = "mastery.overridden"
            else:
                if kp_id not in tx.progress.learner_mastery_overrides:
                    return
                tx.progress.learner_mastery_overrides.pop(kp_id, None)
                event_type = "mastery.override_cleared"
            tx.touch()
            tx.emit(
                event_type,
                {"knowledge_point_id": kp_id, "mastered": bool(mastered)},
            )

        progress, _ = self._store.mutate(book_id, update)
        return progress

    def _recompute_objective_state(
        self,
        progress: LearningProgress,
        kp_id: str,
        scheduler: SpacedRepetitionScheduler | None,
    ) -> None:
        if not kp_id:
            return
        self.update_mastery(progress, kp_id, self.calculate_mastery(progress, kp_id))
        if scheduler is None:
            return
        kp_type = progress.knowledge_types.get(kp_id)
        attempts = [
            attempt
            for attempt in progress.quiz_attempts
            if attempt.knowledge_point_id == kp_id and not attempt.voided
        ]
        events = [
            event for event in progress.learning_evidence if event.knowledge_point_id == kp_id
        ]
        if kp_type is None or (not attempts and not events):
            progress.repetition_states.pop(kp_id, None)
        elif events:
            progress.repetition_states[kp_id] = scheduler.replay(
                kp_type,
                # Live transitions follow durable append order. A linked
                # assessment can arrive after a newer one with an older source
                # timestamp; sorting it here would make repair diverge (#1541).
                events,
                desired_retention=progress.desired_retention,
            )
        else:
            synthesized = [
                LearningEvidence(
                    question_id=attempt.question_id,
                    knowledge_point_id=kp_id,
                    timestamp=attempt.timestamp,
                    assessment_type="quiz",
                    result="correct" if attempt.is_correct else "incorrect",
                    quality=1.0 if attempt.is_correct else 0.0,
                    attempt_count=index,
                )
                for index, attempt in enumerate(
                    sorted(attempts, key=lambda item: item.timestamp),
                    start=1,
                )
            ]
            progress.repetition_states[kp_id] = scheduler.replay(
                kp_type, synthesized, desired_retention=progress.desired_retention
            )
        progress.review_queue = scheduler.build_review_queue(progress)

    def repair_question(
        self,
        book_id: str,
        question_id: str = "",
        *,
        action: str,
        expected_answer: str = "",
        reason: str = "",
        scheduler: SpacedRepetitionScheduler | None = None,
        session_id: str = "",
        turn_id: str = "",
        _assessment: dict | None = None,
        _key_only: bool = False,
    ) -> tuple[LearningProgress, dict]:
        """Void or re-key one question and rebuild that objective's evidence.

        A ``correct`` repair with no live attempt and no stored reply is
        key-only: it saves the new key without grading, because a challenge
        must not become the learner's first counted submission. ``_key_only``
        lets the routed repair force that decision when its own no-attempt
        check fires.
        The returned details carry an explicit ``key_only`` flag so callers do
        not have to infer it from post-repair state.
        """

        action_name = str(action or "").strip().lower()
        if action_name not in {"void", "correct"}:
            raise MasteryInteractionError("action must be 'void' or 'correct'")
        note = str(reason or "").strip()[:500]
        if not note:
            raise MasteryInteractionError("A reason is required so the repair can be audited")
        if action_name == "correct" and not str(expected_answer or "").strip():
            raise MasteryInteractionError("correcting a question requires the new expected_answer")

        def repair(tx):
            requested_id = str(question_id or "").strip()
            interaction = tx.get_interaction(requested_id) if requested_id else None
            if interaction is None and not requested_id:
                interaction = tx.active_interaction()
            pending = tx.progress.pending_question
            if interaction is not None:
                resolved_id = interaction.interaction_id
            elif requested_id:
                resolved_id = requested_id
            elif pending is not None:
                resolved_id = pending.question_id
            else:
                latest = next(
                    (
                        attempt.question_id
                        for attempt in reversed(tx.progress.quiz_attempts)
                        if not attempt.voided
                    ),
                    "",
                )
                resolved_id = latest
            if not resolved_id:
                raise NoPendingInteractionError("No question is available to repair")
            if interaction is None:
                interaction = tx.get_interaction(resolved_id)
            if pending is not None and pending.question_id != resolved_id:
                pending = None
            elif (
                pending is None
                and tx.progress.pending_question is not None
                and tx.progress.pending_question.question_id == resolved_id
            ):
                pending = tx.progress.pending_question

            attempts = [
                attempt
                for attempt in tx.progress.quiz_attempts
                if attempt.question_id == resolved_id
            ]
            question = interaction.question if interaction is not None else pending
            original_expected = question.expected_answer if question is not None else ""
            previous_result = dict(interaction.result) if interaction else {}
            practice_question = bool(
                (question.provenance if question is not None else {}).get("practice_only")
            )
            assessment_receipt = (_assessment or {}).get("receipt") or {}
            graded_by_book_exercise_grader = bool(
                isinstance(assessment_receipt, dict) and assessment_receipt.get("grade_result")
            )
            has_live_attempt = any(not attempt.voided for attempt in attempts)
            stored_reply = (interaction.user_answer if interaction is not None else "") or (
                str(attempts[0].user_answer or "") if attempts else ""
            )
            # A ``correct`` repair with nothing to re-grade only saves the new
            # key. Decide that once, from durable state: post-repair state
            # cannot tell a key-only card from a semantic ``partial`` (both
            # leave ``is_correct`` None) or from a card whose attempts are all
            # voided. The routed helper also forces this when its own no-attempt
            # check fires.
            key_only = _key_only or (
                action_name == "correct"
                and not has_live_attempt
                and not str(stored_reply or "").strip()
            )
            if (
                action_name == "correct"
                and previous_result.get("confidence") is not None
                and not _assessment
            ):
                raise MasteryInteractionError(
                    "A semantic verdict requires semantic re-evaluation; use repair_question_semantic."
                )
            if _assessment:
                from deeptutor.learning.lesson_evidence import (
                    LessonUnavailable,
                    objective_fingerprint,
                )
                from deeptutor.learning.semantic_assessment import fingerprint, validate_question

                if (
                    interaction is None
                    or fingerprint(interaction.model_dump()) != _assessment["state"]
                    or objective_fingerprint(tx.progress, question.knowledge_point_id)
                    != _assessment["objective"]
                ):
                    raise MasteryInteractionError(
                        "Question or answer changed during correction; retry."
                    )
                question = _assessment["question"].model_copy(deep=True)
                try:
                    if not graded_by_book_exercise_grader and not key_only:
                        validate_question(self._store, tx.progress, question)
                except LessonUnavailable as exc:
                    raise MasteryInteractionError(str(exc)) from exc
                interaction.question = question
            if question is not None and question.questions:
                raise MasteryInteractionError(
                    "A group has no aggregate answer key; review or challenge an individual child question_id"
                )
            kp_id = (question.knowledge_point_id if question is not None else "") or (
                attempts[0].knowledge_point_id if attempts else ""
            )
            module_id = (question.module_id if question is not None else "") or (
                attempts[0].module_id if attempts else ""
            )
            question_type = question.question_type if question is not None else "short"
            previous_expected = original_expected
            previous_is_correct = attempts[0].is_correct if attempts else None
            user_answer = stored_reply

            repaired_correct: bool | None = previous_is_correct
            new_expected = previous_expected
            if action_name == "void":
                for attempt in attempts:
                    attempt.voided = True
                    attempt.void_reason = note
                tx.progress.error_records = [
                    record
                    for record in tx.progress.error_records
                    if record.question_id != resolved_id
                ]
                if pending is not None:
                    tx.progress.pending_question = None
                active = tx.active_interaction()
                if active is not None and active.interaction_id == resolved_id:
                    tx.abandon_active_interactions()
                elif interaction is not None and interaction.status != InteractionStatus.ABANDONED:
                    interaction.result = {
                        **dict(interaction.result or {}),
                        "voided": True,
                        "reason": note,
                    }
                    tx.put_interaction(interaction)
                _drop_quiz_evidence_for_attempts(tx.progress, attempts)
                repaired_correct = None
            else:
                new_expected = str(expected_answer or "").strip()
                from deeptutor.learning.lesson_evidence import LessonUnavailable, validate_evidence

                try:
                    if _assessment:
                        if not graded_by_book_exercise_grader and not key_only:
                            validate_question(self._store, tx.progress, question)
                    elif not key_only:
                        validate_evidence(
                            self._store,
                            tx.progress,
                            kp_id,
                            question.source_evidence if question else {},
                        )
                except LessonUnavailable as exc:
                    raise MasteryInteractionError(str(exc)) from exc
                # A grading route computed for the old key must not outlive it.
                from deeptutor.learning.grader import Grader

                for target in (
                    question,
                    interaction.question if interaction is not None else None,
                    tx.progress.pending_question
                    if tx.progress.pending_question is not None
                    and tx.progress.pending_question.question_id == resolved_id
                    else None,
                ):
                    if target is not None:
                        if target.expected_answer != new_expected:
                            # The route names the exercise's grader, not the
                            # answer key. Drop the old key's JEV metadata but
                            # keep the route so the routed repair stays routed.
                            route = (
                                str((target.grading_profile or {}).get("route") or "")
                                if Grader.is_routed_book_exercise(target)
                                else ""
                            )
                            target.grading_profile = {"version": 1, "route": route} if route else {}
                        target.expected_answer = new_expected
                if key_only:
                    # The card has no attempt to re-grade. Re-key it and leave
                    # its state alone: the next mastery_grade is the learner's
                    # real first submission and owns attempt/evidence/theta.
                    if interaction is not None:
                        tx.put_interaction(interaction)
                        if interaction.result.get("group_question_id"):
                            # The parent group holds its own copy of the leaf
                            # question. Re-key that copy too, or a later
                            # _grade_group would grade the reply against the
                            # old key and overwrite this correction.
                            self._refresh_group_result(tx, interaction)
                    tx.touch()
                    tx.emit(
                        "assessment.corrected",
                        {
                            "question_id": resolved_id,
                            "knowledge_point_id": kp_id,
                            "reason": note,
                            "previous_expected": previous_expected,
                            "expected_answer": new_expected,
                            "previous_is_correct": previous_is_correct,
                            "previous_result": previous_result,
                            "learner_answer": user_answer,
                            "is_correct": None,
                        },
                        session_id=session_id or (interaction.session_id if interaction else ""),
                        turn_id=turn_id or (interaction.turn_id if interaction else ""),
                    )
                    return {
                        "action": action_name,
                        "question_id": resolved_id,
                        "knowledge_point_id": kp_id,
                        "module_id": module_id,
                        "reason": note,
                        "previous_expected": previous_expected,
                        "expected_answer": new_expected,
                        "previous_is_correct": previous_is_correct,
                        "is_correct": None,
                        "result": interaction.result.get("result", "") if interaction else "",
                        "feedback": interaction.result.get("feedback", "") if interaction else "",
                        "user_answer": user_answer,
                        "question_type": question_type,
                        "prompt": question.prompt if question is not None else "",
                        "options": question.choice_map if question is not None else {},
                        "explanation": question.explanation if question is not None else "",
                        "difficulty": question.difficulty if question is not None else "",
                        "session_id": session_id or (interaction.session_id if interaction else ""),
                        "turn_id": turn_id or (interaction.turn_id if interaction else ""),
                        "key_only": True,
                    }
                if (
                    attempts
                    and question is not None
                    and question_type != "choice"
                    and not (_assessment or {}).get("receipt")
                    and not key_only
                ):
                    # A short/open answer is re-graded only by semantic
                    # assessment, never by matching it against the new key.
                    raise MasteryInteractionError(
                        "Re-grading a short or open answer needs semantic assessment; "
                        "use repair_question_semantic."
                    )
                if (
                    attempts
                    and question is None
                    and not (_assessment or {}).get("receipt")
                    and not key_only
                    and not all(
                        attempt.voided
                        or re.fullmatch(r"\s*[A-Za-z]\s*", str(attempt.user_answer or ""))
                        for attempt in attempts
                    )
                ):
                    # A record without its question can be re-graded only when
                    # every answer was a bare option label; anything else may be
                    # a short answer, which matching must not decide.
                    raise MasteryInteractionError(
                        "This record has no stored question to re-grade against; void it instead."
                    )
                receipt = _assessment.get("receipt") if _assessment else None
                if (
                    receipt
                    and graded_by_book_exercise_grader
                    and not receipt.get("final", True)
                    and any(not attempt.voided for attempt in attempts)
                ):
                    # A routed re-grade that cannot decide (JEV timeout, low
                    # confidence, feedback_only) must not rewrite a stored
                    # attempt as ungraded. That would invent a negative Elo
                    # delta from a non-answer and leave evidence without a
                    # result. Abort inside the transaction so the original
                    # grade stands.
                    raise MasteryInteractionError(
                        "The book exercise's grader could not decide the challenged "
                        "answer; the stored grade is unchanged."
                    )
                if attempts:
                    for attempt in attempts:
                        if attempt.voided:
                            continue
                        is_correct = (
                            receipt["result"] == "correct"
                            if receipt
                            else bool(new_expected)
                            and grade_answer(
                                str(attempt.user_answer or ""),
                                new_expected,
                                # A record without its question was checked
                                # above to hold only option labels.
                                question_type if question is not None else "choice",
                            )
                        )
                        attempt.is_correct = is_correct
                        attempt.result = (
                            receipt["result"]
                            if receipt
                            else ("correct" if is_correct else "incorrect")
                        )
                        corrected_score = (
                            self._score_fraction_from_verdict(receipt)
                            if receipt
                            else (
                                1.0 if is_correct else (0.5 if attempt.result == "partial" else 0.0)
                            )
                        )
                        repaired_correct = is_correct
                        practice_only_attempt = not attempt.independent and practice_question
                        if practice_only_attempt:
                            # Practice keeps the answer history only. A
                            # repair updates that history and nothing else:
                            # no evidence, mastery, review schedule or error
                            # record may be written or graduated.
                            self._refresh_attempt_delta(
                                tx.progress,
                                kp_id,
                                attempt,
                                score_fraction=corrected_score,
                            )
                            continue
                        if receipt:
                            if question is not None:
                                attempt.ai_graded = self._is_ai_graded(question, receipt)
                            if receipt.get("confidence") is not None:
                                attempt.grade_confidence = float(receipt["confidence"])
                        attempt.error_type = (
                            None
                            if is_correct or attempt.result == "partial"
                            else classify_error(str(attempt.user_answer or ""))
                        )
                        if receipt and graded_by_book_exercise_grader:
                            # The routed receipt's ``s`` is the observed score;
                            # evidence quality for a partial reads it back from
                            # the attempt, so keep the two in step.
                            attempt.mastery_estimate = corrected_score
                        # Write the new verdict before refreshing the delta:
                        # ai_graded selects the AI noise band and confidence
                        # decides whether the attempt counts at all.
                        self._refresh_attempt_delta(
                            tx.progress, kp_id, attempt, score_fraction=corrected_score
                        )
                        if is_correct:
                            for record in tx.progress.error_records:
                                if record.question_id == resolved_id:
                                    record.status = "graduated"
                        elif attempt.result == "partial":
                            tx.progress.error_records = [
                                record
                                for record in tx.progress.error_records
                                if record.question_id != resolved_id
                            ]
                        elif not any(
                            record.question_id == resolved_id
                            for record in tx.progress.error_records
                        ):
                            tx.progress.error_records.append(
                                ErrorRecord(
                                    id=uuid.uuid4().hex,
                                    question_id=resolved_id,
                                    knowledge_point_id=kp_id,
                                    module_id=module_id,
                                    error_type=attempt.error_type
                                    or classify_error(str(attempt.user_answer or "")),
                                    status="active",
                                )
                            )
                if interaction is not None:
                    repair_receipt = (_assessment or {}).get("receipt") or {
                        "result": "correct" if repaired_correct else "incorrect",
                        "final": True,
                        "needs_clarification": False,
                        "feedback": note,
                        "confidence": None,
                    }
                    if _assessment and _assessment.get("receipt"):
                        repaired_correct = repair_receipt["is_correct"]
                    interaction.result = {
                        **dict(interaction.result or {}),
                        "is_correct": repaired_correct,
                        "corrected": True,
                        "reason": note,
                        **repair_receipt,
                    }
                    tx.put_interaction(interaction)
                _update_quiz_evidence_for_attempts(
                    tx.progress,
                    [
                        attempt
                        for attempt in attempts
                        if not attempt.voided
                        and not (practice_question and not attempt.independent)
                    ],
                )

            # Only a practice-only *correction* leaves mastery and review state
            # untouched. A void must still recompute so a revoked grade cannot
            # keep its theta, repetition state or review task.
            practice_only_repair = (
                action_name == "correct"
                and practice_question
                and any(not attempt.voided for attempt in attempts)
                and all(not attempt.independent for attempt in attempts if not attempt.voided)
            )
            if not practice_only_repair:
                self._recompute_objective_state(tx.progress, kp_id, scheduler)
            if interaction is not None and interaction.result.get("group_question_id"):
                self._refresh_group_result(tx, interaction)
            tx.touch()
            tx.emit(
                "assessment.voided" if action_name == "void" else "assessment.corrected",
                {
                    "question_id": resolved_id,
                    "knowledge_point_id": kp_id,
                    "reason": note,
                    "previous_expected": previous_expected,
                    "expected_answer": new_expected,
                    "previous_is_correct": previous_is_correct,
                    "previous_result": previous_result,
                    "learner_answer": user_answer,
                    "is_correct": repaired_correct,
                },
                session_id=session_id or (interaction.session_id if interaction else ""),
                turn_id=turn_id or (interaction.turn_id if interaction else ""),
            )
            return {
                "action": action_name,
                "question_id": resolved_id,
                "knowledge_point_id": kp_id,
                "module_id": module_id,
                "reason": note,
                "previous_expected": previous_expected,
                "expected_answer": new_expected,
                "previous_is_correct": previous_is_correct,
                "is_correct": repaired_correct,
                "result": interaction.result.get("result", "") if interaction else "",
                "feedback": interaction.result.get("feedback", "") if interaction else "",
                "user_answer": user_answer,
                "question_type": question_type,
                "prompt": question.prompt if question is not None else "",
                "options": question.choice_map if question is not None else {},
                "explanation": question.explanation if question is not None else "",
                "difficulty": question.difficulty if question is not None else "",
                "session_id": session_id or (interaction.session_id if interaction else ""),
                "turn_id": turn_id or (interaction.turn_id if interaction else ""),
                "key_only": False,
            }

        progress, details = self._store.mutate(book_id, repair)
        return progress, details

    @staticmethod
    def _group_leaf_result(stored: MasteryInteraction) -> dict:
        """Project a committed leaf, including later repairs, without regrading."""
        from deeptutor.learning.question_card import build_grade_result

        correct = None if stored.result.get("voided") else stored.result.get("is_correct")
        result = build_grade_result(
            question_id=stored.interaction_id,
            is_correct=bool(correct),
            learner_answer=stored.user_answer,
            correct_label=stored.question.expected_answer if correct is not None else "",
            choice_options=stored.question.choice_map,
            explanation=stored.question.explanation
            if correct is not None
            else str(stored.result.get("reason") or stored.result.get("diagnosis") or ""),
            result="ungraded" if correct is None else "",
            independent=stored.result.get("independent", _question_independent(stored.question)),
        )
        result.update(
            {"is_correct": correct, "knowledge_point_id": stored.question.knowledge_point_id}
        )
        result.update(
            {
                key: stored.result[key]
                for key in ("result", "final", "needs_clarification", "feedback", "confidence")
                if key in stored.result
            }
        )
        if stored.result.get("diagnosis"):
            result["diagnosis"] = stored.result["diagnosis"]
        return result

    def _refresh_group_result(self, tx, leaf: MasteryInteraction) -> None:
        """Keep a complete or partial parent consistent after a native leaf repair."""
        parent = tx.get_interaction(leaf.result["group_question_id"])
        if parent is None:
            return
        results = []
        questions = []
        for question in parent.question.questions:
            stored = tx.get_interaction(question.question_id)
            if stored is None or stored.result.get("group_question_id") != parent.interaction_id:
                questions.append(question)
                continue
            questions.append(stored.question)
            results.append(self._group_leaf_result(stored))
        parent.question.questions = questions
        parent.result = self._group_result(parent.question, results)
        if (
            tx.progress.pending_question is not None
            and tx.progress.pending_question.question_id == parent.interaction_id
        ):
            tx.progress.pending_question = parent.question
        tx.put_interaction(parent)

    def list_path_overviews(self) -> list[dict]:
        """Gate-accurate one-line state for every path the learner owns.

        ``list_progress`` reports an *average* mastery percentage, which is the
        right number for a progress bar and the wrong one for deciding what is
        finished: mastery is a per-objective gate, so "3 of 4 cleared" is the
        fact, and an average can sit at 75% with nothing actually mastered.
        This reports the counts the gate itself produces.
        """
        from deeptutor.learning import policy
        from deeptutor.learning.course_store import CourseStore

        # Archived courses are not offered as destinations; their data stays.
        hidden = CourseStore(self._store).archived_path_ids()
        overviews: list[dict] = []
        for path_id in self._store.list_all():
            if path_id in hidden:
                continue
            try:
                progress = self._store.load(path_id)
            except Exception:
                logging.getLogger(__name__).warning(
                    "Failed to load mastery path %s for overview", path_id, exc_info=True
                )
                continue
            if progress is None:
                continue
            summary = policy.map_summary(progress)
            counts = summary["counts"]
            overviews.append(
                {
                    "path_id": progress.book_id,
                    "name": policy.path_display_name(progress),
                    "objectives": counts["total"],
                    "mastered": counts["mastered"],
                    "learning": counts["learning"],
                    "not_started": counts["new"],
                    "due_reviews": summary["due_reviews"],
                    "complete": summary["complete"],
                    "open_question": progress.pending_question is not None,
                    "updated_at": progress.updated_at,
                }
            )
        overviews.sort(key=lambda overview: overview["updated_at"], reverse=True)
        return overviews

    def list_progress(self, *, include_archived: bool = True) -> dict:
        """Return summary of all book progress with per-book error info.

        ``include_archived=False`` leaves out the default paths of archived courses.
        """
        from deeptutor.learning import policy
        from deeptutor.learning.course_store import CourseStore

        logger = logging.getLogger(__name__)

        hidden = set() if include_archived else CourseStore(self._store).archived_path_ids()
        book_ids = [bid for bid in self._store.list_all() if bid not in hidden]
        summaries = []
        errors = []
        for bid in book_ids:
            try:
                progress = self._store.load(bid)
                if progress is None:
                    continue
                # Only count KPs from current modules (exclude stale IDs)
                current_kp_ids = {kp.id for m in progress.modules for kp in m.knowledge_points}
                total_kps = len(current_kp_ids)
                total_mastery = sum(
                    progress.mastery_levels.get(kp_id, 0) for kp_id in current_kp_ids
                )
                summaries.append(
                    {
                        "book_id": progress.book_id,
                        "name": policy.path_display_name(progress),
                        "modules_count": len(progress.modules),
                        "kp_count": total_kps,
                        "current_stage": progress.current_stage.value
                        if progress.current_stage
                        else "",
                        # Average mastery across current KPs (not the % of KPs mastered).
                        "avg_mastery_pct": round(total_mastery / total_kps * 100)
                        if total_kps
                        else 0,
                        "updated_at": progress.updated_at,
                    }
                )
            except Exception:
                logger.warning("Failed to load progress for book %s, skipping", bid, exc_info=True)
                errors.append({"book_id": bid, "error": "Failed to load"})
                continue
        return {"summaries": summaries, "errors": errors}

    def save(self, progress: LearningProgress) -> None:
        self._store.save(progress)

    @staticmethod
    def _judge_evidence(question: PendingQuestion) -> dict[str, Any]:
        """Source evidence the semantic judge sees for ``question``.

        A question generated for tm-service keeps that turn's retrieval
        locations in ``provenance.source_refs``. They join the judge
        payload as ``retrieval_refs`` but are not persisted into
        ``source_evidence``, which stays DeepTutor's verified lesson contract
        (``register_question``/``validate_evidence`` own it).
        """
        refs = question.provenance.get("source_refs") if question.provenance else None
        if not refs:
            return question.source_evidence
        return {**question.source_evidence, "retrieval_refs": list(refs)}

    async def grade_interaction_semantic(self, book_id: str, *, config=None, **kwargs):
        """Evaluate outside the transaction, then fence every input at commit."""
        from deeptutor.learning import semantic_assessment as semantic
        from deeptutor.learning.lesson_evidence import LessonUnavailable, objective_fingerprint

        question_id = kwargs.get("question_id", "")
        interaction = (
            self._store.get_interaction(book_id, question_id)
            if question_id
            else self._store.get_active_interaction(book_id)
        )
        if interaction is None:
            legacy_progress = self._store.load(book_id)
            legacy = legacy_progress.pending_question if legacy_progress else None
            if legacy is not None and (not question_id or legacy.question_id == question_id):
                interaction = self.record_question_answer(
                    book_id,
                    kwargs.get("answer", ""),
                    answers=kwargs.get("answers"),
                    interaction_id=question_id,
                    session_id=kwargs.get("session_id", ""),
                    turn_id=kwargs.get("turn_id", ""),
                )
        if interaction is None or interaction.status in {
            InteractionStatus.GRADED,
            InteractionStatus.ABANDONED,
        }:
            return self.grade_interaction(book_id, **kwargs)
        from deeptutor.learning.grader import Grader

        if any(
            Grader.is_routed_book_exercise(leaf)
            for leaf in (interaction.question.questions or [interaction.question])
        ):
            # Defence in depth: a routed book exercise is scored by its own
            # grader through ``grade_book_exercise_interaction``. The semantic
            # judge must never count it.
            raise MasteryInteractionError(
                "This book exercise is graded by its own route, not the semantic judge"
            )
        progress = self._store.load(book_id)
        state = semantic.fingerprint(interaction.model_dump())
        pending = interaction.question
        answers = (
            self._merge_group_answers(interaction, kwargs.get("answers"))
            if pending.questions
            else {
                pending.question_id: interaction.user_answer
                if interaction.status == InteractionStatus.ANSWERED
                else kwargs.get("answer", "")
            }
        )
        if not pending.questions and pending.question_type == "choice":
            from deeptutor.learning.pending import is_readable_choice_answer

            if not is_readable_choice_answer(answers[pending.question_id], pending.choice_map):
                answers[pending.question_id] = kwargs.get("answer", "")
        verdicts, items, objectives, source_updates = {}, [], {}, {}
        exact_jobs = []
        try:
            for question in pending.questions or [pending]:
                if question.question_id not in answers:
                    continue
                if len(answers[question.question_id]) > 10000:
                    raise MasteryInteractionError(
                        "An assessment answer must be at most 10000 characters."
                    )
                stored = (
                    self._store.get_interaction(book_id, question.question_id)
                    if pending.questions
                    else None
                )
                if (
                    stored
                    and stored.status == InteractionStatus.GRADED
                    and stored.result.get("final", True)
                ):
                    continue
                if question.source_evidence and not question.source_evidence.get(
                    "assessment_contract"
                ):
                    await semantic.bind_question(self._store, progress, question, config)
                    source_updates[question.question_id] = question.source_evidence
                await asyncio.to_thread(
                    semantic.validate_question, self._store, progress, question
                )
                objectives[question.knowledge_point_id] = objective_fingerprint(
                    progress, question.knowledge_point_id
                )
                # The fill-in check may take up to its timeout; start every check now and
                # collect them together so a batch waits once, not once per question.
                exact_jobs.append(
                    (
                        len(items),
                        question,
                        asyncio.ensure_future(
                            semantic.exact_with_reason_async(
                                question, answers[question.question_id]
                            )
                        ),
                    )
                )
                items.append(None)
            jev_candidates = []
            for slot, question, job in exact_jobs:
                exact, reason = await job
                if exact:
                    verdicts[question.question_id] = exact.receipt()
                else:
                    reason = semantic.item_fallback_reason(reason)
                    items[slot] = {
                        **semantic.question_contract(question),
                        "answer": answers[question.question_id],
                        "source_evidence": self._judge_evidence(question),
                        **({"fallback_reason": reason} if reason else {}),
                    }
                    if semantic.is_fill_blank_leaf(question):
                        jev_candidates.append((slot, question))
            if jev_candidates:
                # Undecided fill-in-the-blank answers go to JEV; the items it cannot grade keep the LLM judge.
                jev_verdicts = await semantic.jev_grade_fill_blanks(
                    [
                        {"question": question, "answer": answers[question.question_id]}
                        for _, question in jev_candidates
                    ]
                )
                for slot, question in jev_candidates:
                    verdict = jev_verdicts.get(question.question_id)
                    if verdict is not None:
                        verdicts[question.question_id] = verdict.receipt()
                        items[slot] = None
            items = [item for item in items if item is not None]
            if items:
                decisions = await semantic.judge_answers(config, items)
                verdicts.update({key: value.receipt() for key, value in decisions.items()})
        except (semantic.AssessmentUnavailable, LessonUnavailable) as exc:
            await _settle_jobs([job for _, _, job in exact_jobs])
            raise MasteryInteractionError(str(exc)) from exc
        except BaseException:
            await _settle_jobs([job for _, _, job in exact_jobs])
            raise
        return self.grade_interaction(
            book_id,
            _assessment={
                "state": state,
                "objectives": objectives,
                "verdicts": verdicts,
                "sources": source_updates,
            },
            **kwargs,
        )

    async def repair_question_semantic(self, book_id, question_id="", *, config=None, **kwargs):
        """A challenged grade is corrected durably, with the same source/answer fences."""
        if kwargs.get("action") != "correct":
            return self.repair_question(book_id, question_id, **kwargs)
        from deeptutor.learning import semantic_assessment as semantic
        from deeptutor.learning.grader import Grader
        from deeptutor.learning.lesson_evidence import LessonUnavailable, objective_fingerprint

        progress = self._store.load(book_id)
        interaction = (
            self._store.get_interaction(book_id, question_id)
            if question_id
            else self._store.get_active_interaction(book_id)
        )
        if interaction is None and not question_id and progress.quiz_attempts:
            interaction = self._store.get_interaction(
                book_id, progress.quiz_attempts[-1].question_id
            )
        if interaction is None or interaction.question.questions:
            raise MasteryInteractionError(
                "Correct an exact stored leaf question_id; otherwise void the unsupported record."
            )
        routed = Grader.is_routed_book_exercise(interaction.question)
        question = interaction.question.model_copy(deep=True)
        question.expected_answer = str(kwargs.get("expected_answer") or "").strip()
        if question.expected_answer != interaction.question.expected_answer:
            question.accepted_answers = []
            if routed:
                # The route is the exercise's grader, not a decision about its
                # old key. Keep it while dropping key-specific JEV metadata.
                route = str((interaction.question.grading_profile or {}).get("route") or "")
                question.grading_profile = {"version": 1, "route": route} if route else {}
            else:
                question.grading_profile = {}  # routed for the old key; bind_question routes it again
        if not question.expected_answer:
            raise MasteryInteractionError("Correcting a question requires its answer key.")
        choice_options = None
        if routed and question.question_type == "choice" and question.choice_map:
            # A legacy card persisted only the A/B/C labels while the turn that
            # posed it carried the real option bodies. Recover them once here,
            # before the key check, so the corrected key may be given as option
            # text; the routed repair below reuses this map instead of
            # recovering it a second time.
            from deeptutor.learning.pending import has_option_bodies

            if has_option_bodies(question.choice_map):
                choice_options = dict(question.choice_map)
            else:
                recovery_turn_id = LearningTransaction.posing_turn_id(interaction) or str(
                    kwargs.get("turn_id") or ""
                )
                if recovery_turn_id:
                    from deeptutor.capabilities.mastery.tools import _resolve_pending_choice

                    choice_options, _ = await _resolve_pending_choice(question, recovery_turn_id)
        if question.question_type == "choice" and question.choice_map:
            from deeptutor.learning.pending import resolve_choice_submission

            corrected_label = resolve_choice_submission(
                question.expected_answer, choice_options or question.choice_map
            )
            if not corrected_label:
                raise MasteryInteractionError("The corrected key must identify one stored option.")
            question.expected_answer = corrected_label
            kwargs["expected_answer"] = corrected_label
        answers = {
            str(a.user_answer or "")
            for a in progress.quiz_attempts
            if a.question_id == interaction.interaction_id and not a.voided
        }
        if len(answers) > 1:
            raise MasteryInteractionError(
                "This legacy question has multiple distinct attempts; void it rather than overwriting their independent decisions."
            )
        answer = next(iter(answers), interaction.user_answer)
        if routed:
            return await self._repair_routed_book_exercise(
                book_id,
                interaction,
                question,
                progress,
                answer,
                _choice_options=choice_options,
                **kwargs,
            )
        receipt = None
        try:
            await semantic.bind_question(self._store, progress, question, config)
            if answer:
                exact, reason = await semantic.exact_with_reason_async(question, answer)
                if exact:
                    receipt = exact.receipt()
                else:
                    reason = semantic.item_fallback_reason(reason)
                    jev_verdict = None
                    if semantic.is_fill_blank_leaf(question):
                        # JEV first for an undecided fill-in-the-blank; the LLM judge is the fallback.
                        jev_verdict = (
                            await semantic.jev_grade_fill_blanks(
                                [{"question": question, "answer": answer}]
                            )
                        ).get(question.question_id)
                    if jev_verdict is not None:
                        receipt = jev_verdict.receipt()
                    else:
                        decisions = await semantic.judge_answers(
                            config,
                            [
                                {
                                    **semantic.question_contract(question),
                                    "answer": answer,
                                    "source_evidence": self._judge_evidence(question),
                                    **({"fallback_reason": reason} if reason else {}),
                                }
                            ],
                        )
                        receipt = decisions[question.question_id].receipt()
                if not receipt["final"]:
                    raise MasteryInteractionError(
                        "The challenged grade remains uncertain; clarify or void it. No correction was saved."
                    )
        except (semantic.AssessmentUnavailable, LessonUnavailable, ValueError) as exc:
            raise MasteryInteractionError(str(exc)) from exc
        return self.repair_question(
            book_id,
            interaction.interaction_id,
            _assessment={
                "state": semantic.fingerprint(interaction.model_dump()),
                "objective": objective_fingerprint(progress, question.knowledge_point_id),
                "question": question,
                "receipt": receipt,
            },
            **kwargs,
        )

    async def _repair_routed_book_exercise(
        self,
        book_id,
        interaction,
        question,
        progress,
        answer,
        *,
        _choice_options=None,
        **kwargs,
    ):
        """Re-run a challenged routed exercise through its own grader.

        A routed card's authority is its stored key and scoring points, not a
        lesson-evidence packet or a semantic verdict. The result is committed
        through the same repair bookkeeping the semantic path uses, so an
        unchanged verdict recomputes the existing attempt's delta instead of
        appending a second attempt.
        """
        from deeptutor.learning import fill_blank_jev as jev
        from deeptutor.learning.grader import Grader
        from deeptutor.learning.lesson_evidence import (
            LessonUnavailable,
            objective_fingerprint,
        )
        from deeptutor.learning.semantic_assessment import fingerprint

        try:
            assessment_state = fingerprint(interaction.model_dump())
            objective_state = objective_fingerprint(progress, question.knowledge_point_id)
        except LessonUnavailable as exc:
            raise MasteryInteractionError(str(exc)) from exc
        attempts = [
            attempt
            for attempt in progress.quiz_attempts
            if attempt.question_id == interaction.interaction_id and not attempt.voided
        ]
        if not attempts:
            # A challenge is not the learner's first submission. Save
            # the corrected key and leave the card answered/pending; the next
            # mastery_grade is the first grading and owns attempt, evidence
            # and theta.
            return self.repair_question(
                book_id,
                interaction.interaction_id,
                _assessment={
                    "state": assessment_state,
                    "objective": objective_state,
                    "question": question,
                },
                _key_only=True,
                **kwargs,
            )
        answer = self.select_answer_to_grade(interaction, answer).strip()
        if question.question_type == "choice" and question.choice_map:
            from deeptutor.learning.pending import (
                has_option_bodies,
                resolve_answer,
                resolve_choice_submission,
            )

            # Legacy cards persisted only the A/B/C labels, although the turn
            # that posed them carried the real option bodies. The corrected-key
            # check in ``repair_question_semantic`` recovers them once and hands
            # them here; recover only when repair was reached another way.
            if _choice_options is not None:
                options = _choice_options
            else:
                options = question.choice_map
                recovery_turn_id = LearningTransaction.posing_turn_id(interaction) or str(
                    kwargs.get("turn_id") or ""
                )
                if not has_option_bodies(options) and recovery_turn_id:
                    from deeptutor.capabilities.mastery.tools import _resolve_pending_choice

                    options, _ = await _resolve_pending_choice(question, recovery_turn_id)
            expected_answer = resolve_answer(question.expected_answer, options)
            expected_answer = expected_answer or question.expected_answer
            resolved = resolve_choice_submission(answer, options)
            if not resolved:
                # An unreadable pick is not a wrong answer. Keep the routed
                # card ungraded exactly as the card-answer adapter does.
                receipt = self._book_exercise_receipt({"result": "feedback_only", "counted": False})
                return self.repair_question(
                    book_id,
                    interaction.interaction_id,
                    _assessment={
                        "state": assessment_state,
                        "objective": objective_state,
                        "question": question,
                        "receipt": receipt,
                    },
                    **kwargs,
                )
            answer = resolved
            if expected_answer != question.expected_answer:
                question = question.model_copy(update={"expected_answer": expected_answer})
                kwargs["expected_answer"] = expected_answer
        try:
            outcome = await Grader(jev_client=jev.default_client()).grade(question, answer)
        except Exception as exc:
            raise MasteryInteractionError(
                "The book exercise could not be re-graded by its route; no correction was saved."
            ) from exc
        receipt = self._book_exercise_receipt(outcome.to_dict())
        return self.repair_question(
            book_id,
            interaction.interaction_id,
            _assessment={
                "state": assessment_state,
                "objective": objective_state,
                "question": question,
                "receipt": receipt,
            },
            **kwargs,
        )


__all__ = [
    "LearningService",
    "MasteryInteractionError",
    "NoPendingInteractionError",
    "ForeignSessionInteractionError",
    "StaleInteractionError",
]
