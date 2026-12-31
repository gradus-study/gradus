# MIT-licensed project file (not derived from DeepTutor sources).
"""Tools that only the academic affairs agent mounts.

They are created here and never registered with the process tool registry, so no
other agent, setting or plugin list sees them.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import PurePosixPath
from typing import Any

from deeptutor.capabilities.academic.conversation_links import ConversationLinks
from deeptutor.capabilities.academic.course_tools import (
    CONFIRMED_TOOLS,
    REVISE_OUTLINE,
    UNDO_OUTLINE,
)
from deeptutor.capabilities.academic.history import (
    ReadEarlierTurnTool,
    ReadPointLearningRecordTool,
)
from deeptutor.capabilities.academic.reading import ANY_COURSE, CourseReading
from deeptutor.capabilities.academic.records import CourseRecords
from deeptutor.core.tool_protocol import BaseTool, ToolDefinition, ToolParameter, ToolResult
from deeptutor.tools.builtin import BookTocTool
from deeptutor.tools.file_tools import EditFileTool, WriteFileTool

#: Courses that one call of ``academic_status`` may read.
MAX_COURSES = 5

#: The whole tool surface. Nothing the account, the deployment or a plugin adds gets past it.
#: ``rag`` and ``kb_files`` stay out: evidence decides where to look, not this agent.
ACADEMIC_TOOLS: frozenset[str] = frozenset(
    {
        "academic_status",
        "ask_user",
        "book_toc",
        "draft_about_me",
        "edit_file",
        "export_document",
        "find_practice_material",
        "list_courses",
        "read_earlier_turn",
        "read_about_me",
        "read_point_learning_record",
        "read_sent_file",
        "read_student_records",
        "delete_learning_trait",
        "delete_record_evidence",
        "offer_about_me_draft",
        "revise_learning_objective",
        REVISE_OUTLINE,
        UNDO_OUTLINE,
        "web_fetch",
        "web_search",
        "workspace_list",
        "workspace_present",
        "workspace_read",
        "workspace_search",
        "write_file",
    }
    | CONFIRMED_TOOLS
)


#: Formats of office programs. Text saved under one of these names opens with a warning or not at all.
_OFFICE_SUFFIXES = frozenset(
    ".doc .docm .docx .dot .dotx .odp .ods .odt .pdf .pps .ppsx .ppt .pptm .pptx .rtf .wps .xls "
    ".xlsb .xlsm .xlsx".split()
)


def _office_refusal(kwargs: dict[str, Any], instead: str) -> ToolResult | None:
    suffix = PurePosixPath(str(kwargs.get("path") or "").strip()).suffix.lower()
    if suffix not in _OFFICE_SUFFIXES:
        return None
    return ToolResult(
        content=f"A {suffix} file is not text, so this tool cannot make or change one. {instead}",
        success=False,
    )


class AcademicWriteFileTool(WriteFileTool):
    async def execute(self, **kwargs: Any) -> ToolResult:
        return _office_refusal(
            kwargs,
            "For Word or PDF, write the text as Markdown (.md), unless it already exists, and use "
            "export_document. For a spreadsheet, write a .csv file.",
        ) or await super().execute(**kwargs)


class AcademicEditFileTool(EditFileTool):
    async def execute(self, **kwargs: Any) -> ToolResult:
        return _office_refusal(
            kwargs, "Change the text it was made from and use export_document again."
        ) or await super().execute(**kwargs)


class ListCoursesTool(BaseTool):
    def get_definition(self) -> ToolDefinition:
        return ToolDefinition(
            name="list_courses",
            description=(
                "List the student's courses in Gradus, archived ones included: name, discipline, "
                "how many knowledge points the outline has and how many were explained in Gradus. "
                "An empty list means the student has no course here."
            ),
            parameters=[],
        )

    async def execute(self, **_kwargs: Any) -> ToolResult:
        courses = await asyncio.to_thread(lambda: CourseRecords().courses())
        content = json.dumps({"courses": courses}, ensure_ascii=False)
        return CourseReading(content=content, versions={ANY_COURSE: 0})


class AcademicStatusTool(BaseTool):
    """Facts only; the steps for using them come from the turn's registry."""

    def get_definition(self) -> ToolDefinition:
        return ToolDefinition(
            name="academic_status",
            description=(
                "Read what Gradus has on record for one or more courses: points of the outline "
                "that were explained in Gradus, points of the outline that were not, and "
                "explanations whose point is no longer in the outline. `outline_groups` gives "
                "chapter membership for listing a chapter's explained points, as well as "
                "group and knowledge point ids and names for outline edits. "
                "Each in-outline explained point has conversation_url "
                "for its latest explanation: a code-checked conversation link, or null if "
                "unavailable. Use these URLs, never invent links; they do not locate a turn. "
                "For older explanations use read_point_learning_record. If the student wants "
                "an explanation, invite them to ask directly next turn. The record covers only "
                "Gradus: a point that is not explained here says nothing about whether the student "
                "knows it from elsewhere. Explanations in a conversation without a course, and "
                "ones that matched no point of the outline, are not on record. `mastery` is "
                "separate from having been explained. `books` lists the course's documents for "
                "book_toc; books_without_a_matching_document names books that cannot be opened. "
                "Fields ending in `omitted` count points left out of a long list; asking for "
                "fewer courses at a time lists more of each."
            ),
            parameters=[
                ToolParameter(
                    name="course_ids",
                    type="array",
                    items={"type": "string"},
                    required=False,
                    description=(
                        f"Up to {MAX_COURSES} course ids from list_courses. Leave out for the "
                        "course of this conversation."
                    ),
                )
            ],
        )

    async def execute(self, **kwargs: Any) -> ToolResult:
        wanted = kwargs.get("course_ids") or []
        if not isinstance(wanted, list) or not all(isinstance(item, str) for item in wanted):
            return ToolResult(content="course_ids must be a list of course ids.", success=False)
        wanted = list(dict.fromkeys(item.strip() for item in wanted if item.strip()))
        if len(wanted) > MAX_COURSES:
            return ToolResult(
                content=f"Ask for at most {MAX_COURSES} courses at a time.", success=False
            )
        payload = await asyncio.to_thread(
            self._read,
            wanted,
            str(kwargs.get("_session_id") or ""),
            str(kwargs.get("_course_path_id") or ""),
        )
        links = ConversationLinks()
        for course in payload["courses"]:
            for point in course.get("in_outline_explained_in_gradus", []):
                point["conversation_url"] = await links.url(point["session_id"])
        # Taken out of the facts: only the tools that write need the versions.
        versions = {
            course["course_id"]: course.pop("outline_version")
            for course in payload["courses"]
            if course["record"] == "read"
        }
        return CourseReading(content=json.dumps(payload, ensure_ascii=False), versions=versions)

    @staticmethod
    def _read(wanted: list[str], session_id: str, path_id: str) -> dict[str, Any]:
        records = CourseRecords()
        current = records.current_course_id(session_id, path_id)
        courses = records.status(wanted or ([current] if current else []))
        return {"course_of_this_conversation": current or None, "courses": courses}


class AcademicBookTocTool(BookTocTool):
    """The same table of contents, without the outline conversation's mode gate."""

    @staticmethod
    def _mastery_mode_refusal(tool_name: str, kwargs: dict[str, Any]) -> ToolResult | None:
        return None

    def get_definition(self) -> ToolDefinition:
        return ToolDefinition(
            name="book_toc",
            description=(
                "Read the table of contents of one book: chapter and section titles, nesting and "
                "starting page. It shows what a course may cover."
            ),
            parameters=[
                ToolParameter(
                    name="kb_name",
                    type="string",
                    description="`kb_name` of a book that academic_status lists for a course.",
                ),
                ToolParameter(
                    name="doc", type="string", description="`doc` of the same book, unchanged."
                ),
            ],
        )


__all__ = [
    "ACADEMIC_TOOLS",
    "MAX_COURSES",
    "AcademicBookTocTool",
    "AcademicEditFileTool",
    "AcademicStatusTool",
    "AcademicWriteFileTool",
    "ListCoursesTool",
    "ReadEarlierTurnTool",
    "ReadPointLearningRecordTool",
]
