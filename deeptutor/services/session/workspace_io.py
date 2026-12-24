# Modified by the Gradus project, 2026.
"""Owner operations for offline workspace snapshots and transcript transfer."""

from __future__ import annotations

from contextlib import closing
import json
from pathlib import Path
import sqlite3
from urllib.parse import quote

from deeptutor.services.session.stored_failures import replace_in_export
from deeptutor.services.workspace.models import WorkspaceError
from deeptutor.services.workspace.references import rebind_local_urls

from .raw_logs import NOT_RAW_LOG_SQL, without_raw_logs


def sqlite_sessions(database: Path) -> list[dict]:
    if not database.exists():
        return []
    with closing(sqlite3.connect(f"file:{quote(str(database), safe='/')}?mode=ro", uri=True)) as conn:
        conn.row_factory = sqlite3.Row
        return [dict(row) for row in conn.execute(
            "SELECT id,title,preferences_json FROM sessions",
        )]


def transfer_workspace_sessions(
    source: Path,
    destination: Path,
    session_ids: set[str],
    source_workspace_id: str,
    destination_workspace_id: str,
) -> int:
    """Compose source deletion delivery and transfer selected transcripts."""
    from deeptutor.services.session.deletion_lifecycle import compose_session_deletions
    from deeptutor.services.session.sqlite_store import SQLiteSessionStore
    from deeptutor.services.session.transfer import transfer_sessions
    from deeptutor.services.workspace.context import workspace_context

    with workspace_context(source_workspace_id):
        source_store = SQLiteSessionStore(source)
        compose_session_deletions(source_store)
    return transfer_sessions(
        source,
        destination,
        session_ids,
        destination_workspace_id,
        deletions=source_store.deletions,
    )


def has_active_turns(database: Path) -> bool:
    if not database.exists():
        return False
    with closing(sqlite3.connect(f"file:{quote(str(database), safe='/')}?mode=ro", uri=True)) as conn:
        return bool(conn.execute(
            "SELECT 1 FROM turns WHERE status IN ('queued','running','waiting_input') LIMIT 1",
        ).fetchone())


def conflicting_ids(source: Path, destination: Path, session_ids: set[str]) -> bool:
    if not session_ids or not destination.exists():
        return False
    with closing(sqlite3.connect(source)) as conn:
        conn.execute("ATTACH DATABASE ? AS target", (str(destination),))
        placeholders = ",".join("?" for _ in session_ids)
        return any(
            conn.execute(
                f"SELECT 1 FROM main.{table} a JOIN target.{table} b ON a.id=b.id "
                f"WHERE a.{owner} IN ({placeholders}) LIMIT 1",
                list(session_ids),
            ).fetchone()
            for table, owner in (
                ("sessions", "id"), ("messages", "session_id"), ("notebook_entries", "session_id"),
            )
        )


def artifact_values(database: Path, session_ids: set[str]) -> tuple[set[str], tuple[str, ...]]:
    """Capture artifact identifiers and serialized values without leaking a connection."""
    identifiers, values = set(session_ids), []
    if database.exists():
        with closing(sqlite3.connect(database)) as conn:
            identifiers.update(
                row[0] for row in conn.execute("SELECT id,session_id FROM turns")
                if row[1] in session_ids
            )
            conn.row_factory = sqlite3.Row
            for table in ("messages", "turn_events"):
                for row in conn.execute(f"SELECT * FROM {table}"):
                    if row["session_id" if table == "messages" else "turn_id"] in identifiers:
                        values.extend(value for value in row if isinstance(value, str))
    return identifiers, tuple(values)


def is_empty(database: Path) -> bool:
    with closing(sqlite3.connect(f"file:{quote(str(database), safe='/')}?mode=ro", uri=True)) as conn:
        for (name,) in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'",
        ).fetchall():
            quoted = '"' + name.replace('"', '""') + '"'
            if conn.execute(f"SELECT 1 FROM {quoted} LIMIT 1").fetchone():
                return False
    return True


