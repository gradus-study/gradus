"""A topic (learning path) created from the topic wizard is created as a course's path.

The wizard sends the course it chose with the topic. The name is checked before the topic is written, so an
existing course is reported (``409 course_exists``) without leaving an orphan path; the course then adopts the
new path in its own transaction. Choosing an *existing* course is not handled here (not handled yet):
every course already has its one default path.
"""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

from typing import Any

from deeptutor.learning.course_models import (
    Course,
    CourseExistsError,
    CourseNameKey,
    CourseVocabulary,
)
from deeptutor.learning.course_store import CourseStore


class CourseTopicLink:
    """Create the course that owns a newly created topic path."""

    def __init__(self, store: CourseStore) -> None:
        self._store = store

    @staticmethod
    def _user_id() -> str:
        try:
            from deeptutor.access.account import get_current_user

            return str(get_current_user().id or "")
        except Exception:  # noqa: BLE001 - single-user installs have no current user
            return ""

    def check(self, *, discipline: str, canonical_name: str, discipline_sub: str = "") -> None:
        """Validate the course fields and refuse a name that is already a course (before any write)."""
        discipline = CourseVocabulary.require_discipline(discipline)
        CourseVocabulary.require_subtype(discipline, discipline_sub)
        name = str(canonical_name or "").strip()
        CourseNameKey.require(name, field="canonical_name")
        found: dict[str, Any] = self._store.lookup(name, discipline)
        existing = found.get("exact") or found.get("alias_hit")
        if existing is not None:
            raise CourseExistsError(
                "a course with this name already exists", existing=existing.model_dump()
            )

    def attach(
        self, path_id: str, *, discipline: str, canonical_name: str, discipline_sub: str = ""
    ) -> Course:
        """Create the course with ``path_id`` as its default path (origin ``user_create``)."""
        course, _binding, _backfilled = self._store.create_course(
            discipline=discipline,
            discipline_sub=discipline_sub,
            canonical_name=canonical_name,
            adopt_path_id=path_id,
            origin="user_create",
            keep_origin=True,
            user_id=self._user_id(),
        )
        return course


__all__ = ["CourseTopicLink"]
