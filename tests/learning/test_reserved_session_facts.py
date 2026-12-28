"""Facts stored under a reserved session id belong to no conversation and stay put.

Production still holds the jump facts the academic-tables migration wrote under
``LEGACY_CURSOR_SESSION_ID``; the course cursor is derived from them. These tests seed one
such fact directly, as it sits on disk, and drive the product paths that could remove it.
"""

from __future__ import annotations

import asyncio
from contextlib import closing
from pathlib import Path
import sqlite3

import pytest

from deeptutor.learning.models import (
    KnowledgePoint,
    KnowledgeType,
    LearningModule,
    LearningProgress,
)
from deeptutor.learning.storage import LearningStore
from deeptutor.learning.teaching_repository import LEGACY_CURSOR_SESSION_ID, TeachingRepository
from deeptutor.services.session.sqlite_store import SQLiteSessionStore

USER = "u-synthetic"
PATH_ID = "course-path"
TURN_ID = f"{LEGACY_CURSOR_SESSION_ID}:{PATH_ID}"


def _seed_fact(tmp_path: Path) -> LearningStore:
    store = LearningStore(root=tmp_path / "mastery")
    progress = LearningProgress(book_id=PATH_ID)
    progress.modules = [
        LearningModule(
            id="m1",
            name="m1",
            order=0,
            knowledge_points=[
                KnowledgePoint(id="m1-k1", name="k1", type=KnowledgeType.MEMORY, module_id="m1")
            ],
        )
    ]
    store.save(progress)
    with closing(sqlite3.connect(store.db_path)) as conn, conn:
        conn.execute(
            "INSERT INTO point_learning_navigation_facts (user_id,workspace_id,course_id,path_id,"
            "kp_id,session_id,turn_id,navigation,occurred_at,created_at,note) "
            "VALUES (?,?,?,?,?,?,?,'jump',1.0,1.0,'legacy cursor')",
            (USER, "", "crs-1", PATH_ID, "m1-k1", LEGACY_CURSOR_SESSION_ID, TURN_ID),
        )
    return store


def _facts(store: LearningStore) -> list[tuple[str, str]]:
    with closing(sqlite3.connect(store.db_path)) as conn:
        return conn.execute(
            "SELECT session_id, turn_id FROM point_learning_navigation_facts"
        ).fetchall()


def test_the_session_store_refuses_a_reserved_session_id(tmp_path: Path) -> None:
    sessions = SQLiteSessionStore(tmp_path / "chat_history.db")
    with pytest.raises(ValueError):
        asyncio.run(sessions.create_session(session_id=LEGACY_CURSOR_SESSION_ID))


def test_detaching_a_reserved_session_keeps_its_facts(tmp_path: Path) -> None:
    store = _seed_fact(tmp_path)
    detached = store._application.detach_session(
        LEGACY_CURSOR_SESSION_ID, user_id=USER, workspace_id=""
    )
    assert detached == []
    assert _facts(store) == [(LEGACY_CURSOR_SESSION_ID, TURN_ID)]


def test_revoking_a_reserved_session_turn_keeps_its_facts(tmp_path: Path) -> None:
    store = _seed_fact(tmp_path)
    with closing(sqlite3.connect(store.db_path)) as conn, conn:
        conn.row_factory = sqlite3.Row
        revoked = TeachingRepository(conn).revoke_points(
            user_id=USER,
            workspace_id="",
            session_id=LEGACY_CURSOR_SESSION_ID,
            turn_ids=[TURN_ID],
            now=2.0,
        )
    assert revoked == (set(), set())
    assert _facts(store) == [(LEGACY_CURSOR_SESSION_ID, TURN_ID)]
