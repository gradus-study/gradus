"""Read the current student's recent conversation index through owner ports."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import UTC, datetime

from deeptutor.learning.service import LearningService
from deeptutor.services.session.ports import session_reader


@dataclass(frozen=True, slots=True)
class RecentConversation:
    """A live conversation's identity, title, UTC activity date and course."""

    session_id: str
    title: str
    date: str
    course_id: str | None
    course_name: str | None
    turn_count: int

    @staticmethod
    async def read_recent_conversations(
        *, current_session_id: str
    ) -> tuple[RecentConversation, ...]:
        """Read up to five distinct live old conversations through authorized owner ports.

        Paging is only an index: batch summaries recheck deletion without the
        SQLite list/get fallback. Missing deletion state is not proof of life.
        Read failures propagate so the optional summary can be omitted safely.
        """
        reader = await asyncio.to_thread(session_reader)
        courses, bindings = await asyncio.to_thread(
            lambda: LearningService.for_point_learning_reads().session_map()
        )
        names = {course["course_id"]: course["name"] for course in courses}
        result = []
        seen = {current_session_id}
        offset = 0
        while page := await reader.list_sessions(limit=5, offset=offset, include_deleted=False):
            candidates = [row["id"] for row in page if row["id"] not in seen]
            live = {
                row["id"]: row for row in await reader.get_session_summaries(candidates)
                if "deleted_at" in row and row["deleted_at"] is None
            }
            for index in page:
                session_id = index["id"]
                if session_id in seen:
                    continue
                seen.add(session_id)
                session = live.get(session_id)
                if session is None or session_id.startswith("imported_"):
                    continue
                messages = await reader.get_messages_for_context(session_id)
                turn_count = sum(message["role"] == "user" for message in messages)
                if not turn_count:
                    continue
                course_id = bindings.get(session_id)
                if course_id not in names:
                    course_id = None
                result.append(
                    RecentConversation(
                        session_id=session_id,
                        title=session.get("title") or "Untitled",
                        date=datetime.fromtimestamp(
                            session.get("updated_at") or session.get("created_at") or 0, UTC
                        )
                        .date()
                        .isoformat(),
                        course_id=course_id,
                        course_name=names.get(course_id),
                        turn_count=turn_count,
                    )
                )
                if len(result) == 5:
                    return tuple(result)
            offset += len(page)
        return tuple(result)
