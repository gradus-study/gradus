"""Connection-bound persistence for the course aggregate."""

from __future__ import annotations

from collections.abc import Iterable
import json
import sqlite3
import time
from typing import Any

from deeptutor.learning.course_models import (
    Course,
    CourseBinding,
    CourseNameKey,
    CourseNotFoundError,
    CourseProposal,
    CourseVocabulary,
    InvalidCourseInputError,
    ProposalNotFoundError,
)
from deeptutor.learning.path_repository import PathRepository
from deeptutor.learning.teaching_repository import LEGACY_CURSOR_SESSION_ID


class CourseRepository:
    """Borrow a connection without transaction or schema side effects."""

    MAX_BOOKS = 64
    MAX_NAME_CHARS = 80
    MAX_ALIASES = 32
    _is_scratch = staticmethod(PathRepository._is_scratch_state)

    def __init__(self, connection: sqlite3.Connection) -> None:
        self._connection = connection

    def course_for_native_path(self, path_id: str, user_id: str) -> sqlite3.Row | None:
        return self._connection.execute(
            "SELECT * FROM tm_courses WHERE path_id=? AND user_id IN ('',?) AND status='active'",
            (path_id, user_id),
        ).fetchone()

    def delete_session_bindings(self, session_id: str) -> None:
        self._connection.execute(
            "DELETE FROM tm_session_courses WHERE session_id = ?", (session_id,)
        )

    def delete_session_proposals(self, session_id: str) -> None:
        self._connection.execute(
            "DELETE FROM tm_course_proposals WHERE session_id = ?", (session_id,)
        )

    def mark_session_deleted(self, session_id: str) -> None:
        self._connection.execute(
            "INSERT OR REPLACE INTO tm_deleted_sessions(session_id, deleted_at) VALUES (?, ?)",
            (session_id, time.time()),
        )

    def deletion_receipt(self, user_id: str, workspace_id: str, event_id: str) -> str | None:
        """Return the immutable receipt payload for an already applied event."""
        row = self._connection.execute(
            "SELECT payload FROM academic_session_deletions "
            "WHERE user_id=? AND workspace_id=? AND event_id=?",
            (user_id, workspace_id, event_id),
        ).fetchone()
        return str(row[0]) if row else None

    def session_cleanup_completed(self, user_id: str, workspace_id: str, session_id: str) -> bool:
        return (
            self._connection.execute(
                "SELECT 1 FROM academic_session_deletions "
                "WHERE user_id=? AND workspace_id=? AND session_id=?",
                (user_id, workspace_id, session_id),
            ).fetchone()
            is not None
        )

    def record_session_cleanup(
        self, user_id: str, workspace_id: str, event_id: str, session_id: str, payload: str
    ) -> None:
        self._connection.execute(
            "INSERT OR IGNORE INTO academic_session_deletions VALUES (?,?,?,?,?)",
            (user_id, workspace_id, event_id, session_id, payload),
        )

    def session_cleanup_references(self, after: str, limit: int) -> tuple[str, ...]:
        """Read a keyset page of removable references, excluding retained scored evidence."""
        rows = self._connection.execute(
            "SELECT session_id FROM ("
            "SELECT session_id FROM mastery_path_sessions UNION "
            "SELECT owner_session_id AS session_id FROM mastery_paths UNION "
            "SELECT session_id FROM mastery_interactions "
            "WHERE status IN ('registered','awaiting_input','answered') UNION "
            "SELECT session_id FROM tm_session_courses UNION "
            "SELECT session_id FROM tm_course_proposals UNION "
            "SELECT session_id FROM tm_turn_records UNION "
            "SELECT session_id FROM point_learning_records UNION "
            "SELECT session_id FROM point_learning_navigation_facts WHERE session_id<>? UNION "
            "SELECT session_id FROM tm_events "
            "WHERE session_id NOT IN (SELECT session_id FROM tm_deleted_sessions)) "
            "WHERE session_id>? ORDER BY session_id LIMIT ?",
            (LEGACY_CURSOR_SESSION_ID, after, limit),
        ).fetchall()
        return tuple(row[0] for row in rows)

    def course_insert_alias_insert_course_aliases(self, parameters: Any = ()) -> sqlite3.Cursor:
        return self._connection.execute(
            """
            INSERT INTO tm_course_aliases (course_id, user_id, discipline, alias, alias_key, source, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            parameters,
        )

    def course_bind_path_members_update_course_proposals(
        self, parameters: Any = ()
    ) -> sqlite3.Cursor:
        return self._connection.execute(
            """
            UPDATE tm_course_proposals SET status = 'accepted', resolved_at = ?
            WHERE kind = 'upgrade' AND status = 'open' AND json_extract(payload_json, '$.legacy_path_id') = ?
            """,
            parameters,
        )

    def course_apply_status_update_courses(self, parameters: Any = ()) -> sqlite3.Cursor:
        return self._connection.execute(
            "UPDATE tm_courses SET status = ? WHERE course_id = ?", parameters
        )

    def course_insert_proposal_insert_course_proposals(
        self, parameters: Any = ()
    ) -> sqlite3.Cursor:
        return self._connection.execute(
            """
            INSERT INTO tm_course_proposals (
                proposal_id, session_id, turn_id, binding_id, kind, payload_json, jev_json, status, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            parameters,
        )

    def course_settle_proposals_update_course_proposals(
        self, placeholders: Any, parameters: Any = ()
    ) -> sqlite3.Cursor:
        return self._connection.execute(
            f"""
                    UPDATE tm_course_proposals SET status = 'superseded', resolved_at = ?
                    WHERE binding_id = ? AND status = 'open' AND kind IN ({placeholders}) AND proposal_id != ?
                    """,
            parameters,
        )

    def course_bind_existing_update_session_courses(self, parameters: Any = ()) -> sqlite3.Cursor:
        return self._connection.execute(
            """
            UPDATE tm_session_courses SET course_id = ?, state = 'bound', source = ?, confirmed = 1, resolved_at = ?
            WHERE binding_id = ?
            """,
            parameters,
        )

    def course_update_course_update_courses(self, parameters: Any = ()) -> sqlite3.Cursor:
        return self._connection.execute(
            "UPDATE tm_courses SET revision = revision + 1, updated_at = ? WHERE course_id = ?",
            parameters,
        )

    def course_advance_on_build_update_courses(self, parameters: Any = ()) -> sqlite3.Cursor:
        return self._connection.execute(
            """
                UPDATE tm_courses SET path_status = 'designing', revision = revision + 1, updated_at = ?
                WHERE path_id = ? AND path_status = 'draft'
                """,
            parameters,
        )

    def course_discard_draft_course_update_session_courses(
        self, parameters: Any = ()
    ) -> sqlite3.Cursor:
        return self._connection.execute(
            """
                UPDATE tm_session_courses SET state = 'ended', ended_at = ?
                WHERE course_id = ? AND ended_at IS NULL
                """,
            parameters,
        )

    def course_discard_draft_course_update_course_proposals(
        self, parameters: Any = ()
    ) -> sqlite3.Cursor:
        return self._connection.execute(
            """
                UPDATE tm_course_proposals SET status = 'dismissed', resolved_at = ?
                WHERE status = 'open' AND session_id IN (
                    SELECT session_id FROM tm_session_courses WHERE course_id = ?
                )
                """,
            parameters,
        )

    def course_discard_draft_course_delete_courses(self, parameters: Any = ()) -> sqlite3.Cursor:
        return self._connection.execute("DELETE FROM tm_courses WHERE course_id = ?", parameters)

    def course_record_shift_update_course_proposals(self, parameters: Any = ()) -> sqlite3.Cursor:
        return self._connection.execute(
            """
                UPDATE tm_course_proposals SET status = 'superseded', resolved_at = ?
                WHERE session_id = ? AND kind = 'shift' AND status = 'open'
                """,
            parameters,
        )

    def course_set_proposal_suggestion_update_course_proposals(
        self, updates: Any, parameters: Any = ()
    ) -> sqlite3.Cursor:
        return self._connection.execute(
            f"UPDATE tm_course_proposals SET payload_json = json_set(payload_json, {', '.join(updates)}) "  # nosec B608
            "WHERE proposal_id = ?",
            parameters,
        )

    def course_settle_proposals_update_course_proposals_2(
        self, parameters: Any = ()
    ) -> sqlite3.Cursor:
        return self._connection.execute(
            "UPDATE tm_course_proposals SET status = ?, resolved_at = ? WHERE proposal_id = ? AND status = 'open'",
            parameters,
        )

    def course_resolve_in_insert_session_courses(self, parameters: Any = ()) -> sqlite3.Cursor:
        return self._connection.execute(
            """
                INSERT INTO tm_session_courses (
                    binding_id, session_id, course_id, state, source, confirmed, origin_turn_id, created_at, resolved_at
                ) VALUES (?, ?, ?, 'bound', ?, 1, '', ?, ?)
                """,
            parameters,
        )

    def course_correct_update_session_courses(self, parameters: Any = ()) -> sqlite3.Cursor:
        return self._connection.execute(
            "UPDATE tm_session_courses SET course_id = ?, confirmed = 1, resolved_at = ? WHERE binding_id = ?",
            parameters,
        )

    def course_correct_update_course_proposals(self, parameters: Any = ()) -> sqlite3.Cursor:
        return self._connection.execute(
            """
                UPDATE tm_course_proposals SET status = 'superseded', resolved_at = ?
                WHERE binding_id = ? AND status = 'open'
                  AND kind IN ('attach_notice', 'candidates', 'create', 'upgrade')
                """,
            parameters,
        )

    def course_switch_update_session_courses(self, parameters: Any = ()) -> sqlite3.Cursor:
        return self._connection.execute(
            "UPDATE tm_session_courses SET state = 'ended', ended_at = ? WHERE binding_id = ?",
            parameters,
        )

    def course_switch_update_course_proposals(self, parameters: Any = ()) -> sqlite3.Cursor:
        return self._connection.execute(
            """
                UPDATE tm_course_proposals SET status = 'superseded', resolved_at = ?
                WHERE session_id = ? AND kind = 'shift' AND status = 'open'
                """,
            parameters,
        )

    def course_switch_insert_session_courses(self, parameters: Any = ()) -> sqlite3.Cursor:
        return self._connection.execute(
            """
                INSERT INTO tm_session_courses (
                    binding_id, session_id, course_id, state, source, confirmed, origin_turn_id, created_at, resolved_at
                ) VALUES (?, ?, ?, 'bound', 'user_switch', 1, '', ?, ?)
                """,
            parameters,
        )

    def course_decline_update_course_proposals(self, parameters: Any = ()) -> sqlite3.Cursor:
        return self._connection.execute(
            """
                UPDATE tm_course_proposals SET status = 'dismissed', resolved_at = ?
                WHERE binding_id = ? AND status = 'open' AND kind IN ('candidates', 'create', 'upgrade')
                """,
            parameters,
        )

    def course_unbind_update_session_courses(self, parameters: Any = ()) -> sqlite3.Cursor:
        return self._connection.execute(
            "UPDATE tm_session_courses SET state = 'ended', ended_at = ? WHERE binding_id = ?",
            parameters,
        )

    def course_unbind_insert_session_courses(self, parameters: Any = ()) -> sqlite3.Cursor:
        return self._connection.execute(
            """
                INSERT INTO tm_session_courses (
                    binding_id, session_id, course_id, state, source, confirmed, origin_turn_id, created_at, resolved_at
                ) VALUES (?, ?, '', 'declined', 'user_pick', 1, '', ?, ?)
                """,
            parameters,
        )

    def course_commit_turn_select_turn_proposal(self, parameters: Any = ()) -> sqlite3.Cursor:
        return self._connection.execute(
            "SELECT * FROM tm_course_proposals WHERE turn_id = ? AND session_id = ? "
            "ORDER BY created_at LIMIT 1",
            parameters,
        )

    def course_void_turn_update_course_proposals(self, parameters: Any = ()) -> sqlite3.Cursor:
        """Withdraw the still-open candidate cards a voided turn issued.

        Notices about a bound course stay; the binding survives the void.
        """
        return self._connection.execute(
            """
                UPDATE tm_course_proposals SET status = 'superseded', resolved_at = ?
                WHERE session_id = ? AND turn_id = ? AND status = 'open'
                  AND kind IN ('candidates', 'create', 'upgrade')
                """,
            parameters,
        )

    def course_void_turn_update_session_courses(self, parameters: Any = ()) -> sqlite3.Cursor:
        """End the pending binding a voided first turn opened; a bound one stays."""
        return self._connection.execute(
            """
                UPDATE tm_session_courses SET state = 'ended', ended_at = ?
                WHERE session_id = ? AND origin_turn_id = ? AND state = 'pending'
                  AND ended_at IS NULL
                """,
            parameters,
        )

    def course_unbind_update_course_proposals(self, parameters: Any = ()) -> sqlite3.Cursor:
        return self._connection.execute(
            """
                UPDATE tm_course_proposals SET status = 'superseded', resolved_at = ?
                WHERE session_id = ? AND status = 'open'
                """,
            parameters,
        )

    def course_dismiss_update_course_proposals(self, parameters: Any = ()) -> sqlite3.Cursor:
        return self._connection.execute(
            "UPDATE tm_course_proposals SET status = 'dismissed', resolved_at = ? WHERE proposal_id = ? AND status = 'open'",
            parameters,
        )

    def course_aliases_select_course_aliases(self, parameters: Any = ()) -> sqlite3.Cursor:
        return self._connection.execute(
            """
            SELECT alias FROM tm_course_aliases
            WHERE course_id = ? AND source != 'canonical'
            ORDER BY created_at, alias
            """,
            parameters,
        )

    def course_create_course_insert_courses(self, parameters: Any = ()) -> sqlite3.Cursor:
        return self._connection.execute(
            """
                    INSERT INTO tm_courses (
                        course_id, user_id, discipline, discipline_sub, canonical_name, name_key, path_id,
                        path_status, kind, books_json, status, origin, revision, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'active', ?, 1, ?, ?)
                    """,
            parameters,
        )

    def course_adopt_path_select_courses(self, parameters: Any = ()) -> sqlite3.Cursor:
        return self._connection.execute("SELECT 1 FROM tm_courses WHERE path_id = ?", parameters)

    def course_bind_path_members_insert_session_courses(
        self, parameters: Any = ()
    ) -> sqlite3.Cursor:
        return self._connection.execute(
            """
                    INSERT INTO tm_session_courses (
                        binding_id, session_id, course_id, state, source, confirmed, origin_turn_id,
                        created_at, resolved_at
                    ) VALUES (?, ?, ?, 'bound', 'legacy_upgrade', 1, '', ?, ?)
                    """,
            parameters,
        )

    def course_update_course_update_course_aliases(self, parameters: Any = ()) -> sqlite3.Cursor:
        return self._connection.execute(
            "UPDATE tm_course_aliases SET source = 'user' WHERE course_id = ? AND source = 'canonical'",
            parameters,
        )

    def course_update_course_delete_course_aliases(self, parameters: Any = ()) -> sqlite3.Cursor:
        return self._connection.execute(
            "DELETE FROM tm_course_aliases WHERE course_id = ? AND alias_key = ?", parameters
        )

    def course_update_course_update_courses_2(self, parameters: Any = ()) -> sqlite3.Cursor:
        return self._connection.execute(
            "UPDATE tm_courses SET canonical_name = ?, name_key = ? WHERE course_id = ?", parameters
        )

    def course_set_status_update_courses(self, parameters: Any = ()) -> sqlite3.Cursor:
        return self._connection.execute(
            "UPDATE tm_courses SET revision = revision + 1, updated_at = ? WHERE course_id = ?",
            parameters,
        )

    def course_mark_outline_prompted_update_courses(self, parameters: Any = ()) -> sqlite3.Cursor:
        return self._connection.execute(
            "UPDATE tm_courses SET outline_prompted_at = ? WHERE course_id = ?", parameters
        )

    def course_sync_books_update_courses(self, parameters: Any = ()) -> sqlite3.Cursor:
        return self._connection.execute(
            "UPDATE tm_courses SET books_json = ?, updated_at = ? WHERE course_id = ?", parameters
        )

    def course_confirm_path_update_courses(self, parameters: Any = ()) -> sqlite3.Cursor:
        return self._connection.execute(
            """
                    UPDATE tm_courses SET path_status = 'final', revision = revision + 1, updated_at = ?
                    WHERE course_id = ?
                    """,
            parameters,
        )

    def course_is_legacy_plan_select_courses(self, parameters: Any = ()) -> sqlite3.Cursor:
        return self._connection.execute("SELECT 1 FROM tm_courses WHERE path_id = ?", parameters)

    def course_open_binding_select_session_courses(self, parameters: Any = ()) -> sqlite3.Cursor:
        return self._connection.execute(
            "SELECT * FROM tm_session_courses WHERE session_id = ? AND ended_at IS NULL", parameters
        )

    def course_course_path_select_courses(self, parameters: Any = ()) -> sqlite3.Cursor:
        return self._connection.execute(
            "SELECT path_id FROM tm_courses WHERE course_id = ?", parameters
        )

    def course_switch_update_course_proposals_2(self, parameters: Any = ()) -> sqlite3.Cursor:
        return self._connection.execute(
            "UPDATE tm_course_proposals SET status = 'accepted', resolved_at = ? WHERE proposal_id = ? AND status = 'open'",
            parameters,
        )

    def course_decline_insert_session_courses(self, parameters: Any = ()) -> sqlite3.Cursor:
        return self._connection.execute(
            """
                    INSERT INTO tm_session_courses (
                        binding_id, session_id, course_id, state, source, confirmed, origin_turn_id, created_at
                    ) VALUES (?, ?, '', 'declined', 'user_pick', 1, '', ?)
                    """,
            parameters,
        )

    def course_decline_update_session_courses(self, parameters: Any = ()) -> sqlite3.Cursor:
        return self._connection.execute(
            "UPDATE tm_session_courses SET state = 'declined', confirmed = 1, resolved_at = ? WHERE binding_id = ?",
            parameters,
        )

    def course_decline_update_course_proposals_2(self, parameters: Any = ()) -> sqlite3.Cursor:
        return self._connection.execute(
            "UPDATE tm_course_proposals SET status = 'dismissed', resolved_at = ? WHERE proposal_id = ? AND status = 'open'",
            parameters,
        )

    def course_get_course_select_courses(self, parameters: Any = ()) -> sqlite3.Cursor:
        return self._connection.execute("SELECT * FROM tm_courses WHERE course_id = ?", parameters)

    def course_course_for_path_select_courses(self, parameters: Any = ()) -> sqlite3.Cursor:
        return self._connection.execute("SELECT * FROM tm_courses WHERE path_id = ?", parameters)

    def course_list_courses_select_courses(
        self, where: Any, parameters: Any = ()
    ) -> sqlite3.Cursor:
        return self._connection.execute(
            f"SELECT * FROM tm_courses {where} ORDER BY updated_at DESC, course_id", parameters
        )

    def course_lookup_select_course_aliases(self, parameters: Any = ()) -> sqlite3.Cursor:
        return self._connection.execute(
            """
                SELECT course_id, source FROM tm_course_aliases
                WHERE discipline = ? AND alias_key = ?
                """,
            parameters,
        )

    def course_lookup_select_course_aliases_2(self, parameters: Any = ()) -> sqlite3.Cursor:
        return self._connection.execute(
            """
                SELECT DISTINCT course_id FROM tm_course_aliases
                WHERE discipline = ? AND (instr(alias_key, ?) > 0 OR instr(?, alias_key) > 0)
                """,
            parameters,
        )

    def course_collision_select_course_aliases(self, parameters: Any = ()) -> sqlite3.Cursor:
        return self._connection.execute(
            """
                SELECT c.* FROM tm_course_aliases a JOIN tm_courses c ON c.course_id = a.course_id
                WHERE a.discipline = ? AND a.alias_key = ? AND a.course_id != ?
                LIMIT 1
                """,
            parameters,
        )

    def course_update_course_select_courses(self, parameters: Any = ()) -> sqlite3.Cursor:
        return self._connection.execute("SELECT * FROM tm_courses WHERE course_id = ?", parameters)

    def course_update_course_delete_course_aliases_2(self, parameters: Any = ()) -> sqlite3.Cursor:
        return self._connection.execute(
            "DELETE FROM tm_course_aliases WHERE course_id = ? AND alias_key = ? AND source != 'canonical'",
            parameters,
        )

    def course_set_status_select_courses(self, parameters: Any = ()) -> sqlite3.Cursor:
        return self._connection.execute("SELECT * FROM tm_courses WHERE course_id = ?", parameters)

    def course_mark_outline_prompted_select_courses(self, parameters: Any = ()) -> sqlite3.Cursor:
        return self._connection.execute("SELECT * FROM tm_courses WHERE course_id = ?", parameters)

    def course_sync_books_select_courses(self, parameters: Any = ()) -> sqlite3.Cursor:
        return self._connection.execute(
            "SELECT course_id, books_json FROM tm_courses WHERE path_id = ?", parameters
        )

    def course_advance_on_build_select_courses(self, parameters: Any = ()) -> sqlite3.Cursor:
        return self._connection.execute("SELECT * FROM tm_courses WHERE path_id = ?", parameters)

    def course_confirm_path_select_courses(self, parameters: Any = ()) -> sqlite3.Cursor:
        return self._connection.execute("SELECT * FROM tm_courses WHERE course_id = ?", parameters)

    def course_discard_draft_course_select_courses(self, parameters: Any = ()) -> sqlite3.Cursor:
        return self._connection.execute("SELECT * FROM tm_courses WHERE course_id = ?", parameters)

    def course_session_view_select_course_proposals(self, parameters: Any = ()) -> sqlite3.Cursor:
        return self._connection.execute(
            "SELECT * FROM tm_course_proposals WHERE session_id = ? ORDER BY created_at, proposal_id",
            parameters,
        )

    def course_get_proposal_select_course_proposals(self, parameters: Any = ()) -> sqlite3.Cursor:
        return self._connection.execute(
            "SELECT * FROM tm_course_proposals WHERE proposal_id = ?", parameters
        )

    def course_commit_turn_insert_session_courses(self, parameters: Any = ()) -> sqlite3.Cursor:
        return self._connection.execute(
            """
                        INSERT INTO tm_session_courses (
                            binding_id, session_id, course_id, state, source, confirmed, origin_turn_id,
                            created_at, resolved_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
            parameters,
        )

    def course_commit_turn_update_session_courses(self, parameters: Any = ()) -> sqlite3.Cursor:
        return self._connection.execute(
            "UPDATE tm_session_courses SET origin_turn_id = ? WHERE binding_id = ?", parameters
        )

    def course_has_dismissed_shift_select_course_proposals(
        self, parameters: Any = ()
    ) -> sqlite3.Cursor:
        return self._connection.execute(
            """
                SELECT 1 FROM tm_course_proposals
                WHERE binding_id = ? AND kind = 'shift' AND status = 'dismissed'
                  AND json_extract(payload_json, '$.candidates[0].course_id') = ?
                LIMIT 1
                """,
            parameters,
        )

    def course_active_course_select_courses(self, parameters: Any = ()) -> sqlite3.Cursor:
        return self._connection.execute("SELECT * FROM tm_courses WHERE course_id = ?", parameters)

    def course_dismiss_select_course_proposals(self, parameters: Any = ()) -> sqlite3.Cursor:
        return self._connection.execute(
            "SELECT * FROM tm_course_proposals WHERE proposal_id = ? AND session_id = ?", parameters
        )

    def course_update_course_select_courses_2(self, parameters: Any = ()) -> sqlite3.Cursor:
        return self._connection.execute("SELECT * FROM tm_courses WHERE course_id = ?", parameters)

    def course_set_status_select_courses_2(self, parameters: Any = ()) -> sqlite3.Cursor:
        return self._connection.execute("SELECT * FROM tm_courses WHERE course_id = ?", parameters)

    def course_mark_outline_prompted_select_courses_2(self, parameters: Any = ()) -> sqlite3.Cursor:
        return self._connection.execute("SELECT * FROM tm_courses WHERE course_id = ?", parameters)

    def course_confirm_path_select_courses_2(self, parameters: Any = ()) -> sqlite3.Cursor:
        return self._connection.execute("SELECT * FROM tm_courses WHERE course_id = ?", parameters)

    def course_commit_turn_update_course_proposals(self, parameters: Any = ()) -> sqlite3.Cursor:
        return self._connection.execute(
            """
                            UPDATE tm_course_proposals
                            SET turn_id = ?, payload_json = json_set(payload_json, '$.turn_id', ?)
                            WHERE proposal_id = ?
                            """,
            parameters,
        )

    def course_books_for_turn_select_courses(self, parameters: Any = ()) -> sqlite3.Cursor:
        return self._connection.execute("SELECT * FROM tm_courses WHERE course_id = ?", parameters)

    def course_dismiss_select_course_proposals_2(self, parameters: Any = ()) -> sqlite3.Cursor:
        return self._connection.execute(
            "SELECT * FROM tm_course_proposals WHERE proposal_id = ?", parameters
        )

    def course_lookup_select_courses(self, parameters: Any = ()) -> sqlite3.Cursor:
        return self._connection.execute("SELECT * FROM tm_courses WHERE course_id = ?", parameters)

    def course_lookup_select_courses_2(self, parameters: Any = ()) -> sqlite3.Cursor:
        return self._connection.execute("SELECT * FROM tm_courses WHERE course_id = ?", parameters)

    def course_create_course_select_courses(self, parameters: Any = ()) -> sqlite3.Cursor:
        return self._connection.execute("SELECT * FROM tm_courses WHERE course_id = ?", parameters)

    def course_update_course_select_course_aliases(self, parameters: Any = ()) -> sqlite3.Cursor:
        return self._connection.execute(
            "SELECT alias_key FROM tm_course_aliases WHERE course_id = ?", parameters
        )

    def course_archived_path_ids_select_courses(self, parameters: Any = ()) -> sqlite3.Cursor:
        return self._connection.execute(
            "SELECT path_id FROM tm_courses WHERE status = 'archived'", parameters
        )

    def course_session_view_select_courses(self, parameters: Any = ()) -> sqlite3.Cursor:
        return self._connection.execute("SELECT * FROM tm_courses WHERE course_id = ?", parameters)

    def course_commit_turn_select_course_proposals(self, parameters: Any = ()) -> sqlite3.Cursor:
        return self._connection.execute(
            """
                        SELECT * FROM tm_course_proposals
                        WHERE binding_id = ? AND turn_id = ? AND kind != 'shift'
                        ORDER BY created_at
                        """,
            parameters,
        )

    def course_create_course_select_courses_2(self, parameters: Any = ()) -> sqlite3.Cursor:
        return self._connection.execute("SELECT 1 FROM tm_courses WHERE path_id = ?", parameters)

    def course_commit_turn_select_course_proposals_2(self, parameters: Any = ()) -> sqlite3.Cursor:
        return self._connection.execute(
            "SELECT * FROM tm_course_proposals WHERE proposal_id = ?", parameters
        )

    def teaching_events_select_deleted_sessions(
        self, source: Any, where: Any, parameters: Any = ()
    ) -> sqlite3.Cursor:
        return self._connection.execute(
            f"""
                        SELECT e.*, e.session_id IN (SELECT session_id FROM tm_deleted_sessions) AS session_deleted
                        FROM {source} AS e {where}
                        ORDER BY e.created_at, e.id LIMIT ?
                        """,
            parameters,
        )

    def _aliases(self, course_id: str) -> list[str]:
        rows = self.course_aliases_select_course_aliases((course_id,)).fetchall()
        return [str(row["alias"]) for row in rows]

    def _course(self, row: sqlite3.Row | None) -> Course | None:
        if row is None:
            return None
        try:
            from deeptutor.learning.course_books import CourseBooks

            books = CourseBooks.resolve(
                json.loads(row["books_json"] or "[]"), owner_id=row["user_id"]
            )
        except (TypeError, ValueError):
            books = []
        return Course(
            course_id=row["course_id"],
            discipline=row["discipline"],
            discipline_sub=row["discipline_sub"],
            canonical_name=row["canonical_name"],
            aliases=self._aliases(row["course_id"]),
            path_id=row["path_id"],
            path_status=row["path_status"],
            kind=row["kind"],
            books=books,
            status=row["status"],
            origin=row["origin"],
            revision=int(row["revision"]),
            created_at=float(row["created_at"]),
            updated_at=float(row["updated_at"]),
            outline_prompted_at=None
            if row["outline_prompted_at"] is None
            else float(row["outline_prompted_at"]),
        )

    @staticmethod
    def _binding(row: sqlite3.Row | None) -> CourseBinding | None:
        if row is None:
            return None
        return CourseBinding(
            binding_id=row["binding_id"],
            session_id=row["session_id"],
            course_id=row["course_id"],
            state=row["state"],
            source=row["source"],
            confirmed=bool(row["confirmed"]),
            origin_turn_id=row["origin_turn_id"],
            created_at=float(row["created_at"]),
            resolved_at=None if row["resolved_at"] is None else float(row["resolved_at"]),
            ended_at=None if row["ended_at"] is None else float(row["ended_at"]),
        )

    @staticmethod
    def _proposal(row: sqlite3.Row | None) -> CourseProposal | None:
        if row is None:
            return None
        try:
            payload = json.loads(row["payload_json"] or "{}")
        except (TypeError, ValueError):
            payload = {}
        payload.update(
            {
                "proposal_id": row["proposal_id"],
                "session_id": row["session_id"],
                "turn_id": row["turn_id"],
                "binding_id": row["binding_id"],
                "kind": row["kind"],
                "status": row["status"],
            }
        )
        return CourseProposal.model_validate(payload)

    @staticmethod
    def _payload_json(proposal: CourseProposal) -> str:
        payload = proposal.wire()
        payload.pop("status", None)
        return json.dumps(payload, ensure_ascii=False)

    def _collision(
        self, discipline: str, keys: Iterable[str], *, exclude_course_id: str = ""
    ) -> Course | None:
        for key in keys:
            row = self.course_collision_select_course_aliases(
                (discipline, key, exclude_course_id)
            ).fetchone()
            if row is not None:
                return self._course(row)
        return None

    @classmethod
    def _alias_entries(
        cls,
        aliases: Iterable[Any],
        *,
        exclude: set[str],
        max_name_chars: int | None = None,
        max_aliases: int | None = None,
    ) -> list[tuple[str, str]]:
        name_limit = cls.MAX_NAME_CHARS if max_name_chars is None else max_name_chars
        alias_limit = cls.MAX_ALIASES if max_aliases is None else max_aliases
        entries: list[tuple[str, str]] = []
        seen = set(exclude)
        for raw in aliases:
            alias = str(raw or "").strip()[:name_limit]
            key = CourseNameKey.of(alias)
            if not key or key in seen:
                continue
            seen.add(key)
            entries.append((alias, key))
        if len(entries) > alias_limit:
            raise InvalidCourseInputError(f"at most {alias_limit} aliases")
        return entries

    def _insert_alias(
        self,
        course_id: str,
        user_id: str,
        discipline: str,
        alias: str,
        key: str,
        source: str,
        now: float,
    ) -> None:
        self.course_insert_alias_insert_course_aliases(
            (course_id, user_id, discipline, alias, key, source, now)
        )

    def _open_binding(self, session_id: str) -> CourseBinding | None:
        row = self.course_open_binding_select_session_courses((session_id,)).fetchone()
        return self._binding(row)

    def _course_path(self, course_id: str) -> str:
        row = self.course_course_path_select_courses((course_id,)).fetchone()
        return str(row["path_id"]) if row is not None else ""

    def _insert_proposal(self, proposal: CourseProposal, jev: dict[str, Any], now: float) -> None:
        self.course_insert_proposal_insert_course_proposals(
            (
                proposal.proposal_id,
                proposal.session_id,
                proposal.turn_id,
                proposal.binding_id,
                proposal.kind,
                self._payload_json(proposal),
                json.dumps(jev, ensure_ascii=False, allow_nan=False),
                proposal.status,
                now,
            )
        )

    def _settle_proposals(
        self, binding_id: str, proposal_id: str, *, status: str, kinds: tuple[str, ...], now: float
    ) -> None:
        if proposal_id:
            self.course_settle_proposals_update_course_proposals_2((status, now, proposal_id))
        placeholders = ", ".join(("?" for _ in kinds))
        self.course_settle_proposals_update_course_proposals(
            placeholders, (now, binding_id, *kinds, proposal_id)
        )

    def _is_legacy_plan(self, path_id: str) -> bool:
        if not path_id:
            return False
        row = (
            PathRepository(self._connection)
            .course_is_legacy_plan_select_paths((path_id,))
            .fetchone()
        )
        if row is None or row["owner_session_id"]:
            return False
        if self.course_is_legacy_plan_select_courses((path_id,)).fetchone():
            return False
        return not self._is_scratch(row["state_json"])

    def get_course(self, course_id: str) -> Course | None:
        row = self.course_get_course_select_courses((str(course_id),)).fetchone()
        return self._course(row)

    def course_for_path(self, path_id: str) -> Course | None:
        row = self.course_course_for_path_select_courses((str(path_id),)).fetchone()
        return self._course(row)

    def list_courses(
        self, *, q: str = "", discipline: str = "", status: str = "active"
    ) -> list[Course]:
        clauses: list[str] = []
        params: list[Any] = []
        if status:
            clauses.append("status = ?")
            params.append(status)
        if discipline:
            clauses.append("discipline = ?")
            params.append(discipline)
        query_key = CourseNameKey.of(q)
        if query_key:
            clauses.append(
                "course_id IN (SELECT course_id FROM tm_course_aliases WHERE instr(alias_key, ?) > 0)"
            )
            params.append(query_key)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        rows = self.course_list_courses_select_courses(where, tuple(params)).fetchall()
        return [item for item in (self._course(row) for row in rows) if item is not None]

    def lookup(self, name: str, discipline: str) -> dict[str, Any]:
        """Query before create: the exact canonical hit, an alias hit, and similar names."""
        key = CourseNameKey.require(name)
        discipline = CourseVocabulary.require_discipline(discipline)
        hits = self.course_lookup_select_course_aliases((discipline, key)).fetchall()
        exact = alias_hit = None
        for hit in hits:
            course = self._course(self.course_lookup_select_courses((hit["course_id"],)).fetchone())
            if hit["source"] == "canonical":
                exact = course
            else:
                alias_hit = course
        seen = {course.course_id for course in (exact, alias_hit) if course is not None}
        rows = self.course_lookup_select_course_aliases_2((discipline, key, key)).fetchall()
        similar: list[Course] = []
        for row in rows:
            if row["course_id"] in seen:
                continue
            course = self._course(
                self.course_lookup_select_courses_2((row["course_id"],)).fetchone()
            )
            if course is not None:
                similar.append(course)
        return {"exact": exact, "alias_hit": alias_hit, "similar": similar[:5]}

    def archived_path_ids(self) -> set[str]:
        return {
            str(row["path_id"]) for row in self.course_archived_path_ids_select_courses().fetchall()
        }

    def mark_outline_prompted(self, course_id: str) -> Course:
        """Record the one-time outline prompt. Idempotent: an existing value is kept."""
        row = self.course_mark_outline_prompted_select_courses((str(course_id),)).fetchone()
        if row is None:
            raise CourseNotFoundError(f"no course {course_id!r}")
        if row["outline_prompted_at"] is None:
            self.course_mark_outline_prompted_update_courses((time.time(), str(course_id)))
            row = self.course_mark_outline_prompted_select_courses_2((str(course_id),)).fetchone()
        course = self._course(row)
        assert course is not None
        return course

    def sync_books(self, path_id: str, books: Iterable[Any]) -> list[dict[str, Any]] | None:
        """Write ``books`` of the course whose path is ``path_id``; nothing else changes.

        Returns the stored list, or ``None`` when the path belongs to no course. ``revision`` is not bumped:
        the list is derived from the topic sources, and a learner's pending rename must not conflict on it.
        """
        from deeptutor.learning.course_books import CourseBooks

        entries = CourseBooks.entries(books, limit=self.MAX_BOOKS)
        row = self.course_sync_books_select_courses((str(path_id),)).fetchone()
        if row is None:
            return None
        payload = json.dumps(entries, ensure_ascii=False)
        if payload != (row["books_json"] or "[]"):
            self.course_sync_books_update_courses((payload, time.time(), row["course_id"]))
        return entries

    def advance_on_build(self, path_id: str) -> Course | None:
        """The first successful ``mastery_build``: draft -> designing. Any other status is kept."""
        self.course_advance_on_build_update_courses((time.time(), str(path_id)))
        row = self.course_advance_on_build_select_courses((str(path_id),)).fetchone()
        return self._course(row)

    def open_binding(self, session_id: str) -> CourseBinding | None:
        return self._open_binding(str(session_id or ""))

    def get_proposal(self, proposal_id: str) -> tuple[CourseProposal, dict[str, Any]] | None:
        row = self.course_get_proposal_select_course_proposals((proposal_id,)).fetchone()
        proposal = self._proposal(row)
        if proposal is None or row is None:
            return None
        try:
            jev = json.loads(row["jev_json"] or "{}")
        except (TypeError, ValueError):
            jev = {}
        return (proposal, jev)

    def has_dismissed_shift(self, binding_id: str, course_id: str) -> bool:
        """A shift card the learner dismissed for this target is not raised again."""
        row = self.course_has_dismissed_shift_select_course_proposals(
            (binding_id, course_id)
        ).fetchone()
        return row is not None

    def dismiss(self, session_id: str, proposal_id: str) -> CourseProposal:
        now = time.time()
        row = self.course_dismiss_select_course_proposals((proposal_id, session_id)).fetchone()
        if row is None:
            raise ProposalNotFoundError(f"no proposal {proposal_id!r} in this conversation")
        self.course_dismiss_update_course_proposals((now, proposal_id))
        proposal = self._proposal(
            self.course_dismiss_select_course_proposals_2((proposal_id,)).fetchone()
        )
        assert proposal is not None
        return proposal

    def record_shift(self, proposal: CourseProposal, jev: dict[str, Any]) -> CourseProposal:
        """Persist a shift proposal; an older open one of the conversation is superseded (one open per chat)."""
        now = time.time()
        self.course_record_shift_update_course_proposals((now, proposal.session_id))
        self._insert_proposal(proposal, jev, now)
        return proposal

    def set_proposal_suggestion(
        self, proposal_id: str, *, name: str = "", discipline: str = ""
    ) -> None:
        updates: list[str] = []
        params: list[Any] = []
        if name:
            updates.append("'$.suggested_name', ?")
            params.append(name)
        if discipline:
            updates.append("'$.suggested_discipline', ?")
            params.append(discipline)
        if not updates:
            return
        self.course_set_proposal_suggestion_update_course_proposals(updates, (*params, proposal_id))

    def is_legacy_plan_path(self, path_id: str) -> bool:
        """A path with a knowledge-point module, owned by no conversation, and not yet a course's path."""
        return self._is_legacy_plan(str(path_id or ""))

    def legacy_plan_paths(self) -> list[dict[str, Any]]:
        rows = PathRepository(self._connection).course_legacy_plan_paths_select_paths().fetchall()
        found: list[dict[str, Any]] = []
        for row in rows:
            path_id = str(row["path_id"])
            if not self._is_legacy_plan(path_id):
                continue
            try:
                state = json.loads(row["state_json"] or "{}")
            except (TypeError, ValueError):
                state = {}
            members = [
                str(item["session_id"])
                for item in PathRepository(self._connection)
                .course_legacy_plan_paths_select_path_sessions((path_id,))
                .fetchall()
            ]
            meta = (
                PathRepository(self._connection)
                .course_legacy_plan_paths_select_topic_meta((path_id,))
                .fetchone()
            )
            found.append(
                {
                    "path_id": path_id,
                    "name": str(state.get("name") or ""),
                    "goal": str(meta["goal"] or "") if meta is not None else "",
                    "modules": [
                        str(module.get("name") or "")
                        for module in state.get("modules") or []
                        if isinstance(module, dict)
                    ],
                    "sessions": members,
                }
            )
        return found

    def select_choice_rows(self, parameters: Any = ()) -> sqlite3.Cursor:
        return self._connection.execute(
            "SELECT candidate_id, checked, updated_at FROM tm_course_draft_choices WHERE path_id = ?",
            parameters,
        )

    def upsert_choices(self, parameters: Any = ()) -> sqlite3.Cursor:
        return self._connection.executemany(
            "\n                INSERT INTO tm_course_draft_choices (path_id, candidate_id, checked, updated_at)\n                VALUES (?, ?, ?, ?)\n                ON CONFLICT(path_id, candidate_id) DO UPDATE SET\n                    checked = excluded.checked, updated_at = excluded.updated_at\n                ",
            parameters,
        )

    def select_jev(self, parameters: Any = ()) -> sqlite3.Cursor:
        return self._connection.execute(
            "SELECT question_key, p FROM tm_course_draft_jev WHERE path_id = ?", parameters
        )

    def upsert_jev(self, parameters: Any = ()) -> sqlite3.Cursor:
        return self._connection.executemany(
            "\n                INSERT INTO tm_course_draft_jev (path_id, question_key, p, asked_at)\n                VALUES (?, ?, ?, ?)\n                ON CONFLICT(path_id, question_key) DO UPDATE SET\n                    p = excluded.p, asked_at = excluded.asked_at\n                ",
            parameters,
        )

    def clear_choice(self, parameters: Any = ()) -> sqlite3.Cursor:
        return self._connection.execute(
            "DELETE FROM tm_course_draft_choices WHERE path_id = ? AND candidate_id = ?", parameters
        )

    def upsert_source_choices(self, parameters: Any = ()) -> sqlite3.Cursor:
        return self._connection.executemany(
            "\n                    INSERT INTO tm_course_draft_choices (path_id, candidate_id, checked, updated_at)\n                    VALUES (?, ?, ?, ?)\n                    ON CONFLICT(path_id, candidate_id) DO UPDATE SET\n                        checked = excluded.checked, updated_at = excluded.updated_at\n                    ",
            parameters,
        )

    def select_versions(self, parameters: Any = ()) -> sqlite3.Cursor:
        return self._connection.execute(
            "SELECT version, author, summary, snapshot_json, created_at\n               FROM tm_course_draft_versions\n               WHERE path_id = ? ORDER BY version ASC",
            parameters,
        )

    def select_path_course_name(self, parameters: Any = ()) -> sqlite3.Cursor:
        return self._connection.execute(
            "SELECT canonical_name FROM tm_courses WHERE path_id = ?", parameters
        )

    def insert_version(self, parameters: Any = ()) -> sqlite3.Cursor:
        return self._connection.execute(
            "INSERT INTO tm_course_draft_versions\n               (path_id, version, author, summary, snapshot_json, created_at)\n               VALUES (?, ?, ?, ?, ?, ?)",
            parameters,
        )

    def select_latest_version_snapshot(self, parameters: Any = ()) -> sqlite3.Cursor:
        return self._connection.execute(
            "SELECT version, snapshot_json FROM tm_course_draft_versions\n               WHERE path_id = ? ORDER BY version DESC LIMIT 1",
            parameters,
        )

    def insert_standalone_version(self, parameters: Any = ()) -> sqlite3.Cursor:
        return self._connection.execute(
            "INSERT INTO tm_course_draft_versions\n                       (path_id, version, author, summary, snapshot_json, created_at)\n                       VALUES (?, ?, ?, ?, ?, ?)",
            parameters,
        )

    def select_latest_version_number(self, parameters: Any = ()) -> sqlite3.Cursor:
        return self._connection.execute(
            "SELECT COALESCE(MAX(version), 0) AS latest\n                       FROM tm_course_draft_versions WHERE path_id = ?",
            parameters,
        )

    def select_latest_version(self, parameters: Any = ()) -> sqlite3.Cursor:
        return self._connection.execute(
            "SELECT version, author, summary, snapshot_json, created_at\n                   FROM tm_course_draft_versions\n                   WHERE path_id = ? ORDER BY version DESC LIMIT 1",
            parameters,
        )

    def select_version(self, parameters: Any = ()) -> sqlite3.Cursor:
        return self._connection.execute(
            "SELECT version, author, summary, snapshot_json, created_at\n                   FROM tm_course_draft_versions WHERE path_id = ? AND version = ?",
            parameters,
        )

    def select_current_version_number(self, parameters: Any = ()) -> sqlite3.Cursor:
        return self._connection.execute(
            "SELECT COALESCE(MAX(version), 0) AS latest FROM tm_course_draft_versions WHERE path_id = ?",
            parameters,
        )

    def select_restore_version(self, parameters: Any = ()) -> sqlite3.Cursor:
        return self._connection.execute(
            "SELECT version, author, summary, snapshot_json, created_at\n                   FROM tm_course_draft_versions WHERE path_id = ? AND version = ?",
            parameters,
        )

    def demote_canonical_alias(self, parameters: Any = ()) -> sqlite3.Cursor:
        return self._connection.execute(
            "UPDATE tm_course_aliases SET source = 'user' WHERE course_id = ? AND source = 'canonical'",
            parameters,
        )

    def delete_restore_alias(self, parameters: Any = ()) -> sqlite3.Cursor:
        return self._connection.execute(
            "DELETE FROM tm_course_aliases WHERE course_id = ? AND alias_key = ?", parameters
        )

    def restore_name(self, parameters: Any = ()) -> sqlite3.Cursor:
        return self._connection.execute(
            "UPDATE tm_courses SET canonical_name = ?, name_key = ? WHERE course_id = ?", parameters
        )

    def select_restore_course(self, parameters: Any = ()) -> sqlite3.Cursor:
        return self._connection.execute("SELECT * FROM tm_courses WHERE path_id = ?", parameters)

    def select_attachment_attempts(self, parameters: Any = ()) -> sqlite3.Cursor:
        return self._connection.execute(
            "SELECT checked FROM tm_course_draft_choices WHERE path_id = ? AND candidate_id = ?",
            parameters,
        )

    def set_attachment_attempts(self, parameters: Any = ()) -> sqlite3.Cursor:
        return self._connection.execute(
            "\n                INSERT INTO tm_course_draft_choices (path_id, candidate_id, checked, updated_at)\n                VALUES (?, ?, ?, ?)\n                ON CONFLICT(path_id, candidate_id) DO UPDATE SET\n                    checked = excluded.checked, updated_at = excluded.updated_at\n                ",
            parameters,
        )

    def session_map(self):
        self._connection.row_factory = sqlite3.Row
        courses = [
            {
                "course_id": str(row["course_id"]),
                "name": str(row["canonical_name"]),
                "discipline": str(row["discipline"]),
                "path_id": str(row["path_id"]),
                "path_status": str(row["path_status"]),
                "status": str(row["status"]),
                "updated_at": float(row["updated_at"]),
            }
            for row in self._connection.execute(
                f"SELECT {', '.join(('course_id', 'canonical_name', 'discipline', 'path_id', 'path_status', 'status', 'updated_at'))} FROM tm_courses "  # nosec B608 - fixed columns
                "ORDER BY updated_at DESC, course_id"
            ).fetchall()
        ]
        bound = {
            str(row["session_id"]): str(row["course_id"]) if row["state"] == "bound" else ""
            for row in self._connection.execute(
                "SELECT session_id, course_id, state FROM tm_session_courses WHERE ended_at IS NULL"
            ).fetchall()
        }
        return courses, bound

    def dependency_session_ids(self):
        if not self._connection.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='tm_session_courses'"
        ).fetchone():
            return set()
        return {
            str(row[0])
            for row in self._connection.execute("SELECT session_id FROM tm_session_courses")
        }

    def has_alias(self, key: str, *, discipline: str) -> bool:
        return (
            self._connection.execute(
                "SELECT 1 FROM tm_course_aliases WHERE discipline = ? AND alias_key = ?",
                (discipline, key),
            ).fetchone()
            is not None
        )

    def alias_matches(self, key: str, *, discipline: str | None = None) -> list[dict[str, Any]]:
        sql = (
            "SELECT c.course_id, c.path_id, c.discipline, c.status, c.path_status, a.source "
            "FROM tm_course_aliases a JOIN tm_courses c ON c.course_id = a.course_id "
            "WHERE a.alias_key = ?"
        )
        params = (key,)
        if discipline is not None:
            sql += " AND a.discipline = ?"
            params += (discipline,)
        sql += " ORDER BY c.course_id"
        return [dict(row) for row in self._connection.execute(sql, params).fetchall()]

    def active_courses_with_aliases(self):
        return [
            dict(row)
            for row in self._connection.execute(
                "SELECT c.course_id, c.path_id, c.discipline, c.status, c.path_status, a.alias_key "
                "FROM tm_courses c LEFT JOIN tm_course_aliases a ON a.course_id = c.course_id "
                "WHERE c.status = 'active' ORDER BY c.course_id, a.alias_key"
            ).fetchall()
        ]

    URL_TABLES = {
        "tm_deleted_sessions",
        "tm_course_proposals",
        "tm_course_draft_jev",
        "tm_course_aliases",
        "tm_course_draft_choices",
        "tm_course_draft_versions",
        "tm_courses",
        "tm_session_courses",
    }

    def rebind_workspace_urls(self, table, name, target_id):
        from deeptutor.services.workspace.references import rebind_local_urls

        if table not in self.URL_TABLES:
            raise ValueError(table)
        quoted = '"' + table.replace('"', '""') + '"'
        column = '"' + name.replace('"', '""') + '"'
        values = self._connection.execute(
            f"SELECT DISTINCT {column} FROM {quoted} WHERE {column} LIKE '%/files/%'"
        ).fetchall()
        for (value,) in values:
            updated = rebind_local_urls(value, target_id)
            if updated != value:
                self._connection.execute(
                    f"UPDATE {quoted} SET {column}=? WHERE {column}=?",
                    (updated, value),
                )
