"""The admin surface writes only ``qb.sqlite3``; a learner's ``mastery.sqlite3`` is never touched."""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

import hashlib
import sqlite3
from contextlib import closing
from pathlib import Path

from tests.acceptance.question_bank.harness import SRC_A, qb_db_path

BASE = "/api/question-bank"


def _digest(path: Path) -> str:
    with closing(sqlite3.connect(str(path))) as conn:
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_every_admin_write_leaves_the_mastery_database_unchanged(admin_api, tmp_path: Path) -> None:
    from deeptutor.learning.storage import LearningStore

    mastery = LearningStore(root=tmp_path / "learning").db_path
    before = _digest(mastery)

    client = admin_api(seeded=True)
    client.post(f"{BASE}/sources", json={"source_id": "synth-new", "name": "SYNTH new", "kind": "workbook"})
    client.put(f"{BASE}/sources/{SRC_A}", json={"name": "SYNTH renamed"})
    client.post(f"{BASE}/sources/{SRC_A}/enabled", json={"enabled": False})

    assert _digest(mastery) == before
    assert mastery != qb_db_path(tmp_path)


def test_opening_the_store_again_after_admin_writes_is_idempotent(admin_api, tmp_path: Path) -> None:
    from tests.acceptance.question_bank.harness import new_store

    client = admin_api(seeded=True)
    client.post(f"{BASE}/sources", json={"source_id": "synth-new", "name": "SYNTH new", "kind": "workbook"})
    again = new_store(tmp_path)
    assert {s["source_id"] for s in again.list_sources()} >= {SRC_A, "synth-new"}
