# Modified by the Gradus project, 2026.
import json
from pathlib import Path
import sqlite3

from deeptutor.services.session.workspace_io import drop_raw_logs


def test_export_cleanup_removes_raw_turn_events_but_keeps_regular_events(
    tmp_path: Path,
) -> None:
    database = tmp_path / "session-copy.db"
    with sqlite3.connect(database) as connection:
        connection.execute(
            "CREATE TABLE turn_events (id INTEGER PRIMARY KEY, metadata_json TEXT NOT NULL)"
        )
        connection.executemany(
            "INSERT INTO turn_events (metadata_json) VALUES (?)",
            [
                (json.dumps({"trace_layer": "raw"}),),
                (json.dumps({"trace_layer": "status"}),),
                ("not-json",),
            ],
        )

    drop_raw_logs(database)

    with sqlite3.connect(database) as connection:
        assert connection.execute(
            "SELECT metadata_json FROM turn_events ORDER BY id"
        ).fetchall() == [('{"trace_layer": "status"}',), ("not-json",)]
