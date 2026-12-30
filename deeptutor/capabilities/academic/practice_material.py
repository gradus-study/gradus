"""Read-only evidence lookup for questions the academic agent will write."""

from __future__ import annotations

import asyncio
import json
from typing import Any

from deeptutor.adapters.tm_service import retrieval_endpoint
from deeptutor.adapters.tm_service.capability import issue_academic_retrieval_grant
from deeptutor.adapters.tm_service.retrieval_search_v6_contract import RetrievalSearchV6Request
from deeptutor.capabilities.academic.records import CourseRecords
from deeptutor.core.tool_protocol import BaseTool, ToolDefinition, ToolParameter, ToolResult
from deeptutor.learning.course_books import CourseBooks

# Bound the serialized facts, including titles, locators and notes, not just passage text.
MAX_RESULT_CHARS = 24_000


def _preferred_documents(course_id: str, session_id: str, path_id: str) -> list[str]:
    records = CourseRecords()
    course_id = course_id or records.current_course_id(session_id, path_id)
    course = records.course(course_id) if course_id else None
    return (
        list(
            dict.fromkeys(
                book["document_key"]
                for book in CourseBooks.entries(course.books)
                if not book["unresolved"]
            )
        )[:50]
        if course
        else []
    )


def _bounded(payload: dict[str, Any]) -> ToolResult:
    def rendered() -> str:
        return json.dumps(payload, ensure_ascii=False)

    payload["truncated"] = False
    if len(rendered()) > MAX_RESULT_CHARS:
        payload["truncated"] = True
        payload["notes"].append("Tool result truncated to fit the character limit.")
        while len(rendered()) > MAX_RESULT_CHARS and payload["sources"]:
            last = payload["sources"][-1]
            excess = len(rendered()) - MAX_RESULT_CHARS
            if len(last["text"]) > excess:
                last["text"] = last["text"][: -(excess + 1)]
            else:
                payload["sources"].pop()
        while len(rendered()) > MAX_RESULT_CHARS:
            # Preserve the truncation notice, even if upstream notes alone exceed the budget.
            payload["notes"].pop(0)
    return ToolResult(content=rendered())


class FindPracticeMaterialTool(BaseTool):
    def get_definition(self) -> ToolDefinition:
        return ToolDefinition(
            name="find_practice_material",
            description=(
                "Find reference material before writing practice questions. Ask for worked "
                "examples, exercises or definitions for this course's current knowledge point. "
                "Evidence decides where to search; do not name libraries. Returns numbered "
                "passages, their provenance, outcome, reason_code and notes. Unavailable means "
                "the lookup failed, not that no material exists."
            ),
            parameters=[
                ToolParameter(
                    name="query",
                    type="string",
                    description=(
                        "Describe the material wanted in full, including the course and current "
                        "knowledge point: e.g. worked examples, exercises and definitions of "
                        "conditional probability for an introductory probability course."
                    ),
                ),
                ToolParameter(
                    name="course_id",
                    type="string",
                    required=False,
                    description=(
                        "Optional course id: prefer its documents without excluding other sources. "
                        "Leave out to use the course of this conversation; if it cannot be "
                        "found, no documents are preferred."
                    ),
                ),
            ],
        )

    async def execute(self, **kwargs: Any) -> ToolResult:
        query = kwargs.get("query")
        if not isinstance(query, str) or not query.strip():
            return ToolResult(content="query must describe the material wanted.", success=False)
        try:
            fields = await asyncio.to_thread(
                issue_academic_retrieval_grant,
                str(kwargs.get("_turn_id") or ""),
                str(kwargs.get("_session_id") or ""),
            )
            request = RetrievalSearchV6Request(
                schema_version="dt.retrieval_search.v6",
                material_kind="reference",
                kb_names=[],
                turn_id=str(kwargs.get("_turn_id") or ""),
                query=query,
                prefer_document_ids=await asyncio.to_thread(
                    _preferred_documents,
                    str(kwargs.get("course_id") or ""),
                    str(kwargs.get("_session_id") or ""),
                    str(kwargs.get("_course_path_id") or ""),
                ),
                **fields,
            )
            response = await retrieval_endpoint.search_in_process(request)
        except retrieval_endpoint.RetrievalSearchError as exc:
            return _bounded(
                {
                    "outcome": "unavailable",
                    "reason_code": (
                        "configuration_unavailable"
                        if exc.code == "retrieval_not_configured"
                        else "dependency_unavailable"
                    ),
                    "notes": [
                        "Material lookup did not work this time; whether material exists is unknown.",
                        f"Retrieval error: {exc.status} {exc.code}.",
                    ],
                    "sources": [],
                }
            )
        sources = [
            {
                "number": number,
                "chunk_id": source.chunk_id,
                "title": (
                    source.title
                    or source.book_title
                    or source.book_name
                    or source.book
                    or getattr(source, "file_name", None)
                    or source.source
                    or source.url
                ),
                "page": source.page,
                "section": source.section,
                "material_role": source.material_role,
                "source_identity": source.source_identity,
                "text": source.text,
            }
            for number, source in enumerate(response.sources, 1)
        ]
        return _bounded(
            {
                "outcome": response.outcome,
                "reason_code": response.reason_code,
                "notes": list(response.notes),
                "sources": sources,
            }
        )
