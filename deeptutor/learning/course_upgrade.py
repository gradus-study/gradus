"""Legacy data and courses: book-reference pinning and the legacy plan-path upgrade.

* :func:`bookref_pin_path` decides the one-time migration ``tm_course_bookref_pin_v1``: it keeps every
  older conversation on the path its first book used to select, now that a book reference no longer picks
  a path. The offline academic-tables migration applies it; the academic store never opens the session database.
* :class:`LegacyPathUpgrader` lists legacy plan paths with an AI-suggested name and discipline (dry run),
  and applies only user-confirmed rows. Nothing is created without confirmation.
"""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

import asyncio
from collections.abc import Callable, Mapping
import json
import logging
from pathlib import Path
from typing import Any

from deeptutor.learning.course_config import CourseMatchSettings
from deeptutor.learning.course_matcher import CourseMatcher
from deeptutor.learning.course_models import CourseError
from deeptutor.learning.course_store import CourseStore

logger = logging.getLogger(__name__)


def bookref_pin_path(
    preferences: Mapping[str, Any],
    snapshot_references: Any,
    path_exists: Callable[[str], bool],
) -> str:
    """The path a conversation from before courses existed took from its first book, or ``""``.

    One-time migration ``tm_course_bookref_pin_v1``: a book reference no longer selects a path,
    so a conversation with book references, no ``mastery_path_id`` preference, and whose first
    book's path exists is pinned to that path. An explicit preference always wins; the
    preference references come before the last user message's request snapshot. The offline
    academic-tables migration reads the conversations, applies the pins through the session side and
    records ``tm_course_bookref_pin_v1_pass``; opening the academic store never does this.
    """
    from deeptutor.learning.identity import first_book_id, sanitize_mastery_path_id

    if str(preferences.get("mastery_path_id") or "").strip():
        return ""
    book_id = first_book_id(preferences.get("book_references")) or first_book_id(
        snapshot_references
    )
    if not book_id:
        return ""
    path_id = sanitize_mastery_path_id(book_id)
    return path_id if path_exists(path_id) else ""


class LegacyPathUpgrader:
    """Upgrade legacy plan paths into courses, keeping their path ids."""

    def __init__(
        self, store: CourseStore | None = None, settings: CourseMatchSettings | None = None
    ) -> None:
        self._settings = settings or CourseMatchSettings()
        self._store = store or CourseStore(None, self._settings)

    async def candidates(self, *, suggest: bool = True) -> list[dict[str, Any]]:
        """Dry run: candidate paths with an AI-suggested name and a JEV discipline guess. Writes nothing."""
        from deeptutor.learning.course_binding import CourseNameSuggester

        rows = await asyncio.to_thread(self._store.legacy_plan_paths)
        namer = CourseNameSuggester(self._settings)
        matcher = CourseMatcher(self._settings)
        for row in rows:
            goal = (
                "；".join(part for part in (row["name"], row["goal"]) if part)
                or "（未命名的学习路径）"
            )
            row["suggested_name"] = (
                await namer.suggest(goal, source_labels=row["modules"][:12], source="outline")
                if suggest
                else ""
            ) or row["name"]
            row["suggested_discipline"] = await matcher.guess_discipline(goal) if suggest else ""
            row["confirmed"] = False
        return rows

    def apply(self, reviewed: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Create courses for the rows a user confirmed (``confirmed: true``, a name and a discipline)."""
        results: list[dict[str, Any]] = []
        for row in reviewed:
            if row.get("confirmed") is not True:
                continue
            path_id = str(row.get("path_id") or "")
            try:
                course, _binding, _rows = self._store.create_course(
                    discipline=str(row.get("discipline") or row.get("suggested_discipline") or ""),
                    canonical_name=str(
                        row.get("canonical_name") or row.get("suggested_name") or ""
                    ),
                    aliases=row.get("aliases") or [],
                    adopt_path_id=path_id,
                    origin="legacy_upgrade",
                )
            except CourseError as exc:
                results.append({"path_id": path_id, "ok": False, "error": exc.detail()})
                continue
            results.append({"path_id": path_id, "ok": True, "course_id": course.course_id})
        return results

    @staticmethod
    def read_map(path: Path) -> list[dict[str, Any]]:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        rows = data.get("paths", data) if isinstance(data, dict) else data
        if not isinstance(rows, list):
            raise ValueError('the reviewed map must be a list of rows (or {"paths": [...]})')
        return [row for row in rows if isinstance(row, dict)]


__all__ = ["LegacyPathUpgrader", "bookref_pin_path"]
