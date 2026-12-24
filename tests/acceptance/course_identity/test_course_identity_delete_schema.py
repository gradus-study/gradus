"""Conversation deletion and schema upgrade of a database without course tables.

Interface assumptions beyond harness.py A1-A12:
  D1  Deletion (case 15) goes through LearningStore().detach_session with explicit scope, the path the session router
      calls (sessions.py:740). Afterwards the conversation's tm_session_courses, tm_turn_records and
      tm_course_proposals rows are gone, and tm_deleted_sessions has one row for it.
      The course, its path and the mastery evidence stay. The evidence rows are not rewritten.
  D2  Evidence label (case 15): the read projection of evidence, LearningStore().list_learning_evidence(path_id),
      shows the text "来自已删除对话" for evidence whose session was deleted. The gate searches the serialized rows
      for the label. The exact field that carries it is not fixed.
  D3  Schema (case 16): fixtures/pre_course_upgrade_mastery.sql is a dump of a mastery.sqlite3 from before the
      course tables, with one legacy path "legacy-path" and one member conversation "sess-legacy". Loading it and
      initializing LearningStore twice must add the course tables, record the migrations tm_course_identity_v1
      and tm_course_bookref_pin_v1 once each, keep the membership, and create no course.
"""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

import json
from pathlib import Path
import sqlite3

import pytest

from deeptutor.access.account import get_current_user
from deeptutor.services.workspace.context import current_workspace_id
from tests.acceptance.course_identity.harness import (
    PRE_COURSE_UPGRADE_SQL,
    CourseEnv,
    rows,
    table_names,
)

pytestmark = pytest.mark.asyncio

P3_TABLES = {
    "tm_courses",
    "tm_course_aliases",
    "tm_session_courses",
    "tm_turn_records",
    "tm_course_proposals",
    "tm_deleted_sessions",
}


async def test_deleting_a_conversation_keeps_course_path_and_evidence(course_env: CourseEnv):
    env = course_env
    from deeptutor.learning.models import LearningEvidence
    from deeptutor.learning.storage import LearningStore

    linalg = await env.create_course("线性代数", "math")
    env.jev.probs = {"线性代数": 0.95}
    first = await env.turns.send(None, "线性代数的特征值")
    await env.turns.send(first.session_id, "再讲一下")
    sid = first.session_id
    path_id = linalg["path_id"]

    # One durable evidence row written by the conversation (mastery_learning_evidence).
    evidence = LearningEvidence(knowledge_point_id="kp1", result="correct", question_id="q1")
    conn = sqlite3.connect(env.db_path)
    conn.execute(
        """INSERT INTO mastery_learning_evidence
           (path_id, ordinal, knowledge_point_id, timestamp, source, assessment_type, result, quality,
            session_id, turn_id, evidence_json)
           VALUES (?, 1, 'kp1', 1000.0, 'mastery_path', 'quiz', 'correct', 0.9, ?, ?, ?)""",
        (path_id, sid, first.turn_id, evidence.model_dump_json()),
    )
    conn.commit()
    conn.close()
    before_evidence = rows(env.db_path, "SELECT * FROM mastery_learning_evidence WHERE path_id = ?", (path_id,))
    assert len(before_evidence) == 1

    store = LearningStore()
    store.detach_session(user_id=get_current_user().id, workspace_id=current_workspace_id(), session_id=sid)

    assert env.binding_rows(sid) == [], "binding rows of the deleted conversation must be removed"
    assert rows(env.db_path, "SELECT COUNT(*) AS n FROM tm_turn_records WHERE session_id = ?", (sid,))[0]["n"] == 0
    assert rows(env.db_path, "SELECT COUNT(*) AS n FROM tm_course_proposals WHERE session_id = ?", (sid,))[0]["n"] == 0
    deleted = rows(env.db_path, "SELECT session_id FROM tm_deleted_sessions WHERE session_id = ?", (sid,))
    assert len(deleted) == 1, "the deletion must be recorded in tm_deleted_sessions"

    assert rows(env.db_path, "SELECT name FROM tm_courses WHERE course_id = ?", (linalg["course_id"],)), (
        "the course survives its conversation"
    )
    assert store.exists(path_id), "the course path is owned by no conversation, so orphan cleanup keeps it"
    assert store.count_learning_evidence(path_id) >= 1, "mastery evidence is kept"

    after_evidence = rows(env.db_path, "SELECT * FROM mastery_learning_evidence WHERE path_id = ?", (path_id,))
    assert after_evidence == before_evidence, "evidence rows are never rewritten by a deletion"

    projected = store.list_learning_evidence(path_id)
    dumped = json.dumps([item.model_dump(mode="json") for item in projected], ensure_ascii=False)
    assert "来自已删除对话" in dumped, "evidence from a deleted conversation must be labelled"


async def test_deleted_conversation_leaves_the_turn_history_of_others(course_env: CourseEnv):
    env = course_env
    await env.create_course("线性代数", "math")
    env.jev.probs = {"线性代数": 0.95}
    keep = await env.turns.send(None, "线性代数的特征值")
    gone = await env.turns.send(None, "线性代数的行列式")

    from deeptutor.learning.storage import LearningStore

    LearningStore().detach_session(user_id=get_current_user().id, workspace_id=current_workspace_id(), session_id=gone.session_id)
    assert env.binding_rows(keep.session_id), "another conversation's binding is untouched"
    assert rows(env.db_path, "SELECT COUNT(*) AS n FROM tm_turn_records WHERE turn_id = ?", (keep.turn_id,))[0]["n"] == 1


def test_database_predating_course_upgrade_upgrades_idempotently(tmp_path: Path):
    from deeptutor.learning.storage import LearningStore

    root = tmp_path / "learning"
    root.mkdir(parents=True)
    db = root / "mastery.sqlite3"
    conn = sqlite3.connect(db)
    conn.executescript(PRE_COURSE_UPGRADE_SQL.read_text(encoding="utf-8"))
    conn.commit()
    conn.close()

    before_tables = table_names(db)
    assert not (P3_TABLES & before_tables), "the fixture must predate the course upgrade"
    assert rows(db, "SELECT COUNT(*) AS n FROM mastery_path_sessions WHERE path_id='legacy-path' AND session_id='sess-legacy'")[0]["n"] == 1

    LearningStore(root=root)
    LearningStore(root=root)

    after_tables = table_names(db)
    missing = P3_TABLES - after_tables
    assert not missing, f"course tables missing after upgrade: {sorted(missing)}"

    for marker in ("tm_course_identity_v1", "tm_course_bookref_pin_v1"):
        count = rows(db, "SELECT COUNT(*) AS n FROM mastery_schema_migrations WHERE name = ?", (marker,))[0]["n"]
        assert count == 1, f"migration {marker} must be recorded exactly once"
    assert rows(db, "SELECT COUNT(*) AS n FROM mastery_schema_migrations WHERE name = 'learning_evidence_projection_v1'")[0]["n"] == 1

    assert rows(db, "SELECT COUNT(*) AS n FROM mastery_path_sessions WHERE path_id='legacy-path' AND session_id='sess-legacy'")[0]["n"] == 1, (
        "existing membership is preserved (_converge_single_membership)"
    )
    assert rows(db, "SELECT COUNT(*) AS n FROM mastery_paths WHERE path_id='legacy-path'")[0]["n"] == 1
    assert rows(db, "SELECT COUNT(*) AS n FROM tm_courses")[0]["n"] == 0, "the upgrade must not create courses"
