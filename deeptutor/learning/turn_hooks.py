"""Academic turn declarations; tutoring-history policy stays in the mastery ACL."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Protocol, Required, TypedDict

from deeptutor.core.stream import StreamEvent
from deeptutor.services.session.events import AbandonedTurnRefs, TurnVoided
from deeptutor.services.session.ports import JsonValue, MessageId


class CourseBlock(TypedDict):
    """Existing CourseWireBlock values; no course storage object crosses the port."""

    schema: str
    status: str
    binding_id: str
    course_id: str
    path_id: str
    canonical_name: str
    discipline: str
    discipline_sub: str
    aliases: list[str]
    books: list[str]
    path_status: str
    kind: str
    binding_source: str
    confirmed: bool


@dataclass(frozen=True, slots=True)
class CourseContextRequest:
    """Read-only course inputs for one learning-mode turn after the first.

    ``content`` is the learner's message, empty for a card answer or skip; it
    only feeds the post-turn course-shift check started with the opening events.
    """

    session_id: str
    mode: str
    path_hint: str = ""
    remembered_path_id: str = ""
    content: str = ""


@dataclass(frozen=True, slots=True)
class CourseMatchRequest:
    """First-turn matching inputs and session-owned turn identity."""

    session_id: str
    turn_id: str
    content: str
    language: str = ""
    path_hint: str = ""
    explicit_path_id: str = ""
    requested_mode: str = ""


@dataclass(frozen=True, slots=True)
class CourseContext:
    """Course facts forwarded unchanged into this turn's execution."""

    course_block: CourseBlock
    path_id: str
    mode: str
    first_turn: bool


@dataclass(frozen=True, slots=True)
class CardAnswer:
    """Existing single/group card submission; None answers selects single text."""

    question_id: str
    text: str = ""
    answers: Mapping[str, str] | None = None


@dataclass(frozen=True, slots=True)
class CardSkip:
    """The explicit question the learner declined."""

    question_id: str


class CardGrade(TypedDict, total=False):
    """Existing mastery_grade metadata, including single and group variants."""

    question_id: Required[str]
    is_correct: bool
    final: bool
    replayed: bool
    question_type: str
    complete: bool
    remaining_question_ids: list[str]
    path_revision: int
    knowledge_point_id: str
    mastery: float
    threshold: float
    gate: str
    mastered: bool
    result: Mapping[str, JsonValue]
    next: Mapping[str, JsonValue]
    instruction: str


class CardSkipResult(TypedDict):
    """Existing mastery_skip_question metadata passed unchanged to the tutor seed."""

    status: str
    skipped: bool
    path_revision: int
    question_id: str
    next: Mapping[str, JsonValue]
    instruction: str


@dataclass(frozen=True, slots=True)
class CardTurnOutcome:
    """Ordered trace events plus structured seeds; never reconstruct seeds from events."""

    events: tuple[StreamEvent, ...]
    grade: CardGrade | None
    skip: CardSkipResult | None


@dataclass(frozen=True, slots=True)
class TopicManifest:
    """Rendered material manifest and read_source index; no action-policy facts."""

    manifest: str
    source_index: Mapping[str, str]


class TurnRuntimeControl(Protocol):
    """Coordinator-owned liveness/cancellation; never infer death from a local task map."""

    async def awaiting_user_reply(self, turn_id: str) -> bool:
        """Return coordinated waiting state, not local Python task presence."""
        ...

    async def cancel_turn_and_wait(self, turn_id: str) -> bool:
        """Wait until the prior writer stops; False means it could not be stopped."""
        ...


class AcademicTurnHooks(Protocol):
    """Academic application operations bound to one explicit user/workspace.

    Composition injects scoped reads, runtime control and event registry.
    LearningApplication alone owns academic writes; no SQL, execution mixin or
    tutoring-history builder crosses this interface. All event handlers use
    explicit scope even in workers; never instantiate an ambient default store.
    """

    async def course_context(self, request: CourseContextRequest) -> CourseContext:
        """Read the current binding and mode without writing academic state.

        A native mastery-path mismatch raises instead of rebinding silently.
        """
        ...

    async def match_course(self, request: CourseMatchRequest) -> CourseContext:
        """Bind or attach candidate cards on the first learning-mode turn only.

        Writes the first turn's academic record with the binding. A repeat for
        the same turn, or a call on an already bound session, writes nothing.
        """
        ...

    def void_turn(self, voided: TurnVoided) -> None:
        """Void turn facts and unanswered cards atomically; repeats write nothing.

        Reject foreign scope before storage access. Preserve graded answers,
        mastery and course bindings. The session acknowledges after return.
        """
        ...

    async def record_answer(
        self, *, path_id: str, session_id: str, turn_id: str, answer: CardAnswer
    ) -> None:
        """Record before first context build; duplicate answers do not re-score.

        A stale card or storage failure is logged and does not fail the turn.
        """
        ...

    async def grade_or_skip(
        self,
        *,
        path_id: str,
        session_id: str,
        turn_id: str,
        answer: CardAnswer | None,
        skip: CardSkip | None,
        course_block: CourseBlock | None,
        superseded_turn_id: str = "",
        abandoned_refs: AbandonedTurnRefs | None = None,
    ) -> CardTurnOutcome:
        """Grade then skip before model output, returning traces AND structured seeds.

        Executor directly seeds mastery_card_grade/mastery_card_skip from the
        named results. The session supplies superseded_turn_id/abandoned_refs to
        DT event writers and ingest unchanged; no runtime payload is inspected.
        Grade commits before derived learning events; model/JEV calls stay out
        of academic writes. Existing stale/ungradable best effort remains; replay
        returns the committed attempt without changing mastery twice.
        """
        ...

    async def opening_events(self, context: CourseContext) -> tuple[StreamEvent, ...]:
        """Start the context's tasks once, then return its events for before content."""
        ...

    async def closing_events(self, turn_id: str) -> tuple[StreamEvent, ...]:
        """Return proposals after content/before done with existing best effort."""
        ...

    async def finish(
        self, turn_id: str, *, status: str = "", message_id: MessageId | None = None
    ) -> None:
        """Close after the session turn lease is released; failure/cancellation revokes derived facts.

        Same terminal outcome is idempotent; scored answers are retained.
        """
        ...

    async def turn_for_message(self, session_id: str, message_id: MessageId) -> str | None:
        """Resolve legacy regeneration references from scoped academic records."""
        ...

    async def topic_manifest(self, path_id: str) -> TopicManifest:
        """Read only material manifest/index for read_source; no action context."""
        ...

    async def topic_action_context(self, path_id: str, *, materials: TopicManifest) -> str:
        """Read bounded goal/stage/module/objective facts for standalone actions.

        Render using the supplied manifest/index, matching _mastery_action_context.
        Never return repositories or merge this output with the material index.
        """
        ...
