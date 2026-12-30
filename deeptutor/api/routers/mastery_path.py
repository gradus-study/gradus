# Modified by the Gradus project, 2026.
"""Guided Learning API Router."""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager, suppress
import logging
import re
import time
from typing import Any
import uuid

from fastapi import APIRouter, HTTPException, WebSocket, WebSocketDisconnect
from pydantic import BaseModel, ConfigDict, Field, StrictInt, field_validator
from pydantic import ValidationError as PydanticValidationError

from deeptutor.learning import policy as learning_policy
from deeptutor.learning.models import (
    KnowledgeKind,
    KnowledgePoint,
    KnowledgeType,
    KnowledgeWeight,
    LearningModule,
    LearningProgress,
    MasteryInteraction,
    MasteryTopic,
    ReviewStrategyTemplate,
    TopicMetadata,
    TopicSource,
    TopicSourceKind,
)
from deeptutor.learning.objective_relations import (
    ObjectiveRelationError,
    RelationRefs,
    normalize_refs,
)
from deeptutor.learning.outline_classifier import OutlineClassifier
from deeptutor.learning.service import LearningService
from deeptutor.learning.storage import LearningStore
from deeptutor.learning.topic_generation import MAX_MODULE_LIMIT
from deeptutor.services.settings.interface_settings import get_response_language

router = APIRouter()
ws_router = APIRouter()
logger = logging.getLogger(__name__)

#: Signals that change what a topic screen shows without advancing the path's
#: revision, so they are forwarded even when the durable event tail is empty.
#: A conversation joining or leaving the topic changes its session list; a
#: deleted topic changes everything.
_SCREEN_ONLY_SIGNALS = frozenset({"session.bound", "session.released", "topic.deleted"})


def get_learning_service() -> LearningService:
    # Create a fresh store + service per request to avoid object-level race conditions.
    store = LearningStore()
    return LearningService(store)


def _turn_application_service():
    from deeptutor.app.container import get_application_container

    return get_application_container().turns


def _validate_book_id(book_id: str) -> None:
    """Reject empty or path-traversal-bearing book ids (shared by all endpoints)."""
    if not book_id or ".." in book_id or "/" in book_id or "\\" in book_id or ":" in book_id:
        raise HTTPException(status_code=400, detail="Invalid book_id")


def _parse_modules(body_modules: list[dict]) -> list[LearningModule]:
    """Parse raw module dicts into LearningModule objects (shared by init/replace)."""
    modules: list[LearningModule] = []
    for i, m in enumerate(body_modules):
        kps_data = m.get("knowledge_points", [])
        try:
            # Request-local aliases are not fields of the persisted objective.
            kps = [
                KnowledgePoint(
                    **{
                        key: value
                        for key, value in kp.items()
                        if key not in {"client_ref", "prerequisite_refs", "topic_source_refs"}
                    }
                )
                for kp in kps_data
            ]
        except PydanticValidationError as exc:
            raise HTTPException(
                status_code=422,
                detail=f"Invalid knowledge_point data in modules[{i}]: {exc.errors()}",
            ) from exc
        # Remove knowledge_points from m to avoid duplicate argument to LearningModule.
        m_clean = {k: v for k, v in m.items() if k != "knowledge_points"}
        try:
            modules.append(LearningModule(knowledge_points=kps, **m_clean))
        except PydanticValidationError as exc:
            raise HTTPException(
                status_code=422,
                detail=f"Invalid module data in modules[{i}]: {exc.errors()}",
            ) from exc
    return modules


def _validate_runnable_modules(modules: list[LearningModule], *, status_code: int = 400) -> None:
    if not modules:
        raise HTTPException(
            status_code=status_code, detail="At least one learning module is required"
        )
    for mod in modules:
        if not mod.knowledge_points:
            raise HTTPException(
                status_code=status_code,
                detail=f"Module {mod.id!r} must contain at least one knowledge point",
            )


async def _cancel_active_learning_turn(book_id: str) -> None:
    """Stop the native mastery turns of the conversations on this path; 409 if one cannot."""
    learning_store = LearningStore()
    turns = _turn_application_service()
    session_ids = await asyncio.to_thread(learning_store.list_session_ids, book_id)
    if book_id not in session_ids:
        session_ids.append(book_id)
    from deeptutor.services.session.ports import session_reader

    session_store = session_reader()
    for session_id in session_ids:
        for turn in await session_store.list_active_turns(session_id):
            if str(turn.get("capability") or "") == "mastery_path":
                if not await turns.cancel_turn_and_wait(turn["id"]):
                    raise HTTPException(
                        status_code=409,
                        detail="Active learning turn could not be stopped before changing this path",
                    )


@asynccontextmanager
async def _exclusive_path_mutation(book_id: str):
    """Stop the tutor before applying a transactional path mutation."""
    await _cancel_active_learning_turn(book_id)
    yield


# ── Request models ───────────────────────────────────────────────────────────


class KnowledgePointInput(BaseModel):
    id: str | None = None
    client_ref: str = ""
    name: str = Field(..., min_length=1, max_length=200)
    type: KnowledgeType = KnowledgeType.CONCEPT
    kind: KnowledgeKind | None = None
    weight: KnowledgeWeight | None = None
    module_id: str = ""
    learning_objective: str | None = Field(default=None, max_length=200)
    prerequisite_ids: list[str] = Field(default_factory=list)
    prerequisite_refs: list[str] = Field(default_factory=list)
    topic_source_ids: list[str] = Field(default_factory=list)
    topic_source_refs: list[str] = Field(default_factory=list)


class ModuleInput(BaseModel):
    id: str | None = None
    name: str = Field(..., min_length=1, max_length=200)
    order: int | None = None
    objective: str = Field(default="", max_length=300)
    pass_threshold: float = 0.7
    knowledge_points: list[KnowledgePointInput] = Field(default_factory=list)


class InitModulesRequest(BaseModel):
    modules: list[ModuleInput]


class RenamePathRequest(BaseModel):
    """An empty name is a valid request: it restores the derived display name."""

    name: str = ""


class ReviewSettingsRequest(BaseModel):
    """A per-path recall target; higher values schedule shorter intervals."""

    desired_retention: float = Field(..., ge=0.7, le=0.99, allow_inf_nan=False)


class ReviewStrategyRequest(BaseModel):
    """Create/edit a custom review strategy: per-round intervals per type."""

    name: str = Field(..., min_length=1, max_length=120)
    description: str = Field(default="", max_length=500)
    #: Optional recall target applied when the strategy is bound to a path.
    desired_retention: float | None = Field(default=None, ge=0.7, le=0.99, allow_inf_nan=False)
    intervals: dict[KnowledgeType, list[StrictInt]]


class DuplicateReviewStrategyRequest(BaseModel):
    name: str = Field(default="", max_length=120)


class PathReviewStrategyRequest(BaseModel):
    """Bind a path to a strategy; an empty template_id restores the default."""

    template_id: str = ""


class ChapterImport(BaseModel):
    title: str
    knowledge_points: list[str] = []


class ImportFromBookRequest(BaseModel):
    chapters: list[ChapterImport]


class TopicSourceRequest(BaseModel):
    id: str = ""
    client_ref: str = ""
    kind: TopicSourceKind
    source_id: str = ""
    label: str = Field(..., min_length=1, max_length=200)
    excerpt: str = Field(default="", max_length=8_000)
    available: bool = True
    metadata: dict = Field(default_factory=dict)


