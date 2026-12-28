"""Connection-bound persistence for the teaching aggregate."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
import hashlib
import json
import logging
import sqlite3
import time
from typing import TYPE_CHECKING, Any

from deeptutor.learning.learning_data_vocabulary import LearningDataVocabulary
from deeptutor.learning.learning_ingest import IngestRequest, LearningIngestLimits, NotationWrite
from deeptutor.learning.notation import NotationDefinition
from deeptutor.learning.path_repository import PathRepository
from deeptutor.services.session.ports import RESERVED_SESSION_ID_PREFIX, is_reserved_session_id

if TYPE_CHECKING:
    from deeptutor.learning.learning_data import DtEvent, TurnKeys
logger = logging.getLogger(__name__)

#: Reserved session id of the navigation facts that carry a course's formerly stored cursor.
#: The session store refuses reserved ids, revocation ignores them and session
#: reference reconciliation skips them, so only a course reset removes these facts.
LEGACY_CURSOR_SESSION_ID = f"{RESERVED_SESSION_ID_PREFIX}legacy-cursor"


class TeachingRepository:
    """Borrow a connection without transaction or schema side effects."""

    DT_SCHEMA = LearningDataVocabulary.ENVELOPE_SCHEMA
    EXPOSURE_KINDS = LearningDataVocabulary.EXPOSURE_KINDS

    def __init__(self, connection: sqlite3.Connection) -> None:
        self._connection = connection

    def point_records(self, path_id: str, user_id: str, workspace_id: str) -> list[dict[str, Any]]:
        records = [
            dict(r)
            for r in self._connection.execute(
                "SELECT * FROM point_learning_records WHERE user_id=? AND workspace_id=? "
                "AND path_id=? ORDER BY occurred_at,id",
                (user_id, workspace_id, path_id),
            )
        ]
        for row in self._connection.execute(
            "SELECT * FROM point_learning_navigation_facts WHERE user_id=? AND workspace_id=? "
            "AND path_id=? ORDER BY occurred_at,id",
            (user_id, workspace_id, path_id),
        ):
            fact = dict(row)
            records.append(
                {
                    **fact,
                    "entry_type": "navigation",
                    "relation": None,
                    "coverage": None,
                    "learner_said": None,
                    "taught": None,
                    "answer_ref": None,
                }
            )
        turns = {
            (row["session_id"], row["turn_id"]): row
            for row in self._connection.execute(
                "SELECT id,session_id,turn_id,created_at FROM tm_turn_records WHERE path_id=?",
                (path_id,),
            )
        }
        for record in records:
            turn = turns.get((record["session_id"], record["turn_id"]))
            record["turn_created_at"] = turn["created_at"] if turn else record["occurred_at"]
            record["turn_order"] = turn["id"] if turn else 0
        return sorted(
            records,
            key=lambda record: (
                record["occurred_at"],
                record["entry_type"] == "navigation",
                record["id"],
            ),
        )

    def point_record_page(
        self,
        path_id: str,
        kp_id: str,
        *,
        user_id: str,
        workspace_id: str,
        before: tuple[float, int] | None,
        limit: int,
    ) -> list[dict[str, Any]]:
        """Newest facts for one point; the composite index also supplies the requested order."""
        cursor_clause = "AND (occurred_at,id) < (?,?) " if before is not None else ""
        parameters: tuple[Any, ...] = (user_id, workspace_id, path_id, kp_id)
        if before is not None:
            parameters += before
        parameters += (limit,)
        return [
            dict(row)
            for row in self._connection.execute(
                "SELECT * FROM point_learning_records WHERE user_id=? AND workspace_id=? "
                "AND path_id=? AND kp_id=? "
                f"{cursor_clause}ORDER BY occurred_at DESC,id DESC LIMIT ?",
                parameters,
            )
        ]

    def append_navigation(
        self,
        *,
        user_id: str,
        workspace_id: str,
        course_id: str,
        path_id: str,
        kp_id: str,
        session_id: str,
        turn_id: str,
        navigation: str,
        occurred_at: float,
        created_at: float,
        note: str = "",
    ) -> bool:
        turn = self.point_turn_context(session_id, turn_id)
        if (
            turn is None
            or turn["status"] != "active"
            or turn["path_id"] != path_id
            or turn["course_id"] != course_id
            or turn["course_user_id"] not in ("", user_id)
            or self.point_revoked(
                user_id, workspace_id, session_id, turn_id, str(turn["message_id"] or "")
            )
        ):
            raise ValueError("Navigation requires an active course turn")
        cursor = self._connection.execute(
            "INSERT INTO point_learning_navigation_facts "
            "(user_id,workspace_id,course_id,path_id,kp_id,session_id,turn_id,navigation,"
            "occurred_at,created_at,note) VALUES (?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT DO NOTHING",
            (
                user_id,
                workspace_id,
                course_id,
                path_id,
                kp_id,
                session_id,
                turn_id,
                navigation,
                turn["created_at"],
                created_at,
                note,
            ),
        )
        return bool(cursor.rowcount)

    def append_legacy_cursor(
        self,
        *,
        user_id: str,
        workspace_id: str,
        course_id: str,
        path_id: str,
        kp_id: str,
        occurred_at: float,
        now: float,
    ) -> bool:
        """Record a course's former stored cursor as one jump fact on a migration turn."""
        cursor = self._connection.execute(
            "INSERT INTO point_learning_navigation_facts "
            "(user_id,workspace_id,course_id,path_id,kp_id,session_id,turn_id,navigation,"
            "occurred_at,created_at,note) VALUES (?,?,?,?,?,?,?,'jump',?,?,'legacy cursor') "
            "ON CONFLICT DO NOTHING",
            (
                user_id,
                workspace_id,
                course_id,
                path_id,
                kp_id,
                LEGACY_CURSOR_SESSION_ID,
                f"{LEGACY_CURSOR_SESSION_ID}:{path_id}",
                occurred_at,
                now,
            ),
        )
        return bool(cursor.rowcount)

    def earliest_cursor_fact(self, path_id: str, user_id: str, workspace_id: str) -> float | None:
        """When the first fact that can move this course's cursor happened; ``None`` if none.

        Counts navigation facts and complete main-explanation turns, on the time basis
        ``derive_cursor`` uses (the surviving turn row's time, else ``occurred_at``).
        """
        tables = {
            row[0]
            for row in self._connection.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name IN "
                "('point_learning_navigation_facts','point_learning_records','tm_turn_records')"
            )
        }
        turn_time = (
            "COALESCE((SELECT t.created_at FROM tm_turn_records t WHERE t.path_id=f.path_id "
            "AND t.session_id=f.session_id AND t.turn_id=f.turn_id), f.occurred_at)"
            if "tm_turn_records" in tables
            else "f.occurred_at"
        )
        sources = []
        if "point_learning_navigation_facts" in tables:
            sources.append(
                "SELECT path_id, session_id, turn_id, occurred_at FROM "
                "point_learning_navigation_facts WHERE path_id=? AND user_id=? "
                "AND workspace_id=? AND session_id<>?"
            )
        if "point_learning_records" in tables:
            sources.append(
                "SELECT path_id, session_id, turn_id, occurred_at FROM point_learning_records "
                "WHERE path_id=? AND user_id=? AND workspace_id=? AND session_id<>? "
                "AND entry_type='teaching_turn' AND relation='teach' AND coverage='complete'"
            )
        if not sources:
            return None
        row = self._connection.execute(
            f"SELECT MIN({turn_time}) FROM ({' UNION ALL '.join(sources)}) f",  # nosec B608
            (path_id, user_id, workspace_id, LEGACY_CURSOR_SESSION_ID) * len(sources),
        ).fetchone()
        return None if row is None or row[0] is None else float(row[0])

    def project_points(self, progress: Any, *, user_id: str, workspace_id: str) -> None:
        if not user_id or workspace_id is None:
            raise ValueError("Point projection requires an explicit user_id and workspace_id")
        progress._point_migration_pending = self.point_migration_pending(user_id)
        # Internal grading still needs assistance evidence while public reads are gated.
        progress._point_records = self.point_records(progress.book_id, user_id, workspace_id)
        from deeptutor.learning.turn_focus import TurnFocusProjection

        TurnFocusProjection.project_cursor(progress)

    def point_migration_pending(self, user_id: str) -> bool:
        marker = self._connection.execute(
            "SELECT 1 FROM point_learning_legacy_migrations WHERE user_id=?", (user_id,)
        ).fetchone()
        if marker is not None:
            return False
        return self.has_legacy_point_sources(user_id)

    def clean_point_user_needs_stamp(self, user_id: str) -> bool:
        marker = self._connection.execute(
            "SELECT 1 FROM point_learning_legacy_migrations WHERE user_id=?", (user_id,)
        ).fetchone()
        return marker is None and not self.has_legacy_point_sources(user_id)

    def stamp_clean_point_user(self, user_id: str) -> None:
        if not self.clean_point_user_needs_stamp(user_id):
            return
        self._connection.execute(
            "INSERT OR IGNORE INTO point_learning_legacy_migrations VALUES (?,?)",
            (user_id, time.time()),
        )

    def point_turn_context(self, session_id: str, turn_id: str) -> sqlite3.Row | None:
        return self._connection.execute(
            "SELECT t.*,c.user_id AS course_user_id FROM tm_turn_records t "
            "LEFT JOIN tm_courses c ON c.course_id=t.course_id "
            "WHERE t.session_id=? AND t.turn_id=?",
            (session_id, turn_id),
        ).fetchone()

    def course_commit_turn_select_turn_records(self, parameters: Any = ()) -> sqlite3.Cursor:
        return self._connection.execute(
            "SELECT course_id, path_id FROM tm_turn_records WHERE turn_id = ? AND session_id = ?",
            parameters,
        )

    def point_turn_session(self, turn_id: str) -> str | None:
        row = self._connection.execute(
            "SELECT session_id FROM tm_turn_records WHERE turn_id=?", (turn_id,)
        ).fetchone()
        return row["session_id"] if row else None

    def point_session_refs(self, user: str, workspace: str, session: str) -> list[sqlite3.Row]:
        return self._connection.execute(
            "SELECT turn_id,message_id FROM point_learning_records "
            "WHERE user_id=? AND workspace_id=? AND session_id=? UNION "
            "SELECT n.turn_id,t.message_id FROM point_learning_navigation_facts n "
            "LEFT JOIN tm_turn_records t ON t.turn_id=n.turn_id AND t.session_id=n.session_id "
            "WHERE n.user_id=? AND n.workspace_id=? AND n.session_id=? UNION "
            "SELECT t.turn_id,t.message_id FROM tm_turn_records t "
            "LEFT JOIN tm_courses c ON c.course_id=t.course_id "
            "WHERE t.session_id=? AND COALESCE(c.user_id,'') IN ('',?)",
            (user, workspace, session, user, workspace, session, session, user),
        ).fetchall()

    _LEGACY_POINT_SOURCES = """
        SELECT p.path_id, 'state_json' AS source, p.state_json AS payload_json,
               NULL AS kp_id, NULL AS session_id, NULL AS turn_id,
               NULL AS voided, NULL AS event_id, NULL AS created_at
        FROM mastery_paths p JOIN tm_courses c ON c.path_id=p.path_id
        WHERE c.user_id=? AND (
            EXISTS (SELECT 1 FROM json_each(p.state_json, '$.taught_points')) OR
            EXISTS (SELECT 1 FROM json_each(p.state_json, '$.explained_objectives'))
        )
        UNION ALL
        SELECT e.path_id, 'tm_events', e.payload_json, e.kp_id, e.session_id,
               e.turn_id, e.voided, e.event_id, e.created_at
        FROM tm_events e JOIN mastery_paths p ON p.path_id=e.path_id
        JOIN tm_courses c ON c.path_id=p.path_id
        WHERE c.user_id=? AND e.user_id IN ('',?) AND e.event_type='turn_focus'
        UNION ALL
        SELECT e.path_id, 'mastery_events', e.payload_json, NULL, e.session_id,
               e.turn_id, NULL, NULL, NULL
        FROM mastery_events e JOIN mastery_paths p ON p.path_id=e.path_id
        JOIN tm_courses c ON c.path_id=p.path_id
        WHERE c.user_id=? AND e.event_type IN ('objective.explained','progress.turn_focus')
    """

    def has_legacy_point_sources(self, user_id: str) -> bool:
        return (
            self._connection.execute(
                f"SELECT 1 FROM ({self._LEGACY_POINT_SOURCES}) LIMIT 1", (user_id,) * 4
            ).fetchone()
            is not None
        )

    def legacy_point_sources(self, user_id: str) -> list[dict[str, Any]]:
        sources = []
        for row in self._connection.execute(self._LEGACY_POINT_SOURCES, (user_id,) * 4):
            payload = json.loads(row["payload_json"])
            if row["source"] == "state_json":
                for field in ("taught_points", "explained_objectives"):
                    for kp_id, value in payload.get(field, {}).items():
                        sources.append(
                            {
                                "path_id": row["path_id"],
                                "kp_id": kp_id,
                                "field": field,
                                "value": value,
                            }
                        )
                continue
            if row["source"] == "tm_events":
                points = payload.get("points")
                if not isinstance(points, list):
                    points = [{"kp_id": row["kp_id"], **payload}]
                for point in points:
                    sources.append(
                        {
                            "path_id": row["path_id"],
                            "kp_id": point.get("kp_id"),
                            "field": "tm_events",
                            "value": {
                                **point,
                                "session_id": row["session_id"],
                                "turn_id": row["turn_id"],
                                "voided": row["voided"],
                                "source_event_id": row["event_id"],
                                "reported_at": row["created_at"],
                            },
                        }
                    )
            else:
                sources.append(
                    {
                        "path_id": row["path_id"],
                        "kp_id": payload.get("knowledge_point_id") or payload.get("kp_id"),
                        "field": "mastery_events",
                        "value": {
                            **payload,
                            "session_id": row["session_id"],
                            "turn_id": row["turn_id"],
                        },
                    }
                )
        return sources

    def migration_point_turns(self, user_id: str) -> dict[tuple[str, str], dict[str, Any]]:
        result = {}
        for row in self._connection.execute(
            "SELECT t.* FROM tm_turn_records t JOIN tm_courses c ON c.course_id=t.course_id "
            "WHERE c.user_id=?",
            (user_id,),
        ):
            result[(row["session_id"], row["turn_id"])] = {
                **dict(row),
                "deleted": self.point_session_deleted(row["session_id"]),
            }
        return result

    def point_session_deleted(self, session: str) -> bool:
        return (
            self._connection.execute(
                "SELECT 1 FROM tm_deleted_sessions WHERE session_id=?", (session,)
            ).fetchone()
            is not None
        )

    def point_revoked(
        self, user: str, workspace: str, session: str, turn: str, message: str = ""
    ) -> bool:
        if self.point_session_deleted(session):
            return True
        return (
            self._connection.execute(
                "SELECT 1 FROM point_learning_record_receipts WHERE user_id=? AND workspace_id=? "
                "AND session_id=? AND revoked_at IS NOT NULL AND "
                "((ref_kind='turn' AND ref_id=?) OR (ref_kind='message' AND ref_id=?)) LIMIT 1",
                (user, workspace, session, turn, message),
            ).fetchone()
            is not None
        )

    def accept_point_focus(
        self, request: IngestRequest, row: dict[str, Any], now: float, message: str = ""
    ) -> str:
        identity = (request.user_id, request.workspace_id, request.session_id)
        if self.point_revoked(*identity, request.turn_id, message):
            return "revoked"
        digest = hashlib.sha256(
            json.dumps(
                {
                    "schema": row["schema"],
                    "session_id": request.session_id,
                    "turn_id": request.turn_id,
                    "course_id": request.course_id,
                    "seq": row["seq"],
                    "kp_id": row["kp_id"],
                    "payload": json.loads(row["payload_json"]),
                },
                sort_keys=True,
                ensure_ascii=False,
            ).encode()
        ).hexdigest()
        existing = self._connection.execute(
            "SELECT focus_hash FROM point_learning_record_receipts WHERE user_id=? "
            "AND workspace_id=? AND session_id=? AND ref_kind='turn' AND ref_id=?",
            (*identity, request.turn_id),
        ).fetchone()
        if existing is not None:
            return "replay" if existing["focus_hash"] == digest else "conflict"
        self._connection.execute(
            "INSERT INTO point_learning_record_receipts "
            "(user_id,workspace_id,session_id,ref_kind,ref_id,focus_hash,source_event_id,accepted_at) "
            "VALUES (?,?,?,'turn',?,?,?,?)",
            (*identity, request.turn_id, digest, f"tm:{request.turn_id}:{row['seq']}", now),
        )
        return "accepted"

    def append_point(self, **record: Any) -> bool:
        columns = tuple(record)
        cursor = self._connection.execute(
            f"INSERT INTO point_learning_records ({','.join(columns)}) "
            f"VALUES ({','.join('?' for _ in columns)}) ON CONFLICT DO NOTHING",
            tuple(record.values()),
        )
        return bool(cursor.rowcount)

    def append_point_answer(self, interaction: Any, *, user_id: str, workspace_id: str) -> bool:
        if interaction.status.value != "graded" or interaction.question.question_type == "group":
            return False
        turn = self.point_turn_context(interaction.session_id, interaction.turn_id)
        user, workspace = user_id, workspace_id
        if (
            turn is None
            or turn["status"] != "active"
            or not turn["course_id"]
            or turn["path_id"] != interaction.path_id
            or self.point_revoked(
                user,
                workspace,
                interaction.session_id,
                interaction.turn_id,
                str(turn["message_id"] or ""),
            )
        ):
            return False
        return self.append_point(
            entry_key=f"answer:{interaction.interaction_id}",
            user_id=user,
            workspace_id=workspace,
            course_id=turn["course_id"],
            path_id=interaction.path_id,
            kp_id=interaction.question.knowledge_point_id,
            entry_type="answer",
            session_id=interaction.session_id,
            turn_id=interaction.turn_id,
            message_id=turn["message_id"] or None,
            source_ref=interaction.interaction_id,
            answer_ref=interaction.interaction_id,
            origin="grading",
            occurred_at=turn["created_at"],
            created_at=time.time(),
        )

    def migration_focus_receipt(
        self, user: str, workspace: str, session: str, turn: str, path_id: str
    ) -> None:
        self._connection.execute(
            "INSERT OR IGNORE INTO point_learning_record_receipts "
            "(user_id,workspace_id,session_id,ref_kind,ref_id,focus_hash,accepted_at) "
            "VALUES (?,?,?,'turn',?,?,?)",
            (
                user,
                workspace,
                session,
                turn,
                hashlib.sha256(f"migration:{path_id}:{turn}".encode()).hexdigest(),
                time.time(),
            ),
        )

    def revoke_points(
        self,
        *,
        user_id: str,
        workspace_id: str,
        session_id: str,
        turn_ids: Iterable[str] = (),
        message_ids: Iterable[str] = (),
        change_event_id: str = "",
        now: float,
    ) -> tuple[set[str], set[str]]:
        if is_reserved_session_id(session_id):
            # No conversation owns a reserved id; its migration facts are never revoked.
            return set(), set()
        turns, messages = set(turn_ids), set(message_ids)
        identity = (user_id, workspace_id, session_id)
        rows = self._connection.execute(
            "SELECT * FROM point_learning_records WHERE user_id=? AND workspace_id=? "
            "AND session_id=?",
            identity,
        ).fetchall()
        navigation_rows = self._connection.execute(
            "SELECT * FROM point_learning_navigation_facts "
            "WHERE user_id=? AND workspace_id=? AND session_id=?",
            identity,
        ).fetchall()
        for r in self.point_session_refs(user_id, workspace_id, session_id):
            if r["message_id"] in messages:
                turns.add(r["turn_id"])
        for kind, refs in (("turn", turns), ("message", messages)):
            for ref in sorted(refs):
                self._connection.execute(
                    "INSERT INTO point_learning_record_receipts "
                    "(user_id,workspace_id,session_id,ref_kind,ref_id,revoked_at,change_event_id) "
                    "VALUES (?,?,?,?,?,?,?) ON CONFLICT DO UPDATE SET "
                    "revoked_at=COALESCE(revoked_at,excluded.revoked_at), "
                    "change_event_id=COALESCE(NULLIF(change_event_id,''),excluded.change_event_id) "
                    "WHERE revoked_at IS NULL OR change_event_id=''",
                    (*identity, kind, ref, now, change_event_id),
                )
        affected = [r for r in rows if r["turn_id"] in turns or r["message_id"] in messages]
        for r in affected:
            self._connection.execute("DELETE FROM point_learning_records WHERE id=?", (r["id"],))
        affected_navigation = [r for r in navigation_rows if r["turn_id"] in turns]
        for row in affected_navigation:
            if row["turn_id"] in turns:
                self._connection.execute(
                    "DELETE FROM point_learning_navigation_facts WHERE id=?", (row["id"],)
                )
        return {r["path_id"] for r in [*affected, *affected_navigation]}, turns

    def reset_points(self, path_id: str, user_id: str, workspace_id: str) -> None:
        refs = self._connection.execute(
            "SELECT DISTINCT session_id,turn_id,message_id FROM point_learning_records "
            "WHERE path_id=? AND user_id=? AND workspace_id=? UNION "
            "SELECT session_id,turn_id,NULL AS message_id FROM point_learning_navigation_facts "
            "WHERE path_id=? AND user_id=? AND workspace_id=? UNION "
            "SELECT session_id,turn_id,message_id FROM tm_turn_records WHERE path_id=?",
            (path_id, user_id, workspace_id, path_id, user_id, workspace_id, path_id),
        ).fetchall()
        for r in refs:
            self._connection.execute(
                "DELETE FROM point_learning_record_receipts WHERE user_id=? AND workspace_id=? "
                "AND session_id=? AND ((ref_kind='turn' AND ref_id=?) "
                "OR (ref_kind='message' AND ref_id=?))",
                (user_id, workspace_id, r["session_id"], r["turn_id"], r["message_id"] or ""),
            )
        self._connection.execute(
            "DELETE FROM point_learning_records WHERE path_id=? AND user_id=? AND workspace_id=?",
            (path_id, user_id, workspace_id),
        )
        self._connection.execute(
            "DELETE FROM point_learning_navigation_facts "
            "WHERE path_id=? AND user_id=? AND workspace_id=?",
            (path_id, user_id, workspace_id),
        )

    def upsert_error_tag_seed(self, seed: dict[str, Any]) -> int:
        version = str(seed.get("dict_version") or "")
        tags = seed.get("tags") or []
        for tag in tags:
            self._connection.execute(
                """
                INSERT INTO tm_error_tags (
                    code, layer, facet, label_zh, definition, example, parent_code, source, skill_ref,
                    active, dict_version
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?)
                ON CONFLICT(code) DO UPDATE SET
                    layer = excluded.layer, facet = excluded.facet, label_zh = excluded.label_zh,
                    definition = excluded.definition, example = excluded.example,
                    parent_code = excluded.parent_code, source = excluded.source,
                    skill_ref = excluded.skill_ref, dict_version = excluded.dict_version
                """,
                (
                    str(tag["code"]),
                    str(tag["layer"]),
                    str(tag.get("facet") or ""),
                    str(tag.get("label_zh") or ""),
                    str(tag.get("definition") or ""),
                    str(tag.get("example") or ""),
                    str(tag.get("parent_code") or ""),
                    str(tag.get("source") or ""),
                    str(tag.get("skill_ref") or ""),
                    version,
                ),
            )
        return len(tags)

    def purge_session(self, session_id: str) -> None:
        deleted_text = "[deleted]"

        def scrub_payload(payload_json: str) -> str:
            payload = json.loads(payload_json or "{}")

            def scrub(value: Any) -> Any:
                if isinstance(value, dict):
                    return {
                        key: deleted_text if key in {"learner_said", "taught"} else scrub(item)
                        for key, item in value.items()
                    }
                if isinstance(value, list):
                    return [scrub(item) for item in value]
                return value

            return json.dumps(scrub(payload), ensure_ascii=False, sort_keys=True)

        event_ids = [
            str(row[0])
            for row in self._connection.execute(
                "SELECT id FROM tm_events WHERE session_id = ?", (session_id,)
            ).fetchall()
        ]
        if event_ids:
            placeholders = ",".join("?" for _ in event_ids)
            misconception_ids = [
                int(row[0])
                for row in self._connection.execute(
                    f"""
                    SELECT DISTINCT misconception_id
                    FROM tm_misconception_evidence
                    WHERE event_id IN ({placeholders})
                    """,
                    event_ids,
                ).fetchall()
            ]
            self._connection.execute(
                f"DELETE FROM tm_misconception_evidence WHERE event_id IN ({placeholders})",
                event_ids,
            )
            if misconception_ids:
                misconception_placeholders = ",".join("?" for _ in misconception_ids)
                self._connection.execute(
                    f"""
                    DELETE FROM tm_misconceptions
                    WHERE id IN ({misconception_placeholders})
                      AND NOT EXISTS (
                          SELECT 1 FROM tm_misconception_evidence
                          WHERE misconception_id = tm_misconceptions.id
                      )
                    """,
                    misconception_ids,
                )
        self._connection.execute(
            "DELETE FROM mastery_learning_evidence WHERE session_id = ?", (session_id,)
        )
        self._connection.execute(
            "UPDATE mastery_interactions SET user_answer = ? WHERE session_id = ?",
            (deleted_text, session_id),
        )
        self._connection.execute(
            """
            UPDATE point_learning_records
            SET learner_said = ?, taught = ?
            WHERE session_id = ? AND entry_type = 'teaching_turn'
            """,
            (deleted_text, deleted_text, session_id),
        )
        self._connection.execute(
            "UPDATE point_learning_navigation_facts SET note = '' WHERE session_id = ?",
            (session_id,),
        )
        for table in ("mastery_events", "tm_events"):
            rows = self._connection.execute(
                f"SELECT id, payload_json FROM {table} WHERE session_id = ?", (session_id,)
            ).fetchall()
            for row in rows:
                self._connection.execute(
                    f"UPDATE {table} SET payload_json = ? WHERE id = ?",
                    (scrub_payload(str(row["payload_json"])), row["id"]),
                )
        self._connection.execute("DELETE FROM tm_turn_records WHERE session_id = ?", (session_id,))

    def course_bind_existing_update_turn_records(self, parameters: Any = ()) -> sqlite3.Cursor:
        return self._connection.execute(
            """
            UPDATE tm_turn_records SET course_id = ?, path_id = ?
            WHERE binding_id = ? AND course_id = ''
            """,
            parameters,
        )

    def course_commit_turn_insert_turn_records(self, parameters: Any = ()) -> sqlite3.Cursor:
        return self._connection.execute(
            """
                INSERT OR IGNORE INTO tm_turn_records (
                    session_id, turn_id, binding_id, course_id, path_id, mode, status, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, 'active', ?)
                """,
            parameters,
        )

    def course_finish_turn_update_turn_records(self, parameters: Any = ()) -> sqlite3.Cursor:
        return self._connection.execute(
            """
                UPDATE tm_turn_records SET
                    finished_at = COALESCE(finished_at, ?),
                    message_id = CASE WHEN ? != '' THEN ? ELSE message_id END,
                    status = CASE WHEN status = 'active' AND ? != '' THEN ? ELSE status END
                WHERE turn_id = ?
                """,
            parameters,
        )

    def course_resolve_in_update_turn_records(self, parameters: Any = ()) -> sqlite3.Cursor:
        return self._connection.execute(
            """
                UPDATE tm_turn_records SET binding_id = ?, course_id = ?, path_id = ?
                WHERE session_id = ? AND binding_id = '' AND course_id = ''
                """,
            parameters,
        )

    def course_correct_update_turn_records(self, parameters: Any = ()) -> sqlite3.Cursor:
        return self._connection.execute(
            "UPDATE tm_turn_records SET course_id = ?, path_id = ? WHERE binding_id = ?", parameters
        )

    def course_books_for_turn_select_turn_records(self, parameters: Any = ()) -> sqlite3.Cursor:
        return self._connection.execute(
            "SELECT course_id FROM tm_turn_records WHERE turn_id = ?", parameters
        )

    def course_turn_for_message_select_turn_records(self, parameters: Any = ()) -> sqlite3.Cursor:
        return self._connection.execute(
            """
                SELECT turn_id FROM tm_turn_records
                WHERE session_id = ? AND message_id = ? AND message_id != ''
                ORDER BY id DESC LIMIT 1
                """,
            parameters,
        )

    def course_finish_turn_select_turn_records(self, parameters: Any = ()) -> sqlite3.Cursor:
        return self._connection.execute(
            "SELECT status FROM tm_turn_records WHERE turn_id = ?", parameters
        )

    def teaching_upsert_notation_insert_notation(self, parameters: Any = ()) -> sqlite3.Cursor:
        return self._connection.execute(
            """
            INSERT INTO tm_notation (
                course_id, binding_id, topic, kind, symbol, meaning, term_zh, term_en, norm_key,
                source_book, first_event_id, first_turn_id, last_used_at, voided
            ) VALUES (?, ?, '', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0)
            """,
            parameters,
        )

    def teaching_mark_turn_update_turn_records(self, parameters: Any = ()) -> sqlite3.Cursor:
        return self._connection.execute(
            """
            UPDATE tm_turn_records
            SET events_count = ?, rejected_count = ?, ingest_status = ?, ingest_error = ?
            WHERE turn_id = ?
            """,
            parameters,
        )

    def teaching_void_failed_turn_update_events(self, parameters: Any = ()) -> sqlite3.Cursor:
        return self._connection.execute(
            """
            UPDATE tm_events SET voided = 1, void_reason = ?
            WHERE turn_id = ? AND producer = 'tm' AND voided = 0
            """,
            parameters,
        )

    def teaching_void_failed_turn_update_turn_records(self, parameters: Any = ()) -> sqlite3.Cursor:
        return self._connection.execute(
            "UPDATE tm_turn_records SET ingest_status = 'none', ingest_error = ? WHERE turn_id = ?",
            parameters,
        )

    def teaching_materialize_session_voids_update_events(
        self, parameters: Any = ()
    ) -> sqlite3.Cursor:
        return self._connection.execute(
            """
            UPDATE tm_events SET voided = 1, void_reason = 'superseded',
                voided_by_turn_id = (
                    SELECT t.superseded_by_turn_id FROM tm_turn_records AS t WHERE t.turn_id = tm_events.turn_id
                )
            WHERE session_id = ? AND supersede_keep = 0 AND voided = 0
              AND turn_id IN (
                  SELECT turn_id FROM tm_turn_records WHERE session_id = ? AND status = 'superseded'
              )
            """,
            parameters,
        )

    def teaching_insert_dt_event_insert_events(self, parameters: Any = ()) -> sqlite3.Cursor:
        return self._connection.execute(
            """
            INSERT OR IGNORE INTO tm_events (
                event_id, schema, producer, user_id, workspace_id, course_id, path_id, binding_id,
                session_id, turn_id, seq, task_id, kp_id, phase, move, move_subtype, move_vocab_version,
                event_type, payload_json, voided, supersede_keep, created_at, ingested_at
            ) VALUES (?, ?, 'dt', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, '', '', '', '', ?, ?, 0, ?, ?, ?)
            """,
            parameters,
        )

    def teaching_backfill_binding_update_notation(self, parameters: Any = ()) -> sqlite3.Cursor:
        return self._connection.execute(
            "UPDATE OR IGNORE tm_notation SET course_id = ? WHERE binding_id = ? AND course_id = ''",
            parameters,
        )

    def teaching_rekey_binding_update_events(self, parameters: Any = ()) -> sqlite3.Cursor:
        return self._connection.execute(
            "UPDATE tm_events SET course_id = ? WHERE binding_id = ?", parameters
        )

    def teaching_rekey_binding_update_attempt_meta(self, parameters: Any = ()) -> sqlite3.Cursor:
        return self._connection.execute(
            "UPDATE tm_attempt_meta SET course_id = ? WHERE binding_id = ?", parameters
        )

    def teaching_rekey_binding_update_notation(self, parameters: Any = ()) -> sqlite3.Cursor:
        return self._connection.execute(
            "UPDATE OR IGNORE tm_notation SET course_id = ? WHERE binding_id = ?", parameters
        )

    def teaching_rekey_binding_delete__tm_rekey_refs(self, parameters: Any = ()) -> sqlite3.Cursor:
        return self._connection.execute("DELETE FROM _tm_rekey_refs", parameters)

    def teaching_rekey_binding_insert__tm_rekey_refs(self, parameters: Any = ()) -> sqlite3.Cursor:
        return self._connection.executemany(
            "INSERT OR IGNORE INTO _tm_rekey_refs(ref) VALUES (?)", parameters
        )

    def teaching_upsert_notation_update_notation(self, parameters: Any = ()) -> sqlite3.Cursor:
        return self._connection.execute(
            "UPDATE tm_notation SET last_used_at = ? WHERE id = ?", parameters
        )

    def teaching_void_notation_of_turns_update_notation(
        self, placeholders: Any, parameters: Any = ()
    ) -> sqlite3.Cursor:
        return self._connection.execute(
            f"""
                        UPDATE tm_notation SET voided = 1, void_reason = ?
                        WHERE voided = 0 AND first_turn_id IN ({placeholders})
                        """,
            parameters,
        )

    def teaching_apply_supersession_update_turn_records(
        self, parameters: Any = ()
    ) -> sqlite3.Cursor:
        return self._connection.execute(
            """
                UPDATE tm_turn_records SET status = 'superseded', superseded_by_turn_id = ?
                WHERE turn_id = ? AND session_id = ? AND status = 'active'
                """,
            parameters,
        )

    def teaching_void_deleted_turns_update_turn_records(
        self, parameters: Any = ()
    ) -> sqlite3.Cursor:
        return self._connection.execute(
            """
                UPDATE tm_turn_records SET status = 'superseded', superseded_by_turn_id = ?
                WHERE turn_id = ? AND session_id = ? AND status = 'active'
                """,
            parameters,
        )

    def teaching_supersede_turns_update_events(self, parameters: Any = ()) -> sqlite3.Cursor:
        return self._connection.execute(
            """
                UPDATE tm_events
                SET voided = 1, void_reason = 'superseded', voided_by_turn_id = ?
                WHERE turn_id = ? AND session_id = ? AND supersede_keep = 0 AND voided = 0
                """,
            parameters,
        )

    def teaching_flag_dependents_update_notation(
        self, placeholders: Any, parameters: Any = ()
    ) -> sqlite3.Cursor:
        return self._connection.execute(
            f"""
                        UPDATE tm_notation SET voided = 1, void_reason = 'superseded'
                        WHERE voided = 0 AND first_event_id IN ({placeholders})
                        """,
            parameters,
        )

    def teaching_flag_dependents_update_misconceptions(
        self, placeholders: Any, parameters: Any = ()
    ) -> sqlite3.Cursor:
        return self._connection.execute(
            f"""
                        UPDATE tm_misconceptions SET needs_recompute = 1
                        WHERE needs_recompute = 0 AND (
                            id IN (SELECT misconception_id FROM tm_misconception_evidence
                                   WHERE event_id IN ({placeholders}))
                            OR first_event_id IN ({placeholders}) OR last_event_id IN ({placeholders}))
                        """,
            parameters,
        )

    def teaching_rekey_binding_delete__tm_rekey_refs_2(
        self, parameters: Any = ()
    ) -> sqlite3.Cursor:
        return self._connection.execute("DELETE FROM _tm_rekey_refs", parameters)

    def teaching_rekey_misconceptions_update_misconception_evidence(
        self, parameters: Any = ()
    ) -> sqlite3.Cursor:
        return self._connection.execute(
            """
                UPDATE OR IGNORE tm_misconception_evidence SET misconception_id = ?
                WHERE misconception_id = ? AND event_id IN (SELECT ref FROM _tm_rekey_refs)
                """,
            parameters,
        )

    def teaching_rekey_misconceptions_delete_misconception_evidence(
        self, parameters: Any = ()
    ) -> sqlite3.Cursor:
        return self._connection.execute(
            """
                DELETE FROM tm_misconception_evidence
                WHERE misconception_id = ? AND event_id IN (SELECT ref FROM _tm_rekey_refs)
                """,
            parameters,
        )

    def teaching_rekey_misconceptions_update_misconceptions(
        self, parameters: Any = ()
    ) -> sqlite3.Cursor:
        return self._connection.execute(
            "UPDATE tm_misconceptions SET needs_recompute = 1, updated_at = ? WHERE id IN (?, ?)",
            parameters,
        )

    def teaching_turn_keys_select_turn_records(self, parameters: Any = ()) -> sqlite3.Cursor:
        return self._connection.execute(
            "SELECT session_id, binding_id, course_id, path_id, status FROM tm_turn_records WHERE turn_id = ?",
            parameters,
        )

    def teaching_ingest_once_insert_events(self, parameters: Any = ()) -> sqlite3.Cursor:
        return self._connection.execute(
            """
                    INSERT OR IGNORE INTO tm_events (
                        event_id, schema, producer, user_id, workspace_id, course_id, path_id, binding_id,
                        session_id, turn_id, seq, kp_id, phase, move, move_subtype,
                        move_vocab_version, event_type, payload_json,
                        validator_failures_json, template_fallback, voided, supersede_keep, created_at, ingested_at
                    ) VALUES (?, ?, 'tm', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, 0, ?, ?)
                    """,
            parameters,
        )

    def teaching_tm_rows_select_events(self, parameters: Any = ()) -> sqlite3.Cursor:
        return self._connection.execute(
            "SELECT COUNT(*) AS n FROM tm_events WHERE turn_id = ? AND producer = 'tm'", parameters
        )

    def teaching_upsert_notation_select_notation(self, parameters: Any = ()) -> sqlite3.Cursor:
        return self._connection.execute(
            """
            SELECT id FROM tm_notation
            WHERE course_id = ? AND kind = ? AND norm_key = ? AND voided = 0
            """,
            parameters,
        )

    def teaching_record_attempts_insert_attempt_meta(self, parameters: Any = ()) -> sqlite3.Cursor:
        return self._connection.execute(
            """
                    INSERT OR IGNORE INTO tm_attempt_meta (
                        attempt_ref, path_id, kp_id, session_id, turn_id, binding_id, course_id,
                        question_id, interaction_id, independent, attempt_index, closed_book,
                        answer_status, verifiability, question_snapshot_json, exercise_id, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, NULL, '', '', ?, ?, ?)
                    """,
            parameters,
        )

    def teaching_record_attempts_update_events(
        self, placeholders: Any, parameters: Any = ()
    ) -> sqlite3.Cursor:
        return self._connection.execute(
            f"""
                            UPDATE tm_events SET supersede_keep = 1
                            WHERE id = (
                                SELECT id FROM tm_events
                                WHERE event_type = 'practice_requested' AND session_id = ? AND voided = 0
                                  AND (json_extract(payload_json, '$.question_id') IN ({placeholders})
                                       OR json_extract(payload_json, '$.interaction_id') IN ({placeholders}))
                                ORDER BY created_at DESC, id DESC LIMIT 1
                            )
                            """,
            parameters,
        )

    def teaching_record_exercise_skips_insert_attempt_meta(
        self, parameters: Any = ()
    ) -> sqlite3.Cursor:
        return self._connection.execute(
            """
                    INSERT OR IGNORE INTO tm_attempt_meta (
                        attempt_ref, path_id, kp_id, session_id, turn_id, binding_id, course_id,
                        question_id, interaction_id, independent, attempt_index, closed_book,
                        answer_status, verifiability, question_snapshot_json, exercise_id, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, NULL, NULL, NULL, '', '', NULL, ?, ?)
                    """,
            parameters,
        )

    def teaching_void_failed_turn_select_events(self, parameters: Any = ()) -> sqlite3.Cursor:
        return self._connection.execute(
            "SELECT id, event_id FROM tm_events WHERE turn_id = ? AND producer = 'tm' AND voided = 1",
            parameters,
        )

    def teaching_materialize_session_voids_select_turn_records(
        self, parameters: Any = ()
    ) -> sqlite3.Cursor:
        return self._connection.execute(
            """
            SELECT turn_id, status FROM tm_turn_records
            WHERE session_id = ? AND status IN ('failed', 'cancelled')
            """,
            parameters,
        )

    def teaching_materialize_session_voids_select_events(
        self, parameters: Any = ()
    ) -> sqlite3.Cursor:
        return self._connection.execute(
            "SELECT id, event_id FROM tm_events WHERE session_id = ? AND voided = 1", parameters
        )

    def teaching_insert_dt_event_select_events(self, parameters: Any = ()) -> sqlite3.Cursor:
        return self._connection.execute("SELECT 1 FROM tm_events WHERE event_id = ?", parameters)

    def teaching_record_answer_exposures_insert_answer_exposures(
        self, parameters: Any = ()
    ) -> sqlite3.Cursor:
        return self._connection.execute(
            """
                    INSERT OR IGNORE INTO tm_answer_exposures (
                        event_id, kind, exercise_id, document_key, chapter_key, user_id, workspace_id,
                        course_id, path_id, session_id, turn_id, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
            parameters,
        )

    def teaching_skipped_exercise_ids_select_attempt_meta(
        self, parameters: Any = ()
    ) -> sqlite3.Cursor:
        return self._connection.execute(
            """
            SELECT DISTINCT exercise_id FROM tm_attempt_meta
            WHERE path_id = ? AND exercise_id IS NOT NULL AND exercise_id != ''
              AND attempt_index IS NULL
            """,
            parameters,
        )

    def teaching_hinted_select_events_effective(self, parameters: Any = ()) -> sqlite3.Cursor:
        return self._connection.execute(
            """
            SELECT 1 FROM tm_events_effective
            WHERE session_id = ? AND kp_id = ? AND event_type = 'hint_given' LIMIT 1
            """,
            parameters,
        )

    def teaching_supersede_turns_select_events(
        self, placeholders: Any, parameters: Any = ()
    ) -> sqlite3.Cursor:
        return self._connection.execute(
            f"SELECT id, event_id FROM tm_events WHERE voided = 1 AND turn_id IN ({placeholders})",
            parameters,
        )

    def teaching_rekey_binding_select_events(self, parameters: Any = ()) -> sqlite3.Cursor:
        return self._connection.execute(
            "SELECT id, event_id FROM tm_events WHERE binding_id = ?", parameters
        )

    def teaching_rekey_misconceptions_select_misconceptions(
        self, parameters: Any = ()
    ) -> sqlite3.Cursor:
        return self._connection.execute(
            """
            SELECT DISTINCT m.* FROM tm_misconceptions AS m
            JOIN tm_misconception_evidence AS e ON e.misconception_id = m.id
            WHERE e.event_id IN (SELECT ref FROM _tm_rekey_refs) AND m.course_id != ?
            """,
            parameters,
        )

    def teaching_rekey_misconceptions_update_misconceptions_2(
        self, parameters: Any = ()
    ) -> sqlite3.Cursor:
        return self._connection.execute(
            "UPDATE tm_misconceptions SET course_id = ?, needs_recompute = 1, updated_at = ? WHERE id = ?",
            parameters,
        )

    def teaching_rekey_misconceptions_insert_misconceptions(
        self, parameters: Any = ()
    ) -> sqlite3.Cursor:
        return self._connection.execute(
            """
                    INSERT INTO tm_misconceptions (
                        user_id, course_id, path_id, kp_id, error_code, statement, status, first_event_id,
                        last_event_id, evidence_count, alternatives_json, valid_context, relapse_count,
                        context_count, last_delayed_check_at, needs_recompute, updated_at
                    )
                    SELECT user_id, ?, path_id, kp_id, error_code, statement, status, NULL,
                           NULL, evidence_count, alternatives_json, valid_context, relapse_count,
                           context_count, last_delayed_check_at, 1, ?
                    FROM tm_misconceptions WHERE id = ?
                    """,
            parameters,
        )

    def teaching_rekey_misconceptions_delete_misconceptions(
        self, parameters: Any = ()
    ) -> sqlite3.Cursor:
        return self._connection.execute("DELETE FROM tm_misconceptions WHERE id = ?", parameters)

    def teaching_exercise_history_select_attempt_meta(self, parameters: Any = ()) -> sqlite3.Cursor:
        return self._connection.execute(
            """
                SELECT exercise_id,
                       MAX(CASE WHEN attempt_index IS NOT NULL THEN created_at END) AS last_attempt
                FROM tm_attempt_meta
                WHERE path_id = ? AND exercise_id IS NOT NULL AND exercise_id != ''
                GROUP BY exercise_id
                """,
            parameters,
        )

    def teaching_rekey_misconceptions_select_misconceptions_2(
        self, parameters: Any = ()
    ) -> sqlite3.Cursor:
        return self._connection.execute(
            "SELECT id FROM tm_misconceptions WHERE course_id = ? AND kp_id = ? AND error_code IS ?",
            parameters,
        )

    def teaching_materialize_session_voids_select_turn_records_2(
        self, parameters: Any = ()
    ) -> sqlite3.Cursor:
        return self._connection.execute(
            "SELECT turn_id FROM tm_turn_records WHERE session_id = ? AND status = 'superseded'",
            parameters,
        )

    def teaching_insert_dt_event_select_events_2(self, parameters: Any = ()) -> sqlite3.Cursor:
        return self._connection.execute(
            "SELECT COALESCE(MAX(seq), ?) + 1 AS next FROM tm_events WHERE turn_id = ? AND seq >= ?",
            parameters,
        )

    def teaching_rekey_misconceptions_select_misconception_evidence(
        self, parameters: Any = ()
    ) -> sqlite3.Cursor:
        return self._connection.execute(
            """
                SELECT COUNT(*) AS n FROM tm_misconception_evidence
                WHERE misconception_id = ? AND event_id NOT IN (SELECT ref FROM _tm_rekey_refs)
                """,
            parameters,
        )

    def teaching_rekey_misconceptions_select_misconception_evidence_2(
        self, parameters: Any = ()
    ) -> sqlite3.Cursor:
        return self._connection.execute(
            "SELECT COUNT(*) AS n FROM tm_misconception_evidence WHERE misconception_id = ?",
            parameters,
        )

    def turn_keys(
        self,
        session_id: str,
        turn_id: str,
        *,
        fallback_binding_id: str = "",
        fallback_path_id: str = "",
        fallback_course_id: str = "",
    ) -> TurnKeys:
        from deeptutor.learning.learning_data import TurnKeys

        row = self.teaching_turn_keys_select_turn_records((turn_id,)).fetchone()
        if row is not None:
            return TurnKeys(
                session_id=str(row["session_id"] or session_id),
                turn_id=turn_id,
                binding_id=str(row["binding_id"] or ""),
                course_id=str(row["course_id"] or ""),
                path_id=str(row["path_id"] or ""),
                recorded=True,
                status=str(row["status"] or ""),
            )
        return TurnKeys(
            session_id=session_id,
            turn_id=turn_id,
            binding_id=fallback_binding_id,
            course_id=fallback_course_id,
            path_id=fallback_path_id,
        )

    def outline_kp_ids(self, path_id: str) -> frozenset[str] | None:
        """Knowledge-point ids of the path outline; ``None`` when the turn runs on no path."""
        if not path_id:
            return None
        row = (
            PathRepository(self._connection)
            .teaching_outline_kp_ids_select_paths((path_id,))
            .fetchone()
        )
        if row is None:
            return None
        try:
            state = json.loads(row["state_json"] or "{}")
        except (TypeError, ValueError):
            return frozenset()
        found: set[str] = set()
        for module in state.get("modules") or []:
            if not isinstance(module, Mapping):
                continue
            for kp in module.get("knowledge_points") or []:
                if isinstance(kp, Mapping) and kp.get("id"):
                    found.add(str(kp["id"]))
        return frozenset(found)

    def _tm_rows(self, turn_id: str) -> int:
        row = self.teaching_tm_rows_select_events((turn_id,)).fetchone()
        return int(row["n"] if row else 0)

    def _write_notation(self, keys: TurnKeys, writes: list[NotationWrite], *, now: float) -> int:
        """Write the turn's freshly ingested notation items; returns how many were dropped (unbound turn)."""
        if not writes:
            return 0
        if not keys.course_id:
            return len(writes)
        for write in writes:
            self._upsert_notation(keys, write.definition, seq=write.seq, now=now)
        return 0

    def _upsert_notation(
        self, keys: TurnKeys, definition: NotationDefinition, *, seq: int, now: float
    ) -> None:
        """Key ``(course_id, kind, norm_key)``: insert the first introduction, else only move ``last_used_at``.

        Idempotency is the caller's: an event that was already ingested never reaches this method, so a
        live key here always means a *different*, later event with the same key.
        """
        live = self.teaching_upsert_notation_select_notation(
            (keys.course_id, definition.kind, definition.norm_key)
        ).fetchone()
        if live is not None:
            self.teaching_upsert_notation_update_notation((now, live["id"]))
            return
        self.teaching_upsert_notation_insert_notation(
            (
                keys.course_id,
                keys.binding_id,
                definition.kind,
                definition.symbol,
                definition.meaning,
                definition.term_zh,
                definition.term_en,
                definition.norm_key,
                definition.source_book,
                f"tm:{keys.turn_id}:{seq}",
                keys.turn_id,
                now,
            )
        )

    def void_notation_of_turns(self, turn_ids: Iterable[str], *, reason: str = "superseded") -> int:
        """A row first introduced by a voided turn is voided with it.

        ``void_reason`` follows the event cascade (``superseded``, ``turn_failed``, ``turn_cancelled``); an
        already voided row keeps its first mark. Returns the number of rows voided now.
        """
        targets = [str(turn_id) for turn_id in turn_ids if str(turn_id)]
        if not targets:
            return 0
        voided = 0
        chunk = 400
        for start in range(0, len(targets), chunk):
            part = targets[start : start + chunk]
            placeholders = ", ".join(("?" for _ in part))
            cursor = TeachingRepository(
                self._connection
            ).teaching_void_notation_of_turns_update_notation(placeholders, (reason, *part))
            voided += int(cursor.rowcount or 0)
        return voided

    def _mark_turn(
        self, turn_id: str, *, status: str, error: str, rejected: int, events: int | None = None
    ) -> None:
        cursor = self.teaching_mark_turn_update_turn_records(
            (self._tm_rows(turn_id) if events is None else events, rejected, status, error, turn_id)
        )
        if not cursor.rowcount:
            logger.info(
                "no tm_turn_records row for %s; ingest status %s not recorded", turn_id, status
            )

    def void_failed_turn(self, *, turn_id: str, status: str) -> int:
        """A turn that ends ``failed``/``cancelled`` keeps no live AI-derived event.

        Called from ``CourseStore.finish_turn`` in its transaction. DT-produced rows are untouched.
        """
        reason = "turn_cancelled" if status == "cancelled" else "turn_failed"
        cursor = self.teaching_void_failed_turn_update_events((reason, turn_id))
        self.void_notation_of_turns([turn_id], reason=reason)
        refs: list[str] = []
        for row in self.teaching_void_failed_turn_select_events((turn_id,)).fetchall():
            refs.extend((str(row["id"]), str(row["event_id"])))
        self.flag_dependents(refs)
        self.teaching_void_failed_turn_update_turn_records((reason, turn_id))
        return int(cursor.rowcount or 0)

    def materialize_session_voids(self, session_id: str) -> int:
        """Before a conversation's turn records are deleted, the view's fallback becomes marks."""
        cursor = TeachingRepository(
            self._connection
        ).teaching_materialize_session_voids_update_events((session_id, session_id))
        failed = self.teaching_materialize_session_voids_select_turn_records(
            (session_id,)
        ).fetchall()
        for row in failed:
            self.void_failed_turn(turn_id=str(row["turn_id"]), status=str(row["status"]))
        superseded = [
            str(row["turn_id"])
            for row in self.teaching_materialize_session_voids_select_turn_records_2(
                (session_id,)
            ).fetchall()
        ]
        self.void_notation_of_turns(superseded)
        refs: list[str] = []
        for row in self.teaching_materialize_session_voids_select_events((session_id,)).fetchall():
            refs.extend((str(row["id"]), str(row["event_id"])))
        self.flag_dependents(refs)
        return int(cursor.rowcount or 0)

    def _keys_with_fallback(
        self, session_id: str, turn_id: str, fallback: Mapping[str, Any] | None
    ) -> TurnKeys:
        block = fallback or {}
        return self.turn_keys(
            session_id,
            turn_id,
            fallback_binding_id=str(block.get("binding_id") or ""),
            fallback_path_id=str(block.get("path_id") or ""),
            fallback_course_id=str(block.get("course_id") or ""),
        )

    def _insert_dt_event(
        self, keys: TurnKeys, event: DtEvent, *, user_id: str, workspace_id: str
    ) -> int:
        event_id = f"dt:{keys.turn_id}:{event.event_type}:{event.key}"
        if self.teaching_insert_dt_event_select_events((event_id,)).fetchone():
            return 0
        seq = int(
            self.teaching_insert_dt_event_select_events_2(
                (
                    LearningIngestLimits.DT_SEQ_BASE - 1,
                    keys.turn_id,
                    LearningIngestLimits.DT_SEQ_BASE,
                )
            ).fetchone()["next"]
        )
        now = time.time()
        cursor = self.teaching_insert_dt_event_insert_events(
            (
                event_id,
                self.DT_SCHEMA,
                user_id,
                workspace_id,
                keys.course_id,
                keys.path_id,
                keys.binding_id,
                keys.session_id,
                keys.turn_id,
                seq,
                event.task_id or None,
                event.kp_id or None,
                event.event_type,
                json.dumps(event.payload, ensure_ascii=False, sort_keys=True),
                1 if event.supersede_keep else 0,
                now,
                now,
            )
        )
        return int(cursor.rowcount or 0)

    def _attempt_counts(self, path_id: str) -> dict[str, int]:
        """How many quiz attempts each knowledge point has on the path (the graded one included)."""
        counts: dict[str, int] = {}
        if not path_id:
            return counts
        row = (
            PathRepository(self._connection)
            .teaching_attempt_counts_select_paths((path_id,))
            .fetchone()
        )
        if row is None:
            return counts
        try:
            state = json.loads(row["state_json"] or "{}")
        except (TypeError, ValueError):
            return counts
        for attempt in state.get("quiz_attempts") or []:
            if isinstance(attempt, Mapping):
                kp_id = str(attempt.get("knowledge_point_id") or "")
                counts[kp_id] = counts.get(kp_id, 0) + 1
        return counts

    @classmethod
    def exposures_of(cls, row: Mapping[str, Any]) -> list[tuple[str, str, str, str]]:
        """``(kind, exercise_id, document_key, chapter_key)`` of one validated ``hint_given`` row.

        The kind is ``payload.kind`` when it is an exposure kind, else ``move_subtype``. ``answer_shown`` names bank
        items (``payload.exercise_ids``); ``chapter_answers_seen`` names one chapter (``payload.document_key`` and
        ``payload.chapter_key``, both required). Any other row has no exposure.
        """
        if row.get("event_type") != "hint_given":
            return []
        try:
            payload = json.loads(row.get("payload_json") or "{}")
        except ValueError:
            return []
        if not isinstance(payload, Mapping):
            return []
        kind = payload.get("kind")
        if kind not in cls.EXPOSURE_KINDS:
            kind = row.get("move_subtype")
        if kind == "answer_shown":
            ids = payload.get("exercise_ids")
            if not isinstance(ids, list):
                return []
            return [
                (kind, item, "", "")
                for item in dict.fromkeys(ids)
                if isinstance(item, str) and item
            ]
        if kind == "chapter_answers_seen":
            document_key, chapter_key = (payload.get("document_key"), payload.get("chapter_key"))
            if (
                isinstance(document_key, str)
                and document_key
                and isinstance(chapter_key, str)
                and chapter_key
            ):
                return [(kind, "", document_key, chapter_key)]
        return []

    def record_answer_exposures(
        self, request: IngestRequest, keys: TurnKeys, rows: Iterable[Mapping[str, Any]]
    ) -> int:
        """Write the exposures of one turn's validated rows to ``tm_answer_exposures`` (idempotent).

        Called before the outcome and turn-status checks: a failed, cancelled or superseded turn keeps its
        exposures, and nothing voids them later. Returns the number of rows written now.
        """
        written = 0
        now = time.time()
        for row in rows:
            event_id = f"tm:{request.turn_id}:{row['seq']}"
            for kind, exercise_id, document_key, chapter_key in self.exposures_of(row):
                cursor = TeachingRepository(
                    self._connection
                ).teaching_record_answer_exposures_insert_answer_exposures(
                    (
                        event_id,
                        kind,
                        exercise_id,
                        document_key,
                        chapter_key,
                        request.user_id,
                        request.workspace_id,
                        keys.course_id,
                        keys.path_id,
                        keys.session_id,
                        request.turn_id,
                        row["created_at"] if row.get("created_at") is not None else now,
                    )
                )
                written += int(cursor.rowcount or 0)
        return written

    def _exposure_rows(self, kind: str, user_id: str) -> list[sqlite3.Row]:
        """Exposure rows of this learner on every path and session.

        Isolation between learners comes from the per-user store (``mastery.sqlite3`` lives in the learner's own
        workspace), not from this filter: ``user_id IN (?, '')`` only leaves out rows recorded for another non-empty
        user, and keeps rows written without a user id, which in a per-user store can only be this learner's."""
        sql = (
            "SELECT exercise_id, document_key, chapter_key FROM tm_answer_exposures WHERE kind = ?"
        )
        params: list[Any] = [kind]
        if user_id:
            sql += " AND user_id IN (?, '')"
            params.append(user_id)
        return self._connection.execute(sql, params).fetchall()

    def answer_shown_exercise_ids(self, *, user_id: str = "") -> set[str]:
        """Bank items whose answer the tutor showed this learner (``answer_shown``): never served again as new
        cards, and a later attempt on one is never independent. Read from ``tm_answer_exposures``, so voided and
        superseded turns still count."""
        return {str(row[0]) for row in self._exposure_rows("answer_shown", user_id) if row[0]}

    def answers_seen_chapters(self, *, user_id: str = "") -> set[tuple[str, str]]:
        """``(document_key, chapter_key)`` of chapters whose answers this learner saw (``chapter_answers_seen``):
        their items are not served again as new cards; scoring is unchanged."""
        return {
            (str(row[1]), str(row[2]))
            for row in self._exposure_rows("chapter_answers_seen", user_id)
            if row[1] and row[2]
        }

    def skipped_exercise_ids(self, *, path_id: str) -> set[str]:
        """Exercise ids of cards this learner skipped on one path (``attempt_index IS NULL`` rows).

        ``seen_exercise_ids`` unions these rows with graded attempts and answer exposures; this view keeps a
        skip distinguishable from an attempt, because a skip is never a chapter-fallback candidate.
        """
        if not path_id:
            return set()
        rows = self.teaching_skipped_exercise_ids_select_attempt_meta((path_id,)).fetchall()
        return {str(row[0]) for row in rows if row[0]}

    def exercise_history(self, *, user_id: str = "", path_id: str = "") -> dict[str, Any]:
        """What one learner already met, split for the book-exercise picker.

        Answer exposures are per user and span every path (an answer shown is never unseen). Attempts and skips
        are per ``path_id``: an attempt counts however it was later voided (an invalid question or a wrong key
        must not be served as new), a skip row (``attempt_index IS NULL``) is not an attempt, and rows without
        an ``exercise_id`` are ignored. ``attempted`` maps an id to its most recent attempt time.
        """
        answer_shown = self.answer_shown_exercise_ids(user_id=user_id)
        chapters = self.answers_seen_chapters(user_id=user_id)
        attempted: dict[str, float] = {}
        skipped: set[str] = set()
        if path_id:
            rows = self.teaching_exercise_history_select_attempt_meta((path_id,)).fetchall()
            for row in rows:
                exercise_id = str(row[0] or "")
                if not exercise_id:
                    continue
                last_attempt = row[1]
                if last_attempt is None:
                    skipped.add(exercise_id)
                else:
                    attempted[exercise_id] = float(last_attempt or 0.0)
        return {
            "answer_shown": frozenset(answer_shown),
            "attempted": attempted,
            "skipped": frozenset(skipped),
            "answers_seen_chapters": frozenset(chapters),
        }

    def _hinted(self, session_id: str, kp_id: str) -> bool:
        """A hint or demonstration on this objective earlier in the conversation."""
        if not kp_id:
            return False
        row = self.teaching_hinted_select_events_effective((session_id, kp_id)).fetchone()
        return row is not None

    def supersede_turns(self, *, session_id: str, turn_ids: Iterable[str], by_turn_id: str) -> int:
        """Void the AI-derived events of superseded turns and flag what depended on them.

        ``supersede_keep = 1`` rows (an answered card's ``attempt_graded`` and its ``practice_requested``)
        stay. Already voided rows keep their first mark. Returns the number of rows voided now.
        """
        targets = [str(turn_id) for turn_id in turn_ids if turn_id and str(turn_id) != by_turn_id]
        if not targets:
            return 0
        voided = 0
        for turn_id in targets:
            cursor = self.teaching_supersede_turns_update_events((by_turn_id, turn_id, session_id))
            voided += int(cursor.rowcount or 0)
        placeholders = ", ".join(("?" for _ in targets))
        self.void_notation_of_turns(targets)
        refs: list[str] = []
        if voided:
            for row in self.teaching_supersede_turns_select_events(
                placeholders, tuple(targets)
            ).fetchall():
                refs.extend((str(row["id"]), str(row["event_id"])))
            self.flag_dependents(refs)
        return voided

    def flag_dependents(self, refs: list[str]) -> None:
        """Notation first introduced by a voided event is voided; misconceptions citing one need recompute."""
        if not refs:
            return
        chunk = 400
        for start in range(0, len(refs), chunk):
            part = refs[start : start + chunk]
            placeholders = ", ".join(("?" for _ in part))
            self.teaching_flag_dependents_update_notation(placeholders, tuple(part))
            self.teaching_flag_dependents_update_misconceptions(placeholders, tuple(part) * 3)

    def backfill_binding(self, *, binding_id: str, course_id: str, path_id: str) -> None:
        """A pending binding that resolves gives its unfiled rows the course (and path)."""
        for table in ("tm_events", "tm_attempt_meta"):
            self._connection.execute(
                f"UPDATE {table} SET course_id = ?, path_id = ? WHERE binding_id = ? AND course_id = ''",
                (course_id, path_id, binding_id),
            )
        self.teaching_backfill_binding_update_notation((course_id, binding_id))

    def adopt_unbound(
        self, *, session_id: str, binding_id: str, course_id: str, path_id: str
    ) -> None:
        """A conversation that had no binding row at all: its rows join the new binding (as turn records do)."""
        for table in ("tm_events", "tm_attempt_meta"):
            self._connection.execute(
                f"""
                UPDATE {table} SET binding_id = ?, course_id = ?, path_id = ?
                WHERE session_id = ? AND binding_id = '' AND course_id = ''
                """,
                (binding_id, course_id, path_id, session_id),
            )

    def _rekey_misconceptions(self, course_id: str) -> None:
        now = time.time()
        rows = self.teaching_rekey_misconceptions_select_misconceptions((course_id,)).fetchall()
        for row in rows:
            mid = int(row["id"])
            others = self.teaching_rekey_misconceptions_select_misconception_evidence(
                (mid,)
            ).fetchone()["n"]
            target = self.teaching_rekey_misconceptions_select_misconceptions_2(
                (course_id, row["kp_id"], row["error_code"])
            ).fetchone()
            if target is None and (not others):
                TeachingRepository(
                    self._connection
                ).teaching_rekey_misconceptions_update_misconceptions_2((course_id, now, mid))
                continue
            if target is None:
                cursor = TeachingRepository(
                    self._connection
                ).teaching_rekey_misconceptions_insert_misconceptions((course_id, now, mid))
                target_id = int(cursor.lastrowid)
            else:
                target_id = int(target["id"])
            TeachingRepository(
                self._connection
            ).teaching_rekey_misconceptions_update_misconception_evidence((target_id, mid))
            TeachingRepository(
                self._connection
            ).teaching_rekey_misconceptions_delete_misconception_evidence((mid,))
            TeachingRepository(
                self._connection
            ).teaching_rekey_misconceptions_update_misconceptions((now, mid, target_id))
            remaining = self.teaching_rekey_misconceptions_select_misconception_evidence_2(
                (mid,)
            ).fetchone()["n"]
            if not remaining:
                TeachingRepository(
                    self._connection
                ).teaching_rekey_misconceptions_delete_misconceptions((mid,))

    def notation_items(self, course_id, limit):
        return [
            dict(row)
            for row in self._connection.execute(
                "\n                SELECT n.kind, n.norm_key, n.symbol, n.meaning, n.term_zh, n.term_en, n.last_used_at,\n                       t.session_id AS first_session_id\n                FROM tm_notation AS n\n                LEFT JOIN tm_turn_records AS t ON t.turn_id = n.first_turn_id\n                WHERE n.course_id = ? AND n.voided = 0\n                ORDER BY n.last_used_at IS NULL, n.last_used_at DESC,\n                         COALESCE(t.created_at, 0) DESC, n.id DESC\n                LIMIT ?\n                ",
                (course_id, limit),
            ).fetchall()
        ]

    def seen_exercise_ids(self, *, path_id: str = "") -> set[str]:
        sql = (
            "SELECT DISTINCT exercise_id FROM tm_attempt_meta "
            "WHERE exercise_id IS NOT NULL AND exercise_id != ''"
        )
        params = ()
        if path_id:
            sql += " AND path_id = ?"
            params = (path_id,)
        return {row[0] for row in self._connection.execute(sql, params).fetchall()}

    URL_TABLES = {
        "tm_notation",
        "tm_attempt_meta",
        "tm_kp_facets",
        "tm_misconceptions",
        "tm_events",
        "tm_misconception_evidence",
        "tm_answer_exposures",
        "tm_error_tags",
        "tm_turn_records",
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
