"""Academic turn declarations; tutoring-history policy stays in the mastery ACL."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import TypedDict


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

    ``content`` is the learner's message; it only feeds the post-turn
    course-shift check started with the opening events.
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
class TopicManifest:
    """Rendered material manifest and read_source index; no action-policy facts."""

    manifest: str
    source_index: Mapping[str, str]