class GenerateTopicDraftRequest(BaseModel):
    name: str = Field(..., min_length=1, max_length=120)
    goal: str = Field(..., min_length=1, max_length=2_000)
    sources: list[TopicSourceRequest] = Field(default_factory=list, max_length=16)
    #: Documents a previous draft left out. Sent when the learner asks for
    #: them to be covered, so the regeneration is told what was missed rather
    #: than being asked the same question and expected to answer differently.
    must_cover: list[str] = Field(default_factory=list, max_length=40)


class TopicCourseRequest(BaseModel):
    """The new course a topic is created for."""

    discipline: str = Field(..., max_length=32)
    discipline_sub: str = Field(default="", max_length=32)
    canonical_name: str = Field(..., min_length=1, max_length=80)

    @field_validator("canonical_name", mode="before")
    @classmethod
    def _strip_name(cls, value: object) -> object:
        # Measured as the course store keeps it: surrounding spaces are not
        # part of the name, so they neither count toward 80 nor make it non-empty.
        return value.strip() if isinstance(value, str) else value


class ConfirmTopicRequest(GenerateTopicDraftRequest):
    # The learner states a goal and picks materials; naming is not one more
    # box to fill before they can start. An empty name is derived from the
    # goal below, and stays renameable afterwards.
    name: str = Field(default="", max_length=120)
    description: str = Field(default="", max_length=500)
    emoji: str = Field(default="🧭", max_length=16)
    # Optional: a mastery goal is created *before* it has an outline, and the
    # outline is then designed with the tutor in the goal's first session.
    # The region ceiling is the generator's, not a second opinion: a route
    # over a fourteen-document library legitimately has more than eight, and
    # this used to reject the very draft the server had just produced.
    modules: list[ModuleInput] = Field(default_factory=list, max_length=MAX_MODULE_LIMIT)
    # The topic is created as this new course's path. Optional on the
    # wire so older callers keep working; the topic wizard always sends it.
    course: TopicCourseRequest | None = None


class EditTopicMapRequest(BaseModel):
    modules: list[ModuleInput] = Field(..., min_length=1, max_length=MAX_MODULE_LIMIT)
    #: The path revision the edit was made against; a mismatch
    #: answers 409 instead of overwriting a newer outline. Omitted keeps the old behaviour.
    base_revision: int | None = None
    #: The draft page's "save changes" summary. Present only when the learner saved
    #: an edit there, so other callers of PUT /map keep writing only the map.
    edit_summary: str = Field(default="", max_length=500)
    #: The conversation the edit was made in; it receives the summary as a durable system line.
    session_id: str = Field(default="", max_length=120)


class DraftVersionRestoreRequest(BaseModel):
    #: The conversation the learner restored from; it is not required for the restore itself.
    session_id: str = Field(default="", max_length=120)


from deeptutor.learning.course_books import CourseBook
from deeptutor.learning.course_draft import SOURCE_ID_MAX_CHARS, SOURCE_LABEL_MAX_CHARS


class DraftSourceRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kb_id: str = Field(..., min_length=1, max_length=200)
    document_key: str = Field(..., min_length=1, max_length=SOURCE_ID_MAX_CHARS)
    title: str = Field(default="", max_length=SOURCE_LABEL_MAX_CHARS)


class DraftCourseSummaryResponse(BaseModel):
    course_id: str
    canonical_name: str
    discipline: str
    path_status: str
    books: list[CourseBook]
    revision: int


class DraftAttachedSourceResponse(BaseModel):
    id: str
    kind: str
    source_id: str
    kb_id: str = ""
    kb_name: str = ""
    label: str
    candidate_id: str | None = None
    available: bool


class DraftCandidateGroupResponse(BaseModel):
    group: str
    candidates: list[dict[str, Any]]


class CourseDraftResponse(BaseModel):
    path_id: str
    path_revision: int
    course: DraftCourseSummaryResponse | None = None
    outline: list[dict[str, Any]]
    groups: list[DraftCandidateGroupResponse]
    attached: list[DraftAttachedSourceResponse]
    versions: list[dict[str, Any]]
    version: int
    user_modified: bool
    ranker: str


class LearnerOverrideRequest(BaseModel):
    mastered: bool
    note: str = Field(default="", max_length=500)


def _topic_sources(items: list[TopicSourceRequest]) -> list[TopicSource]:
    return [
        TopicSource(
            id=item.id.strip() or f"source_{uuid.uuid4().hex}",
            kind=item.kind,
            source_id=item.source_id.strip()[:300],
            label=item.label.strip(),
            excerpt=item.excerpt.strip(),
            position=index,
            available=item.available,
            metadata=dict(item.metadata),
        )
        for index, item in enumerate(items)
    ]


def _topic_source_aliases(
    items: list[TopicSourceRequest], sources: list[TopicSource]
) -> dict[str, str]:
    aliases: dict[str, str] = {}
    for item, source in zip(items, sources, strict=True):
        alias = item.client_ref.strip()
        if alias:
            if alias in aliases and aliases[alias] != source.id:
                raise ObjectiveRelationError(f"Source reference {alias!r} is ambiguous")
            aliases[alias] = source.id
    return aliases


def _module_payloads(modules: list[ModuleInput]) -> list[dict]:
    return [module.model_dump(mode="json") for module in modules]


def _relation_refs(
    inputs: list[ModuleInput], modules: list[LearningModule], *, draft_ids: bool = False
) -> dict[str, RelationRefs]:
    """Request-local relation refs per final point id.

    ``draft_ids``: a new topic is created from a generated draft whose points carry draft ids
    (``draft_m0_kp1``) and name each other by those ids in ``prerequisite_ids``. The
    draft id then serves as the point's ``client_ref`` unless the client sent one, so the
    prerequisites resolve to the new topic's ids.
    """
    refs: dict[str, RelationRefs] = {}
    for input_module, module in zip(inputs, modules, strict=True):
        for input_point, point in zip(
            input_module.knowledge_points, module.knowledge_points, strict=True
        ):
            client_ref = input_point.client_ref.strip()
            if draft_ids and not client_ref:
                client_ref = str(input_point.id or "").strip()
            refs[point.id] = RelationRefs(
                client_ref=client_ref,
                prerequisite_refs=normalize_refs(
                    [*input_point.prerequisite_refs, *input_point.prerequisite_ids],
                    label="prerequisite",
                ),
                topic_source_refs=normalize_refs(
                    [*input_point.topic_source_refs, *input_point.topic_source_ids],
                    label="topic source",
                ),
            )
    return refs


def _review_queue(progress, *, now: float | None = None) -> list[dict]:
    from deeptutor.learning.review_strategy import scheduler_for_progress
    from deeptutor.learning.scheduler import review_sort_key

    moment = time.time() if now is None else now
    scheduler = scheduler_for_progress(progress)
    names = {kp.id: kp.name for module in progress.modules for kp in module.knowledge_points}
    return [
        {
            "id": task.id,
            "knowledge_point_id": task.knowledge_point_id,
            "knowledge_point_name": names.get(task.knowledge_point_id, ""),
            "knowledge_type": task.knowledge_type.value,
            "due_at": task.due_at,
            "priority": task.priority,
            "due": task.due_at <= moment,
            "forgetting_risk": round(task.forgetting_risk, 3),
            "reason": task.reason,
            "evidence_source": task.evidence_source,
            "evidence_id": task.evidence_id,
            "stability": round(task.state.stability, 3),
            "retrievability": round(scheduler.retrievability(task.state, now=moment), 3),
            "desired_retention": task.state.desired_retention,
            "lapse_count": task.state.lapse_count,
            "recent_failure": bool(
                task.state.consecutive_wrong
                or any(
                    error.knowledge_point_id == task.knowledge_point_id
                    and error.status in ("active", "retrying")
                    for error in progress.error_records
                )
            ),
        }
        for task in sorted(
            learning_policy.reviewable_tasks(progress),
            key=lambda item: review_sort_key(item, now=moment),
        )
    ]


