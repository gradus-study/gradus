"""tm-service ``practice_request`` events and the question-card plumbing.

tm-service decides *when* to practise and sends what to practise. It never
sends an answer. DeepTutor poses the card from the course's own book exercises:
the picker chooses one unit of the registered sources'
chapter trees with a single JEV call and picks a problem from that unit's
cached exercise list; the answer stays server-side. A request with
no course knowledge base, or with nothing the picker can serve, is answered
with a notice, no card and no state change. The card infrastructure
(``bind_questions``, registration, the ordinary ``mastery_question`` card) is
shared. Grading and write-back stay on DeepTutor's existing card-answer path,
so mastery has one owner.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Mapping, Sequence
import logging
from typing import Any, ClassVar, Literal

from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt, StrictStr, ValidationError
from typing_extensions import Annotated

from deeptutor.core.stream import StreamEvent, StreamEventType

from .errors import TmServiceError

logger = logging.getLogger(__name__)


class PracticeSourceRef(BaseModel):
    """Where this turn's retrieval evidence came from; a location, never content."""

    model_config = ConfigDict(extra="forbid")

    document_key: StrictStr = Field(min_length=1, max_length=300)
    page: StrictInt | Annotated[StrictStr, Field(max_length=64)] | None = None
    chunk: StrictStr | None = Field(default=None, max_length=300)


class PracticeSourcePolicy(BaseModel):
    model_config = ConfigDict(extra="forbid")

    allow_exam_questions: StrictBool = False


class PracticeRequest(BaseModel):
    """The validated payload of one ``practice_request`` event."""

    model_config = ConfigDict(extra="forbid")

    #: Answer-bearing keys are a protocol error anywhere in the payload: the
    #: answer key is DeepTutor's to write and must never cross the wire.
    ANSWER_KEYS: ClassVar[frozenset[str]] = frozenset(
        {"expected_answer", "answer", "answers", "accepted_answers", "explanation", "correct"}
    )

    #: The payload is at most three levels deep (source_refs -> ref -> field).
    MAX_DEPTH: ClassVar[int] = 6

    knowledge_point: StrictStr = Field(min_length=1, max_length=200)
    knowledge_point_id: StrictStr = Field(default="", max_length=200)
    question_type: Literal["choice", "short", "group"]
    difficulty: Literal["", "easy", "medium", "hard"] = ""
    requirements: StrictStr = Field(min_length=1, max_length=4000)
    source_refs: list[PracticeSourceRef] = Field(default_factory=list, max_length=8)
    source_policy: PracticeSourcePolicy
    practice_only: StrictBool = False

    @classmethod
    def parse(cls, data: Any, *, partial_response: bool) -> PracticeRequest:
        """Validate one event's data, mapping every violation to a protocol error."""
        if not isinstance(data, Mapping):
            raise cls._protocol("practice_request data must be an object", partial_response)
        if cls._too_deep(data, cls.MAX_DEPTH):
            raise cls._protocol("practice_request is nested too deeply", partial_response)
        if cls._carries_answer(data):
            raise cls._protocol(
                "practice_request must not carry an answer, key or explanation", partial_response
            )
        try:
            request = cls.model_validate(dict(data))
        except ValidationError as exc:
            # Field names are server-controlled; report only how many failed.
            raise cls._protocol(
                f"practice_request has {len(exc.errors())} invalid field(s)", partial_response
            ) from None
        except RecursionError:
            raise cls._protocol("practice_request is nested too deeply", partial_response) from None
        if not request.knowledge_point.strip() or not request.requirements.strip():
            raise cls._protocol(
                "practice_request needs a knowledge_point and requirements", partial_response
            )
        return request

    @classmethod
    def _too_deep(cls, value: Any, budget: int) -> bool:
        """Iterative depth check, so a hostile payload cannot overflow the stack."""
        stack = [(value, 0)]
        while stack:
            item, depth = stack.pop()
            if depth > budget:
                return True
            if isinstance(item, Mapping):
                stack.extend((child, depth + 1) for child in item.values())
            elif isinstance(item, (list, tuple)):
                stack.extend((child, depth + 1) for child in item)
        return False

    @classmethod
    def _carries_answer(cls, value: Any) -> bool:
        if isinstance(value, Mapping):
            for key, item in value.items():
                name = str(key).strip().lower()
                if name in cls.ANSWER_KEYS or name.startswith("correct_"):
                    return True
                if cls._carries_answer(item):
                    return True
        elif isinstance(value, (list, tuple)):
            return any(cls._carries_answer(item) for item in value)
        return False

    @staticmethod
    def _protocol(detail: str, partial_response: bool) -> TmServiceError:
        return TmServiceError(
            "tm_service_protocol", detail, retryable=False, partial_response=partial_response
        )


