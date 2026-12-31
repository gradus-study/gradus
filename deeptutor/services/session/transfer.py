# Modified by the Gradus project, 2026.
"""Session-owned lossless SQLite transfer; all numeric references are preserved."""

from __future__ import annotations

import json
from pathlib import Path
import re
import sqlite3
from typing import Iterable
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from deeptutor.services.session.deletion_outbox import SQLiteSessionDeletionOutbox, deleted_event
from deeptutor.services.session.workspace_models import WorkspaceError

_LOCAL_URL = re.compile(
    r"(?<![A-Za-z0-9:/])/files/(?:attachments|outputs|workspace-items)/[^\s\"'<>\\)\]]+"
)


def _rebind_local_urls(text: str) -> str:
    def replace(match):
        parts = urlsplit(match.group(0))
        query = dict(parse_qsl(parts.query, keep_blank_values=True))
        query.pop("dt_workspace", None)
        query.pop("workspace", None)
        return urlunsplit(parts._replace(query=urlencode(query)))

    return _LOCAL_URL.sub(replace, text)


def transfer_sessions(
    source: Path,
    destination: Path,
    session_ids: Iterable[str],
    workspace_id: str,
    *,
    deletions: SQLiteSessionDeletionOutbox | None = None,
) -> int:
    ids = sorted(set(session_ids))
    if not ids or source.resolve() == destination.resolve():
        return 0
    from deeptutor.services.session.sqlite_store import SQLiteSessionStore

    source_store = SQLiteSessionStore(source)
    deletions = deletions or source_store.deletions
    SQLiteSessionStore(destination)
    conn = sqlite3.connect(source, timeout=30)
    conn.row_factory = sqlite3.Row
    maintenance = deletions.maintenance()
    maintenance.__enter__()
    try:
        conn.execute("ATTACH DATABASE ? AS target", (str(destination),))
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute("BEGIN IMMEDIATE")
        conn.execute("CREATE TEMP TABLE selected_sessions (id TEXT PRIMARY KEY)")
        conn.executemany("INSERT INTO selected_sessions VALUES (?)", [(sid,) for sid in ids])
        selected = "SELECT id FROM selected_sessions"
        live = conn.execute(
            f"SELECT id FROM turns WHERE session_id IN ({selected}) "
            "AND status IN ('queued','running','waiting_input') LIMIT 1"
        ).fetchone()
        if live:
            raise WorkspaceError("Wait for active conversations before migrating data.")
        tables = [
            ("sessions", f"id IN ({selected})"),
            ("messages", f"session_id IN ({selected})"),
            ("turns", f"session_id IN ({selected})"),
            (
                "turn_events",
                f"turn_id IN (SELECT id FROM main.turns WHERE session_id IN ({selected}))",
            ),
            (
                "notebook_categories",
                f"id IN (SELECT category_id FROM main.notebook_entry_categories "
                f"WHERE entry_id IN (SELECT id FROM main.notebook_entries "
                f"WHERE session_id IN ({selected})))",
            ),
            ("notebook_entries", f"session_id IN ({selected})"),
            (
                "notebook_entry_categories",
                f"entry_id IN (SELECT id FROM main.notebook_entries WHERE session_id IN ({selected}))",
            ),
            ("assessment_attempts", f"session_id IN ({selected})"),
        ]
        for table, where in tables:
            rows = conn.execute(f'SELECT * FROM main."{table}" WHERE {where}').fetchall()
            if not rows:
                continue
            columns = rows[0].keys()
            target_columns = {
                row[1] for row in conn.execute(f'PRAGMA target.table_info("{table}")')
            }
            for info in conn.execute(f'PRAGMA main.table_info("{table}")').fetchall():
                if info[1] not in target_columns:
                    name = info[1].replace('"', '""')
                    kind = (
                        info[2]
                        if info[2] in {"TEXT", "INTEGER", "REAL", "BLOB", "NUMERIC"}
                        else "TEXT"
                    )
                    conn.execute(f'ALTER TABLE target."{table}" ADD COLUMN "{name}" {kind}')
            column_sql = ",".join(f'"{name}"' for name in columns)
            placeholders = ",".join("?" for _ in columns)
            for row in rows:
                values = {
                    key: _rebind_local_urls(value) if isinstance(value, str) else value
                    for key, value in dict(row).items()
                }
                if table == "sessions":
                    prefs = json.loads(values.get("preferences_json") or "{}")
                    values["preferences_json"] = json.dumps(
                        {**prefs, "workspace_id": workspace_id}, ensure_ascii=False
                    )
                if table == "notebook_categories":
                    existing = conn.execute(
                        "SELECT * FROM target.notebook_categories WHERE id = ?", (row["id"],)
                    ).fetchone()
                    if existing and dict(existing) == dict(row):
                        continue
                conn.execute(
                    f'INSERT INTO target."{table}" ({column_sql}) VALUES ({placeholders})',
                    tuple(values[name] for name in columns),
                )
                info = conn.execute(f'PRAGMA main.table_info("{table}")').fetchall()
                keys = [column[1] for column in info if column[5]]
                predicate = " AND ".join(f'"{name}"=?' for name in keys)
                saved = conn.execute(
                    f'SELECT {column_sql} FROM target."{table}" WHERE {predicate}',
                    tuple(values[key] for key in keys),
                ).fetchone()
                if saved is None or dict(saved) != values:
                    raise WorkspaceError("The conversation copy could not be verified.")
        copied = conn.execute(
            f"SELECT count(*) FROM target.sessions WHERE id IN ({selected})"
        ).fetchone()[0]
        if copied != len(ids):
            raise WorkspaceError("The conversation copy could not be verified.")
        conn.execute(f"DELETE FROM main.notebook_entries WHERE session_id IN ({selected})")
        conn.execute(f"DELETE FROM main.assessment_attempts WHERE session_id IN ({selected})")
        for sid in ids:
            deletions.record(conn, deleted_event(deletions.scope, sid), operation="transfer")
        conn.execute(f"DELETE FROM main.sessions WHERE id IN ({selected})")
        conn.commit()
        deletions.after_commit()
        return copied
    except sqlite3.IntegrityError as exc:
        conn.rollback()
        raise WorkspaceError(
            "The destination contains conflicting conversation or question IDs. "
            "Choose an empty workspace."
        ) from exc
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()
        maintenance.__exit__(None, None, None)
