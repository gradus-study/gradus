"""The path cleanup changes only four obsolete keys at their model levels."""

import json
import sqlite3

from deeptutor.learning.models import LearningProgress
from scripts.migrate import drop_legacy_learning_path_keys as migration


def _store(tmp_path):
    path = tmp_path / "mastery.sqlite3"
    state = {
        "book_id": "synthetic-book",
        "explained_objectives": ["legacy"],
        "taught_points": ["legacy"],
        "other_root_extra": {"mode": "keep"},
        "modules": [{
            "id": "module",
            "name": "Synthetic module",
            "order": 1,
            "knowledge_points": [{
                "id": "point",
                "name": "Synthetic point",
                "type": "concept",
                "module_id": "module",
                "mode": "legacy",
                "required_visual_tasks": ["legacy"],
                "other_point_extra": {"mode": "keep"},
            }],
            "mode": "keep",
            "required_visual_tasks": ["keep"],
        }],
    }
    with sqlite3.connect(path) as db:
        db.execute(
            "CREATE TABLE mastery_paths "
            "(id TEXT PRIMARY KEY, state_json TEXT NOT NULL, revision INTEGER NOT NULL, "
            "version INTEGER NOT NULL, updated_at REAL NOT NULL, error TEXT NOT NULL)"
        )
        db.executemany(
            "INSERT INTO mastery_paths VALUES (?, ?, 7, 8, 9.5, 'untouched')",
            [
                ("valid", json.dumps(state, separators=(",", ":"))),
                ("broken", "{not-json"),
            ],
        )
    return path, state


def _invoke(monkeypatch, path, arguments):
    monkeypatch.setattr(
        migration.LegacyLearningPathCleanup,
        "discover",
        lambda self: setattr(self, "databases", [path]),
    )
    return migration.main(arguments)


def _rows(path):
    with sqlite3.connect(path) as db:
        return db.execute(
            "SELECT id, state_json, revision, version, updated_at, error "
            "FROM mastery_paths ORDER BY id"
        ).fetchall()


def test_preview_is_read_only_and_reports_planned_counts(tmp_path, monkeypatch, capsys):
    path, _ = _store(tmp_path)
    before = _rows(path)

    assert _invoke(monkeypatch, path, []) == 0

    assert _rows(path) == before
    report = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert report == [
        {
            "database": 1,
            "rows_changed": 1,
            "keys_removed": 4,
            "json_parse_failures": 1,
        },
        {
            "databases": 1,
            "rows_changed": 1,
            "keys_removed": 4,
            "json_parse_failures": 1,
            "mode": "dry-run",
        },
    ]


def test_apply_removes_only_target_keys_and_preserves_other_columns(
    tmp_path, monkeypatch, capsys
):
    path, original = _store(tmp_path)
    assert _invoke(monkeypatch, path, ["--apply"]) == 0
    capsys.readouterr()

    rows = _rows(path)
    valid = next(row for row in rows if row[0] == "valid")
    state = json.loads(valid[1])
    assert "explained_objectives" not in state
    assert "taught_points" not in state
    point = state["modules"][0]["knowledge_points"][0]
    assert "mode" not in point
    assert "required_visual_tasks" not in point
    assert state["other_root_extra"] == original["other_root_extra"]
    assert point["other_point_extra"] == original["modules"][0]["knowledge_points"][0][
        "other_point_extra"
    ]
    assert state["modules"][0]["mode"] == "keep"
    assert state["modules"][0]["required_visual_tasks"] == ["keep"]
    assert valid[2:] == (7, 8, 9.5, "untouched")
    broken = next(row for row in rows if row[0] == "broken")
    assert broken[1:] == ("{not-json", 7, 8, 9.5, "untouched")

    loaded = LearningProgress.model_validate(state)
    assert loaded.book_id == "synthetic-book"
    assert loaded.modules[0].knowledge_points[0].id == "point"


def test_repeated_apply_is_idempotent(tmp_path, monkeypatch, capsys):
    path, _ = _store(tmp_path)
    assert _invoke(monkeypatch, path, ["--apply"]) == 0
    capsys.readouterr()

    assert _invoke(monkeypatch, path, ["--apply"]) == 0

    report = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert report == [
        {
            "database": 1,
            "rows_changed": 0,
            "keys_removed": 0,
            "json_parse_failures": 1,
        },
        {
            "databases": 1,
            "rows_changed": 0,
            "keys_removed": 0,
            "json_parse_failures": 1,
            "mode": "apply",
        },
    ]
