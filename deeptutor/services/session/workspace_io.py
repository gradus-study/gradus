# Modified by the Gradus project, 2026.
"""Owner operations for offline conversation database copies."""

from __future__ import annotations

from contextlib import closing
import json
from pathlib import Path
import sqlite3
from urllib.parse import quote

from deeptutor.services.session.stored_failures import replace_in_export
from deeptutor.services.workspace.models import WorkspaceError

from .raw_logs import NOT_RAW_LOG_SQL, without_raw_logs


def transfer_workspace_sessions(
    source: Path,
    destination: Path,
    session_ids: set[str],
    source_workspace_id: str,
    destination_workspace_id: str,
) -> int:
    from deeptutor.multi_user.paths import workspace_context
    from deeptutor.services.session.deletion_lifecycle import compose_session_deletions
    from deeptutor.services.session.sqlite_store import SQLiteSessionStore
    from deeptutor.services.session.transfer import transfer_sessions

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
    with closing(
        sqlite3.connect(f"file:{quote(str(database), safe='/')}?mode=ro", uri=True)
    ) as conn:
        return bool(
            conn.execute(
                "SELECT 1 FROM turns WHERE status IN ('queued','running','waiting_input') LIMIT 1",
            ).fetchone()
        )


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
                ("sessions", "id"),
                ("messages", "session_id"),
                ("notebook_entries", "session_id"),
            )
        )


def artifact_values(database: Path, session_ids: set[str]) -> tuple[set[str], tuple[str, ...]]:
    identifiers, values = set(session_ids), []
    if database.exists():
        with closing(sqlite3.connect(database)) as conn:
            identifiers.update(
                row[0]
                for row in conn.execute("SELECT id,session_id FROM turns")
                if row[1] in session_ids
            )
            conn.row_factory = sqlite3.Row
            for table in ("messages", "turn_events"):
                for row in conn.execute(f"SELECT * FROM {table}"):
                    if row["session_id" if table == "messages" else "turn_id"] in identifiers:
                        values.extend(value for value in row if isinstance(value, str))
    return identifiers, tuple(values)


def is_empty(database: Path) -> bool:
    with closing(
        sqlite3.connect(f"file:{quote(str(database), safe='/')}?mode=ro", uri=True)
    ) as conn:
        for (name,) in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'",
        ).fetchall():
            quoted = '"' + name.replace('"', '""') + '"'
            if conn.execute(f"SELECT 1 FROM {quoted} LIMIT 1").fetchone():
                return False
    return True


def backup(source: Path, destination: Path) -> None:
    with (
        closing(
            sqlite3.connect(f"file:{quote(str(source), safe='/')}?mode=ro", uri=True)
        ) as original,
        closing(sqlite3.connect(destination)) as copy,
        copy,
    ):
        original.backup(copy)
        if copy.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
            raise WorkspaceError("Session database verification failed")


def prune_snapshot(database: Path, session_ids: set[str]) -> None:
    with closing(sqlite3.connect(database)) as conn, conn:
        conn.execute("PRAGMA foreign_keys=ON")
        conn.execute("CREATE TEMP TABLE retained_sessions (id TEXT PRIMARY KEY)")
        conn.executemany(
            "INSERT INTO retained_sessions VALUES (?)", [(sid,) for sid in session_ids]
        )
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
    with closing(sqlite3.connect(database)) as conn, conn:
        _drop_raw_logs(conn)
        conn.commit()
        conn.execute("VACUUM")


def _drop_raw_logs(conn: sqlite3.Connection) -> None:
    columns = {
        table: {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}
        for table in ("turn_events", "messages")
    }
    if "metadata_json" in columns["turn_events"]:
        conn.execute(f"DELETE FROM turn_events WHERE NOT ({NOT_RAW_LOG_SQL})")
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
