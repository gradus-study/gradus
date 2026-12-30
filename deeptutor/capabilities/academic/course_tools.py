# MIT-licensed project file (not derived from DeepTutor sources).
"""Creating a course and writing its first outline, each confirmed by the student on a card."""

from __future__ import annotations

import asyncio
from collections.abc import Sequence
import json
from typing import TYPE_CHECKING, Any

from deeptutor.capabilities.academic.confirm import ConfirmFirst
from deeptutor.capabilities.academic.records import CourseRecords
from deeptutor.core.tool_protocol import BaseTool, ToolDefinition, ToolParameter, ToolResult
from deeptutor.learning.course_models import (
    CourseError,
    CourseExistsError,
    CourseNameKey,
    CourseVocabulary,
    CourseWireBlock,
    InvalidCourseInputError,
)
from deeptutor.learning.models import KnowledgeType
from deeptutor.learning.objective_relations import ObjectiveRelationError
from deeptutor.learning.outline_graph import OutlineFields
from deeptutor.services.i18n import t

if TYPE_CHECKING:
    from deeptutor.learning.course_models import Course
    from deeptutor.learning.models import LearningModule

CREATE_COURSE = "create_course"
WRITE_OUTLINE = "write_outline"
#: Tools whose write waits for the student's click.
CONFIRMED_TOOLS = frozenset({CREATE_COURSE, WRITE_OUTLINE})
MAX_NAME_CHARS = 80
#: Sections of one outline; the course page and restoring a version have the same limit.
MAX_SECTIONS = 20


def _refused(reason: str) -> ToolResult:
    return ToolResult(content=f"Nothing was written. {reason}", success=False)


def _exists(course: dict[str, Any]) -> ToolResult:
    known = {key: course[key] for key in ("course_id", "canonical_name", "status")}
    return _refused(f"The student already has this course: {json.dumps(known, ensure_ascii=False)}")


class CreateCourseTool(BaseTool):
    def get_definition(self) -> ToolDefinition:
        return ToolDefinition(
            name=CREATE_COURSE,
            description=(
                "Create a course for a subject the student wants to work through. Call list_courses "
                "first; a course they already have is not created again. This shows the student a "
                "confirmation card, and the course is created only if they agree. The new course "
                "has no outline: read it with academic_status, giving its course_id, then use "
                "write_outline."
            ),
            parameters=[
                ToolParameter(
                    name="name",
                    type="string",
                    description=(
                        "The name of the course, as the student or their school calls it, without "
                        f"dates or plans. At most {MAX_NAME_CHARS} characters."
                    ),
                ),
                ToolParameter(
                    name="discipline",
                    type="string",
                    enum=list(CourseVocabulary.DISCIPLINES),
                    description="The discipline the course belongs to.",
                ),
                ToolParameter(
                    name="discipline_sub",
                    type="string",
                    required=False,
                    enum=list(CourseVocabulary.MEDICAL_SUBTYPES),
                    description="Only for a medical course.",
                ),
            ],
        )

    async def execute(self, **kwargs: Any) -> ToolResult:
        name = str(kwargs.get("name") or "").strip()
        session_id = str(kwargs.get("_session_id") or "")
        language = str(kwargs.get("_language") or "")
        try:
            discipline = CourseVocabulary.require_discipline(kwargs.get("discipline"))
            subtype = CourseVocabulary.require_subtype(discipline, kwargs.get("discipline_sub"))
            CourseNameKey.require(name, field="name")
            if len(name) > MAX_NAME_CHARS:
                raise InvalidCourseInputError(f"name is longer than {MAX_NAME_CHARS} characters")
        except InvalidCourseInputError as exc:
            return _refused(exc.message)
        known, current = await asyncio.to_thread(self._look, name, discipline, session_id)
        if known is not None:
            return _exists(known.model_dump())

        async def write() -> ToolResult:
            return await self._create(name, discipline, subtype, session_id)

        place = (
            t("academic.course_elsewhere", language=language, name=current)
            if current
            else t("academic.course_here", language=language)
        )
        subject = t(f"academic.discipline.{discipline}", language=language)
        asked = t("academic.course_ask", language=language, name=name, discipline=subject)
        return ConfirmFirst.ask(
            f"{asked}\n{place}",
            header=t("academic.course_header", language=language),
            yes=t("academic.course_yes", language=language),
            no=t("academic.course_no", language=language),
            write=write,
        )

    @staticmethod
    def _look(name: str, discipline: str, session_id: str) -> tuple[Course | None, str]:
        """The course that has this name, and the name of this conversation's course."""
        records = CourseRecords()
        current = records.course(records.current_course_id(session_id, ""))
        return records.named(name, discipline), current.canonical_name if current else ""

    @staticmethod
    async def _create(name: str, discipline: str, subtype: str, session_id: str) -> ToolResult:
        from deeptutor.learning.course_binding import CourseBindingService

        try:
            course, binding = await CourseBindingService().create_in_turn(
                session_id=session_id, name=name, discipline=discipline, discipline_sub=subtype
            )
        except CourseExistsError as exc:
            return _exists(exc.extra["existing"])
        except CourseError as exc:
            return _refused(exc.message)
        facts = {
            "course_id": course.course_id,
            "name": course.canonical_name,
            "outline": "none",
            "this_conversation_belongs_to_it": binding is not None,
        }
        block = CourseWireBlock.build("bound", binding=binding, course=course)
        return ToolResult(
            content=f"Written: the course was created. {json.dumps(facts, ensure_ascii=False)}",
            metadata={"course": block} if binding is not None else {},
        )


