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


async def read_recent_conversations(*, current_session_id: str) -> tuple[RecentConversation, ...]:
    """Return up to five previous conversations in the current authorized workspace.

    Uses the session owner's activity/ID order, excluding the current conversation
    and recycled or empty rows. Continues paging until five rows or EOF.
    Course names come only from the current scope's academic session map; unbound
    or missing courses have null course fields. A turn is one user message on the
    selected live branch, including attachment-only messages; sibling branches
    and assistant/tool messages do not add turns. Transcripts are read only to
    count turns and are not returned. No models are called. Synchronous academic
    storage access runs in a worker with the caller's authorization context.
    Owner-port and academic read errors propagate for the caller to handle.
    """
    reader = await asyncio.to_thread(session_reader)
    courses, bindings = await asyncio.to_thread(
        lambda: LearningService.for_point_learning_reads().session_map()
    )
    names = {course["course_id"]: course["name"] for course in courses}
    result = []
    offset = 0
    while page := await reader.list_sessions(limit=5, offset=offset, include_deleted=False):
        for session in page:
            if session["id"] == current_session_id or session.get("deleted_at") is not None:
                continue
            messages = await reader.get_messages_for_context(session["id"])
            turn_count = sum(message["role"] == "user" for message in messages)
            if not turn_count:
                continue
            course_id = bindings.get(session["id"])
            if course_id not in names:
                course_id = None
            result.append(
                RecentConversation(
                    session_id=session["id"],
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