def _read_projection(progress, *, now: float | None = None):
    """Build a fresh queue for reads without persisting hydration or time drift."""
    from deeptutor.learning.review_strategy import scheduler_for_progress

    projected = progress.model_copy(deep=True)
    moment = time.time() if now is None else now
    projected.review_queue = scheduler_for_progress(projected).build_review_queue(
        projected, now=moment
    )
    return projected


def _next_step_from_interaction(
    progress: LearningProgress,
    interaction: MasteryInteraction | None,
) -> dict:
    return learning_policy.next_objective(
        progress,
        pending_session_id=interaction.session_id if interaction is not None else "",
    ).to_dict()


def _review_settings_payload(progress: LearningProgress) -> dict:
    binding = progress.review_strategy
    strategy = None
    if binding is not None:
        strategy = {
            "template_id": binding.template_id,
            "name": binding.name,
            "builtin": binding.builtin,
            "desired_retention": binding.desired_retention,
            "intervals": {
                knowledge_type.value: list(rounds)
                for knowledge_type, rounds in binding.intervals.items()
            },
        }
    return {
        "desired_retention": progress.desired_retention,
        "scope": "path",
        "strategy": strategy,
    }


def _topic_payload_from_snapshot(
    progress: LearningProgress,
    topic: MasteryTopic,
    session_count: int,
    active_interaction: MasteryInteraction | None,
) -> dict:
    path_id = progress.book_id
    moment = time.time()
    projected = _read_projection(progress, now=moment)
    return {
        "path_id": path_id,
        "name": learning_policy.path_display_name(progress),
        "metadata": topic.metadata.model_dump(mode="json"),
        "sources": [source.model_dump(mode="json") for source in topic.sources],
        "path_revision": progress.version,
        "next": learning_policy.next_objective(
            projected,
            now=moment,
            pending_session_id=active_interaction.session_id if active_interaction else "",
        ).to_dict(),
        "map": learning_policy.map_summary(projected, now=moment),
        "reviews": _review_queue(projected, now=moment),
        "review_settings": _review_settings_payload(progress),
        # Who this goal is for. Null until intake has happened, which is also
        # what the dashboard renders as "not asked yet".
        "learner_profile": (
            progress.learner_profile.model_dump(mode="json")
            if progress.learner_profile is not None and not progress.learner_profile.is_empty()
            else None
        ),
        "session_count": session_count,
        # The outline lacks the structure fields or its prerequisite graph is invalid: the path
        # sends no snapshot to the tutor and the learner is asked to re-plan it.
        "replan_required": progress.replan_required,
        "updated_at": progress.updated_at,
    }


def _topic_payload(store: LearningStore, path_id: str) -> dict:
    progress = store.load(path_id)
    if progress is None:
        raise HTTPException(status_code=404, detail="Mastery topic not found")
    topic = store.get_topic(path_id, progress=progress)
    if topic is None:  # pragma: no cover - a loaded path always synthesizes metadata
        raise HTTPException(status_code=404, detail="Mastery topic not found")
    active_interaction = (
        store.get_active_interaction(path_id) if progress.pending_question is not None else None
    )
    return _topic_payload_from_snapshot(
        progress,
        topic,
        len(store.list_session_ids(path_id)),
        active_interaction,
    )


# ── Endpoints ────────────────────────────────────────────────────────────────


def _topic_status(status: str) -> str:
    if status not in {"active", "archived"}:
        raise HTTPException(status_code=422, detail="status must be active or archived")
    return status


@router.get("/topics")
async def list_topics(status: str = "active"):
    """Topics of the learner; ``status=archived`` lists the archived courses' paths."""
    store = LearningStore()
    topics = await asyncio.to_thread(
        lambda: [
            _topic_payload_from_snapshot(*snapshot)
            for snapshot in store.list_topic_snapshots(status=_topic_status(status))
        ]
    )
    return {"topics": topics}


@router.get("/topics/index")
async def list_topic_index(status: str = "active"):
    """Just enough to *name* a topic: id, title, emoji.

    The sidebar groups study conversations under their topic, and it refreshes
    on every stream end. ``/topics`` answers with each path's whole knowledge
    map, review queue and source excerpts — kilobytes per topic, none of which
    a group header renders. This is the same walk with the payload cut to what
    a label needs.

    Declared above ``/topics/{path_id}``: that route matches any single
    segment, so a literal path below it would never be reached.
    """
    store = LearningStore()
    return {
        "topics": await asyncio.to_thread(
            lambda: [
                {
                    "path_id": progress.book_id,
                    "name": learning_policy.path_display_name(progress),
                    "emoji": topic.metadata.emoji,
                }
                for progress, topic, _session_count, _interaction in store.list_topic_snapshots(
                    status=_topic_status(status)
                )
            ]
        )
    }


@router.post("/topics/draft")
async def generate_topic_route(body: GenerateTopicDraftRequest):
    from deeptutor.core.errors import AccessError
    from deeptutor.learning.topic_generation import TopicGenerationError, generate_topic_draft
    from deeptutor.services.model_selection.granted import LLMNotGranted, granted_llm_scope

    sources = _topic_sources(body.sources)
    try:
        async with granted_llm_scope():
            return await generate_topic_draft(
                name=body.name,
                goal=body.goal,
                sources=sources,
                language=get_response_language(),
                must_cover=body.must_cover,
            )
    except LLMNotGranted as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except TopicGenerationError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    except (AccessError, HTTPException):
        raise
    except Exception as exc:
        logger.exception("Learning route draft failed")
        raise HTTPException(
            status_code=502, detail="The learning route could not be drafted. Please try again."
        ) from exc


#: Longest provisional name derived from a goal. A goal is a paragraph; a name
#: has to fit on a card.
_PROVISIONAL_NAME_CHARS = 32


def _provisional_name(goal: str) -> str:
    """A card-sized name for a goal the learner did not name themselves.

    The goal's own opening clause, because that is the sentence they wrote and
    the one they will recognise in a list. Anything is better than the storage
    id, which is what an unnamed path displayed before goals could be created
    without an outline to borrow a module name from.
    """
    head = re.split(r"[\n。.!?！？;；]", str(goal or "").strip(), maxsplit=1)[0].strip()
    if not head:
        return ""
    if len(head) <= _PROVISIONAL_NAME_CHARS:
        return head
    return head[:_PROVISIONAL_NAME_CHARS].rstrip() + "…"


