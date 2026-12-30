"""Bounded mastery snapshots expose facts without question text or answers."""

import json
import sqlite3

import pytest

from deeptutor.adapters.tm_service.snapshot import MasterySnapshotBuilder
from deeptutor.learning.models import KnowledgePoint, KnowledgeType, PendingQuestion
from deeptutor.learning.storage import LearningStore
from tests._support.learning_progress import learning_progress


def test_snapshot_lists_points_levels_and_hides_open_question(tmp_path):
    progress = learning_progress()
    progress.mastery_levels["kp1"] = 0.5
    progress.pending_question = PendingQuestion(
        question_id="q1",
        knowledge_point_id="kp1",
        prompt="SECRET-PROMPT",
        question_type="short",
        expected_answer="ANS-SNAP",
        explanation="EXPL-SNAP",
    )
    store = LearningStore(root=tmp_path)
    store.save(progress)
    snapshot = MasterySnapshotBuilder(store).build("path1")
    assert snapshot["status"] == "ready"
    assert snapshot["current"]["kp_id"] == "kp1"
    assert "mastery_levels" not in snapshot and "knowledge_points" not in snapshot
    assert snapshot["open_question"] == {
        "question_id": "q1",
        "knowledge_point_id": "kp1",
        "question_type": "short",
        "exercise_id": None,
        "practice_only": False,
    }
    text = json.dumps(snapshot, ensure_ascii=False)
    for secret in ("ANS-SNAP", "EXPL-SNAP", "SECRET-PROMPT"):
        assert secret not in text


def test_path_id_only_for_mastery_turns():
    assert (
        MasterySnapshotBuilder.path_id_for({"mastery_mode": True, "mastery_path_id": " p "}) == "p"
    )
    assert MasterySnapshotBuilder.path_id_for({"mastery_mode": False, "mastery_path_id": "p"}) == ""


def test_snapshot_is_bounded_in_size_and_name_length(tmp_path):
    progress = learning_progress()
    progress.modules[0].knowledge_points = [
        KnowledgePoint(
            id=f"kp{i}",
            name="名" * 500,
            type=KnowledgeType.MEMORY,
            kind="concept",
            weight="normal",
            module_id="m1",
            prerequisite_ids=[f"kp{j}" for j in range(1, 64)] if i == 0 else [],
        )
        for i in range(64)
    ]
    store = LearningStore(root=tmp_path)
    store.save(progress)
    builder = MasterySnapshotBuilder(store)
    snapshot = builder.build("path1")
    assert snapshot["status"] == "ready"
    assert len(json.dumps(snapshot, ensure_ascii=False).encode("utf-8")) <= builder.MAX_BYTES
    assert len(snapshot["prerequisites"]) == builder.MAX_PREREQUISITES
    assert all(
        len(point["name"]) <= builder.MAX_NAME
        for point in [snapshot["current"], *snapshot["prerequisites"]]
    )


def test_snapshot_failure_reports_unavailable(tmp_path):
    store = LearningStore(root=tmp_path)
    store.save(learning_progress())
    builder = MasterySnapshotBuilder(store)

    with sqlite3.connect(store.db_path) as conn:
        conn.execute(
            "UPDATE mastery_paths SET state_json = ? WHERE path_id = ?",
            ("not JSON", "path1"),
        )
    assert builder.build("path1") == {
        "schema": "deeptutor.mastery_snapshot.v3",
        "path_id": "path1",
        "status": "unavailable",
    }


def test_unreadable_path_reports_unavailable(tmp_path):
    snapshot = MasterySnapshotBuilder(LearningStore(root=tmp_path)).build("missing")
    assert snapshot["status"] == "unavailable"


@pytest.mark.parametrize(
    ("source_type", "exercise_id", "expected"),
    [("book_exercise", "bx-synth", None), ("textbook", "bank-synth", "bank-synth")],
)
def test_only_bank_items_expose_an_exercise_id(tmp_path, source_type, exercise_id, expected):
    progress = learning_progress()
    progress.pending_question = PendingQuestion(
        question_id="q1",
        knowledge_point_id="kp1",
        provenance={"source_type": source_type, "exercise_id": exercise_id},
    )
    store = LearningStore(root=tmp_path)
    store.save(progress)
    snapshot = MasterySnapshotBuilder(store).build("path1")
    assert snapshot["status"] == "ready"
    assert snapshot["open_question"]["exercise_id"] == expected
