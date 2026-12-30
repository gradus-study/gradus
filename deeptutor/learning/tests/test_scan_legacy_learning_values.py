from contextlib import closing
import hashlib
import json
from pathlib import Path
import sqlite3

from deeptutor.learning.db import LearningDatabase
from deeptutor.learning.migration import mastery_v2_root
from deeptutor.services.session.sqlite_store import SQLiteSessionStore
from scripts.migrate import scan_legacy_learning_values as scanner


def _digest(path: Path) -> tuple[int, str]:
    content = path.read_bytes()
    return len(content), hashlib.sha256(content).hexdigest()


def test_scan_reports_extra_keys_and_legacy_sources_without_writing(tmp_path: Path) -> None:
    learning_root = mastery_v2_root(tmp_path / "learning")
    database = LearningDatabase(learning_root)
    session_store = SQLiteSessionStore(tmp_path / "chat_history.db")
    state = {
        "book_id": "synthetic-book",
        "modules": [
            {
                "id": "module-1",
                "name": "Synthetic module",
                "order": 0,
                "knowledge_points": [
                    {
                        "id": "kp-1",
                        "name": "Synthetic point",
                        "type": "memory",
                        "module_id": "module-1",
                        "invented_point_key": "private-sentinel-value",
                    }
                ],
            }
        ],
        "pending_question": {
            "question_id": "question-1",
            "knowledge_point_id": "kp-1",
            "prompt": "Synthetic prompt",
            "options": [{"label": "A", "body": "synthetic", "invented_option_key": 42}],
        },
        "repetition_states": {
            "kp-normal-1": {"next_review_at": 1},
            "kp-normal-2": {"next_review_at": 2},
            "kp-extra": {"next_review_at": 3, "invented_nested_key": True},
        },
    }
    with closing(sqlite3.connect(database.db_path)) as db, db:
        db.execute(
            "INSERT INTO mastery_paths "
            "(path_id, state_json, revision, created_at, updated_at, owner_session_id) "
            "VALUES (?, ?, 1, 0, 0, '')",
            ("synthetic-path", json.dumps(state)),
        )
        db.executemany(
            "INSERT INTO mastery_topic_sources "
            "(source_id, path_id, kind, label, created_at) VALUES (?, ?, ?, ?, 0)",
            [
                ("src-book", "synthetic-path", "book", "Synthetic book"),
                ("src-cowriter", "synthetic-path", "cowriter", "Synthetic draft"),
            ],
        )
    assessment = {
        "session_id": "synthetic-session",
        "question_id": "synthetic-question",
        "question": "Synthetic question",
        "source": "book",
        "occurred_at": 123,
        "invented_assessment_key": "synthetic-value",
    }
    with closing(sqlite3.connect(session_store.db_path)) as db, db:
        db.execute(
            "INSERT INTO assessment_attempts "
            "(attempt_id, origin_ref, question_id, source, assessment_type, result, occurred_at, "
            "assessment_json) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (
                "synthetic-attempt",
                "synthetic-session",
                "synthetic-question",
                "book",
                "quiz",
                "correct",
                123,
                json.dumps(assessment),
            ),
        )
        db.execute(
            "INSERT INTO notebook_entries "
            "(origin_ref, question_id, question, source, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, 0, 0)",
            ("synthetic-session", "notebook-q", "Synthetic question", "partner_chat"),
        )

    second_learning = tmp_path / "learning-copy.db"
    second_session = tmp_path / "session-copy.db"
    for original, duplicate in (
        (database.db_path, second_learning),
        (session_store.db_path, second_session),
    ):
        with (
            closing(sqlite3.connect(original)) as source,
            closing(sqlite3.connect(duplicate)) as destination,
        ):
            source.backup(destination)
    # Fixture connections must finish their WAL checkpoints before the read-only check.
    before = (_digest(database.db_path), _digest(session_store.db_path))
    reports = scanner.scan_paths(
        [database.db_path, second_learning], [session_store.db_path, second_session]
    )
    after = (_digest(database.db_path), _digest(session_store.db_path))
    lines = "\n".join(json.dumps(row, sort_keys=True) for row in reports)
    actual = {
        (row.get("table"), row.get("model_path"), row.get("extra_key")): row["count"]
        for row in reports
        if "extra_key" in row
    }

    assert actual == {
        ("mastery_paths", "LearningProgress.modules.knowledge_points", "invented_point_key"): 2,
        ("mastery_paths", "LearningProgress.pending_question.options", "invented_option_key"): 2,
        ("mastery_paths", "LearningProgress.repetition_states", "invented_nested_key"): 2,
        ("assessment_attempts", "AssessmentRecord", "invented_assessment_key"): 2,
    }
    assert {
        (row["table"], row["kind"]): row["count"]
        for row in reports
        if "kind" in row
    } == {
        ("mastery_topic_sources", "book"): 2,
        ("mastery_topic_sources", "cowriter"): 2,
        ("assessment_attempts", "book"): 2,
        ("notebook_entries", "partner_chat"): 2,
    }
    assert reports[-1] == {
        "learning_databases": 2,
        "session_databases": 2,
        "json_parse_failures": 0,
    }
    for private_value in (
        "private-sentinel-value",
        "synthetic-value",
        "Synthetic question",
        "Synthetic book",
        "synthetic-attempt",
        "synthetic-path",
    ):
        assert private_value not in lines
    assert str(tmp_path) not in lines
    assert before == after
