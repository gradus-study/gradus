# Modified by the Gradus project, 2026.
from __future__ import annotations

from collections.abc import Iterable, Iterator
from contextlib import contextmanager
import logging
import posixpath
import time
from typing import TYPE_CHECKING, Any, Protocol
import uuid

from deeptutor.learning.earlier_turns import EarlierTurn
from deeptutor.learning.models import (
    KnowledgePoint,
    LearnerMasteryOverride,
    LearnerProfile,
    LearningModule,
    LearningProgress,
    LearningStage,
    TopicMetadata,
    TopicSource,
)
from deeptutor.learning.objective_relations import (
    ObjectiveRelationError,
    RelationRefs,
    resolve_relation_refs,
    validate_objective_relations,
)
from deeptutor.learning.point_learning import PointLearningRecordPage
from deeptutor.learning.session_cleanup import AcademicSessionCleanup
from deeptutor.learning.storage import LearningStore
from deeptutor.services.session.events import SessionEventSubscriptions, SessionScope

if TYPE_CHECKING:
    from pathlib import Path

    from deeptutor.learning.condition_store import ConditionRecordStore
    from deeptutor.learning.course_models import Course
    from deeptutor.learning.learner_record import BuiltLearnerRecord
    from deeptutor.learning.turn_operations import AcademicTurnService
    from deeptutor.learning.turn_record_repository import TurnRecordRef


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

    hooks.execution = LearningTurnAdapter(sessions or session_reader(), runtime)
    return hooks


def empty_course_block():
    """Return the existing unbound course wire value for failed admission."""
    from deeptutor.learning.course_models import CourseWireBlock

    return CourseWireBlock.none()