@router.post("/topics")
async def create_topic(body: ConfirmTopicRequest):
    from deeptutor.learning.topic_generation import (
        TopicGenerationError,
        materialize_modules,
    )

    path_id = f"topic_{uuid.uuid4().hex}"
    modules = []
    if body.modules:
        try:
            modules = materialize_modules(
                path_id,
                _module_payloads(body.modules),
                strict=True,
                module_limit=MAX_MODULE_LIMIT,
            )
        except TopicGenerationError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
    # Nodes the draft did not classify get their kind / weight from one outline-agent call.
    await OutlineClassifier().fill(modules)
    sources = _topic_sources(body.sources)
    source_aliases = _topic_source_aliases(body.sources, sources)
    store = LearningStore()
    course_link = None
    if body.course is not None:
        from deeptutor.learning.course_models import CourseError
        from deeptutor.learning.course_store import CourseStore
        from deeptutor.learning.course_topic import CourseTopicLink

        course_link = CourseTopicLink(CourseStore(store))
        try:
            # Refused before the topic is written: an existing course leaves no orphan path.
            await asyncio.to_thread(
                lambda: course_link.check(
                    discipline=body.course.discipline,
                    discipline_sub=body.course.discipline_sub,
                    canonical_name=body.course.canonical_name,
                )
            )
        except CourseError as exc:
            raise HTTPException(status_code=exc.status_code, detail=exc.detail()) from None
    metadata = TopicMetadata(
        path_id=path_id,
        goal=body.goal.strip(),
        description=body.description.strip(),
        emoji=body.emoji.strip() or "🧭",
        map_seed=store._default_map_seed(path_id),
    )
    # A name is a different object from a goal: the goal is the sentence they
    # wrote, the name is the label they will recognise in a list months later.
    # The task model writes it; the truncated goal stands in when it cannot.
    resolved_name = body.name.strip() or (
        body.course.canonical_name.strip() if body.course is not None else ""
    )
    if not resolved_name:
        from deeptutor.learning.topic_naming import suggest_topic_name

        resolved_name = await suggest_topic_name(
            body.goal,
            source_labels=[source.label for source in sources],
        ) or _provisional_name(body.goal)
    service = LearningService(store)
    try:
        progress = await asyncio.to_thread(
            service.create_topic,
            path_id,
            name=resolved_name,
            modules=modules,
            metadata=metadata,
            sources=sources,
            relation_refs=_relation_refs(body.modules, modules, draft_ids=True),
            source_aliases=source_aliases,
        )
    except ObjectiveRelationError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    course = None
    if course_link is not None and body.course is not None:
        from deeptutor.learning.course_models import CourseError

        try:
            course = await asyncio.to_thread(
                lambda: course_link.attach(
                    path_id,
                    discipline=body.course.discipline,
                    discipline_sub=body.course.discipline_sub,
                    canonical_name=body.course.canonical_name,
                )
            )
        except Exception as exc:
            # No topic without its course: a racing writer took the
            # name, or anything else failed. The cleanup is best effort and
            # must not mask the original error.
            try:
                await asyncio.to_thread(store.delete, path_id)
            except Exception:
                logger.exception("could not remove topic %s after its course failed", path_id)
            if isinstance(exc, CourseError):
                raise HTTPException(status_code=exc.status_code, detail=exc.detail()) from None
            raise
    if course is not None:
        # course.books follows the topic's book and file sources.
        from deeptutor.learning.course_draft import CourseDraft

        books = await asyncio.to_thread(CourseDraft.sync_course_books, store, path_id)
        if books is not None:
            course = course.model_copy(update={"books": books})
    payload = await asyncio.to_thread(_topic_payload, store, path_id)
    payload["path_revision"] = progress.version
    if course is not None:
        payload["course"] = course.model_dump()
    return payload


@router.get("/topics/{path_id}")
async def get_topic(path_id: str):
    _validate_book_id(path_id)
    return await asyncio.to_thread(_topic_payload, LearningStore(), path_id)


class DraftCandidateRequest(BaseModel):
    checked: bool


async def _append_draft_notice(
    session_id: str,
    *,
    notice: str,
    content: str,
    path_id: str,
    version: int = 0,
    restored_from: int = 0,
) -> None:
    """Keep a draft event as a durable, quiet line in the planning conversation.

    It is stored as a ``system`` row the transcript shows but the loop never replays to the model
    nor folds into the rolling summary (``expand_message_context`` drops these notices); the draft
    itself reaches the tutor through ``mastery_status``. The text is sanitised exactly like the
    version row. Best effort: the outline or the abandon has already been saved.
    """
    try:
        from deeptutor.learning.course_draft import CourseDraft
        from deeptutor.services.session.ports import SystemNotice, session_commands

        await session_commands().append_system_notice(
            session_id,
            SystemNotice(
                notice=notice,
                content=CourseDraft.clean_summary(content),
                path_id=path_id,
                version=int(version or 0),
                restored_from=int(restored_from or 0),
            ),
        )
    except Exception:  # noqa: BLE001 - a notice must never fail the edit
        logger.warning("draft notice not recorded for %s", session_id, exc_info=True)


@router.get("/topics/{path_id}/draft")
async def get_topic_draft(path_id: str):
    """The draft card — outline, grouped candidate materials, course status."""
    from deeptutor.learning.course_draft import CourseDraft, DraftError

    _validate_book_id(path_id)
    store = LearningStore()
    try:
        # Reads the cached JEV answers only; the rerank itself is the explicit POST below.
        return await asyncio.to_thread(CourseDraft.build_draft, store, path_id)
    except DraftError as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc)) from None


@router.post("/topics/{path_id}/draft/rerank")
async def rerank_topic_draft(path_id: str):
    """Ask JEV for uncached recommendations (draft only), then return the draft."""
    from deeptutor.learning.course_draft import CourseDraft, DraftError

    _validate_book_id(path_id)
    store = LearningStore()
    try:
        # async, on the event loop; failures and cooldowns fall back to the rule-based draft.
        await CourseDraft.ensure_jev(store, path_id)
        return await asyncio.to_thread(CourseDraft.build_draft, store, path_id)
    except DraftError as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc)) from None


@router.put("/topics/{path_id}/draft/candidates/{candidate_id}")
async def set_topic_draft_candidate(path_id: str, candidate_id: str, body: DraftCandidateRequest):
    """Checking a candidate adds its topic source; unchecking removes it."""
    from deeptutor.learning.course_draft import CourseDraft, DraftError

    _validate_book_id(path_id)
    try:
        return await asyncio.to_thread(
            CourseDraft.toggle_candidate, LearningStore(), path_id, candidate_id, body.checked
        )
    except DraftError as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc)) from None


class TopicDraftSourcesEndpoint:
    """Draft source attachment endpoint (class-based for OO gate compliance)."""

    @staticmethod
    def _verify_readable_document(kb_id: str, document_key: str) -> str:
        from deeptutor.access.knowledge import resolve_kb, resolve_kb_document_path
        from deeptutor.core.errors import AccessError

        try:
            resource = resolve_kb(kb_id, require_write=False)
        except AccessError as exc:
            raise HTTPException(status_code=exc.status_code, detail=exc.detail) from None
        if resolve_kb_document_path(resource.id, document_key) is None:
            raise HTTPException(status_code=404, detail="Document not found in knowledge base")
        return resource.id

    @staticmethod
    async def add(path_id: str, body: DraftSourceRequest):
        """Attach a library book picked outside the draft's candidate list."""
        from deeptutor.learning.course_draft import CourseDraft, DraftError

        _validate_book_id(path_id)
        kb_id = await asyncio.to_thread(
            TopicDraftSourcesEndpoint._verify_readable_document,
            body.kb_id,
            body.document_key,
        )
        try:
            return await asyncio.to_thread(
                CourseDraft.add_source,
                LearningStore(),
                path_id,
                kb_id,
                body.document_key,
                body.title,
            )
        except DraftError as exc:
            raise HTTPException(status_code=exc.status_code, detail=str(exc)) from None


router.add_api_route(
    "/topics/{path_id}/draft/sources",
    TopicDraftSourcesEndpoint.add,
    methods=["POST"],
    name="add_topic_draft_source",
    response_model=CourseDraftResponse,
)


@router.delete("/topics/{path_id}/draft/sources/{source_id}")
async def remove_topic_draft_source(path_id: str, source_id: str):
    """Take one attached material off the course — wizard books and
    materials added through mastery_sources included. The learning goal cannot be removed."""
    from deeptutor.learning.course_draft import CourseDraft, DraftError

    _validate_book_id(path_id)
    try:
        return await asyncio.to_thread(
            CourseDraft.remove_source, LearningStore(), path_id, source_id
        )
    except DraftError as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc)) from None


