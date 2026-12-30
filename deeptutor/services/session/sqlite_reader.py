"""Detached SQLite projections without initialization or schema changes."""

from __future__ import annotations

from contextlib import contextmanager
from copy import deepcopy
import json
import logging
from pathlib import Path
import re
import sqlite3

from .cited_attachments import SentFiles
from .ports import (
    ListedTurnAttachment,
    SessionActivity,
    SessionPreferences,
    SessionSource,
    TurnAttachment,
)
from .quote_attachments import is_quote
from .sqlite_store import SQLiteSessionStore

logger = logging.getLogger(__name__)
# Pictures the app took out of a sent document (``document_extractor``). Matched by ID because an
# edited question resends them without their ``embedded`` mark.
_EXTRACTED_PICTURE_ID = re.compile(r".+-e\d{2,}")


def page_bounds(limit: int, offset: int = 0) -> None:
    if not 1 <= limit <= 1000 or offset < 0:
        raise ValueError("Session page requires limit 1..1000 and nonnegative offset")


def summary_value(row):
    if row is None:
        return None
    value = deepcopy(row)
    value["preferences"] = SessionPreferences(value.get("preferences") or {})
    value["summary_up_to_msg_id"] = value.get("summary_up_to_msg_id") or None
    return value


class _ReadOnlyStore(SQLiteSessionStore):
    def __init__(self, path: Path) -> None:
        self.db_path = path

    def read_connection(self):
        return self._connect()

    @contextmanager
    def _connect(self):
        conn = sqlite3.connect(f"{self.db_path.as_uri()}?mode=ro", uri=True)
        conn.row_factory = sqlite3.Row
        try:
            conn.execute("PRAGMA query_only=ON")
            with conn:
                yield conn
        finally:
            conn.close()


