"""Read-only map from the learner's conversations to their courses, for the sidebar.

``GET /api/courses/session-map`` answers, in one request, what the conversation tree needs: every
course of the learner (name, path, path status, course status) and, for each of the learner's
conversations that belongs to a course, its course, path and folder. Folders do not exist yet,
so ``folder_id`` is always ``null``.

Ownership: the course tables live in the learner's own ``mastery.sqlite3`` and the conversations in
the learner's own session store, both resolved from the request's user. The map additionally keeps
only conversations the session store lists for this user, so a binding left behind by a deleted
conversation, or one from another store, never appears.

Cost: two SQL statements on the course database and one paged read of the session index, whatever
the number of conversations (no per-conversation queries).
"""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

import asyncio
from collections.abc import Callable, Iterable
import sqlite3
from typing import Any

from fastapi import APIRouter

COURSE_COLUMNS = (
    "course_id",
    "canonical_name",
    "discipline",
    "path_id",
    "path_status",
    "status",
    "updated_at",
)


class SessionCourseIndex:
    """The two batch reads behind the map, on one connection to the course database."""

    @staticmethod
    def read(conn: sqlite3.Connection) -> tuple[list[dict[str, Any]], dict[str, str]]:
        """Return ``(courses, {session_id: course_id})`` for every open binding.

        A bound conversation maps to its course; a pending or declined one (taken out of its
        course) maps to ``""``, so it is never filed by a remembered path.
        """
        from deeptutor.learning.service import LearningService

        return LearningService.session_map_on_connection(conn)

    @staticmethod
    def assemble(
        courses: list[dict[str, Any]],
        bound: dict[str, str],
        sessions: Iterable[dict[str, Any]],
    ) -> dict[str, Any]:
        """Join the reads with the learner's conversations.

        A conversation belongs to the course its open binding names. A study conversation with no binding
        at all, filed under a course path before bindings existed (``preferences.mastery_path_id``),
        belongs to that path's course.
        """
        by_id = {course["course_id"]: course for course in courses}
        by_path = {course["path_id"]: course for course in courses if course["path_id"]}
        mapped: dict[str, dict[str, Any]] = {}
        for session in sessions:
            session_id = str(session.get("session_id") or session.get("id") or "")
            if not session_id:
                continue
            course = by_id.get(bound.get(session_id, ""))
            if course is None and session_id not in bound:
                preferences = session.get("preferences") or {}
                from deeptutor.services.session.ports import SessionPreferences

                if isinstance(preferences, SessionPreferences):
                    preferences = preferences.values
                if preferences.get("workspace_mode") == "mastery_path":
                    course = by_path.get(str(preferences.get("mastery_path_id") or ""))
            if course is None:
                continue
            mapped[session_id] = {
                "course_id": course["course_id"],
                "path_id": course["path_id"],
                "folder_id": None,
            }
        return {"courses": courses, "sessions": mapped}


class CourseMapRouter:
    """The sidebar's batch read, as a router with injectable stores (tests, embedders)."""

    def __init__(
        self,
        course_store: Callable[[], Any] | None = None,
        session_store: Callable[[], Any] | None = None,
    ) -> None:
        self._course_store = course_store or self._default_course_store
        self._session_store = session_store or self._default_session_store
        self.router = APIRouter()
        self.router.add_api_route("", self.session_map, methods=["GET"])

    @staticmethod
    def _default_course_store() -> Any:
        from deeptutor.learning.course_store import CourseStore

        return CourseStore()

    @staticmethod
    def _default_session_store() -> Any:
        from deeptutor.services.session.ports import session_reader

        return session_reader()

    def _read_courses(self) -> tuple[list[dict[str, Any]], dict[str, str]]:
        # Resolved per request: the store's database is the current user's own.
        store = self._course_store()
        from deeptutor.learning.service import LearningService

        return LearningService(store.learning_store).session_map()

    async def session_map(self) -> dict[str, Any]:
        from deeptutor.services.session.ports import session_snapshots

        courses, bound = await asyncio.to_thread(self._read_courses)
        sessions = await session_snapshots(self._session_store())
        return SessionCourseIndex.assemble(courses, bound, sessions)


router = CourseMapRouter().router

__all__ = ["CourseMapRouter", "SessionCourseIndex", "router"]