@router.post("/topics/{path_id}/draft/versions/{version}/restore")
async def restore_topic_draft_version(
    path_id: str, version: int, body: DraftVersionRestoreRequest | None = None
):
    """Restore an old draft. The restore is appended as a new version (never a rewrite),
    and the panel reloads the draft from the response."""
    from deeptutor.learning.course_draft import CourseDraft, DraftError

    _validate_book_id(path_id)
    async with _exclusive_path_mutation(path_id):
        store = LearningStore()
        try:
            result = await asyncio.to_thread(CourseDraft.restore_version, store, path_id, version)
        except DraftError as exc:
            raise HTTPException(status_code=exc.status_code, detail=str(exc)) from None
    session_id = (body.session_id if body is not None else "").strip()
    if session_id:
        await _append_draft_notice(
            session_id,
            notice="draft_restored",
            content="",
            path_id=path_id,
            version=int(result.get("version") or 0),
            restored_from=version,
        )
    return await asyncio.to_thread(CourseDraft.build_draft, store, path_id)


@router.post("/topics/{path_id}/draft/abandon")
async def abandon_topic_draft(path_id: str, body: DraftVersionRestoreRequest | None = None):
    """Give up planning. The course and its path are removed; the conversation stays
    and gains one quiet line. A confirmed course is refused — this is not "delete a course"."""
    from deeptutor.learning.course_draft import CourseDraft, DraftError
    from deeptutor.learning.course_store import CourseStore

    _validate_book_id(path_id)
    store = LearningStore()
    course = await asyncio.to_thread(CourseStore(store).course_for_path, path_id)
    if course is None:
        raise HTTPException(status_code=404, detail="This topic is not a course draft")
    async with _exclusive_path_mutation(path_id):
        try:
            await asyncio.to_thread(CourseDraft.abandon_course, store, course.course_id)
        except DraftError as exc:
            raise HTTPException(status_code=exc.status_code, detail=str(exc)) from None
        except Exception as exc:  # noqa: BLE001 - the store raises typed course errors
            from deeptutor.learning.course_models import CourseError

            if isinstance(exc, CourseError):
                raise HTTPException(status_code=exc.status_code, detail=exc.detail()) from None
            raise
    session_id = (body.session_id if body is not None else "").strip()
    if session_id:
        await _append_draft_notice(
            session_id,
            notice="draft_abandoned",
            content="",
            path_id=path_id,
        )
    return {"abandoned": True, "path_id": path_id, "course_id": course.course_id}


@router.get("/topics/{path_id}/draft/versions/{version}")
async def get_topic_draft_version(path_id: str, version: int):
    """One version with its snapshot, fetched only when the learner opens it (the
    draft list ships the lines without snapshot bodies)."""
    from deeptutor.learning.course_draft import CourseDraft, DraftError

    _validate_book_id(path_id)
    try:
        return await asyncio.to_thread(CourseDraft.get_version, LearningStore(), path_id, version)
    except DraftError as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc)) from None


@router.get("/topics/{path_id}/review-settings")
async def get_review_settings(path_id: str):
    _validate_book_id(path_id)
    progress = await asyncio.to_thread(LearningStore().load, path_id)
    if progress is None:
        raise HTTPException(status_code=404, detail="Mastery topic not found")
    return _review_settings_payload(progress)


@router.put("/topics/{path_id}/review-settings")
async def update_review_settings(path_id: str, body: ReviewSettingsRequest):
    _validate_book_id(path_id)
    if not await asyncio.to_thread(LearningStore().exists, path_id):
        raise HTTPException(status_code=404, detail="Mastery topic not found")
    async with _exclusive_path_mutation(path_id):
        store = LearningStore()

        def update(tx):
            from deeptutor.learning.review_strategy import scheduler_for_progress

            if tx.progress.desired_retention == body.desired_retention and all(
                state.desired_retention == body.desired_retention
                for state in tx.progress.repetition_states.values()
            ):
                return
            scheduler_for_progress(tx.progress).set_desired_retention(
                tx.progress, body.desired_retention
            )
            tx.touch()
            tx.emit(
                "review.settings_changed",
                {"desired_retention": tx.progress.desired_retention},
            )

        try:
            await asyncio.to_thread(store.mutate, path_id, update)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="Mastery topic not found") from exc
    return await asyncio.to_thread(_topic_payload, LearningStore(), path_id)


# ── Review strategy templates (#1908) ─────────────────────────────────────────


def _strategy_payload(template: ReviewStrategyTemplate) -> dict:
    return template.model_dump(mode="json")


def _resolve_review_strategy(
    store: LearningStore, template_id: str
) -> ReviewStrategyTemplate | None:
    """Find a strategy by id: preset templates in code, custom ones in the store."""
    from deeptutor.learning.review_strategy import builtin_templates

    builtin = builtin_templates().get(template_id)
    if builtin is not None:
        return builtin
    try:
        return store.get_review_strategy(template_id)
    except ValueError:
        # Ids that cannot be a stored template are simply unknown ones.
        return None


def _build_custom_template(
    body: ReviewStrategyRequest, *, template_id: str
) -> ReviewStrategyTemplate:
    try:
        return ReviewStrategyTemplate(
            template_id=template_id,
            name=body.name,
            description=body.description,
            desired_retention=body.desired_retention,
            intervals=body.intervals,
        )
    except PydanticValidationError as exc:
        raise HTTPException(status_code=422, detail=str(exc.errors())) from exc


@router.get("/review-strategies")
async def list_review_strategies():
    """Every strategy the learner can bind: presets first, then their own."""
    from deeptutor.learning.review_strategy import BUILTIN_TEMPLATE_IDS, builtin_templates

    store = LearningStore()
    presets = builtin_templates()
    customs = await asyncio.to_thread(store.list_review_strategies)
    strategies = [presets[template_id] for template_id in BUILTIN_TEMPLATE_IDS]
    strategies.extend(customs)
    return {"strategies": [_strategy_payload(template) for template in strategies]}


@router.post("/review-strategies", status_code=201)
async def create_review_strategy(body: ReviewStrategyRequest):
    store = LearningStore()
    template = _build_custom_template(body, template_id=f"custom-{uuid.uuid4().hex[:12]}")
    try:
        saved = await asyncio.to_thread(store.save_review_strategy, template)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return _strategy_payload(saved)


@router.get("/review-strategies/{template_id}")
async def get_review_strategy(template_id: str):
    template = await asyncio.to_thread(_resolve_review_strategy, LearningStore(), template_id)
    if template is None:
        raise HTTPException(status_code=404, detail="Review strategy not found")
    return _strategy_payload(template)


@router.put("/review-strategies/{template_id}")
async def update_review_strategy(template_id: str, body: ReviewStrategyRequest):
    from deeptutor.learning.review_strategy import BUILTIN_TEMPLATE_IDS

    if template_id in BUILTIN_TEMPLATE_IDS:
        raise HTTPException(status_code=403, detail="Built-in preset strategies cannot be edited")
    store = LearningStore()

    def _load_existing() -> ReviewStrategyTemplate | None:
        try:
            return store.get_review_strategy(template_id)
        except ValueError:
            return None

    existing = await asyncio.to_thread(_load_existing)
    if existing is None:
        raise HTTPException(status_code=404, detail="Review strategy not found")
    replacement = _build_custom_template(body, template_id=template_id)
    replacement.created_at = existing.created_at
    try:
        saved = await asyncio.to_thread(store.save_review_strategy, replacement)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return _strategy_payload(saved)