class SQLiteSessionReader:
    """Read existing storage; source verification must distinguish failures from absence."""

    def __init__(self, path: Path, *, source_verification: bool = False) -> None:
        self._store = _ReadOnlyStore(Path(path).absolute())
        self._path = self._store.db_path
        self._source_verification = source_verification

    def get_session(self, session_id):
        if not self._path.exists():
            return None
        try:
            rows = self._store._get_session_summaries_sync([session_id])
        except sqlite3.Error:
            with self._store.read_connection() as conn:
                row = conn.execute(
                    "SELECT id,title,created_at,updated_at FROM sessions WHERE id=?",
                    (session_id,),
                ).fetchone()
            rows = [dict(row)] if row else []
        if not rows:
            return None
        return summary_value(rows[0])

    def get_session_summaries(self, session_ids):
        if len(session_ids) > 1000:
            raise ValueError("Session batch requires at most 1000 IDs")
        if not session_ids or (not self._source_verification and not self._path.exists()):
            return ()
        return tuple(summary_value(row) for row in self._store._get_session_summaries_sync(list(session_ids)))

    def list_sessions(
        self, *, limit=200, offset=0, include_deleted=False, include_imported=False
    ):
        page_bounds(limit, offset)
        if not self._path.exists():
            return ()
        where = self._where(include_deleted, include_imported)
        try:
            rows = self._store._list_session_summaries_sync(where, limit, offset)
        except sqlite3.Error:
            with self._store.read_connection() as conn:
                rows = [dict(row) for row in conn.execute(
                    "SELECT id,title,created_at,updated_at FROM sessions "
                    "ORDER BY updated_at DESC,id ASC LIMIT ? OFFSET ?", (limit, offset)
                )]
        return tuple(summary_value(row) for row in rows)

    @staticmethod
    def _where(include_deleted, include_imported):
        clauses = ["1=1"]
        if not include_deleted:
            clauses.append("s.deleted_at IS NULL")
        if not include_imported:
            clauses.append("substr(s.id,1,9) != 'imported_'")
        return "WHERE " + " AND ".join(clauses)

    def get_messages(self, session_id):
        if not self._source_verification and not self._path.exists():
            return ()
        try:
            rows = self._store._get_messages_sync(session_id)
        except (sqlite3.Error, TypeError, ValueError):
            if self._source_verification:
                raise
            rows = self._raw_messages(session_id)
        else:
            unreadable = self._unreadable_metadata_ids(session_id)
            if unreadable:
                rows = [
                    {**row, "_metadata_error": True} if row.get("id") in unreadable else row
                    for row in rows
                ]
        return tuple(sorted(rows, key=lambda r: (r["created_at"], r["id"])))

    def _unreadable_metadata_ids(self, session_id):
        """Ids whose stored metadata is not JSON; the store reads them as empty."""
        with self._store.read_connection() as conn:
            return {
                row[0]
                for row in conn.execute(
                    "SELECT id FROM messages WHERE session_id=? AND metadata_json IS NOT NULL "
                    "AND metadata_json!='' AND json_valid(metadata_json)=0",
                    (session_id,),
                )
            }

    def _raw_messages(self, session_id):
        with self._store.read_connection() as conn:
            columns = {
                row["name"] for row in conn.execute("PRAGMA table_info(messages)")
            }
            selected = [
                column if column in columns else default
                for column, default in (
                    ("id", "NULL AS id"),
                    ("session_id", "'' AS session_id"),
                    ("role", "'' AS role"),
                    ("content", "'' AS content"),
                    ("capability", "'' AS capability"),
                    ("metadata_json", "'{}' AS metadata_json"),
                    ("created_at", "0 AS created_at"),
                    ("parent_message_id", "NULL AS parent_message_id"),
                )
            ]
            rows = conn.execute(
                f"SELECT {','.join(selected)} FROM messages WHERE session_id=? ORDER BY id",
                (session_id,),
            ).fetchall()
        result = []
        for row in rows:
            value = dict(row)
            try:
                value["metadata"] = json.loads(value.pop("metadata_json") or "{}")
            except (TypeError, ValueError):
                # Callers such as data migration report the skipped metadata.
                value["metadata"] = {}
                value["_metadata_error"] = True
            result.append(value)
        return result

    def get_messages_for_context(self, session_id, *, leaf_message_id=None):
        if not self._source_verification and not self._path.exists():
            return ()
        if leaf_message_id is None:
            with self._store.read_connection() as conn:
                row = conn.execute(
                    "SELECT id FROM messages WHERE session_id=? ORDER BY id DESC LIMIT 1",
                    (session_id,),
                ).fetchone()
            if row is None:
                return ()
            leaf_message_id = row[0]
        try:
            rows = self._store._get_messages_for_context_sync(session_id, int(leaf_message_id))
        except (TypeError, ValueError):
            return ()
        return tuple({**row, "session_id": session_id} for row in rows)

    def get_turn(self, turn_id):
        if not self._source_verification and not self._path.exists():
            return None
        return self._store._get_turn_sync(turn_id)

    def get_turn_attachment(self, turn_id, attachment_id):
        for item in self._branch_attachments(turn_id) or ():
            if item["attachment_id"] == attachment_id:
                return TurnAttachment(
                    session_id=item["session_id"],
                    attachment_id=attachment_id,
                    filename=item["filename"],
                    mime_type=item["mime_type"],
                )
        return None

    def list_turn_attachments(self, turn_id):
        found = self._branch_attachments(turn_id)
        if found is None:
            return None
        nearest = {}
        for item in found:
            if not _EXTRACTED_PICTURE_ID.fullmatch(item["attachment_id"]):
                nearest.setdefault(item["attachment_id"], item)
        return tuple(nearest.values())

    def name_cited_attachments(self, turn_id, rows):
        if not self._path.exists():
            raise LookupError("No conversation store")
        with self._store.read_connection() as conn:
            turn = conn.execute("SELECT session_id FROM turns WHERE id=?", (turn_id,)).fetchone()
            if turn is None:
                raise LookupError("Unknown turn")
            return SentFiles.of_session(conn, turn["session_id"]).mark(rows)

    def _branch_attachments(self, turn_id):
        """Files of the turn's branch, newest message first and in sent order; None: no such turn."""
        if not self._path.exists():
            return None
        with self._store.read_connection() as conn:
            turn = conn.execute(
                "SELECT t.session_id FROM turns t JOIN sessions s ON s.id=t.session_id "
                "WHERE t.id=? AND s.deleted_at IS NULL",
                (turn_id,),
            ).fetchone()
            if turn is None:
                return None
            session_id = turn["session_id"]
            leaf = self._turn_message_id(conn, session_id, turn_id)
            # UNION (not UNION ALL) also ends the walk on a corrupted parent cycle.
            rows = conn.execute(
                """WITH RECURSIVE branch(id) AS (
                       SELECT ?
                       UNION
                       SELECT m.parent_message_id FROM messages m JOIN branch b ON m.id=b.id
                       WHERE m.session_id=? AND m.parent_message_id IS NOT NULL)
                   SELECT m.id, m.parent_message_id, m.role,
                          CASE WHEN m.role='user' THEN m.attachments_json END AS attachments_json
                   FROM messages m JOIN branch b ON m.id=b.id
                   WHERE m.session_id=?""",
                (leaf, session_id, session_id),
            ).fetchall()
        by_id = {row["id"]: row for row in rows}
        if leaf not in by_id:
            return None
        found, turns_ago = [], 0
        # The branch is ordered by its parent links; message IDs do not promise that order.
        while (row := by_id.pop(leaf, None)) is not None:
            leaf = row["parent_message_id"]
            if row["role"] != "user":
                continue
            try:
                records = json.loads(row["attachments_json"] or "[]")
            except ValueError:
                logger.warning("Unreadable attachment records on message %s", row["id"])
                records = []
            for record in records:
                attachment_id = str(record.get("id") or "")
                if attachment_id and not is_quote(record):
                    found.append(
                        ListedTurnAttachment(
                            session_id=session_id,
                            attachment_id=attachment_id,
                            filename=str(record.get("filename") or ""),
                            mime_type=str(record.get("mime_type") or ""),
                            turns_ago=turns_ago,
                        )
                    )
            turns_ago += 1
        return found

    @staticmethod
    def _turn_message_id(conn, session_id, turn_id):
        """The student's message this turn answers; a regenerated turn names an earlier one."""
        row = conn.execute(
            "SELECT id FROM messages WHERE session_id=? AND role='user' "
            "AND json_valid(metadata_json) AND json_extract(metadata_json,'$.turn_id')=? "
            "ORDER BY id DESC LIMIT 1",
            (session_id, turn_id),
        ).fetchone()
        if row is None:
            row = conn.execute(
                "SELECT json_extract(metadata_json,'$.regenerated_from_message_id') AS id "
                "FROM turn_events WHERE turn_id=? AND type='session' AND json_valid(metadata_json) "
                "ORDER BY seq LIMIT 1",
                (turn_id,),
            ).fetchone()
        return int(row["id"]) if row is not None and row["id"] is not None else None

    def list_active_turns(self, session_id):
        if not self._path.exists():
            return ()
        rows = self._store._list_active_turns_sync(session_id)
        return tuple(sorted(rows, key=lambda row: (row["created_at"], row["id"])))

    def get_turn_events(self, turn_id):
        return tuple(self._store._get_turn_events_sync(turn_id)) if self._path.exists() else ()

    def activity(self, *, start, end):
        if not self._path.exists():
            return ()
        with self._store.read_connection() as conn:
            rows = conn.execute(
                """SELECT s.id,s.title,m.created_at FROM messages m
                   JOIN sessions s ON s.id=m.session_id
                   WHERE s.deleted_at IS NULL AND m.role='user'
                     AND m.created_at>=? AND m.created_at<?
                   ORDER BY m.created_at,m.id""",
                (start, end),
            ).fetchall()
        return tuple(SessionActivity(*row) for row in rows)

    def read_source(self, source_id):
        from .source_inventory import serialize_referenced_transcript

        session = self.get_session(source_id)
        if session is None:
            return None
        rows = self.get_messages_for_context(source_id)
        text = serialize_referenced_transcript(session, rows, language="en")
        return SessionSource(text, session.get("title") or "") if text else None