def backup(source: Path, destination: Path) -> None:
    with (
        closing(sqlite3.connect(f"file:{quote(str(source), safe='/')}?mode=ro", uri=True)) as original,
        closing(sqlite3.connect(destination)) as copy,
        copy,
    ):
        original.backup(copy)
        if copy.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
            raise WorkspaceError("Session database verification failed")


def rebind_urls(database: Path, workspace_id: str) -> None:
    """Rebind an offline copy, retaining the legacy extension-column behavior."""
    with closing(sqlite3.connect(database)) as conn, conn:
        tables = conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'",
        ).fetchall()
        for (table,) in tables:
            quoted = '"' + table.replace('"', '""') + '"'
            columns = conn.execute(f"PRAGMA table_info({quoted})").fetchall()
            for name in [r[1] for r in columns if str(r[2]).upper() in {"TEXT", "JSON"}]:
                column = '"' + name.replace('"', '""') + '"'
                values = conn.execute(
                    f"SELECT DISTINCT {column} FROM {quoted} WHERE {column} LIKE '%/files/%'",
                ).fetchall()
                for (value,) in values:
                    updated = rebind_local_urls(value, workspace_id)
                    if updated != value:
                        conn.execute(
                            f"UPDATE {quoted} SET {column}=? WHERE {column}=?", (updated, value),
                        )


def prune_snapshot(database: Path, session_ids: set[str]) -> None:
    """Filter an offline export; never emit live session deletion events."""
    with closing(sqlite3.connect(database)) as conn, conn:
        conn.execute("PRAGMA foreign_keys=ON")
        conn.execute("CREATE TEMP TABLE retained_sessions (id TEXT PRIMARY KEY)")
        conn.executemany("INSERT INTO retained_sessions VALUES (?)", [(sid,) for sid in session_ids])
        conn.execute("DELETE FROM sessions WHERE id NOT IN (SELECT id FROM retained_sessions)")
        replace_in_export(conn)
        conn.execute(
            "DELETE FROM notebook_categories WHERE id NOT IN "
            "(SELECT category_id FROM notebook_entry_categories)",
        )
        _drop_raw_logs(conn)
        conn.commit()
        conn.execute("VACUUM")


def drop_raw_logs(database: Path) -> None:
    """Clean an offline copy of a conversation database from any version."""
    with closing(sqlite3.connect(database)) as conn, conn:
        _drop_raw_logs(conn)
        conn.commit()
        conn.execute("VACUUM")


def _drop_raw_logs(conn: sqlite3.Connection) -> None:
    # The oldest databases predate the event table and the message column.
    columns = {
        table: {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}
        for table in ("turn_events", "messages")
    }
    if "metadata_json" in columns["turn_events"]:
        conn.execute(f"DELETE FROM turn_events WHERE NOT ({NOT_RAW_LOG_SQL})")  # nosec B608 - literal
    if "events_json" in columns["messages"]:
        for message_id, raw in conn.execute(
            "SELECT id,events_json FROM messages WHERE events_json LIKE '%trace_layer%'",
        ).fetchall():
            try:
                events = json.loads(raw)
            except ValueError:
                continue
            kept = without_raw_logs(events)
            if kept != events:
                conn.execute(
                    "UPDATE messages SET events_json=? WHERE id=?",
                    (json.dumps(kept, ensure_ascii=False), message_id),
                )


def adopt_legacy_bindings(database: Path, *, save_original) -> int:
    """Preserve the existing account-wide legacy adoption, backups and timestamp behavior."""
    original = []
    if database.exists():
        with closing(sqlite3.connect(database)) as conn, conn:
            for sid, raw in conn.execute("SELECT id,preferences_json FROM sessions"):
                prefs = json.loads(raw or "{}")
                if prefs.get("workspace_id"):
                    original.append({"id": sid, "preferences": prefs})
            save_original(original)
            for row in original:
                prefs = row["preferences"]
                conn.execute(
                    "UPDATE sessions SET preferences_json=? WHERE id=?",
                    (json.dumps({
                        **prefs, "legacy_workspace_id": prefs["workspace_id"], "workspace_id": "",
                    }), row["id"]),
                )
    return len(original)