@router.post("/review-strategies/{template_id}/duplicate", status_code=201)
async def duplicate_review_strategy(template_id: str, body: DuplicateReviewStrategyRequest):
    source = await asyncio.to_thread(_resolve_review_strategy, LearningStore(), template_id)
    if source is None:
        raise HTTPException(status_code=404, detail="Review strategy not found")
    copy = ReviewStrategyTemplate(
        template_id=f"custom-{uuid.uuid4().hex[:12]}",
        name=body.name.strip() or f"{source.name} (copy)",
        description=source.description,
        desired_retention=source.desired_retention,
        intervals=source.intervals,
    )
    saved = await asyncio.to_thread(LearningStore().save_review_strategy, copy)
    return _strategy_payload(saved)


@router.delete("/review-strategies/{template_id}")
async def delete_review_strategy(template_id: str):
    from deeptutor.learning.review_strategy import BUILTIN_TEMPLATE_IDS

    if template_id in BUILTIN_TEMPLATE_IDS:
        raise HTTPException(status_code=403, detail="Built-in preset strategies cannot be deleted")

    def _delete() -> bool:
        try:
            return LearningStore().delete_review_strategy(template_id)
        except ValueError:
            return False

    if not await asyncio.to_thread(_delete):
        raise HTTPException(status_code=404, detail="Review strategy not found")
    return {"deleted": True}


@router.put("/topics/{path_id}/review-strategy")
async def update_path_review_strategy(path_id: str, body: PathReviewStrategyRequest):
    """Bind which strategy a mastery path schedules with.

    The binding snapshots the template's intervals onto the path, so later
    edits to the template do not rewrite existing schedules. A strategy that
    carries a recall target applies it. Every bind or switch replays durable
    evidence under the new interval snapshot; unbinding keeps the learner's
    current target.
    """
    _validate_book_id(path_id)
    store = LearningStore()
    if not await asyncio.to_thread(store.exists, path_id):
        raise HTTPException(status_code=404, detail="Mastery topic not found")
    template: ReviewStrategyTemplate | None = None
    if body.template_id:
        template = await asyncio.to_thread(_resolve_review_strategy, store, body.template_id)
        if template is None:
            raise HTTPException(status_code=404, detail="Review strategy not found")
    async with _exclusive_path_mutation(path_id):
        store = LearningStore()

        def update(tx):
            from deeptutor.learning.review_strategy import scheduler_for_progress

            retention = template.desired_retention if template is not None else None
            current = tx.progress.review_strategy
            replacement = (
                template.as_binding(bound_at=current.bound_at if current is not None else None)
                if template is not None
                else None
            )
            if current == replacement and (
                retention is None or retention == tx.progress.desired_retention
            ):
                return
            if template is None:
                tx.progress.review_strategy = None
            else:
                tx.progress.review_strategy = replacement
                retention = template.desired_retention
            if retention is not None:
                tx.progress.desired_retention = retention
            scheduler_for_progress(tx.progress).rebuild_from_evidence(tx.progress)
            tx.touch()
            tx.emit(
                "review.strategy_changed",
                {
                    "template_id": template.template_id if template is not None else "",
                    "name": template.name if template is not None else "",
                },
            )

        try:
            await asyncio.to_thread(store.mutate, path_id, update)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="Mastery topic not found") from exc
    return await asyncio.to_thread(_topic_payload, LearningStore(), path_id)


def _keep_omitted_node_settings(
    progress: LearningProgress, inputs: list[ModuleInput], modules: list[LearningModule]
) -> None:
    """A kept module keeps its pass threshold unless the edit
    sends one."""
    old_modules = {module.id: module for module in progress.modules}
    old_points = {kp.id: kp for module in progress.modules for kp in module.knowledge_points}
    for module_input, module in zip(inputs, modules, strict=False):
        old = old_modules.get(module.id)
        if old is not None and "pass_threshold" not in module_input.model_fields_set:
            module.pass_threshold = old.pass_threshold
        for point in module.knowledge_points:
            previous = old_points.get(point.id)
            if previous is not None:
                # An edit that omits the structure fields keeps the node's stored ones.
                point.kind = point.kind or previous.kind
                point.weight = point.weight or previous.weight
                # The edit body may not carry the learning objective; a kept node keeps it.
                point.learning_objective = point.learning_objective or previous.learning_objective


@router.put("/topics/{path_id}/map")
async def edit_topic_map(path_id: str, body: EditTopicMapRequest):
    _validate_book_id(path_id)
    from deeptutor.learning.topic_generation import (
        TopicGenerationError,
        materialize_modules,
    )

    saved_version = 0
    async with _exclusive_path_mutation(path_id):
        store = LearningStore()
        progress = await asyncio.to_thread(store.load, path_id)
        if progress is None:
            raise HTTPException(status_code=404, detail="Mastery topic not found")
        if body.base_revision is not None and body.base_revision != progress.version:
            raise HTTPException(
                status_code=409,
                detail="The outline changed since it was loaded; reload it and edit again.",
            )
        existing_module_ids = {module.id for module in progress.modules}
        existing_objective_ids = {
            point.id for module in progress.modules for point in module.knowledge_points
        }
        try:
            modules = materialize_modules(
                path_id,
                _module_payloads(body.modules),
                strict=True,
                existing_module_ids=existing_module_ids,
                existing_objective_ids=existing_objective_ids,
                existing_objective_counts={
                    module.id: len(module.knowledge_points) for module in progress.modules
                },
                module_limit=MAX_MODULE_LIMIT,
            )
        except TopicGenerationError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        _keep_omitted_node_settings(progress, body.modules, modules)
        await OutlineClassifier().fill(modules)
        try:
            if body.edit_summary.strip():
                # A save from the draft page writes the map and the learner's version
                # in ONE transaction, so a failure can never leave the outline saved without its
                # history row. An unchanged draft records no version (and so no notice).
                _progress, saved_version = await asyncio.to_thread(
                    LearningService(store).replace_modules_and_record_version,
                    path_id,
                    modules,
                    author="user",
                    summary=body.edit_summary.strip(),
                    event_type="topic.map_edited",
                    relation_refs=_relation_refs(body.modules, modules),
                    identity_mode="learner",
                )
            else:
                await asyncio.to_thread(
                    LearningService(store).replace_modules_for_path,
                    path_id,
                    modules,
                    event_type="topic.map_edited",
                    relation_refs=_relation_refs(body.modules, modules),
                    # A learner's direct edit keeps the id of every node it
                    # keeps (renamed or moved); only new nodes get new ids.
                    identity_mode="learner",
                )
        except ObjectiveRelationError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
    if saved_version and body.session_id.strip():
        await _append_draft_notice(
            body.session_id.strip(),
            notice="draft_edit_summary",
            content=body.edit_summary.strip(),
            path_id=path_id,
            version=saved_version,
        )
    return await asyncio.to_thread(_topic_payload, LearningStore(), path_id)


@router.post("/topics/{path_id}/objectives/{kp_id}/override")
async def set_learner_override(
    path_id: str,
    kp_id: str,
    body: LearnerOverrideRequest,
):
    _validate_book_id(path_id)
    async with _exclusive_path_mutation(path_id):
        try:
            progress = await asyncio.to_thread(
                LearningService(LearningStore()).set_learner_mastery_override,
                path_id,
                kp_id,
                mastered=body.mastered,
                note=body.note,
            )
        except Exception as exc:
            from deeptutor.learning.service import MasteryInteractionError

            if isinstance(exc, MasteryInteractionError):
                raise HTTPException(status_code=404, detail=str(exc)) from exc
            raise
    return {
        "status": "ok",
        "path_revision": progress.version,
        "map": learning_policy.map_summary(progress),
    }


@router.get("/topics/{path_id}/sessions")
async def list_topic_sessions(path_id: str):
    _validate_book_id(path_id)
    learning_store = LearningStore()
    if not await asyncio.to_thread(learning_store.exists, path_id):
        raise HTTPException(status_code=404, detail="Mastery topic not found")
    # The same walk chat's navigation tools use (``learning.navigation``), so
    # the atlas screen and a hand-off card can never disagree about which
    # conversations a topic has.
    from deeptutor.learning.navigation import topic_sessions

    return {
        "path_id": path_id,
        "sessions": await topic_sessions(path_id, store=learning_store),
    }


