"""Offline session-side steps of the academic-tables migration, on a borrowed connection.

The session database owns these reads and writes; the migration script orchestrates
them and hands typed rows to the academic application. Nothing here runs in the live
service: ``turn_change_intents`` is dropped once drained (PR-B converts leftover rows
at startup), and the book-reference pin writes preferences exactly as
``update_session_preferences(..., touch=False)`` does. Callers own transactions.
"""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
import sqlite3
from typing import Any

from .sqlite_store import SQLiteSessionStore, _json_dumps, _json_loads
from .workspace_preferences import upgrade_workspace_preferences

TURN_INTENT_TABLE = "turn_change_intents"
@dataclass(frozen=True, slots=True)
class BookrefCandidate:
    """A live native conversation as the former pin pass saw it."""

    session_id: str
    preferences: Mapping[str, Any] = field(repr=False)
    snapshot_references: Any = field(repr=False)


def table_names(conn: sqlite3.Connection) -> set[str]:
    return {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}


def turn_intent_status(conn: sqlite3.Connection) -> tuple[bool, int]:
    """Whether ``turn_change_intents`` exists, and how many rows are not yet finished."""
    if TURN_INTENT_TABLE not in table_names(conn):
        return False, 0
    pending = conn.execute(
        "SELECT COUNT(*) FROM turn_change_intents WHERE state NOT IN ('completed','aborted')"
    ).fetchone()[0]
    return True, int(pending)


def drop_turn_change_intents(conn: sqlite3.Connection) -> None:
    """Drop the drained table; an unfinished row keeps it for PR-B's startup conversion."""
    exists, pending = turn_intent_status(conn)
    if not exists:
        return
    if pending:
        raise ValueError("turn_change_intents still has unfinished rows")
    conn.execute("DROP TABLE turn_change_intents")


def bookref_candidates(conn: sqlite3.Connection) -> list[BookrefCandidate]:
    """Live native conversations (as ``list_sessions`` lists them) with their pin inputs."""
    candidates = []
    rows = conn.execute(
        "SELECT s.id, s.preferences_json FROM sessions s "
        + SQLiteSessionStore._WHERE_NATIVE
        + " ORDER BY s.id"
    ).fetchall()
    for session_id, preferences_json in rows:
        last_user = conn.execute(
            "SELECT metadata_json FROM messages WHERE session_id=? AND role='user' "
            "ORDER BY id DESC LIMIT 1",
            (session_id,),
        ).fetchone()
        metadata = _json_loads(last_user[0], {}) if last_user else {}
        snapshot = (
            (metadata.get("request_snapshot") or metadata.get("requestSnapshot") or {})
            if isinstance(metadata, dict)
            else {}
        )
        preferences = _json_loads(preferences_json, {})
        candidates.append(
            BookrefCandidate(
                str(session_id),
                preferences if isinstance(preferences, dict) else {},
                snapshot.get("bookReferences") if isinstance(snapshot, dict) else None,
            )
        )
    return candidates


def pin_session_path(conn: sqlite3.Connection, session_id: str, path_id: str) -> bool:
    """Merge ``mastery_path_id`` without touching ``updated_at``; an explicit one wins."""
    row = conn.execute("SELECT preferences_json FROM sessions WHERE id=?", (session_id,)).fetchone()
    if row is None:
        return False
    current = _json_loads(row[0], {})
    if str(current.get("mastery_path_id") or "").strip():
        return False
    merged = upgrade_workspace_preferences({**current, "mastery_path_id": path_id})
    conn.execute(
        "UPDATE sessions SET preferences_json=? WHERE id=?", (_json_dumps(merged), session_id)
    )
    return True


__all__ = [
    "BookrefCandidate",
    "TURN_INTENT_TABLE",
    "bookref_candidates",
    "drop_turn_change_intents",
    "pin_session_path",
    "turn_intent_status",
]
