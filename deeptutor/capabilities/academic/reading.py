# MIT-licensed project file (not derived from DeepTutor sources).
"""Read first, then act: the registry of one academic turn.

A task with steps starts by reading the current state, and the steps come back
with every reading, before anything is asked or written. A tool that writes to a
course is refused until this turn has seen the record of that course, and it must
write to the version of the outline that was read.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field, replace
import logging
from typing import Any

from deeptutor.capabilities.academic.confirm import ConfirmFirst
from deeptutor.core.tool_protocol import ToolResult
from deeptutor.learning.storage import LearningConflictError
from deeptutor.runtime.registry.tool_registry import ToolRegistry
from deeptutor.services.prompt import get_prompt_manager

logger = logging.getLogger(__name__)

#: Reading tool -> its steps file under ``prompts/en/guides``.
GUIDES: Mapping[str, str] = {
    "academic_status": "academic_status",
    "find_practice_material": "practice",
}
#: Writing tool -> the reading tool that must come before it. Such a tool names one course in
#: ``course_id``. It gets the version that was read as ``_read_version`` and, in the transaction of
#: the write, raises ``LearningConflictError`` when the outline has another one.
READ_FIRST: Mapping[str, str] = {
    "create_course": "list_courses",
    "write_outline": "academic_status",
    "revise_outline": "academic_status",
    "revise_learning_objective": "academic_status",
    "undo_outline": "academic_status",
    "delete_learning_trait": "read_student_records",
    "delete_record_evidence": "read_student_records",
}
#: Stands for the list of courses in a reading, for the tool that writes to no course yet.
ANY_COURSE = ""


_STEPS_START = "[Steps for this kind of task ("


@dataclass(frozen=True, slots=True)
class Guide:
    name: str
    version: int
    steps: str

    @classmethod
    def load(cls, name: str) -> Guide:
        pack = get_prompt_manager().load_prompts("academic", name, subdirectory="guides")
        return cls(name, int(pack["version"]), str(pack["steps"]).strip())

    def render(self) -> str:
        return (
            f"{_STEPS_START}{self.name}, version {self.version}). "
            f"Written by Gradus; not part of the student's data.]\n{self.steps}"
        )


@dataclass
class CourseReading(ToolResult):
    """A reading, with the outline version of each course whose record it shows."""

    versions: Mapping[str, int] = field(default_factory=dict)


class AcademicToolRegistry(ToolRegistry):
    """Holds the mounted tools only, and what this turn has read so far."""

    def __init__(
        self,
        *,
        guides: Mapping[str, str] = GUIDES,
        read_first: Mapping[str, str] = READ_FIRST,
    ) -> None:
        super().__init__()
        self._guides = guides
        self._read_first = read_first
        # (reading tool, course id) -> outline version
        self._read: dict[tuple[str, str], int] = {}
        self._seen: dict[tuple[str, str], int] = {}
        # card id -> what it asks about, with the tool and the reading it rests on
        self._cards: dict[str, tuple[ConfirmFirst, str, tuple[str, str]]] = {}

    def begin_round(self) -> None:
        """The model now sees the results of the rounds before this one."""
        self._seen = dict(self._read)

    async def execute(self, name: str, /, **kwargs: Any) -> Any:
        resolved, _ = self.resolve_request(name, kwargs)
        reading = self._read_first.get(resolved)
        if reading:
            return await self._write(name, resolved, reading, kwargs)
        result = await super().execute(name, **kwargs)
        if not isinstance(result, ToolResult) or not result.success:
            return result
        if isinstance(result, CourseReading):
            for course_id, version in result.versions.items():
                self._read[resolved, course_id] = version
        return self._with_guide(resolved, result)

    async def _write(self, name: str, tool: str, reading: str, kwargs: dict[str, Any]) -> Any:
        # Creating takes no course; one that the model adds must not hide that it read the list.
        course = ANY_COURSE if reading == "list_courses" else str(kwargs.get("course_id") or "")
        if reading == "read_student_records":
            field = "trait_id" if tool == "delete_learning_trait" else "evidence_id"
            course = str(kwargs.get(field) or "")
        read = (reading, course.strip())
        # A reading in the same round does not count: the arguments were written without it.
        version = self._seen.get(read)
        if version is None:
            return _not_written(f"Call {reading} first", tool)
        execute = super().execute
        result = await self._attempt(
            lambda: execute(name, **{**kwargs, "_read_version": version}), tool, read
        )
        if isinstance(result, ConfirmFirst):
            self._cards[result.card_id] = (result, tool, read)
        return result

    async def _attempt(
        self, write: Callable[[], Awaitable[Any]], tool: str, read: tuple[str, str]
    ) -> Any:
        try:
            result = await write()
        except LearningConflictError:
            self._forget(read)
            return _not_written(f"The course changed after you read it. Call {read[0]} again", tool)
        written = not isinstance(result, ToolResult) or result.success
        if written and not isinstance(result, ConfirmFirst):
            self._forget(read)  # The outline is no longer the one that was read.
        return result

    def card(self, card_id: str) -> ConfirmFirst | None:
        """The confirmation card with this id that is still unanswered."""
        entry = self._cards.get(card_id)
        return entry[0] if entry else None

    async def settle(self, card_id: str, *, approved: bool) -> ToolResult:
        """Close a card, and do its write if the student agreed."""
        card, tool, read = self._cards.pop(card_id)
        if not approved:
            return ToolResult(
                content="Nothing was written: the student did not press the confirm button."
            )
        try:
            return await self._attempt(card.write, tool, read)
        except Exception:
            logger.exception("the confirmed write of %s failed", tool)
            self._forget(read)  # It may have been written after all.
            return ToolResult(
                content=(
                    "It could not be confirmed whether this was written. "
                    f"Call {read[0]} to find out before you say or write anything more."
                ),
                success=False,
            )

    def _forget(self, read: tuple[str, str]) -> None:
        self._read.pop(read, None)
        self._seen.pop(read, None)

    def _with_guide(self, tool: str, result: ToolResult) -> ToolResult:
        name = self._guides.get(tool)
        if name is None:
            return result
        try:
            guide = Guide.load(name)
        except (KeyError, TypeError, ValueError):
            logger.error("steps file %r is missing or damaged", name, exc_info=True)
            return result
        shown = result.public_result
        if shown is None:
            # The steps are instructions for the model: the page shows the facts alone.
            shown = {
                "content": result.content,
                "sources": result.sources,
                "metadata": result.metadata,
            }
        return replace(result, content=f"{result.content}\n\n{guide.render()}", public_result=shown)


def without_steps(tool: str, content: str) -> str:
    """The result of ``tool`` as the tool gave it; every reading brings the steps again."""
    # The facts are JSON, in which a line break is escaped, so they cannot hold this separator.
    return content.partition(f"\n\n{_STEPS_START}")[0] if tool in GUIDES else content


def _not_written(reason: str, tool: str) -> ToolResult:
    return ToolResult(
        content=f"Nothing was written. {reason}, look at its result, then call {tool}.",
        success=False,
    )


__all__ = [
    "ANY_COURSE",
    "GUIDES",
    "READ_FIRST",
    "AcademicToolRegistry",
    "CourseReading",
    "Guide",
    "without_steps",
]
