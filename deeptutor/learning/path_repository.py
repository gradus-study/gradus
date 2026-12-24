# Modified by the Gradus project, 2026.
"""Connection-bound persistence of paths and their dependent records."""

from __future__ import annotations

import hashlib
import json
import sqlite3
import time
from typing import Any

from deeptutor.learning.models import (
    InteractionStatus,
    LearningEvidence,
    LearningProgress,
    MasteryEvent,
    MasteryInteraction,
    MasteryTopic,
    ReviewStrategyTemplate,
    TopicMetadata,
    TopicSource,
)

_ACTIVE_INTERACTION_STATES = (
    InteractionStatus.REGISTERED.value,
    InteractionStatus.AWAITING_INPUT.value,
    InteractionStatus.ANSWERED.value,
)
_ALLOWED_INTERACTION_TRANSITIONS: dict[InteractionStatus, frozenset[InteractionStatus]] = {
    InteractionStatus.REGISTERED: frozenset(InteractionStatus),
    InteractionStatus.AWAITING_INPUT: frozenset(
        {
            InteractionStatus.AWAITING_INPUT,
            InteractionStatus.ANSWERED,
            InteractionStatus.GRADED,
            InteractionStatus.ABANDONED,
        }
    ),
    InteractionStatus.ANSWERED: frozenset(
        {
            InteractionStatus.ANSWERED,
            InteractionStatus.GRADED,
            InteractionStatus.ABANDONED,
        }
    ),
    InteractionStatus.GRADED: frozenset({InteractionStatus.GRADED}),
    InteractionStatus.ABANDONED: frozenset({InteractionStatus.ABANDONED}),
}


class LearningStoreError(RuntimeError):
    """Base error for durable mastery state operations."""


class LearningConflictError(LearningStoreError):
    """Raised when a stale aggregate revision attempts to overwrite a path."""

    def __init__(self, path_id: str, expected: int, actual: int) -> None:
        self.path_id = path_id
        self.expected = expected
        self.actual = actual
        super().__init__(
            f"Course {path_id!r} changed concurrently "
            f"(expected revision {expected}, current revision {actual})"
        )