class PracticeUnavailable(RuntimeError):
    """A valid request that could not become a card; the turn itself still stands."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


class PracticeCardPoser:
    """Pose the card one ``practice_request`` asks for from the course's book exercises, or say why none was posed."""

    #: A valid request the book-exercise picker could not serve this turn (no self-contained exercise, no KB).
    UNAVAILABLE = "practice_unavailable"
    #: The course has no enabled, registered question source: the student is told nothing is configured.
    NO_SOURCES = "practice_no_sources"
    #: Every exercise of the chosen chapter was already met and no answer-free retry remains.
    CHAPTER_EXHAUSTED = "practice_chapter_exhausted"
    #: A protocol-valid request that cannot be served because the target does not
    #: resolve still means "no card"; the learner gets the same notice, and the
    #: distinct reason code stays in the event metadata and the log.
    NOTICE_REASONS = frozenset(
        {
            "practice_bank_empty",
            "practice_unavailable",
            "practice_no_sources",
            "practice_chapter_exhausted",
            "practice_needs_mastery_path",
            "practice_unavailable_unbound",
            "practice_path_missing",
            "practice_unknown_knowledge_point",
        }
    )
    BANK_EMPTY_MESSAGES = {
        "zh": "本节暂无题库题目",
        "en": "No question-bank items are available for this section yet.",
    }
    UNAVAILABLE_MESSAGES = {
        "zh": "本节暂时找不到合适的课本习题",
        "en": "No suitable book exercise is available for this section yet.",
    }
    NO_SOURCES_MESSAGES = {
        "zh": "本节暂无配置好的练习题",
        "en": "No practice exercises have been set up for this section yet.",
    }
    CHAPTER_EXHAUSTED_MESSAGES = {
        "zh": "本节的题都做过了",
        "en": "You have already done every exercise in this section.",
    }
    #: Practice opens only once the conversation belongs to a course.
    UNBOUND = "practice_unavailable_unbound"
    UNBOUND_MESSAGES = {
        "zh": "归入课程后即可练习",
        "en": "Practice is available once this conversation belongs to a course.",
    }

    def __init__(
        self,
        *,
        stream: Any,
        metadata: Mapping[str, Any],
        session_id: str,
        turn_id: str,
        service: Any = None,
        picker: Any = None,
        jev: Any = None,
        knowledge_bases: Sequence[str] = (),
        target_level_for: Callable[[Any], int] | None = None,
    ) -> None:
        self._stream = stream
        self._metadata = metadata
        self._session_id = session_id
        self._turn_id = turn_id
        self._service = service
        self._picker = picker
        self._jev = jev
        self._knowledge_bases = tuple(str(name) for name in knowledge_bases if str(name))
        self._target_level_for = target_level_for
        #: (service, progress) of the turn's path, set by ``_pose`` so the default target can read θ.
        self._theta_source: tuple[Any, Any] | None = None

    async def pose(self, request: PracticeRequest) -> dict[str, Any] | None:
        """Pose the card, or publish why it could not be posed and return ``None``."""
        try:
            card = await self._pose(request)
        except PracticeUnavailable as exc:
            await self._publish_unavailable(exc.reason)
            await self._record(request, unavailable_reason=exc.reason)
            return None
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - the teaching text already stands
            logger.warning("practice card failed (%s)", type(exc).__name__, exc_info=True)
            await self._publish_unavailable("practice_failed")
            await self._record(request, unavailable_reason="practice_failed")
            return None
        await self._record(request, question_id=str((card or {}).get("question_id") or ""))
        return card

    async def _record(
        self, request: PracticeRequest, *, question_id: str = "", unavailable_reason: str = ""
    ) -> None:
        """``practice_requested`` and, without a card, ``practice_unavailable``."""
        from deeptutor.learning.learning_data import DtLearningEvents

        course = self._metadata.get("course")
        await DtLearningEvents(
            session_id=self._session_id,
            turn_id=self._turn_id,
            course_block=course if isinstance(course, Mapping) else None,
            superseded_turn_id=str(self._metadata.get("superseded_turn_id") or ""),
            abandoned=self._metadata.get("tm_abandoned_refs"),
        ).practice(
            knowledge_point_id=request.knowledge_point_id,
            question_type=request.question_type,
            difficulty=request.difficulty,
            practice_only=request.practice_only,
            question_id=question_id,
            unavailable_reason=unavailable_reason,
        )

    async def _pose(self, request: PracticeRequest) -> dict[str, Any]:
        from deeptutor.learning.book_exercise import BookExercisePicker, BookExerciseUnavailable

        path_id = self._path_id()
        service = await self._learning_service()
        progress = await asyncio.to_thread(service.store.load, path_id)
        if progress is None:
            raise PracticeUnavailable("practice_path_missing")
        kp, module_id, _module_name = self._resolve_point(progress, request)
        self._theta_source = (service, progress)
        await self._add_course_sources(service, path_id, progress)
        picker = self._exercise_picker(path_id)
        if picker is None:
            # No course knowledge base (or no JEV client): nothing can be posed.
            raise PracticeUnavailable(self.UNAVAILABLE)
        try:
            pending = await picker.pose(
                request=request,
                knowledge_point=kp,
                module_id=module_id,
                goal=await self._goal(service, path_id, progress),
                chapter=str(self._metadata.get("chapter") or ""),
            )
        except BookExerciseUnavailable as exc:
            logger.info("book exercise not posed: %s", exc.reason)
            if exc.reason in BookExercisePicker.NOT_CONFIGURED:
                raise PracticeUnavailable(self.NO_SOURCES) from None
            if exc.reason == BookExercisePicker.CHAPTER_EXHAUSTED:
                raise PracticeUnavailable(self.CHAPTER_EXHAUSTED) from None
            raise PracticeUnavailable(self.UNAVAILABLE) from None
        return await self._present(service, progress, path_id, kp, pending)

    def _exercise_picker(self, path_id: str) -> Any:
        """The book-exercise picker, built on first use from the injected or production dependencies."""
        if self._picker is not None:
            return self._picker
        if not self._knowledge_bases:
            return None
        jev = self._jev
        model: str | None = None
        if jev is None:
            from deeptutor.learning import fill_blank_jev

            jev = fill_blank_jev.default_client()
            if jev is None:
                # JEV is not configured: nothing can choose the chapter, so nothing is posed.
                return None
            model = fill_blank_jev.model_name()
        from deeptutor.access.account import get_current_user
        from deeptutor.learning.book_exercise import BookExercisePicker, LearningDataExerciseHistory
        from deeptutor.learning.exercise_index import ExerciseIndexJobs, FulltextIndexBookText

        user_id = str(getattr(get_current_user(), "id", "") or "")
        self._picker = BookExercisePicker(
            jev=jev,
            knowledge_bases=self._knowledge_bases,
            fingerprints=FulltextIndexBookText(),
            exercise_history=LearningDataExerciseHistory(
                self._service.store,
                path_id=path_id,
                user_id=user_id,
            ),
            on_stale=ExerciseIndexJobs.process().schedule,
            target_level_for=self._target_level_for or self._elo_target_level,
            model=model,
        )
        return self._picker

    def _elo_target_level(self, knowledge_point: Any) -> int:
        """Level nearest θ - TARGET_OFFSET for the objective (Elo); 3 only while θ is unknown.

        θ comes from ``LearningService.current_theta``, which never seeds an untouched objective.
        """
        from deeptutor.learning.book_exercise import BookExerciseConfig
        from deeptutor.learning.elo import EloMastery

        default = BookExerciseConfig.DEFAULT_TARGET_LEVEL
        if self._theta_source is None:
            return default
        service, progress = self._theta_source
        kp_id = str(getattr(knowledge_point, "id", "") or "")
        theta = service.current_theta(progress, kp_id) if kp_id else None
        return default if theta is None else EloMastery().target_level(theta)

    async def _topic(self, service: Any, path_id: str, progress: Any) -> Any:
        try:
            return await asyncio.to_thread(service.store.get_topic, path_id, progress=progress)
        except Exception:  # noqa: BLE001 - a missing topic is not a missing exercise
            return None

    async def _goal(self, service: Any, path_id: str, progress: Any) -> str:
        """``mastery_topic_meta.goal``: the course goal JEV's difficulty anchors are relative to."""
        topic = await self._topic(service, path_id, progress)
        metadata = getattr(topic, "metadata", None)
        return str(getattr(metadata, "goal", "") or "")

    async def _add_course_sources(self, service: Any, path_id: str, progress: Any) -> None:
        """Add the course's own book sources to the knowledge bases the turn was granted.

        The turn context carries only the learner's selection; a course's reference books live on its topic
        sources: a ``knowledge_base`` source names the base, a ``file`` source names the base holding that one
        document in ``metadata.kb_name`` (the same rule the mastery loop uses to grant them).
        """
        if self._picker is not None:
            return
        topic = await self._topic(service, path_id, progress)
        names: list[str] = list(self._knowledge_bases)
        for source in getattr(topic, "sources", None) or []:
            kind = getattr(getattr(source, "kind", None), "value", getattr(source, "kind", ""))
            if kind == "knowledge_base":
                names.append(str(getattr(source, "source_id", "") or "").strip())
            elif kind == "file":
                names.append(str((getattr(source, "metadata", None) or {}).get("kb_name") or "").strip())
        self._knowledge_bases = tuple(dict.fromkeys(name for name in names if name))

    async def _present(
        self, service: Any, progress: Any, path_id: str, kp: Any, pending: Any
    ) -> dict[str, Any]:
        """Bind, register and publish an already-built ``pending`` question card.

        The one card and registration route, shared by every posed question
        (the book-exercise picker today).
        """
        from deeptutor.learning.lesson_evidence import LessonUnavailable
        from deeptutor.learning.policy import find_knowledge_point
        from deeptutor.learning.question_card import attempt_number, build_question_card
        from deeptutor.learning.semantic_assessment import AssessmentUnavailable, bind_questions
        from deeptutor.learning.service import MasteryInteractionError

        try:
            await bind_questions(service.store, progress, pending.questions or [pending])
            progress, interaction = await asyncio.to_thread(self._register, service, path_id, pending)
            try:
                await asyncio.to_thread(
                    service.mark_question_awaiting,
                    path_id,
                    interaction_id=interaction.interaction_id,
                    session_id=self._session_id,
                    turn_id=self._turn_id,
                )
            except Exception:
                # Never leave a registered question the learner cannot see.
                await asyncio.to_thread(service.abandon_active_question, path_id)
                raise
        except (ValueError, AssessmentUnavailable, LessonUnavailable, MasteryInteractionError) as exc:
            logger.warning("practice card not registered (%s)", type(exc).__name__)
            raise PracticeUnavailable("practice_contract_rejected") from None
        pending = interaction.question
        card = build_question_card(
            pending,
            objective_name=kp.name if not pending.questions else "",
            attempt=attempt_number(progress, pending.knowledge_point_id),
        )
        for leaf_card, leaf in zip(card.get("questions") or [], pending.questions, strict=False):
            objective, _, _ = find_knowledge_point(progress, leaf.knowledge_point_id)
            leaf_card["objective"]["name"] = objective.name if objective else ""
            leaf_card["attempt"] = attempt_number(progress, leaf.knowledge_point_id)
        await self._publish_card(pending, card, progress.version)
        return card

    def _path_id(self) -> str:
        path_id = str(self._metadata.get("mastery_path_id") or "").strip()
        if self._metadata.get("mastery_mode") is not True:
            raise PracticeUnavailable("practice_needs_mastery_path")
        if not path_id:
            raise PracticeUnavailable(self.UNBOUND)
        return path_id

    async def _learning_service(self) -> Any:
        if self._service is None:
            from deeptutor.learning.service import LearningService

            self._service = await asyncio.to_thread(LearningService)
        return self._service

    @staticmethod
    def _resolve_point(progress: Any, request: PracticeRequest) -> tuple[Any, str, str]:
        """The path objective the request names: by id first, else by exact name."""
        from deeptutor.learning.policy import find_knowledge_point

        wanted_id = request.knowledge_point_id.strip()
        if wanted_id:
            kp, module_id, module_name = find_knowledge_point(progress, wanted_id)
            if kp is None:
                raise PracticeUnavailable("practice_unknown_knowledge_point")
            return kp, module_id, module_name
        wanted = " ".join(request.knowledge_point.split()).casefold()
        matches = [
            (kp, module.id, module.name)
            for module in progress.modules
            for kp in module.knowledge_points
            if " ".join(kp.name.split()).casefold() == wanted
        ]
        if len(matches) != 1:
            raise PracticeUnavailable("practice_unknown_knowledge_point")
        return matches[0]

    def _register(self, service: Any, path_id: str, pending: Any) -> tuple[Any, Any]:
        """Register ``pending``, replacing an open question the learner left unanswered.

        A practice request is a new question by definition: re-presenting the
        old card (``retain``) would silently ignore what tm-service asked for.
        """
        from deeptutor.learning.models import InteractionStatus

        active = service.store.get_active_interaction(path_id)
        if active is not None and (
            active.status == InteractionStatus.ANSWERED or active.answers
        ):
            # The learner has committed an answer that is not graded yet;
            # replacing the card would throw it away.
            if not self._is_unscored_answer(active):
                raise PracticeUnavailable("practice_open_answer_pending")
            # A card built without a verified key can never be graded, so its committed answer is
            # already the end of the interaction. Close it instead of blocking every later pose.
            service.abandon_active_question(path_id)
            active = None
        progress, interaction, _created = service.register_question(
            path_id,
            pending,
            pending_action="replace" if active is not None else "retain",
            replace_question_id=active.interaction_id if active is not None else "",
            session_id=self._session_id,
            turn_id=self._turn_id,
        )
        return progress, interaction

    @staticmethod
    def _is_unscored_answer(interaction: Any) -> bool:
        """An answered card that is ungraded by construction, rather than awaiting a richer answer."""
        profile = getattr(interaction.question, "grading_profile", None) or {}
        result = interaction.result or {}
        return profile.get("gradable") is False and not result.get("final", False)

    async def _publish_card(self, pending: Any, card: dict[str, Any], revision: int) -> None:
        from deeptutor.core.trace import build_trace_metadata
        from deeptutor.learning.pending import public_pending_question
        from deeptutor.learning.question_card import QUESTION_CARD_KEY

        call_id = f"mastery-practice-{self._turn_id}-{pending.question_id}"
        trace = build_trace_metadata(
            call_id=call_id,
            phase="practice",
            label="Mastery Practice",
            call_kind="tool_call",
            trace_id=call_id,
            tool="mastery_quiz",
        )
        quiz = {
            "status": "registered",
            "path_revision": revision,
            "knowledge_point_id": pending.knowledge_point_id,
            "question_id": pending.question_id,
            "pending_question": public_pending_question(pending).to_dict(),
        }
        await self._stream.emit(
            StreamEvent(
                type=StreamEventType.TOOL_RESULT,
                source="tm_mastery",
                stage="responding",
                content="The practice question is on the learner's answer card.",
                metadata={
                    **trace,
                    "trace_kind": "tool_result",
                    "tool": "mastery_quiz",
                    "tool_metadata": {"mastery_quiz": quiz, QUESTION_CARD_KEY: card},
                },
            )
        )
        await self._stream.emit(
            StreamEvent(
                type=StreamEventType.PROGRESS,
                source="tm_mastery",
                stage="responding",
                content="",
                metadata={**trace, "trace_kind": "call_status", "call_state": "complete"},
            )
        )

    def _message_language(self) -> str:
        language = str(self._metadata.get("language") or "").strip().lower()
        return "zh" if language.startswith("zh") else "en"

    async def _publish_unavailable(self, reason: str) -> None:
        logger.warning("tm-service practice_request not posed: %s", reason)
        if reason in self.NOTICE_REASONS:
            # PROGRESS is a trace/status event the learner does not read; the
            # notice is answer text, so it travels as CONTENT after the teaching text.
            if reason == self.UNBOUND:
                messages = self.UNBOUND_MESSAGES
            elif reason == self.UNAVAILABLE:
                messages = self.UNAVAILABLE_MESSAGES
            elif reason == self.NO_SOURCES:
                messages = self.NO_SOURCES_MESSAGES
            elif reason == self.CHAPTER_EXHAUSTED:
                messages = self.CHAPTER_EXHAUSTED_MESSAGES
            else:
                messages = self.BANK_EMPTY_MESSAGES
            await self._stream.emit(
                StreamEvent(
                    type=StreamEventType.CONTENT,
                    source="tm_mastery",
                    stage="responding",
                    content="\n\n" + messages[self._message_language()],
                    metadata={"tm_event": "practice_unavailable", "reason": reason},
                )
            )
            return
        await self._stream.emit(
            StreamEvent(
                type=StreamEventType.PROGRESS,
                source="tm_mastery",
                stage="responding",
                content="The practice card could not be prepared this turn.",
                metadata={"tm_event": "practice_unavailable", "reason": reason},
            )
        )


__all__ = [
    "PracticeCardPoser",
    "PracticeRequest",
    "PracticeSourcePolicy",
    "PracticeSourceRef",
    "PracticeUnavailable",
]