class SetSessionModeRequest(BaseModel):
    mode: str = Field(..., max_length=32)


@router.put("/topics/{path_id}/sessions/{session_id}/mode")
async def set_session_mode(path_id: str, session_id: str, body: SetSessionModeRequest):
    """Change what a conversation is doing, from the learner's own buttons.

    The same move the tutor makes with ``mastery_mode``, through the same
    admission rule — so pressing "Study" on a goal with no outline is refused
    with the sentence the tutor would have said, rather than silently putting
    the conversation somewhere its tools will then refuse to work.
    """
    from deeptutor.learning.session_mode import MODES, SessionMode

    _validate_book_id(path_id)
    requested = str(body.mode or "").strip().lower()
    if requested not in MODES:
        raise HTTPException(
            status_code=422,
            detail=f"mode must be one of: {', '.join(MODES)}",
        )

    store = LearningStore()
    progress = await asyncio.to_thread(store.load, path_id)
    has_outline = progress is not None and any(
        module.knowledge_points for module in progress.modules
    )
    refusal = SessionMode.admission_error(requested, has_outline=has_outline)
    if refusal:
        raise HTTPException(status_code=409, detail=refusal)

    from deeptutor.services.session.ports import (
        SessionPreferences,
        session_commands,
        session_reader,
    )

    session_store = session_reader()
    if await session_store.get_session(session_id) is None:
        raise HTTPException(status_code=404, detail="Session not found")
    await session_commands().update_preferences(
        session_id, SessionPreferences({"mastery_session_mode": requested})
    )
    return {"session_id": session_id, "mode": SessionMode.normalize_mode(requested)}


@ws_router.websocket("/mastery-paths")
async def mastery_topic_websocket(ws: WebSocket) -> None:
    """Subscribe to one living topic with durable revision replay."""

    from deeptutor.access.account import reset_current_user
    from deeptutor.api.routers.auth import ws_auth_failed, ws_require_auth
    from deeptutor.learning.event_hub import mastery_topic_event_hub

    user_token = await ws_require_auth(ws)
    if user_token is ws_auth_failed:
        return
    await ws.accept()
    send_lock = asyncio.Lock()
    subscription = None
    forward_task: asyncio.Task | None = None
    cursor = 0

    async def send(payload: dict) -> None:
        async with send_lock:
            await ws.send_json(payload)

    async def stop_forwarding() -> None:
        nonlocal subscription, forward_task
        if subscription is not None:
            subscription.close()
            subscription = None
        if forward_task is not None:
            forward_task.cancel()
            with suppress(asyncio.CancelledError):
                await forward_task
            forward_task = None

    async def forward(path_id: str, store: LearningStore) -> None:
        nonlocal cursor
        assert subscription is not None
        while True:
            signal = await subscription.get()
            events = await asyncio.to_thread(
                store.list_events,
                path_id,
                after_revision=cursor,
            )
            if events:
                cursor = max(cursor, max(event.revision for event in events))
            elif signal.revision <= cursor and signal.reason not in _SCREEN_ONLY_SIGNALS:
                continue
            cursor = max(cursor, signal.revision)
            await send(
                {
                    "type": "topic_event",
                    "path_id": path_id,
                    "revision": cursor,
                    "reason": signal.reason,
                    "sequence": signal.sequence,
                    "events": [event.model_dump(mode="json") for event in events],
                }
            )

    try:
        while True:
            try:
                message = await ws.receive_json()
            except WebSocketDisconnect:
                break
            message_type = str(message.get("type") or "").strip()
            if message_type != "subscribe":
                await send({"type": "error", "content": "Expected a subscribe message"})
                continue
            path_id = str(message.get("path_id") or "").strip()
            try:
                _validate_book_id(path_id)
            except HTTPException:
                await send({"type": "error", "content": "Invalid path_id"})
                continue
            store = LearningStore()
            if not await asyncio.to_thread(store.exists, path_id):
                await send({"type": "error", "content": "Mastery topic not found"})
                continue

            await stop_forwarding()
            requested_cursor = max(0, int(message.get("after_revision") or 0))
            progress = await asyncio.to_thread(store.load, path_id)
            current_revision = int(progress.version if progress else 0)
            # A stale browser cache must not be able to pin the subscription
            # beyond the server's durable head and suppress future updates.
            cursor = min(requested_cursor, current_revision)
            # Register before replay. A concurrent commit is therefore either
            # present in this DB tail, queued on the subscription, or both;
            # the cursor in ``forward`` removes the harmless overlap.
            subscription = mastery_topic_event_hub.subscribe(
                path_id,
                scope=store.event_scope,
            )
            events = await asyncio.to_thread(
                store.list_events,
                path_id,
                after_revision=cursor,
            )
            if events:
                cursor = max(cursor, max(event.revision for event in events))
            cursor = max(cursor, current_revision)
            await send(
                {
                    "type": "subscribed",
                    "path_id": path_id,
                    "revision": cursor,
                    "events": [event.model_dump(mode="json") for event in events],
                }
            )
            forward_task = asyncio.create_task(forward(path_id, store))
    finally:
        await stop_forwarding()
        reset_current_user(user_token)


@router.get("/progress")
async def list_all_progress(include_archived: bool = False):
    service = get_learning_service()
    # Archived courses' default paths are hidden unless asked for; their data stays.
    return await asyncio.to_thread(service.list_progress, include_archived=include_archived)


@router.get("/progress/{book_id}")
async def get_progress(book_id: str):
    _validate_book_id(book_id)
    service = get_learning_service()
    progress = await asyncio.to_thread(service.store.load, book_id)
    if progress is None:
        raise HTTPException(status_code=404, detail="Mastery progress not found")
    payload = progress.model_dump(mode="json")
    if progress.pending_question is not None:
        from deeptutor.learning.pending import public_pending_question

        payload["pending_question"] = public_pending_question(progress.pending_question).to_dict()
    return payload


@router.get("/progress/{book_id}/map")
async def get_progress_map(book_id: str):
    """The dashboard view of a path: the gate-decided next step plus a map of
    every objective's status (new / learning / mastered). The per-type gate
    lives in ``learning.policy`` so the dashboard and the tutor agree."""
    _validate_book_id(book_id)
    service = get_learning_service()
    try:
        progress = service.get_or_create(book_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="Mastery progress not found") from exc
    moment = time.time()
    progress = _read_projection(progress, now=moment)
    return {
        "book_id": book_id,
        "name": learning_policy.path_display_name(progress),
        "path_revision": progress.version,
        "next": learning_policy.next_objective(progress, now=moment).to_dict(),
        "map": learning_policy.map_summary(progress, now=moment),
    }


