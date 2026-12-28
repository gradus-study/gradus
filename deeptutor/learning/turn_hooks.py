"""Academic turn declarations; tutoring-history policy stays in the mastery ACL."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Required, TypedDict

from deeptutor.core.stream import StreamEvent
from deeptutor.services.session.ports import JsonValue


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