class PathRepository:
    """Borrow one connection; the caller owns transaction scope and notifications."""

    def __init__(self, connection: sqlite3.Connection) -> None:
        self._connection = connection

    @staticmethod
    def _validate_id(book_id: str) -> str:
        value = str(book_id or "")
        if not value or "/" in value or "\\" in value or ".." in value or ":" in value:
            raise ValueError(f"Invalid book_id: {book_id!r}")
        return value

    @classmethod
    def _progress_from_row(cls, row: sqlite3.Row) -> LearningProgress:
        state = json.loads(row["state_json"])
        legacy_cursor = {
            key: state.pop(key) for key in ("current_module_id", "current_kp_index") if key in state
        }
        progress = LearningProgress.model_validate(state)
        progress._legacy_cursor_state = legacy_cursor
        progress.version = int(row["revision"])
        # ``cls`` rather than the module global: test doubles and SDK wrappers replace
        # ``deeptutor.learning.storage.LearningStore`` with a factory, and a row loaded
        # through an instance must keep resolving its own class's helpers.
        cls._mark_replan(progress)
        return progress

    @staticmethod
    def _mark_replan(progress: LearningProgress) -> None:
        """Refresh ``replan_required`` from the outline itself, so a row written before the structure
        fields existed reads as needing a re-plan and a repaired outline clears the mark."""
        from deeptutor.learning.outline_graph import OutlineGraph

        progress.replan_required = bool(
            progress.modules and OutlineGraph.problems(progress.modules)
        )

    @classmethod
    def _progress_payload(cls, progress: LearningProgress, revision: int, updated_at: float) -> str:
        # Marked on the caller's object too, so a committed in-memory path and a reloaded one agree.
        cls._mark_replan(progress)
        persisted = progress.model_copy(deep=True)
        persisted.version = revision
        persisted.updated_at = updated_at
        for kp_id, previous in persisted._navigation_deferred_before.items():
            if previous is None:
                persisted.deferred_objectives.pop(kp_id, None)
            else:
                persisted.deferred_objectives[kp_id] = previous
        payload = persisted.model_dump(
            mode="json", exclude={"current_module_id", "current_kp_index"}
        )
        payload.update(progress._legacy_cursor_state)
        return json.dumps(payload, ensure_ascii=False)

    @staticmethod
    def _strategy_from_row(row: sqlite3.Row) -> ReviewStrategyTemplate:
        template = ReviewStrategyTemplate.model_validate(json.loads(row["strategy_json"]))
        template.builtin = False
        return template

    @staticmethod
    def _default_map_seed(path_id: str) -> int:
        return int.from_bytes(hashlib.sha256(path_id.encode("utf-8")).digest()[:4], "big")

    def _topic_from_rows(
        self,
        path_id: str,
        progress: LearningProgress,
        meta_row: sqlite3.Row | None,
        source_rows: list[sqlite3.Row],
    ) -> MasteryTopic:
        if meta_row is None:
            metadata = TopicMetadata(
                path_id=path_id,
                map_seed=self._default_map_seed(path_id),
                created_at=progress.created_at,
                updated_at=progress.updated_at,
            )
        else:
            metadata = TopicMetadata(
                path_id=path_id,
                goal=meta_row["goal"] or "",
                description=meta_row["description"] or "",
                emoji=meta_row["emoji"] or "🧭",
                map_seed=int(meta_row["map_seed"] or self._default_map_seed(path_id)),
                status=meta_row["status"] or "active",
                created_at=float(meta_row["created_at"]),
                updated_at=float(meta_row["updated_at"]),
            )
        sources = [
            TopicSource(
                id=row["source_id"],
                kind=row["kind"],
                source_id=row["external_id"] or "",
                label=row["label"],
                excerpt=row["excerpt"] or "",
                position=int(row["position"]),
                available=bool(row["available"]),
                metadata=json.loads(row["metadata_json"] or "{}"),
                created_at=float(row["created_at"]),
            )
            for row in source_rows
        ]
        return MasteryTopic(metadata=metadata, sources=sources)

    @staticmethod
    def _is_scratch_state(state_json: Any) -> bool:
        """Whether a path never got a curriculum, and so is only a scratchpad.

        A conversation that starts tutoring without naming a topic gets a path
        of its own to write into. Until something is built there it is part of
        the conversation and dies with it; once it holds objectives it is a
        course the learner can return to from anywhere, and outlives whichever
        conversation happened to create it.
        """
        try:
            state = json.loads(str(state_json or "{}"))
        except (TypeError, ValueError):
            return False
        modules = state.get("modules") if isinstance(state, dict) else None
        if not isinstance(modules, list):
            return True
        return not any(
            isinstance(module, dict) and module.get("knowledge_points") for module in modules
        )

    @staticmethod
    def _interaction_from_row(row: sqlite3.Row | None) -> MasteryInteraction | None:
        if row is None:
            return None
        question = json.loads(row["question_json"])
        grouped = question.get("question_type") == "group"
        return MasteryInteraction(
            interaction_id=row["interaction_id"],
            path_id=row["path_id"],
            question=question,
            status=InteractionStatus(row["status"]),
            session_id=row["session_id"] or "",
            turn_id=row["turn_id"] or "",
            user_answer="" if grouped else row["user_answer"] or "",
            answers=json.loads(row["user_answer"] or "{}") if grouped else {},
            result=json.loads(row["result_json"] or "{}"),
            created_at=float(row["created_at"]),
            updated_at=float(row["updated_at"]),
        )

    @staticmethod
    def posing_turn_id(interaction: MasteryInteraction) -> str:
        """The turn that posed the card. ``turn_id`` moves to the answering turn, so it is only a fallback."""
        question = interaction.question
        for candidate in (question, *(question.questions or [])):
            posed = str((candidate.assistance_context or {}).get("turn_id") or "")
            if posed:
                return posed
        return str(interaction.turn_id or "")

    def sync_evidence_projection(
        self,
        path_id: str,
        progress: LearningProgress,
        *,
        previous_evidence: list[dict[str, Any]] | None = None,
    ) -> None:
        """Mirror aggregate evidence into the query/index table.

        This helper is always called inside the caller's write transaction, so
        a projection failure rolls back the aggregate and its public events.
        The ordinal is deliberately stable within the aggregate and avoids
        inventing a second evidence identity. Ordinary appends update only
        new rows; shrinking or repairing history removes only the stale tail.
        """
        # Ordinary writes already loaded the previous aggregate. Compare that
        # in-memory snapshot, not a second SELECT of every projection row on
        # every unrelated path edit. Migration/explicit repair passes None and
        # reconciles against the projection itself.
        existing = (
            {
                int(row["ordinal"]): str(row["evidence_json"])
                for row in self._connection.execute(
                    "SELECT ordinal, evidence_json FROM mastery_learning_evidence WHERE path_id = ?",
                    (path_id,),
                ).fetchall()
            }
            if previous_evidence is None
            else None
        )
        for ordinal, evidence in enumerate(progress.learning_evidence):
            payload = evidence.model_dump(mode="json")
            if previous_evidence is not None and ordinal < len(previous_evidence):
                if previous_evidence[ordinal] == payload:
                    continue
            encoded = json.dumps(payload, ensure_ascii=False)
            if existing is not None and existing.get(ordinal) == encoded:
                continue
            self._connection.execute(
                """
                INSERT INTO mastery_learning_evidence (
                    path_id, ordinal, knowledge_point_id, timestamp, source,
                    assessment_type, result, quality, session_id, turn_id,
                    evidence_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(path_id, ordinal) DO UPDATE SET
                    knowledge_point_id = excluded.knowledge_point_id,
                    timestamp = excluded.timestamp,
                    source = excluded.source,
                    assessment_type = excluded.assessment_type,
                    result = excluded.result,
                    quality = excluded.quality,
                    session_id = excluded.session_id,
                    turn_id = excluded.turn_id,
                    evidence_json = excluded.evidence_json
                """,
                (
                    path_id,
                    ordinal,
                    evidence.knowledge_point_id,
                    evidence.timestamp,
                    evidence.source,
                    evidence.assessment_type,
                    evidence.result,
                    evidence.quality,
                    evidence.session_id,
                    evidence.turn_id,
                    encoded,
                ),
            )
        previous_length = len(previous_evidence) if previous_evidence is not None else len(existing)
        if previous_length > len(progress.learning_evidence):
            self._connection.execute(
                "DELETE FROM mastery_learning_evidence WHERE path_id = ? AND ordinal >= ?",
                (path_id, len(progress.learning_evidence)),
            )

    def path_record_module_preview_insert_events(self, parameters: Any = ()) -> sqlite3.Cursor:
        return self._connection.execute(
            """INSERT INTO mastery_events
               (path_id, revision, event_type, payload_json, session_id, created_at)
               VALUES (?, ?, 'path.modules_previewed', ?, ?, ?)""",
            parameters,
        )

    def path_put_interaction_insert_interactions(self, parameters: Any = ()) -> sqlite3.Cursor:
        return self._connection.execute(
            """
            INSERT INTO mastery_interactions (
                interaction_id, path_id, status, question_json, session_id,
                turn_id, user_answer, result_json, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(interaction_id) DO UPDATE SET
                status = excluded.status,
                question_json = excluded.question_json,
                session_id = excluded.session_id,
                turn_id = excluded.turn_id,
                user_answer = excluded.user_answer,
                result_json = excluded.result_json,
                updated_at = excluded.updated_at
            """,
            parameters,
        )

    def path_abandon_active_interactions_update_interactions(
        self, placeholders: Any, parameters: Any = ()
    ) -> sqlite3.Cursor:
        return self._connection.execute(
            f"""
                    UPDATE mastery_interactions
                    SET status = ?, updated_at = ?
                    WHERE path_id = ? AND status IN ({placeholders})
                    """,
            parameters,
        )

    def path_put_topic_insert_topic_meta(self, parameters: Any = ()) -> sqlite3.Cursor:
        return self._connection.execute(
            """
            INSERT INTO mastery_topic_meta (
                path_id, goal, description, emoji, map_seed, status,
                created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(path_id) DO UPDATE SET
                goal = excluded.goal,
                description = excluded.description,
                emoji = excluded.emoji,
                map_seed = excluded.map_seed,
                status = excluded.status,
                updated_at = excluded.updated_at
            """,
            parameters,
        )

    def path_put_topic_delete_topic_sources(self, parameters: Any = ()) -> sqlite3.Cursor:
        return self._connection.execute(
            "DELETE FROM mastery_topic_sources WHERE path_id = ?", parameters
        )

    def path_abandon_session_interactions_update_interactions(
        self, parameters: Any = ()
    ) -> sqlite3.Cursor:
        return self._connection.execute(
            "UPDATE mastery_interactions SET status = ?, updated_at = ? WHERE interaction_id = ?",
            parameters,
        )

    def path_put_topic_insert_topic_sources(self, parameters: Any = ()) -> sqlite3.Cursor:
        return self._connection.execute(
            """
                INSERT INTO mastery_topic_sources (
                    source_id, path_id, kind, external_id, label, excerpt,
                    position, available, metadata_json, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
            parameters,
        )

    def path_module_preview_select_events(self, parameters: Any = ()) -> sqlite3.Cursor:
        return self._connection.execute(
            """SELECT payload_json, created_at FROM mastery_events
               WHERE id = ? AND path_id = ? AND session_id = ?
               AND event_type = 'path.modules_previewed'""",
            parameters,
        )

    def path_module_preview_select_events_2(self, parameters: Any = ()) -> sqlite3.Cursor:
        return self._connection.execute(
            """SELECT revision FROM mastery_events WHERE path_id = ?
               AND event_type = 'path.modules_revision_committed'
               AND json_extract(payload_json, '$.preview_id') = ? LIMIT 1""",
            parameters,
        )

    def path_get_interaction_select_interactions(self, parameters: Any = ()) -> sqlite3.Cursor:
        return self._connection.execute(
            "SELECT * FROM mastery_interactions WHERE interaction_id = ? AND path_id = ?",
            parameters,
        )

    def path_active_interaction_select_interactions(
        self, placeholders: Any, parameters: Any = ()
    ) -> sqlite3.Cursor:
        return self._connection.execute(
            f"""
                    SELECT * FROM mastery_interactions
                    WHERE path_id = ? AND status IN ({placeholders})
                    ORDER BY created_at DESC LIMIT 1
                    """,
            parameters,
        )

    def path_put_interaction_select_interactions(self, parameters: Any = ()) -> sqlite3.Cursor:
        return self._connection.execute(
            "SELECT path_id, status FROM mastery_interactions WHERE interaction_id = ?", parameters
        )

    def path_abandon_session_interactions_select_interactions(
        self, include_unowned: Any, placeholders: Any, parameters: Any = ()
    ) -> sqlite3.Cursor:
        return self._connection.execute(
            f"""
                    SELECT * FROM mastery_interactions
                    WHERE path_id = ? AND status IN ({placeholders})
                      AND (session_id = ?{" OR session_id = ''" if include_unowned else ""})
                    """,
            parameters,
        )

    def path_topic_sources_select_topic_sources(self, parameters: Any = ()) -> sqlite3.Cursor:
        return self._connection.execute(
            """
            SELECT * FROM mastery_topic_sources
            WHERE path_id = ? ORDER BY position ASC, created_at ASC
            """,
            parameters,
        )

    def path_import_legacy_json_insert_paths(self, parameters: Any = ()) -> sqlite3.Cursor:
        return self._connection.execute(
            """
                    INSERT OR IGNORE INTO mastery_paths (
                        path_id, state_json, revision, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?)
                    """,
            parameters,
        )

    def path_save_insert_events(self, parameters: Any = ()) -> sqlite3.Cursor:
        return self._connection.execute(
            """
                    INSERT INTO mastery_events (
                        path_id, revision, event_type, payload_json, created_at
                    ) VALUES (?, ?, ?, '{}', ?)
                    """,
            parameters,
        )

    def path_delete_delete_paths(self, parameters: Any = ()) -> sqlite3.Cursor:
        return self._connection.execute("DELETE FROM mastery_paths WHERE path_id = ?", parameters)

    def path_bind_session_insert_path_sessions(self, parameters: Any = ()) -> sqlite3.Cursor:
        return self._connection.execute(
            """
                    INSERT INTO mastery_path_sessions (
                        path_id, session_id, created_at, last_seen_at
                    ) VALUES (?, ?, ?, ?)
                    ON CONFLICT(path_id, session_id) DO UPDATE SET
                        last_seen_at = excluded.last_seen_at
                    """,
            parameters,
        )

    def path_detach_session_delete_path_sessions(self, parameters: Any = ()) -> sqlite3.Cursor:
        return self._connection.execute(
            "DELETE FROM mastery_path_sessions WHERE session_id = ?", parameters
        )

    def path_import_legacy_json_select_paths(self, parameters: Any = ()) -> sqlite3.Cursor:
        return self._connection.execute("SELECT 1 FROM mastery_paths WHERE path_id = ?", parameters)

    def path_import_legacy_json_insert_events(self, parameters: Any = ()) -> sqlite3.Cursor:
        return self._connection.execute(
            """
                        INSERT INTO mastery_events (
                            path_id, revision, event_type, payload_json, created_at
                        ) VALUES (?, ?, 'path.migrated', '{}', ?)
                        """,
            parameters,
        )

    def path_save_insert_paths(self, parameters: Any = ()) -> sqlite3.Cursor:
        return self._connection.execute(
            """
                        INSERT INTO mastery_paths (
                            path_id, state_json, revision, created_at, updated_at
                        ) VALUES (?, ?, ?, ?, ?)
                        """,
            parameters,
        )

    def path_save_update_paths(self, parameters: Any = ()) -> sqlite3.Cursor:
        return self._connection.execute(
            """
                        UPDATE mastery_paths
                        SET state_json = ?, revision = ?, updated_at = ?
                        WHERE path_id = ? AND revision = ?
                        """,
            parameters,
        )

    def path_transaction_insert_paths(self, parameters: Any = ()) -> sqlite3.Cursor:
        return self._connection.execute(
            """
                        INSERT INTO mastery_paths (
                            path_id, state_json, revision, created_at, updated_at
                        ) VALUES (?, ?, 0, ?, ?)
                        """,
            parameters,
        )

    def path_transaction_update_paths(self, parameters: Any = ()) -> sqlite3.Cursor:
        return self._connection.execute(
            """
                        UPDATE mastery_paths
                        SET state_json = ?, revision = ?, updated_at = ?
                        WHERE path_id = ? AND revision = ?
                        """,
            parameters,
        )

    def path_exists_select_paths(self, parameters: Any = ()) -> sqlite3.Cursor:
        return self._connection.execute("SELECT 1 FROM mastery_paths WHERE path_id = ?", parameters)

    def path_bind_session_delete_path_sessions(self, parameters: Any = ()) -> sqlite3.Cursor:
        return self._connection.execute(
            "DELETE FROM mastery_path_sessions WHERE session_id = ?", parameters
        )

    def path_bind_session_insert_paths(self, parameters: Any = ()) -> sqlite3.Cursor:
        return self._connection.execute(
            """
                        INSERT INTO mastery_paths (
                            path_id, state_json, revision, created_at, updated_at
                        ) VALUES (?, ?, 1, ?, ?)
                        """,
            parameters,
        )

    def path_bind_session_insert_events(self, parameters: Any = ()) -> sqlite3.Cursor:
        return self._connection.execute(
            """
                        INSERT INTO mastery_events (
                            path_id, revision, event_type, payload_json, created_at
                        ) VALUES (?, 1, 'path.created', '{}', ?)
                        """,
            parameters,
        )

    def path_bind_session_update_paths(self, parameters: Any = ()) -> sqlite3.Cursor:
        return self._connection.execute(
            """
                        UPDATE mastery_paths SET owner_session_id = ?
                        WHERE path_id = ? AND owner_session_id = ''
                        """,
            parameters,
        )

    def path_rebuild_learning_evidence_projection_select_paths(
        self, parameters: Any = ()
    ) -> sqlite3.Cursor:
        return self._connection.execute(
            "SELECT state_json, revision FROM mastery_paths WHERE path_id = ?", parameters
        )

    def path_save_select_paths(self, parameters: Any = ()) -> sqlite3.Cursor:
        return self._connection.execute(
            "SELECT revision, created_at, state_json FROM mastery_paths WHERE path_id = ?",
            parameters,
        )

    def path_transaction_select_paths(self, parameters: Any = ()) -> sqlite3.Cursor:
        return self._connection.execute("SELECT * FROM mastery_paths WHERE path_id = ?", parameters)

    def path_transaction_insert_events(self, parameters: Any = ()) -> sqlite3.Cursor:
        return self._connection.execute(
            """
                            INSERT INTO mastery_events (
                                path_id, revision, event_type, payload_json,
                                session_id, turn_id, created_at
                            ) VALUES (?, ?, ?, ?, ?, ?, ?)
                            """,
            parameters,
        )

    def path_bind_session_select_path_sessions(self, parameters: Any = ()) -> sqlite3.Cursor:
        return self._connection.execute(
            "SELECT path_id FROM mastery_path_sessions WHERE session_id = ?", parameters
        )

    def path_bind_session_select_paths(self, parameters: Any = ()) -> sqlite3.Cursor:
        return self._connection.execute("SELECT 1 FROM mastery_paths WHERE path_id = ?", parameters)

    def path_abandon_select_path_sessions(self, parameters: Any = ()) -> sqlite3.Cursor:
        return self._connection.execute(
            """
                    SELECT path_id FROM mastery_path_sessions WHERE session_id = ?
                      AND path_id NOT IN (
                        SELECT path_id FROM mastery_path_sessions WHERE session_id != ?)
                    """,
            parameters,
        )

    def path_detach_session_select_paths(self, parameters: Any = ()) -> sqlite3.Cursor:
        return self._connection.execute(
            """
                    SELECT path_id, state_json FROM mastery_paths
                    WHERE (owner_session_id = ?
                       OR (owner_session_id = '' AND path_id = ?))
                      AND path_id NOT IN (SELECT path_id FROM tm_courses)
                    """,
            parameters,
        )

    def path_import_legacy_json_select_paths_2(self, parameters: Any = ()) -> sqlite3.Cursor:
        return self._connection.execute("SELECT 1 FROM mastery_paths WHERE path_id = ?", parameters)

    def path_list_all_select_paths(self, parameters: Any = ()) -> sqlite3.Cursor:
        return self._connection.execute("SELECT path_id FROM mastery_paths", parameters)

    def path_bind_session_select_paths_2(self, parameters: Any = ()) -> sqlite3.Cursor:
        return self._connection.execute(
            "SELECT revision FROM mastery_paths WHERE path_id = ?", parameters
        )

    def path_abandon_select_interactions(self, parameters: Any = ()) -> sqlite3.Cursor:
        return self._connection.execute(
            "SELECT DISTINCT path_id FROM mastery_interactions WHERE session_id = ?", parameters
        )

    def path_detach_session_delete_paths(self, parameters: Any = ()) -> sqlite3.Cursor:
        return self._connection.execute("DELETE FROM mastery_paths WHERE path_id = ?", parameters)

    def path_save_select_paths_2(self, parameters: Any = ()) -> sqlite3.Cursor:
        return self._connection.execute(
            "SELECT revision FROM mastery_paths WHERE path_id = ?", parameters
        )

    def path_transaction_select_paths_2(self, parameters: Any = ()) -> sqlite3.Cursor:
        return self._connection.execute(
            "SELECT revision FROM mastery_paths WHERE path_id = ?", parameters
        )

    def path_bind_session_select_paths_3(self, parameters: Any = ()) -> sqlite3.Cursor:
        return self._connection.execute(
            "SELECT revision FROM mastery_paths WHERE path_id = ?", parameters
        )

    def path_detach_session_select_path_sessions(self, parameters: Any = ()) -> sqlite3.Cursor:
        return self._connection.execute(
            "SELECT 1 FROM mastery_path_sessions WHERE path_id = ? LIMIT 1", parameters
        )

    def course_insert_default_path_insert_paths(self, parameters: Any = ()) -> sqlite3.Cursor:
        return self._connection.execute(
            """
            INSERT INTO mastery_paths (path_id, state_json, revision, created_at, updated_at, owner_session_id)
            VALUES (?, ?, 1, ?, ?, '')
            """,
            parameters,
        )

    def course_insert_default_path_insert_events(self, parameters: Any = ()) -> sqlite3.Cursor:
        return self._connection.execute(
            """
            INSERT INTO mastery_events (path_id, revision, event_type, payload_json, created_at)
            VALUES (?, 1, 'path.created', '{}', ?)
            """,
            parameters,
        )

    def course_insert_default_path_insert_topic_meta(self, parameters: Any = ()) -> sqlite3.Cursor:
        return self._connection.execute(
            """
            INSERT OR IGNORE INTO mastery_topic_meta (
                path_id, goal, description, emoji, map_seed, status, created_at, updated_at
            ) VALUES (?, '', '', '🧭', ?, 'active', ?, ?)
            """,
            parameters,
        )

    def course_apply_status_update_topic_meta(self, parameters: Any = ()) -> sqlite3.Cursor:
        return self._connection.execute(
            "UPDATE mastery_topic_meta SET status = ?, updated_at = ? WHERE path_id = ?", parameters
        )

    def course_adopt_path_update_paths(self, parameters: Any = ()) -> sqlite3.Cursor:
        return self._connection.execute(
            "UPDATE mastery_paths SET owner_session_id = '' WHERE path_id = ?", parameters
        )

    def course_discard_draft_course_delete_paths(self, parameters: Any = ()) -> sqlite3.Cursor:
        return self._connection.execute("DELETE FROM mastery_paths WHERE path_id = ?", parameters)

    def course_unbind_delete_path_sessions(self, parameters: Any = ()) -> sqlite3.Cursor:
        return self._connection.execute(
            "DELETE FROM mastery_path_sessions WHERE session_id = ?", parameters
        )

    def course_adopt_path_select_paths(self, parameters: Any = ()) -> sqlite3.Cursor:
        return self._connection.execute(
            "SELECT path_id, state_json, owner_session_id FROM mastery_paths WHERE path_id = ?",
            parameters,
        )

    def course_bind_path_members_select_path_sessions(self, parameters: Any = ()) -> sqlite3.Cursor:
        return self._connection.execute(
            "SELECT session_id FROM mastery_path_sessions WHERE path_id = ?", parameters
        )

    def course_has_outline_select_paths(self, parameters: Any = ()) -> sqlite3.Cursor:
        return self._connection.execute(
            "SELECT state_json FROM mastery_paths WHERE path_id = ?", parameters
        )

    def course_is_legacy_plan_select_paths(self, parameters: Any = ()) -> sqlite3.Cursor:
        return self._connection.execute(
            "SELECT state_json, owner_session_id FROM mastery_paths WHERE path_id = ?", parameters
        )

    def course_commit_turn_delete_path_sessions(self, parameters: Any = ()) -> sqlite3.Cursor:
        return self._connection.execute(
            "DELETE FROM mastery_path_sessions WHERE session_id = ?", parameters
        )

    def course_legacy_plan_paths_select_paths(self, parameters: Any = ()) -> sqlite3.Cursor:
        return self._connection.execute(
            "SELECT path_id, state_json FROM mastery_paths WHERE owner_session_id = '' ORDER BY path_id",
            parameters,
        )

    def course_legacy_plan_paths_select_topic_meta(self, parameters: Any = ()) -> sqlite3.Cursor:
        return self._connection.execute(
            "SELECT goal FROM mastery_topic_meta WHERE path_id = ?", parameters
        )

    def course_legacy_plan_paths_select_path_sessions(self, parameters: Any = ()) -> sqlite3.Cursor:
        return self._connection.execute(
            "SELECT session_id FROM mastery_path_sessions WHERE path_id = ? ORDER BY session_id",
            parameters,
        )

    def course_correct_select_learning_evidence(self, parameters: Any = ()) -> sqlite3.Cursor:
        return self._connection.execute(
            "SELECT COUNT(*) AS n FROM mastery_learning_evidence WHERE path_id = ? AND session_id = ?",
            parameters,
        )

    def teaching_outline_kp_ids_select_paths(self, parameters: Any = ()) -> sqlite3.Cursor:
        return self._connection.execute(
            "SELECT state_json FROM mastery_paths WHERE path_id = ?", parameters
        )

    def teaching_attempt_counts_select_paths(self, parameters: Any = ()) -> sqlite3.Cursor:
        return self._connection.execute(
            "SELECT state_json FROM mastery_paths WHERE path_id = ?", parameters
        )

    def focus_save_update_paths(self, parameters: Any = ()) -> sqlite3.Cursor:
        return self._connection.execute(
            "UPDATE mastery_paths SET state_json = ?, revision = ?, updated_at = ? "
            "WHERE path_id = ? AND revision = ?",
            parameters,
        )

    def focus_save_insert_events(self, parameters: Any = ()) -> sqlite3.Cursor:
        return self._connection.execute(
            "INSERT INTO mastery_events (path_id, revision, event_type, payload_json, session_id, turn_id, "
            "created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
            parameters,
        )

    def focus_apply_select_paths(self, parameters: Any = ()) -> sqlite3.Cursor:
        return self._connection.execute(
            "SELECT state_json, revision FROM mastery_paths WHERE path_id = ?", parameters
        )

    def focus_reproject_select_paths(self, parameters: Any = ()) -> sqlite3.Cursor:
        return self._connection.execute(
            "SELECT state_json, revision FROM mastery_paths WHERE path_id = ?", parameters
        )

    def focus_cursor_before_select_events(
        self, placeholders: Any, parameters: Any = ()
    ) -> sqlite3.Cursor:
        return self._connection.execute(
            "SELECT payload_json FROM mastery_events WHERE path_id = ? "  # nosec B608
            f"AND event_type = 'progress.turn_focus' AND turn_id IN ({placeholders}) "
            "ORDER BY revision, id",
            parameters,
        )

    def load(
        self,
        book_id: str,
        *,
        project: bool = True,
        user_id: str | None = None,
        workspace_id: str | None = None,
    ) -> LearningProgress | None:
        if project and (not user_id or workspace_id is None):
            raise ValueError("Point projection requires an explicit user_id and workspace_id")
        path_id = self._validate_id(book_id)
        row = self._connection.execute(
            "SELECT * FROM mastery_paths WHERE path_id = ?", (path_id,)
        ).fetchone()
        if row is None:
            return None
        progress = self._progress_from_row(row)
        return (
            self.project_progress(progress, user_id=user_id, workspace_id=workspace_id)
            if project
            else progress
        )

    def path_requires_replan(self, book_id: str) -> bool:
        """Read and validate only the stored outline, without projecting point history."""
        path_id = self._validate_id(book_id)
        row = self._connection.execute(
            "SELECT state_json,revision,created_at,updated_at FROM mastery_paths WHERE path_id=?",
            (path_id,),
        ).fetchone()
        return row is not None and bool(self._progress_from_row(row).replan_required)

    def project_progress(
        self,
        progress: LearningProgress,
        *,
        user_id: str | None = None,
        workspace_id: str | None = None,
    ) -> LearningProgress:
        from deeptutor.learning.teaching_repository import TeachingRepository

        if not user_id or workspace_id is None:
            raise ValueError("Point projection requires an explicit user_id and workspace_id")
        TeachingRepository(self._connection).project_points(
            progress, user_id=user_id, workspace_id=workspace_id
        )
        return progress

    def point_cursor_audits(self, path_id: str) -> list[sqlite3.Row]:
        return self._connection.execute(
            "SELECT * FROM mastery_events WHERE path_id=? AND event_type IN "
            "('progress.turn_focus','progress.cursor_selected') ORDER BY revision,id",
            (path_id,),
        ).fetchall()

    def reset_cursor_audits(self, path_id: str) -> None:
        self._connection.execute(
            "DELETE FROM mastery_events WHERE path_id=? AND event_type IN "
            "('progress.turn_focus','progress.cursor_selected','progress.turn_focus_revoked')",
            (path_id,),
        )

    def strip_legacy_point_fields(self, path_id: str) -> None:
        progress = self.load(path_id, project=False)
        now, revision = time.time(), progress.version + 1
        self.focus_save_update_paths(
            (
                self._progress_payload(progress, revision, now),
                revision,
                now,
                path_id,
                progress.version,
            )
        )

    #: Retired stored cursor keys; the academic-tables migration turns them into facts.
    LEGACY_CURSOR_KEYS = ("current_module_id", "current_kp_index")

    def legacy_cursor_paths(self) -> list[dict[str, Any]]:
        """Paths whose stored state still carries the retired cursor keys, with their owners."""
        result = []
        for row in self._connection.execute(
            "SELECT path_id, state_json FROM mastery_paths "
            "WHERE json_type(state_json,'$.current_module_id') IS NOT NULL "
            "OR json_type(state_json,'$.current_kp_index') IS NOT NULL ORDER BY path_id"
        ):
            owners = [
                (str(owner["course_id"]), str(owner["user_id"]))
                for owner in self._connection.execute(
                    "SELECT course_id, user_id FROM tm_courses WHERE path_id=? AND user_id<>'' "
                    "ORDER BY course_id",
                    (row["path_id"],),
                )
            ]
            result.append(
                {"path_id": str(row["path_id"]), "state_json": row["state_json"], "owners": owners}
            )
        return result

    def strip_legacy_cursor(self, path_id: str, state_json: str) -> None:
        """Remove the retired keys from the exact stored state; revision and times stay."""
        state = json.loads(state_json)
        for key in self.LEGACY_CURSOR_KEYS:
            state.pop(key, None)
        updated = self._connection.execute(
            "UPDATE mastery_paths SET state_json=? WHERE path_id=? AND state_json=?",
            (json.dumps(state, ensure_ascii=False), path_id, state_json),
        )
        if updated.rowcount != 1:
            raise ValueError("Course changed during migration")

    def point_migration_paths(self, user_id: str) -> dict[str, Any]:
        paths = {}
        for row in self._connection.execute(
            "SELECT p.*,c.course_id FROM mastery_paths p JOIN tm_courses c ON c.path_id=p.path_id "
            "WHERE c.user_id=?",
            (user_id,),
        ):
            state = json.loads(row["state_json"])
            paths[row["path_id"]] = {
                "course_id": row["course_id"],
                "revision": row["revision"],
                "state_json": row["state_json"],
                "kp_ids": [
                    p["id"] for m in state.get("modules", []) for p in m.get("knowledge_points", [])
                ],
            }
        return paths

    def point_migration_users(self) -> list[str]:
        return [
            row[0]
            for row in self._connection.execute(
                "SELECT DISTINCT c.user_id FROM tm_courses c JOIN mastery_paths p "
                "ON p.path_id=c.path_id WHERE c.user_id<>'' ORDER BY c.user_id"
            )
        ]

    def unowned_point_migration_paths(self) -> list[dict[str, Any]]:
        return [
            dict(row)
            for row in self._connection.execute(
                "SELECT p.path_id,c.course_id FROM mastery_paths p "
                "LEFT JOIN tm_courses c ON c.path_id=p.path_id WHERE COALESCE(c.user_id,'')='' "
                "ORDER BY p.path_id"
            )
        ]

    def list_learning_evidence(
        self, book_id: str, knowledge_point_id: str | None = None, *, limit: int | None = None
    ) -> list[LearningEvidence]:
        """Read the indexed evidence projection without mutating progress."""
        path_id = self._validate_id(book_id)
        clauses = ["path_id = ?"]
        params: list[Any] = [path_id]
        if knowledge_point_id:
            clauses.append("knowledge_point_id = ?")
            params.append(str(knowledge_point_id))
        bounded_limit = None if limit is None else max(1, min(int(limit), 1000))
        limit_sql = " LIMIT ?" if bounded_limit is not None else ""
        if bounded_limit is not None:
            params.append(bounded_limit)
        rows = self._connection.execute(
            f"SELECT evidence_json, session_id IN (SELECT session_id FROM tm_deleted_sessions) AS deleted FROM mastery_learning_evidence WHERE {' AND '.join(clauses)} ORDER BY ordinal DESC{limit_sql}",
            tuple(params),
        ).fetchall()
        from deeptutor.learning.course_models import LearningEvidenceView

        views: list[LearningEvidence] = []
        for row in rows:
            view = LearningEvidenceView.model_validate(json.loads(row["evidence_json"]))
            if row["deleted"]:
                view.session_deleted = True
                view.provenance_label = LearningEvidenceView.DELETED_LABEL
            views.append(view)
        return views

    def count_learning_evidence(self, book_id: str, knowledge_point_id: str | None = None) -> int:
        path_id = self._validate_id(book_id)
        args: tuple[str, ...]
        if knowledge_point_id:
            query = "SELECT COUNT(*) AS count FROM mastery_learning_evidence WHERE path_id = ? AND knowledge_point_id = ?"
            args = (path_id, str(knowledge_point_id))
        else:
            query = "SELECT COUNT(*) AS count FROM mastery_learning_evidence WHERE path_id = ?"
            args = (path_id,)
        row = self._connection.execute(query, args).fetchone()
        return int(row["count"] if row else 0)

    def get_topic(
        self, path_id: str, *, progress: LearningProgress | None = None
    ) -> MasteryTopic | None:
        path_id = self._validate_id(path_id)
        if progress is None:
            progress = self.load(path_id)
        elif progress.book_id != path_id:
            raise ValueError("progress does not belong to the requested topic")
        if progress is None:
            return None
        meta_row = self._connection.execute(
            "SELECT * FROM mastery_topic_meta WHERE path_id = ?", (path_id,)
        ).fetchone()
        source_rows = self._connection.execute(
            """
                SELECT * FROM mastery_topic_sources
                WHERE path_id = ? ORDER BY position ASC, created_at ASC
                """,
            (path_id,),
        ).fetchall()
        return self._topic_from_rows(path_id, progress, meta_row, source_rows)

    def list_topic_snapshots(
        self, *, user_id: str, workspace_id: str, status: str = "active"
    ) -> list[tuple[LearningProgress, MasteryTopic, int, MasteryInteraction | None]]:
        """Read the atlas in a constant number of bounded SQLite queries."""
        progress_rows = self._connection.execute(
            """
                SELECT p.* FROM mastery_paths p
                JOIN mastery_topic_meta m ON m.path_id = p.path_id
                WHERE m.status = ?
                ORDER BY p.updated_at DESC
                """,
            (status,),
        ).fetchall()
        meta_rows = {
            str(row["path_id"]): row
            for row in self._connection.execute(
                "SELECT * FROM mastery_topic_meta WHERE status = ?", (status,)
            ).fetchall()
        }
        source_rows: dict[str, list[sqlite3.Row]] = {}
        for row in self._connection.execute(
            """
                SELECT s.* FROM mastery_topic_sources s
                JOIN mastery_topic_meta m ON m.path_id = s.path_id
                WHERE m.status = ?
                ORDER BY s.path_id, s.position ASC, s.created_at ASC
                """,
            (status,),
        ).fetchall():
            source_rows.setdefault(str(row["path_id"]), []).append(row)
        session_counts = {
            str(row["path_id"]): int(row["session_count"])
            for row in self._connection.execute(
                """
                    SELECT b.path_id, COUNT(*) AS session_count
                    FROM mastery_path_sessions b
                    JOIN mastery_topic_meta m ON m.path_id = b.path_id
                    WHERE m.status = ?
                    GROUP BY b.path_id
                    """,
                (status,),
            ).fetchall()
        }
        placeholders = ",".join(("?" for _ in _ACTIVE_INTERACTION_STATES))
        active_rows = {
            str(row["path_id"]): row
            for row in self._connection.execute(
                f"""
                    SELECT i.* FROM mastery_interactions i
                    JOIN mastery_topic_meta m ON m.path_id = i.path_id
                    WHERE m.status = ? AND i.status IN ({placeholders})
                    """,
                (status, *_ACTIVE_INTERACTION_STATES),
            ).fetchall()
        }
        snapshots = []
        for progress_row in progress_rows:
            path_id = str(progress_row["path_id"])
            progress = self.project_progress(
                self._progress_from_row(progress_row), user_id=user_id, workspace_id=workspace_id
            )
            snapshots.append(
                (
                    progress,
                    self._topic_from_rows(
                        path_id, progress, meta_rows.get(path_id), source_rows.get(path_id, [])
                    ),
                    session_counts.get(path_id, 0),
                    PathRepository._interaction_from_row(active_rows.get(path_id)),
                )
            )
        return snapshots

    def has_active_topics(self) -> bool:
        """Whether any named, unarchived topic exists.

        Deliberately not ``len(list_topic_snapshots())``: that walk loads every
        path's state, metadata, sources and open interaction to answer a
        yes/no question a single indexed row settles.
        """
        row = self._connection.execute(
            "SELECT 1 FROM mastery_topic_meta WHERE status = 'active' LIMIT 1"
        ).fetchone()
        return row is not None

    def list_session_ids(self, path_id: str) -> list[str]:
        path_id = self._validate_id(path_id)
        rows = self._connection.execute(
            """
                SELECT session_id FROM mastery_path_sessions
                WHERE path_id = ? ORDER BY last_seen_at DESC
                """,
            (path_id,),
        ).fetchall()
        return [str(row["session_id"]) for row in rows]

    def path_id_for_session(self, session_id: str) -> str:
        """The one path this conversation is on, or ``""`` when it is on none."""
        session_id = str(session_id or "").strip()
        if not session_id:
            return ""
        row = self._connection.execute(
            "SELECT path_id FROM mastery_path_sessions WHERE session_id = ?", (session_id,)
        ).fetchone()
        return str(row["path_id"]) if row is not None else ""

    def get_interaction(self, path_id: str, interaction_id: str) -> MasteryInteraction | None:
        path_id = self._validate_id(path_id)
        row = self._connection.execute(
            """
                SELECT * FROM mastery_interactions
                WHERE path_id = ? AND interaction_id = ?
                """,
            (path_id, str(interaction_id)),
        ).fetchone()
        return PathRepository._interaction_from_row(row)

    def get_active_interaction(self, path_id: str) -> MasteryInteraction | None:
        path_id = self._validate_id(path_id)
        placeholders = ",".join(("?" for _ in _ACTIVE_INTERACTION_STATES))
        row = self._connection.execute(
            f"""
                SELECT * FROM mastery_interactions
                WHERE path_id = ? AND status IN ({placeholders})
                ORDER BY created_at DESC LIMIT 1
                """,
            (path_id, *_ACTIVE_INTERACTION_STATES),
        ).fetchone()
        return PathRepository._interaction_from_row(row)

    def list_interactions(self, path_id: str, *, limit: int = 200) -> list[MasteryInteraction]:
        """Question/answer transactions for a path, most recent first.

        The aggregate keeps only the *current* question; the durable history of
        what was asked lives here, which is what lets a review surface the
        actual prompts behind an objective's attempts.
        """
        path_id = self._validate_id(path_id)
        rows = self._connection.execute(
            """
                SELECT * FROM mastery_interactions
                WHERE path_id = ?
                ORDER BY created_at DESC, rowid DESC
                LIMIT ?
                """,
            (path_id, max(1, int(limit))),
        ).fetchall()
        interactions = (PathRepository._interaction_from_row(row) for row in rows)
        return [interaction for interaction in interactions if interaction is not None]

    def list_events(self, path_id: str, *, after_revision: int = 0) -> list[MasteryEvent]:
        path_id = self._validate_id(path_id)
        rows = self._connection.execute(
            """
                SELECT * FROM mastery_events
                WHERE path_id = ? AND revision > ?
                ORDER BY revision ASC, id ASC
                """,
            (path_id, max(0, int(after_revision))),
        ).fetchall()
        return [
            MasteryEvent(
                id=int(row["id"]),
                path_id=row["path_id"],
                revision=int(row["revision"]),
                event_type=row["event_type"],
                payload=json.loads(row["payload_json"] or "{}"),
                session_id=row["session_id"] or "",
                turn_id=row["turn_id"] or "",
                created_at=float(row["created_at"]),
            )
            for row in rows
        ]

    def list_review_strategies(self) -> list[ReviewStrategyTemplate]:
        """Learner-created strategies, newest first. Presets live in code."""
        rows = self._connection.execute(
            """
                SELECT * FROM mastery_review_strategies
                ORDER BY created_at DESC, template_id
                """
        ).fetchall()
        return [self._strategy_from_row(row) for row in rows]

    def get_review_strategy(self, template_id: str) -> ReviewStrategyTemplate | None:
        template_id = self._validate_id(template_id)
        row = self._connection.execute(
            "SELECT * FROM mastery_review_strategies WHERE template_id = ?", (template_id,)
        ).fetchone()
        return self._strategy_from_row(row) if row is not None else None

    def save_review_strategy(self, template: ReviewStrategyTemplate) -> ReviewStrategyTemplate:
        """Insert or update one custom strategy.

        Preset templates cannot be shadowed or persisted: their ids are
        reserved so a binding always resolves to the code-defined preset.
        """
        from deeptutor.learning.review_strategy import BUILTIN_TEMPLATE_IDS

        if template.builtin or template.template_id in BUILTIN_TEMPLATE_IDS:
            raise ValueError(
                f"template_id {template.template_id!r} is reserved for a built-in preset"
            )
        now = time.time()
        stored = template.model_copy(update={"builtin": False, "updated_at": now})
        self._connection.execute(
            """
                    INSERT INTO mastery_review_strategies (
                        template_id, strategy_json, created_at, updated_at
                    ) VALUES (?, ?, ?, ?)
                    ON CONFLICT(template_id) DO UPDATE SET
                        strategy_json = excluded.strategy_json,
                        updated_at = excluded.updated_at
                    """,
            (
                stored.template_id,
                json.dumps(stored.model_dump(mode="json"), ensure_ascii=False),
                stored.created_at,
                now,
            ),
        )
        return stored

    def delete_review_strategy(self, template_id: str) -> bool:
        """Remove one custom strategy. Paths bound to it keep their snapshot."""
        template_id = self._validate_id(template_id)
        cursor = self._connection.execute(
            "DELETE FROM mastery_review_strategies WHERE template_id = ?", (template_id,)
        )
        return cursor.rowcount == 1

    def load_with_learning_evidence(
        self,
        book_id: str,
        knowledge_point_id: str,
        *,
        user_id: str,
        workspace_id: str,
        limit: int = 20,
    ) -> tuple[LearningProgress | None, list[LearningEvidence], int]:
        """Read an aggregate and its evidence from one SQLite snapshot."""
        path_id = self._validate_id(book_id)
        bounded_limit = max(1, min(int(limit), 1000))
        row = self._connection.execute(
            "SELECT * FROM mastery_paths WHERE path_id = ?", (path_id,)
        ).fetchone()
        if row is None:
            return (None, [], 0)
        evidence_rows = self._connection.execute(
            """
                SELECT evidence_json FROM mastery_learning_evidence
                WHERE path_id = ? AND knowledge_point_id = ?
                ORDER BY ordinal DESC LIMIT ?
                """,
            (path_id, str(knowledge_point_id), bounded_limit),
        ).fetchall()
        count_row = self._connection.execute(
            """
                SELECT COUNT(*) AS count FROM mastery_learning_evidence
                WHERE path_id = ? AND knowledge_point_id = ?
                """,
            (path_id, str(knowledge_point_id)),
        ).fetchone()
        return (
            self.project_progress(
                self._progress_from_row(row), user_id=user_id, workspace_id=workspace_id
            ),
            [
                LearningEvidence.model_validate(json.loads(item["evidence_json"]))
                for item in evidence_rows
            ],
            int(count_row["count"] if count_row else 0),
        )

    def put_interaction(self, interaction: MasteryInteraction) -> None:
        existing = self.path_put_interaction_select_interactions(
            (interaction.interaction_id,)
        ).fetchone()
        if existing is not None and str(existing["path_id"]) != interaction.path_id:
            raise ValueError(
                f"interaction_id {interaction.interaction_id!r} already belongs to another path"
            )
        if existing is not None:
            current_status = InteractionStatus(existing["status"])
            if interaction.status not in _ALLOWED_INTERACTION_TRANSITIONS[current_status]:
                raise LearningStoreError(
                    f"Invalid mastery interaction transition: {current_status.value} -> {interaction.status.value}"
                )
        now = time.time()
        interaction.updated_at = now
        self.path_put_interaction_insert_interactions(
            (
                interaction.interaction_id,
                interaction.path_id,
                interaction.status.value,
                json.dumps(interaction.question.model_dump(mode="json"), ensure_ascii=False),
                interaction.session_id,
                interaction.turn_id,
                json.dumps(interaction.answers, ensure_ascii=False)
                if interaction.question.questions
                else interaction.user_answer,
                json.dumps(interaction.result, ensure_ascii=False),
                interaction.created_at,
                now,
            )
        )

    def put_topic(self, metadata: TopicMetadata, sources: list[TopicSource]) -> None:
        """Persist product metadata and the ordered source set in this unit."""
        now = time.time()
        metadata.updated_at = now
        self.path_put_topic_insert_topic_meta(
            (
                metadata.path_id,
                metadata.goal,
                metadata.description,
                metadata.emoji,
                int(metadata.map_seed),
                metadata.status,
                metadata.created_at,
                now,
            )
        )
        self.path_put_topic_delete_topic_sources((metadata.path_id,))
        for position, source in enumerate(sorted(sources, key=lambda item: item.position)):
            self.path_put_topic_insert_topic_sources(
                (
                    source.id,
                    metadata.path_id,
                    source.kind.value,
                    source.source_id,
                    source.label,
                    source.excerpt,
                    position,
                    int(source.available),
                    json.dumps(source.metadata, ensure_ascii=False),
                    source.created_at,
                )
            )

    def save_with_event(
        self, progress: LearningProgress, *, expected_revision: int, now: float
    ) -> tuple[int, str]:
        path_id = progress.book_id
        row = self.path_save_select_paths((path_id,)).fetchone()
        if row is None:
            if int(expected_revision) != 0:
                raise LearningConflictError(path_id, int(expected_revision), 0)
            revision = 1
            self.path_save_insert_paths(
                (
                    path_id,
                    self._progress_payload(progress, revision, now),
                    revision,
                    progress.created_at,
                    now,
                )
            )
            event_type = "path.created"
        else:
            actual = int(row["revision"])
            expected = int(expected_revision)
            if actual != expected:
                raise LearningConflictError(path_id, expected, actual)
            stored = json.loads(row["state_json"])
            progress._legacy_cursor_state = {
                key: stored[key]
                for key in ("current_module_id", "current_kp_index")
                if key in stored
            }
            revision = actual + 1
            cursor = self.path_save_update_paths(
                (self._progress_payload(progress, revision, now), revision, now, path_id, expected)
            )
            if cursor.rowcount != 1:
                current = self.path_save_select_paths_2((path_id,)).fetchone()
                raise LearningConflictError(
                    path_id, expected, int(current["revision"]) if current else 0
                )
            event_type = "path.saved"
        previous_evidence = (
            json.loads(row["state_json"]).get("learning_evidence", []) if row is not None else []
        )
        self.sync_evidence_projection(path_id, progress, previous_evidence=previous_evidence)
        self.path_save_insert_events((path_id, revision, event_type, now))
        return (revision, event_type)

    def save(self, progress: LearningProgress, *, expected_revision: int, now: float) -> int:
        return self.save_with_event(progress, expected_revision=expected_revision, now=now)[0]

    def legacy_import_inserted(self) -> bool:
        """Probe the immediately preceding INSERT OR IGNORE on the borrowed connection."""
        return bool(self._connection.execute("SELECT changes()").fetchone()[0])

    def select_source_edit_metadata(self, parameters: Any = ()) -> sqlite3.Cursor:
        return self._connection.execute(
            "SELECT * FROM mastery_topic_meta WHERE path_id = ?", parameters
        )

    def insert_source_preview(self, parameters: Any = ()) -> sqlite3.Cursor:
        return self._connection.execute(
            "INSERT INTO mastery_events\n                   (path_id, revision, event_type, payload_json, session_id, created_at)\n                   VALUES (?, ?, ?, ?, ?, ?)",
            parameters,
        )

    def select_pending_source_preview(self, parameters: Any = ()) -> sqlite3.Cursor:
        return self._connection.execute(
            "SELECT id, payload_json, created_at FROM mastery_events\n                   WHERE path_id = ? AND session_id = ? AND event_type = ?\n                   ORDER BY id DESC LIMIT 1",
            parameters,
        )

    def select_source_preview_commit(self, parameters: Any = ()) -> sqlite3.Cursor:
        return self._connection.execute(
            "SELECT 1 FROM mastery_events WHERE path_id = ? AND event_type = ?\n                   AND json_extract(payload_json, '$.preview_id') = ? LIMIT 1",
            parameters,
        )

    def select_stale_source_preview(self, parameters: Any = ()) -> sqlite3.Cursor:
        return self._connection.execute(
            "SELECT id, payload_json, created_at FROM mastery_events\n                   WHERE path_id = ? AND session_id = ? AND event_type = ?\n                   ORDER BY id DESC LIMIT 1",
            parameters,
        )

    def select_stale_preview_commit(self, parameters: Any = ()) -> sqlite3.Cursor:
        return self._connection.execute(
            "SELECT 1 FROM mastery_events WHERE path_id = ? AND event_type = ?\n                   AND json_extract(payload_json, '$.preview_id') = ? LIMIT 1",
            parameters,
        )

    def select_source_preview(self, parameters: Any = ()) -> sqlite3.Cursor:
        return self._connection.execute(
            "SELECT payload_json, created_at FROM mastery_events\n                   WHERE id = ? AND path_id = ? AND session_id = ? AND event_type = ?",
            parameters,
        )

    def select_applied_source_preview(self, parameters: Any = ()) -> sqlite3.Cursor:
        return self._connection.execute(
            "SELECT 1 FROM mastery_events WHERE path_id = ? AND event_type = ?\n                   AND json_extract(payload_json, '$.preview_id') = ? LIMIT 1",
            parameters,
        )

    def select_restore_metadata(self, parameters: Any = ()) -> sqlite3.Cursor:
        return self._connection.execute(
            "SELECT * FROM mastery_topic_meta WHERE path_id = ?", parameters
        )

    def evidence_timestamps(self, start, end):
        return [
            row[0]
            for row in self._connection.execute(
                "SELECT timestamp FROM mastery_learning_evidence WHERE timestamp>=? AND timestamp<?",
                (start, end),
            )
        ]

    def dependency_references(self):
        tables = {
            row[0]
            for row in self._connection.execute("SELECT name FROM sqlite_master WHERE type='table'")
        }
        sessions = (
            {
                str(row[0])
                for row in self._connection.execute("SELECT session_id FROM mastery_path_sessions")
            }
            if "mastery_path_sessions" in tables
            else set()
        )
        sources = (
            [
                (str(row[0]), str(row[1]))
                for row in self._connection.execute(
                    "SELECT kind,external_id FROM mastery_topic_sources"
                )
            ]
            if "mastery_topic_sources" in tables
            else []
        )
        return sessions, sources

    def imported_path_state(self, path_id, event_type):
        row = self._connection.execute(
            "SELECT state_json FROM mastery_paths WHERE path_id = ?", (path_id,)
        ).fetchone()
        events = self._connection.execute(
            "SELECT payload_json FROM mastery_events WHERE path_id = ? AND event_type = ? ORDER BY id",
            (path_id, event_type),
        ).fetchall()
        return dict(row) if row is not None else None, [dict(row) for row in events]

    URL_TABLES = {
        "mastery_review_strategies",
        "mastery_interactions",
        "mastery_path_leases",
        "mastery_topic_meta",
        "mastery_learning_evidence",
        "mastery_path_sessions",
        "mastery_paths",
        "mastery_events",
        "mastery_topic_sources",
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