@router.get("/progress/{book_id}/board")
async def get_progress_board(book_id: str):
    """The visual learning board: every knowledge point as a card, enriched
    with its next review time and a deterministic grid position derived from
    the module order. A read-only projection of the same mastery data the
    tutor and the map view use."""
    _validate_book_id(book_id)
    service = get_learning_service()
    try:
        progress = service.get_or_create(book_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="Mastery progress not found") from exc
    moment = time.time()
    progress = _read_projection(progress, now=moment)
    summary = learning_policy.map_summary(progress, now=moment)

    due_by_kp = {task.knowledge_point_id: task.due_at for task in progress.review_queue}

    cards: list[dict] = []
    modules: list[dict] = []
    for module in summary["modules"]:
        module_cards: list[dict] = []
        for index, kp in enumerate(module["knowledge_points"]):
            card = {
                "id": kp["id"],
                "name": kp["name"],
                "type": kp["type"],
                "module_id": module["id"],
                "module_name": module["name"],
                "status": kp["status"],
                "mastery_level": kp["mastery"],
                "next_review_at": due_by_kp.get(kp["id"]),
                "position": {"column": module["order"], "row": index},
            }
            cards.append(card)
            module_cards.append(card)
        modules.append(
            {
                "id": module["id"],
                "name": module["name"],
                "order": module["order"],
                "mastered": module["mastered"],
                "total": module["total"],
                "cards": module_cards,
            }
        )

    return {
        "book_id": book_id,
        "name": summary["name"],
        "path_revision": progress.version,
        "cards": cards,
        "modules": modules,
    }


@router.get("/progress/{book_id}/objectives/{kp_id}")
async def get_objective_report(book_id: str, kp_id: str):
    """The evidence behind one objective: attempts, schedule, errors, prompts.

    ``policy.objective_report`` is pure over the aggregate, so the questions
    themselves — which live in the durable interaction log, not the aggregate —
    are joined on here, redacted of their answer keys.
    """
    _validate_book_id(book_id)
    store = LearningStore()
    progress, evidence, evidence_count = await asyncio.to_thread(
        store.load_with_learning_evidence, book_id, kp_id, limit=20
    )
    if progress is None:
        raise HTTPException(status_code=404, detail="Progress not found")
    moment = time.time()
    progress = _read_projection(progress, now=moment)
    report = learning_policy.objective_report(progress, kp_id, now=moment)
    if report is None:
        raise HTTPException(status_code=404, detail="Objective not found")

    from deeptutor.learning.pending import public_pending_question

    interactions = await asyncio.to_thread(store.list_interactions, book_id)
    prompts = {
        interaction.interaction_id: public_pending_question(interaction.question).prompt
        for interaction in interactions
    }
    for attempt in report["attempts"]:
        attempt["prompt"] = prompts.get(attempt["question_id"], "")
    report["evidence"] = [item.model_dump(mode="json") for item in evidence]
    report["evidence_count"] = evidence_count
    return {"book_id": book_id, "path_revision": progress.version, "objective": report}


@router.get("/progress/{book_id}/events")
async def get_progress_events(book_id: str, after_revision: int = 0):
    """Ordered, redacted domain events for reconnect and incremental UI sync."""
    _validate_book_id(book_id)
    store = LearningStore()
    progress = await asyncio.to_thread(store.load, book_id)
    if progress is None:
        raise HTTPException(status_code=404, detail="Progress not found")
    events = await asyncio.to_thread(
        store.list_events,
        book_id,
        after_revision=max(0, after_revision),
    )
    return {
        "book_id": book_id,
        "events": [event.model_dump(mode="json") for event in events],
    }


@router.get("/progress/{book_id}/sessions")
async def get_progress_sessions(book_id: str):
    """Expose the explicit conversation associations for this path."""
    _validate_book_id(book_id)
    store = LearningStore()
    if not await asyncio.to_thread(store.exists, book_id):
        raise HTTPException(status_code=404, detail="Progress not found")
    session_ids = await asyncio.to_thread(store.list_session_ids, book_id)
    return {"book_id": book_id, "session_ids": session_ids}


@router.post("/progress/{book_id}/init-modules")
async def init_modules(book_id: str, body: InitModulesRequest):
    _validate_book_id(book_id)
    modules = _parse_modules(_module_payloads(body.modules))
    _validate_runnable_modules(modules)
    await OutlineClassifier().fill(modules)
    async with _exclusive_path_mutation(book_id):
        service = get_learning_service()
        progress = await asyncio.to_thread(service.replace_modules_for_path, book_id, modules)
    return {
        "status": "ok",
        "module_count": len(modules),
        "path_revision": progress.version,
    }


@router.post("/progress/{book_id}/import-from-book")
async def import_from_book(book_id: str, body: ImportFromBookRequest):
    _validate_book_id(book_id)
    modules = []
    for i, ch in enumerate(body.chapters):
        kps = [
            KnowledgePoint(
                id=f"{book_id}_ch{i}_kp{j}",
                name=kp_name,
                type=KnowledgeType("concept"),
                module_id=f"{book_id}_ch{i}",
            )
            for j, kp_name in enumerate(ch.knowledge_points)
        ]
        modules.append(
            LearningModule(
                id=f"{book_id}_ch{i}",
                name=ch.title or f"Chapter {i + 1}",
                order=i,
                pass_threshold=0.7,
                knowledge_points=kps,
            )
        )
    _validate_runnable_modules(modules)
    await OutlineClassifier().fill(modules)
    async with _exclusive_path_mutation(book_id):
        service = get_learning_service()
        progress = await asyncio.to_thread(service.replace_modules_for_path, book_id, modules)
    return {
        "status": "ok",
        "module_count": len(modules),
        "path_revision": progress.version,
    }


@router.patch("/progress/{book_id}")
async def rename_progress(book_id: str, body: RenamePathRequest):
    """Rename a path — the only edit that is the learner's rather than the tutor's.

    Guarded like every other path mutation so a rename cannot interleave with a
    tutoring turn's own commit, and emitted as an event so the activity feed
    records who called it what.
    """
    _validate_book_id(book_id)
    store = LearningStore()
    if not await asyncio.to_thread(store.exists, book_id):
        raise HTTPException(status_code=404, detail="Progress not found")
    async with _exclusive_path_mutation(book_id):
        progress = await asyncio.to_thread(LearningService(store).rename_path, book_id, body.name)
    return {
        "status": "ok",
        "name": learning_policy.path_display_name(progress),
        "path_revision": progress.version,
    }


@router.delete("/progress/{book_id}")
async def delete_progress(book_id: str):
    _validate_book_id(book_id)
    store = LearningStore()
    if not await asyncio.to_thread(store.exists, book_id):
        raise HTTPException(status_code=404, detail="Progress not found")
    from deeptutor.learning.course_store import CourseStore

    course = await asyncio.to_thread(CourseStore(store).course_for_path, book_id)
    if course is not None:
        # A course owns exactly one default path for its whole life.
        raise HTTPException(
            status_code=409,
            detail={
                "code": "course_path_protected",
                "message": "This path belongs to a course and cannot be deleted.",
                "course_id": course.course_id,
            },
        )
    async with _exclusive_path_mutation(book_id):
        await asyncio.to_thread(store.delete, book_id)
    return {"status": "ok"}


@router.post("/progress/{book_id}/skip-question")
async def skip_pending_question(book_id: str):
    """Drop an outstanding question the learner can no longer answer.

    The narrow escape hatch for a path stalled on ``answer_pending``; unlike
    ``redo`` it keeps every mastery level and review the learner has earned.
    """
    _validate_book_id(book_id)
    store = LearningStore()
    if not await asyncio.to_thread(store.exists, book_id):
        raise HTTPException(status_code=404, detail="Progress not found")
    async with _exclusive_path_mutation(book_id):
        progress, skipped = await asyncio.to_thread(
            LearningService(store).skip_active_question, book_id
        )
    return {"status": "ok", "skipped": skipped, "path_revision": progress.version}


@router.post("/progress/{book_id}/redo")
async def redo_progress(book_id: str):
    _validate_book_id(book_id)
    store = LearningStore()
    if not await asyncio.to_thread(store.exists, book_id):
        raise HTTPException(status_code=404, detail="Progress not found")
    async with _exclusive_path_mutation(book_id):
        progress = await asyncio.to_thread(LearningService(store).reset_path, book_id)
    return {"status": "ok", "path_revision": progress.version}
