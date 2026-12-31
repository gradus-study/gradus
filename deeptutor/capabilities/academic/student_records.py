"""Academic tools for a student's own records; removals do not edit mastery levels."""

from __future__ import annotations

import asyncio
import json
import sqlite3
import time
from typing import Any

from deeptutor.capabilities.academic.reading import CourseReading
from deeptutor.core.tool_protocol import BaseTool, ToolDefinition, ToolParameter, ToolResult
from deeptutor.learning.learner_record_sources import RecordSourceUnavailable
from deeptutor.learning.point_learning import PointLearningUnavailable
from deeptutor.learning.service import LearningService


class ReadStudentRecordsTool(BaseTool):
    def get_definition(self) -> ToolDefinition:
        return ToolDefinition(
            name="read_student_records",
            description=(
                "Read the current student's learning traits, weak or confirmed, their evidence, "
                "and removed traits with reasons and dates. These are tentative observations, "
                "not learner types. Supply both course_id and kp_id to also read that point's "
                "mastery, objective conditions, evidence, dates and future checks. "
                "Retained historical versions are listed separately and do not affect the "
                "current level. For temporary points, use path_id and kp_id from this tool's "
                "temporary_points index instead of course_id. "
                "Self-reports are not evidence. No record or level is changed."
            ),
            parameters=[
                ToolParameter(
                    name="path_id",
                    type="string",
                    required=False,
                    description="Temporary point path from this tool's temporary_points index; use instead of course_id.",
                ),
                ToolParameter(
                    name="course_id",
                    type="string",
                    required=False,
                    description="Course id from academic_status.",
                ),
                ToolParameter(
                    name="kp_id",
                    type="string",
                    required=False,
                    description="Knowledge-point id from academic_status or temporary_points.",
                ),
            ],
        )

    async def execute(self, **kwargs: Any) -> ToolResult:
        course, point = (str(kwargs.get(key) or "").strip() for key in ("course_id", "kp_id"))
        path = str(kwargs.get("path_id") or "").strip()
        if (course and path) or bool(course or path) != bool(point):
            return ToolResult(content="Supply both course_id and kp_id, or neither.", success=False)
        try:
            service = await asyncio.to_thread(LearningService.for_student_records)
            payload = await service.student_records.read(
                course_id=course, kp_id=point, path_id=path
            )
        except (PointLearningUnavailable, RecordSourceUnavailable, OSError, sqlite3.Error):
            return ToolResult(content="The student record is unavailable.", success=False)
        versions = {trait["id"]: 0 for trait in payload["traits"]}
        for trait in payload["traits"]:
            versions.update({item["evidence_id"]: 0 for item in trait["evidence"]})
        if payload["mastery"] is not None:
            versions.update({item["evidence_id"]: 0 for item in payload["mastery"]["evidence"]})
            for history in payload["mastery"]["historical_versions"]:
                versions.update({item["evidence_id"]: 0 for item in history["evidence"]})
        return CourseReading(content=json.dumps(payload, ensure_ascii=False), versions=versions)


class DeleteLearningTraitTool(BaseTool):
    def get_definition(self) -> ToolDefinition:
        return ToolDefinition(
            name="delete_learning_trait",
            description=(
                "Remove the learning trait the student asked to delete, immediately and without "
                "a confirmation card. Read it with read_student_records first. Only the current "
                "student's trait is removable; this does not change mastery."
            ),
            parameters=[
                ToolParameter(
                    name="trait_id",
                    type="string",
                    description="Trait id from read_student_records.",
                )
            ],
        )

    async def execute(self, **kwargs: Any) -> ToolResult:
        return await DeleteRecordEvidenceTool.remove(
            "trait", str(kwargs.get("trait_id") or "").strip()
        )


class DeleteRecordEvidenceTool(BaseTool):
    def get_definition(self) -> ToolDefinition:
        return ToolDefinition(
            name="delete_record_evidence",
            description=(
                "Remove one evidence entry the student asked to delete, after reading its "
                "evidence_id with read_student_records. Effective immediately; no confirmation "
                "card. The conversation and unrelated entries remain, and an established mastery "
                "level is unchanged. The same evidence cannot return from its original source; "
                "a distinct later response, including in that conversation, may add evidence."
            ),
            parameters=[
                ToolParameter(
                    name="evidence_id",
                    type="string",
                    description="Evidence id from read_student_records.",
                )
            ],
        )

    async def execute(self, **kwargs: Any) -> ToolResult:
        return await self.remove("evidence", str(kwargs.get("evidence_id") or "").strip())

    @staticmethod
    async def remove(kind: str, identity: str) -> ToolResult:
        def write() -> bool:
            records = LearningService.for_student_records().student_records
            if kind == "trait":
                return records.delete_trait(identity, now=time.time())
            return records.delete_evidence(identity, now=time.time())

        try:
            deleted = await asyncio.to_thread(write)
        except (OSError, sqlite3.Error):
            return ToolResult(
                content="Removal could not be confirmed. Read student records again.", success=False
            )
        return ToolResult(
            content=json.dumps(
                {
                    "status": "deleted" if deleted else "not_found",
                    "kind": kind,
                    "id": identity,
                    "mastery_changed": False,
                }
            ),
            success=deleted,
        )
