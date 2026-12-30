# MIT-licensed project file (not derived from DeepTutor sources).
"""What Gradus has on record about the student's courses, as facts without advice.

Reading creates nothing: no database, no path and no binding of the conversation.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Sequence
from datetime import datetime
import logging
from typing import TYPE_CHECKING, Any

from deeptutor.learning import policy
from deeptutor.learning.course_books import CourseBooks
from deeptutor.learning.course_models import CourseNameKey
from deeptutor.learning.objective_conditions import ObjectiveConditions

if TYPE_CHECKING:
    from deeptutor.learning.course_models import Course
    from deeptutor.learning.models import KnowledgePoint, LearningProgress
    from deeptutor.learning.service import LearningService

logger = logging.getLogger(__name__)

#: Point states with an explanation on record, and how far it went.
_EXTENT = {
    "in_progress": "partly",
    "taught": "complete",
    "taught_qa": "only_while_answering_a_question",
}
#: Explanations of points that a later outline dropped; the newest are kept.
MAX_OUTSIDE_OUTLINE = 40
#: Points in each list of the outline, shared by the courses of one reading: an outline has no
#: size limit of its own, and the model reads all of this at once.
MAX_POINTS = 200


class CourseRecords:
    """The courses of the signed-in student, read through the academic service."""

    def __init__(self, service: LearningService | None = None) -> None:
        self._service = service or self._existing()

    @staticmethod
    def _existing() -> LearningService | None:
        """The service, or ``None`` for a student who never had a record."""
        from deeptutor.learning.db import LearningDatabase
        from deeptutor.learning.service import LearningService

        if not LearningDatabase.default_db_path().is_file():
            return None
        return LearningService.for_point_learning_reads()

    def current_course_id(self, session_id: str, path_id: str) -> str:
        """The course this conversation belongs to, or an empty string."""
        if self._service is None:
            return ""
        return self._service.conversation_course_id(session_id, path_id)

    def course(self, course_id: str) -> Course | None:
        """A course that is not archived."""
        return next((c for c in self._active() if c.course_id == course_id), None)

    def named(self, name: str, discipline: str) -> Course | None:
        """The course that keeps this name from being used again, archived or not."""
        key = CourseNameKey.of(name)
        for course in self._service.all_courses() if self._service else []:
            names = {CourseNameKey.of(known) for known in (course.canonical_name, *course.aliases)}
            if course.discipline == discipline and key in names:
                return course
        return None

    def _active(self) -> list[Course]:
        courses = self._service.all_courses() if self._service else []
        return [course for course in courses if course.status == "active"]

    def courses(self) -> list[dict[str, Any]]:
        if self._service is None:
            return []
        return [self._summary(course) for course in self._service.all_courses()]

    def status(self, course_ids: Sequence[str]) -> list[dict[str, Any]]:
        """One entry for each course, in the order asked.

        An entry has ``outline_version`` when its record could be read.
        """
        limit = MAX_POINTS // max(1, len(course_ids))
        courses = [] if self._service is None else self._service.all_courses()
        known = {course.course_id: course for course in courses}
        return [
            self._course(known[course_id], limit)
            if course_id in known
            else {"course_id": course_id, "record": "no_such_course"}
            for course_id in course_ids
        ]

    def _read(self, course: Course) -> tuple[LearningProgress, list[dict[str, Any]]] | None:
        """The outline with its records; ``None`` if they cannot be read.

        A failed read must stay apart from an empty record, or the student is
        told that nothing was explained.
        """
        from deeptutor.learning.point_learning import PointLearningUnavailable

        assert self._service is not None  # The course came from it.
        try:
            progress, records = self._service.read_course_record(course.course_id)
        except PointLearningUnavailable as exc:
            logger.warning("course record unreadable: %s", exc)
            return None
        return progress, records

    @staticmethod
    def _identity(course: Course) -> dict[str, Any]:
        return {
            "course_id": course.course_id,
            "name": course.canonical_name,
            "discipline": course.discipline,
            "archived": course.status == "archived",
        }

    def _summary(self, course: Course) -> dict[str, Any]:
        summary = self._identity(course)
        read = self._read(course)
        if read is None:
            return {**summary, "record": "unreadable"}
        states = Counter(read[0].point_learning_states.values())
        return {
            **summary,
            "record": "read",
            "points_in_outline": sum(states.values()),
            "points_explained_in_gradus": sum(states[state] for state in _EXTENT),
        }

    def _course(self, course: Course, limit: int) -> dict[str, Any]:
        entry = self._identity(course)
        books = CourseBooks.entries(course.books)
        entry["books"] = [
            {"kb_name": book["kb_name"], "doc": book["document_key"]}
            for book in books
            if not book["unresolved"]
        ]
        # Older courses keep only a file name; no single document of the student's matches it.
        lost = [book["document_key"] for book in books if book["unresolved"]]
        if lost:
            entry["books_without_a_matching_document"] = lost
        read = self._read(course)
        if read is None:
            return {**entry, "record": "unreadable"}
        progress, records = read
        points = [
            kp
            for module in sorted(progress.modules, key=lambda item: item.order)
            for kp in module.knowledge_points
        ]
        states = progress.point_learning_states
        # Oldest first, so the last row of a point wins.
        newest = {row["kp_id"]: row for row in records if row["entry_type"] == "teaching_turn"}
        entry["record"] = "read"
        entry["outline_version"] = progress.version
        entry["outline"] = (
            "none" if not points else "confirmed" if course.path_status == "final" else "draft"
        )
        conditions_enabled = ObjectiveConditions.enabled()
        entry["outline_groups"] = [
            {
                "id": module.id,
                "name": module.name,
                "order": module.order,
                "knowledge_points": [
                    {
                        "id": point.id,
                        "name": point.name,
                        **(
                            {"objective_conditions": point.objective_conditions}
                            if conditions_enabled and point.objective_conditions
                            else {}
                        ),
                    }
                    for point in module.knowledge_points
                ],
            }
            for module in sorted(progress.modules, key=lambda item: item.order)
        ]
        explained = [kp for kp in points if states[kp.id] in _EXTENT]
        others = [kp for kp in points if states[kp.id] not in _EXTENT]
        # Too long an outline keeps what was explained last and what comes next in it.
        recent = sorted(explained, key=lambda kp: newest[kp.id]["occurred_at"], reverse=True)
        kept = {kp.id for kp in recent[:limit]}
        entry["in_outline_explained_in_gradus"] = [
            {
                **self._point(progress, kp),
                "explanation": _EXTENT[states[kp.id]],
                "last_explained": _day(newest[kp.id]["occurred_at"]),
                "last_explanation": newest[kp.id]["taught"],
                "session_id": newest[kp.id]["session_id"],
            }
            for kp in explained
            if kp.id in kept
        ]
        if len(explained) > limit:
            entry["earlier_explained_points_omitted"] = len(explained) - limit
        entry["in_outline_not_explained_in_gradus"] = [
            self._point(progress, kp) for kp in others[:limit]
        ]
        if len(others) > limit:
            entry["later_points_not_explained_omitted"] = len(others) - limit
        # Only the explanation is left of a dropped point: its name went with the old outline.
        outside = [row for kp_id, row in newest.items() if kp_id not in states]
        outside.sort(key=lambda row: row["occurred_at"], reverse=True)
        entry["explained_in_gradus_outside_outline"] = [
            {"last_explained": _day(row["occurred_at"]), "last_explanation": row["taught"]}
            for row in outside[:MAX_OUTSIDE_OUTLINE]
        ]
        if len(outside) > MAX_OUTSIDE_OUTLINE:
            entry["explained_outside_outline_omitted"] = len(outside) - MAX_OUTSIDE_OUTLINE
        return entry

    @staticmethod
    def _point(progress: LearningProgress, kp: KnowledgePoint) -> dict[str, Any]:
        point: dict[str, Any] = {"id": kp.id, "name": kp.name, "mastery": _mastery(progress, kp)}
        if kp.prerequisite_ids:
            point["prerequisite_ids"] = list(kp.prerequisite_ids)
        if kp.id in progress.deferred_objectives:
            point["skipped_for_now"] = True
        return point


def _mastery(progress: LearningProgress, kp: KnowledgePoint) -> str:
    source = policy.mastery_source(progress, kp)
    if source:
        return "mastered" if source == "system" else "mastered_by_own_account"
    if policy.objective_status(progress, kp) == "learning":
        return "not_yet_mastered"
    return "not_assessed"


def _day(timestamp: float) -> str:
    return datetime.fromtimestamp(timestamp).date().isoformat()


__all__ = ["MAX_OUTSIDE_OUTLINE", "MAX_POINTS", "CourseRecords"]