class WriteOutlineTool(BaseTool):
    def get_definition(self) -> ToolDefinition:
        from deeptutor.learning.objective_conditions import ObjectiveConditions

        text = {"type": "string"}
        fields = OutlineFields.tool_properties()
        fields["kind"]["description"] = (
            "The point's role: map (overview), concept (idea), theorem (proved result), model "
            "(representation), program (computation technique), region (domain or geometric "
            "area), mechanism (process), ebm (evidence-based medicine topic)."
        )
        fields["weight"]["description"] = (
            "light for a notation-like point, heavy for a major one, otherwise normal."
        )
        point = {
            "type": "object",
            "properties": {
                "name": {"type": "string", "description": "One idea; never two joined by 'and'."},
                "learning_objective": {
                    "type": "string",
                    "description": (
                        "What the student can do once the point is learnt: one sentence that "
                        "starts with an observable verb and can be checked."
                    ),
                },
                "client_ref": {
                    "type": "string",
                    "description": "A short label of your own, so that later points can name it.",
                },
                "prerequisite_refs": {
                    "type": "array",
                    "items": text,
                    "description": "client_ref of each point this one directly builds on.",
                },
                "type": {
                    "type": "string",
                    "enum": sorted(kind.value for kind in KnowledgeType),
                    "description": (
                        "memory: facts; procedure: step-by-step skills; concept: ideas to "
                        "understand; design: open-ended judgement."
                    ),
                },
                **fields,
            },
            "required": ["name", "learning_objective", "type", "kind", "weight"],
        }
        if ObjectiveConditions.enabled():
            point["properties"].pop("learning_objective")
            point["required"].remove("learning_objective")
        return ToolDefinition(
            name=WRITE_OUTLINE,
            description=(
                "Write the first outline of a course that has none: its knowledge points in the "
                "order they are learnt. Read the course with academic_status first. This shows the "
                "student the outline on a confirmation card, and it is saved only if they agree; "
                "do not repeat it in your reply. Each point is one idea that a single explanation "
                "can cover. An outline has no dates or durations. An outline that exists cannot "
                "be changed here yet: the student edits it on the course page."
            ),
            parameters=[
                ToolParameter(
                    name="course_id", type="string", description="The course, by its id."
                ),
                ToolParameter(
                    name="sections",
                    type="array",
                    description=(
                        f"The points in groups, at most {MAX_SECTIONS} groups of up to 7 points, "
                        "in learning order."
                    ),
                    items={
                        "type": "object",
                        "properties": {
                            "name": text,
                            "objective": {
                                "type": "string",
                                "description": "What the student can do after this group.",
                            },
                            "knowledge_points": {"type": "array", "items": point},
                        },
                        "required": ["name", "objective", "knowledge_points"],
                    },
                ),
            ],
        )

    async def execute(self, **kwargs: Any) -> ToolResult:
        course_id = str(kwargs.get("course_id") or "").strip()
        sections = kwargs.get("sections")
        if not isinstance(sections, list) or not sections:
            return _refused("sections must list at least one group with a knowledge point.")
        if len(sections) > MAX_SECTIONS:
            return _refused(f"An outline has at most {MAX_SECTIONS} groups; merge some.")
        course = await asyncio.to_thread(lambda: CourseRecords().course(course_id))
        if course is None:
            return _refused("There is no such course.")

        from deeptutor.capabilities.mastery.tools import parse_outline

        try:
            modules, relations, problem = parse_outline(sections, course.path_id)
        except ObjectiveRelationError as exc:
            return _refused(str(exc))
        if problem:
            return _refused(problem)
        turn = {
            "read_version": kwargs["_read_version"],
            "relation_refs": relations,
            "session_id": str(kwargs.get("_session_id") or ""),
            "turn_id": str(kwargs.get("_turn_id") or ""),
        }

        def belongs_here() -> bool:
            return CourseRecords().current_course_id(turn["session_id"], "") == course_id

        def save(*, check_only: bool) -> None:
            from deeptutor.learning.service import LearningService

            LearningService().write_first_outline(course_id, modules, check_only=check_only, **turn)

        async def write() -> ToolResult:
            # Looked up first: a failure after the save would cast doubt on what was written.
            facts = {
                "course_id": course_id,
                "name": course.canonical_name,
                "this_conversation_belongs_to_it": await asyncio.to_thread(belongs_here),
            }
            try:
                await asyncio.to_thread(save, check_only=False)
            except (CourseError, ObjectiveRelationError) as exc:
                return _refused(str(exc))
            return ToolResult(
                content=(
                    "Written: the outline was saved as confirmed. "
                    f"{json.dumps(facts, ensure_ascii=False)}"
                )
            )

        try:
            # What cannot be saved must not be shown for confirmation.
            await asyncio.to_thread(save, check_only=True)
        except (CourseError, ObjectiveRelationError) as exc:
            return _refused(str(exc))
        language = str(kwargs.get("_language") or "")
        count = sum(len(module.knowledge_points) for module in modules)
        asked = t(
            "academic.outline_ask", language=language, name=course.canonical_name, count=count
        )
        return ConfirmFirst.ask(
            f"{asked}\n{_as_text(modules)}",
            header=t("academic.outline_header", language=language),
            yes=t("academic.outline_yes", language=language),
            no=t("academic.outline_no", language=language),
            write=write,
        )


def _as_text(modules: Sequence[LearningModule]) -> str:
    """One line for each group; the card shows plain lines, no lists."""
    return "\n".join(
        f"【{module.name}】{' · '.join(point.name for point in module.knowledge_points)}"
        for module in modules
    )


def outline_names(sections: Any) -> str:
    """The names in the ``sections`` argument, for a record that does without the rest."""
    lines = []
    for section in sections if isinstance(sections, list) else []:
        if not isinstance(section, dict):
            continue
        points = section.get("knowledge_points")
        names = [
            str(point.get("name") or "")
            for point in (points if isinstance(points, list) else [])
            if isinstance(point, dict)
        ]
        lines.append(f"{section.get('name') or ''}: {', '.join(names)}")
    return "\n".join(lines)


__all__ = [
    "CONFIRMED_TOOLS",
    "CREATE_COURSE",
    "WRITE_OUTLINE",
    "CreateCourseTool",
    "WriteOutlineTool",
    "outline_names",
]