def course_session_metadata(block):
    """Project committed course facts to the existing session metadata event."""
    from deeptutor.learning.course_models import CourseWireBlock

    return CourseWireBlock.session_meta(block)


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

    @staticmethod
    def learner_record_enabled() -> bool:
        from deeptutor.learning.objective_conditions import ObjectiveConditions

        return ObjectiveConditions.enabled()

    @classmethod
    def for_student_records(cls) -> LearningService:
        """Upgrade an existing library before student writes; never create an empty one."""
        service = cls.for_point_learning_reads()
        if service._store._db.db_path.is_file():
            service._store._db.ensure_initialized()
        return service

    async def read_learner_record_detail(
        self, *, session_id: str, turn_id: str, ref: str, page: int = 1, now: float | None = None
    ) -> dict[str, Any] | None:
        """Read an issued pointer and reauthorize its live sources; never call a model."""
        from deeptutor.learning.learner_record_detail import LearnerRecordDetailReader

        return await LearnerRecordDetailReader(self).read(
            session_id=session_id,
            turn_id=turn_id,
            ref=ref,
            page=page,
            now=time.time() if now is None else now,
        )

    def resolve_record_detail_ref(self, session_id: str, turn_id: str, ref: str, *, now: float):
        return self._store._application.resolve_record_detail_ref(session_id, turn_id, ref, now=now)

    def record_detail_point(self, path_id: str, kp_id: str):
        return self._store._application.record_detail_point(path_id, kp_id)

    def record_detail_live_turns(
        self, session_id: str, messages_by_turn: dict[str, list[str]]
    ) -> set[str]:
        """Filter candidate source identities against this scope's revocation receipts."""
        return self._store._application.record_detail_live_turns(session_id, messages_by_turn)

    def conversation_record_summaries(self, session_id: str) -> dict[str, str]:
        return self._store._application.conversation_record_summaries(session_id)

    def record_detail_trait(self, trait_id: str):
        from deeptutor.learning.trait_store import TraitStore

        return TraitStore(self._store._db, scope=self._store.scope).read(trait_id)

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

    async def rewrite_point_conditions(
        self, course_id: str, kp_id: str, request: str, *, expected_revision: int
    ) -> dict[str, Any]:
        """Edit an unmastered point's objective after reading the course revision.

        Returns accepted conditions or a refusal reason, without changing failed rewrites.
        Raises ValueError for missing input and LearningConflictError for stale readings.
        """
        from deeptutor.learning.course_store import CourseStore
        from deeptutor.learning.objective_conditions import ObjectiveConditions

        if not ObjectiveConditions.enabled():
            return {"status": "disabled", "reason": "Learning objective editing is not open yet."}
        course = CourseStore(self._store).get_course(course_id)
        if course is None:
            raise ValueError("There is no such course.")
        return await self._store._application.rewrite_point_conditions(
            course.path_id, kp_id, request, expected_revision=expected_revision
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

    @property
    def student_records(self):
        """Student-facing facts and scoped removals; never a mastery-level setter."""
        from deeptutor.learning.student_records import StudentRecords

        return StudentRecords(self._store)

    @property
    def condition_records(self) -> ConditionRecordStore:
        """The scope-bound store for condition evidence and deterministic mastery."""
        from deeptutor.learning.condition_store import ConditionRecordStore

        return ConditionRecordStore(self._store._db, scope=self._store.scope)

    async def build_learner_record(
        self, *, snapshot: dict[str, Any] | None, course_name: str | None, session_id: str
    ) -> BuiltLearnerRecord:
        """Build optional facts without changing learning state or invoking a model."""
        from deeptutor.learning.learner_record import LearnerRecordBuilder

        return await LearnerRecordBuilder(self._store, self.condition_records).build(
            snapshot=snapshot, course_name=course_name, session_id=session_id
        )

    def register_turn_record_refs(
        self,
        *,
        user_id: str,
        session_id: str,
        turn_id: str,
        entries: Iterable[TurnRecordRef],
        expires_at: float,
        now: float,
    ) -> bool:
        """Publish only final readable refs, expiring with the actual turn grant."""
        from deeptutor.learning.objective_conditions import ObjectiveConditions

        if not ObjectiveConditions.enabled():
            return False
        if user_id != self._point_scope[0]:
            raise ValueError("Foreign learner record scope")
        self._store._application.register_turn_record_refs(
            user_id=user_id,
            session_id=session_id,
            turn_id=turn_id,
            entries=entries,
            expires_at=expires_at,
            now=now,
        )
        return True

    async def read_earlier_turn(self, session_id: str, turn_id: str) -> EarlierTurn | None:
        """Read one live transcript turn through the session owner's public port."""
        from deeptutor.learning.earlier_turns import EarlierTurnReader

        return await EarlierTurnReader.read(session_id, turn_id)

    @classmethod
    def for_database(cls, path: Path, *, scope: SessionScope | None = None) -> LearningService:
        from deeptutor.learning.db import LearningDatabase

        store = LearningStore(path.parent, initialize=False, scope=scope)
        store._database = LearningDatabase.for_path(path)
        return cls(store)

    def session_map(self) -> tuple[list[dict[str, Any]], dict[str, str]]:
        if not self._store.db_path.exists():
            return [], {}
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


    @property
    def store(self) -> LearningStore:
        """Expose the persistence boundary for read-only interaction queries."""
        return self._store

    def get_or_create(self, book_id: str) -> LearningProgress:
        # The store serializes creation under BEGIN IMMEDIATE, so two callers
        # cannot both manufacture revision 1 and race to overwrite one another.
        with self._store.transaction(book_id, create=True) as tx:
            return tx.progress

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
        from deeptutor.learning.objective_conditions import ObjectiveConditions

        if ObjectiveConditions.enabled():
            previous_versions = {
                point.id: point.objective_conditions_version
                for module in progress.modules
                for point in module.knowledge_points
            }
            for module in modules:
                for point in module.knowledge_points:
                    point.learning_objective = None
                    point.objective_conditions = []
                    point.objective_conditions_status = None
                    # Preview and confirmation of the same revision must agree.
                    point.objective_conditions_version = uuid.uuid5(
                        uuid.NAMESPACE_URL,
                        f"{progress.book_id}:{progress.version}:{point.id}:"
                        f"{previous_versions.get(point.id)}",
                    ).hex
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

    # ── Loop-driven tutoring helpers ─────────────────────────────────────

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
        Exposure is tracked per source page. A failed delivery may
        conservatively leave a receipt.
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
                self._refuse_mastered_point_changes(original, modules)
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
        record_agent_version: bool = False,
    ) -> tuple[LearningProgress, dict[str, Any]]:
        """Apply only the persisted draft; stale state rolls back instead of overwriting."""
        import json

        from deeptutor.learning.course_repository import CourseRepository
        from deeptutor.learning.outline_revision import state_digest
        from deeptutor.learning.storage import LearningConflictError

        with self._store.transaction(book_id) as tx:
            draft = tx.module_preview(preview_id, session_id=session_id)
            replayed = draft["committed_revision"] is not None
            version = 0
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
                proposed_modules = [LearningModule.model_validate(m) for m in draft["modules"]]
                self._refuse_mastered_point_changes(tx.progress, proposed_modules)
                if record_agent_version:
                    from deeptutor.learning.course_draft import CourseDraft

                    current_snapshot = CourseDraft._snapshot_tx(tx)
                    latest = (
                        CourseRepository(tx._conn)
                        .select_latest_version_snapshot((book_id,))
                        .fetchone()
                    )
                    latest_snapshot = (
                        json.loads(latest["snapshot_json"]) if latest is not None else None
                    )
                    if latest_snapshot != current_snapshot:
                        CourseDraft.record_version_in_tx(
                            tx, "ai", "Outline before a small academic edit"
                        )
                self._replace_module_set(
                    tx,
                    proposed_modules,
                    session_id=session_id,
                    turn_id=turn_id,
                )
                if state_digest(tx.progress) != draft["after_digest"]:
                    raise ValueError(
                        "The preview no longer matches the engine result. Nothing was saved."
                    )
                if record_agent_version:
                    from deeptutor.learning.course_draft import CourseDraft

                    version = CourseDraft.record_version_in_tx(
                        tx,
                        "ai",
                        "Small academic outline edit",
                        skip_unchanged=True,
                        change_kind="agent_minor",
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
                **({"outline_version": version} if record_agent_version else {}),
            }
        return tx.progress, receipt

    def restore_latest_agent_revision(
        self, course_id: str, *, expected_revision: int
    ) -> dict[str, Any]:
        """Undo the latest small academic edit, including on a confirmed course.

        The course-page restore entry point remains restricted to unconfirmed drafts.
        """
        from deeptutor.learning.course_store import CourseStore

        course = CourseStore(self._store).get_course(course_id)
        if course is None:
            raise ValueError("There is no such course.")
        progress = self._store.load(course.path_id)
        if progress is None or progress.version != expected_revision:
            from deeptutor.learning.storage import LearningConflictError

            raise LearningConflictError(
                course.path_id,
                expected_revision,
                progress.version if progress is not None else -1,
            )
        return self._store._application.restore_latest_agent_revision(
            course.path_id, expected_revision=expected_revision
        )

    @staticmethod
    def _refuse_mastered_point_changes(
        progress: LearningProgress, proposed: list[LearningModule]
    ) -> None:
        """Keep a mastered point unchanged across a targeted outline revision."""
        from deeptutor.learning.policy import is_mastered

        proposed_points = {
            point.id: point for module in proposed for point in module.knowledge_points
        }
        for module in progress.modules:
            for point in module.knowledge_points:
                replacement = proposed_points.get(point.id)
                if is_mastered(progress, point) and (replacement is None or replacement != point):
                    raise ValueError(
                        f"{point.name!r} is already mastered, so it cannot be changed or removed."
                    )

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


__all__ = [
    "LearningService",
    "MasteryInteractionError",
]
