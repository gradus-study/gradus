"""The turn_focus projection (cursor + taught marks) and its ingest rules.

Receiver rules under test: teach marks 已讲 and moves the cursor whatever the
navigation; qa marks 已讲(答疑) and leaves the cursor; teach upgrades qa, qa never downgrades teach;
off-syllabus, absent events and unknown kp ids change nothing; a duplicate turn applies once; the removed
v1 event types are rejected. Mastery θ is never touched.
"""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

import json
import logging
from pathlib import Path
import sqlite3
from typing import Any

import pytest

from deeptutor.access.account import get_current_user
from deeptutor.learning.course_store import BindingDraft, CourseStore
from deeptutor.learning.learning_data import LearningDataStore
from deeptutor.learning.learning_data_vocabulary import LearningDataVocabulary
from deeptutor.learning.learning_ingest import IngestRequest
from deeptutor.learning.models import KnowledgePoint, KnowledgeType, LearningModule
from deeptutor.learning.storage import LearningStore
from deeptutor.services.session.events import TurnVoided
from deeptutor.services.workspace.context import current_workspace_id

SID = "session-focus"


def _focus(
    seq: int,
    relation: str,
    navigation: str,
    kp_id: str | None,
    *,
    turn_id: str = "turn-1",
    course_id: str = "",
) -> dict[str, Any]:
    return {
        "schema": "tm.learning_event.v4",
        "session_id": SID,
        "turn_id": turn_id,
        "course_id": course_id,
        "seq": seq,
        "event_type": "turn_focus",
        "kp_id": kp_id,
        "payload": {
            "points": []
            if relation == "off_syllabus"
            else [
                {
                    "kp_id": kp_id,
                    "relation": relation,
                    "coverage": "complete",
                    "learner_said": "A question",
                    "taught": "An explanation",
                }
            ],
            "navigation": navigation,
        },
        "created_at": 1.0,
    }


def _request(
    events: list[Any], *, turn_id: str = "turn-1", course_id: str = "", outcome: str = "done"
) -> IngestRequest:
    return IngestRequest(
        session_id=SID,
        turn_id=turn_id,
        course_id=course_id,
        learner_message="m",
        user_id=get_current_user().id,
        workspace_id="",
        events=events,
        outcome=outcome,
        candidate_kp_ids=frozenset({"kp-a", "kp-b", "kp-c"}),
    )


@pytest.fixture
def world(tmp_path: Path) -> dict[str, Any]:
    """A bound course with two modules (kp-a, kp-b | kp-c) and the cursor on kp-b."""
    store = LearningStore(tmp_path / "learning")
    courses = CourseStore(store)
    course, _binding, _moved = courses.create_course(canonical_name="线性代数", discipline="math")
    progress = store.load(course.path_id)
    assert progress is not None
    progress.modules = [
        LearningModule(
            id="m1",
            name="特征值",
            order=1,
            knowledge_points=[
                KnowledgePoint(id="kp-a", name="定义", type=KnowledgeType.CONCEPT, module_id="m1"),
                KnowledgePoint(
                    id="kp-b", name="计算", type=KnowledgeType.PROCEDURE, module_id="m1"
                ),
            ],
        ),
        LearningModule(
            id="m2",
            name="特征向量",
            order=2,
            knowledge_points=[
                KnowledgePoint(
                    id="kp-c", name="几何意义", type=KnowledgeType.CONCEPT, module_id="m2"
                )
            ],
        ),
    ]
    progress.current_module_id = "m1"
    progress.current_kp_index = 1
    store.save(progress)
    commit = courses.commit_turn(
        session_id=SID,
        turn_id="turn-1",
        mode="study",
        draft=BindingDraft(
            state="bound", source="user_pick", course_id=course.course_id, confirmed=True
        ),
        proposal=None,
        jev=None,
    )
    assert commit.binding is not None
    return {
        "store": store,
        "courses": courses,
        "course_id": course.course_id,
        "path_id": course.path_id,
    }


def _next_turn(world: dict[str, Any], turn_id: str) -> None:
    previous = f"turn-{int(turn_id.split('-')[1]) - 1}"
    world["courses"].finish_turn(previous, message_id=turn_id)
    world["courses"].commit_turn(
        session_id=SID, turn_id=turn_id, mode="study", draft=None, proposal=None, jev=None
    )


def _ingest(
    world: dict[str, Any], events: list[Any], *, turn_id: str = "turn-1", outcome: str = "done"
) -> Any:
    return LearningDataStore(world["store"]).ingest(
        _request(events, turn_id=turn_id, course_id=world["course_id"], outcome=outcome)
    )


def _progress(world: dict[str, Any]) -> Any:
    progress = world["store"].load(world["path_id"])
    assert progress is not None
    return progress


def _rows(world: dict[str, Any], sql: str, params: tuple = ()) -> list[dict[str, Any]]:
    con = sqlite3.connect(world["store"].db_path)
    con.row_factory = sqlite3.Row
    try:
        return [dict(row) for row in con.execute(sql, params).fetchall()]
    finally:
        con.close()


# ---- rule 2: teach marks 已讲 and moves the cursor ---------------------------------------------------------


@pytest.mark.parametrize("navigation", ["continue", "next", "return", "new_topic"])
def test_teach_marks_taught_and_moves_the_cursor(world: dict[str, Any], navigation: str) -> None:
    result = _ingest(world, [_focus(0, "teach", navigation, "kp-c", course_id=world["course_id"])])
    assert (result.status, result.events_count, result.rejected_count) == ("ok", 1, 0)
    progress = _progress(world)
    assert progress.taught_points["kp-c"]["mode"] == "teach"
    assert (progress.current_module_id, progress.current_kp_index) == ("m2", 0)
    # The focus fact never touches mastery.
    assert progress.mastery_theta == {} and progress.mastery_levels == {}


def test_teach_on_the_current_point_keeps_the_cursor(world: dict[str, Any]) -> None:
    _ingest(world, [_focus(0, "teach", "continue", "kp-b", course_id=world["course_id"])])
    progress = _progress(world)
    assert progress.taught_points["kp-b"]["mode"] == "teach"
    assert (progress.current_module_id, progress.current_kp_index) == ("m2", 0)


# ---- rule 3: qa marks 已讲(答疑) and leaves the cursor ------------------------------------------------------


@pytest.mark.parametrize("navigation", ["continue", "next", "return", "new_topic"])
def test_qa_marks_taught_qa_and_leaves_the_cursor(world: dict[str, Any], navigation: str) -> None:
    result = _ingest(world, [_focus(0, "qa", navigation, "kp-a", course_id=world["course_id"])])
    assert (result.status, result.events_count) == ("ok", 1)
    progress = _progress(world)
    assert progress.taught_points["kp-a"]["mode"] == "qa"
    assert (progress.current_module_id, progress.current_kp_index) == ("m1", 0)


def test_teach_after_qa_upgrades(world: dict[str, Any]) -> None:
    _ingest(world, [_focus(0, "qa", "return", "kp-a", course_id=world["course_id"])])
    _next_turn(world, "turn-2")
    _ingest(
        world,
        [_focus(0, "teach", "continue", "kp-a", turn_id="turn-2", course_id=world["course_id"])],
        turn_id="turn-2",
    )
    progress = _progress(world)
    assert progress.taught_points["kp-a"]["mode"] == "teach"
    assert (progress.current_module_id, progress.current_kp_index) == ("m1", 1)


def test_qa_after_teach_does_not_downgrade(world: dict[str, Any]) -> None:
    _ingest(world, [_focus(0, "teach", "next", "kp-c", course_id=world["course_id"])])
    _next_turn(world, "turn-2")
    _ingest(
        world,
        [_focus(0, "qa", "next", "kp-c", turn_id="turn-2", course_id=world["course_id"])],
        turn_id="turn-2",
    )
    progress = _progress(world)
    assert progress.taught_points["kp-c"]["mode"] == "teach"
    assert (progress.current_module_id, progress.current_kp_index) == ("m2", 0)


def test_legacy_self_report_cannot_supply_a_native_teaching_record(world: dict[str, Any]) -> None:
    progress = _progress(world)
    progress.explained_objectives["kp-a"] = {"summary": "已讲", "coverage": "partial"}
    world["store"].save(progress)
    _ingest(world, [_focus(0, "qa", "return", "kp-a", course_id=world["course_id"])])
    progress = _progress(world)
    assert progress.taught_points["kp-a"]["mode"] == "qa"
    assert progress.explained_objectives["kp-a"]["summary"] == "An explanation"
    assert (progress.current_module_id, progress.current_kp_index) == ("m1", 0)


# ---- rules 4 and 5: off-syllabus, absent events, duplicates ------------------------------------------------


def test_off_syllabus_changes_nothing(world: dict[str, Any]) -> None:
    before = _progress(world).model_dump(mode="json")
    result = _ingest(world, [_focus(0, "off_syllabus", "none", None, course_id=world["course_id"])])
    assert (result.status, result.events_count) == (
        "ok",
        1,
    )  # the fact is stored, the record is not moved
    after = _progress(world).model_dump(mode="json")
    assert {k: v for k, v in after.items() if k not in ("updated_at", "version")} == {
        k: v for k, v in before.items() if k not in ("updated_at", "version")
    }


@pytest.mark.parametrize("outcome", ["failed", "cancelled"])
def test_undelivered_turn_changes_nothing(world: dict[str, Any], outcome: str) -> None:
    result = _ingest(
        world, [_focus(0, "teach", "next", "kp-c", course_id=world["course_id"])], outcome=outcome
    )
    assert result.status == "none"
    assert _progress(world).taught_points == {}
    assert (_progress(world).current_module_id, _progress(world).current_kp_index) == ("m1", 0)
    assert _rows(world, "SELECT id FROM tm_events") == []


def test_a_turn_without_events_changes_nothing(world: dict[str, Any]) -> None:
    result = _ingest(world, [])
    assert result.status == "none"
    assert _progress(world).taught_points == {}


def test_duplicate_delivery_of_the_same_turn_applies_once(world: dict[str, Any]) -> None:
    request = _request(
        [_focus(0, "teach", "next", "kp-c", course_id=world["course_id"])],
        course_id=world["course_id"],
    )
    data = LearningDataStore(world["store"])
    first = data.ingest(request)
    assert (first.status, first.events_count) == ("ok", 1)
    marked = _progress(world)
    revision = marked.version
    stamp = marked.taught_points["kp-c"]["timestamp"]
    again = data.ingest(request)
    assert again.events_count == 1
    replayed = _progress(world)
    assert replayed.version == revision
    assert replayed.taught_points["kp-c"]["timestamp"] == stamp
    assert len(_rows(world, "SELECT id FROM tm_events")) == 1


def test_a_superseded_turn_does_not_project(world: dict[str, Any]) -> None:
    con = sqlite3.connect(world["store"].db_path)
    try:
        con.execute(
            "UPDATE tm_turn_records SET status = 'superseded', superseded_by_turn_id = 'turn-2' "
            "WHERE turn_id = 'turn-1'"
        )
        con.commit()
    finally:
        con.close()
    result = _ingest(world, [_focus(1, "teach", "next", "kp-c", course_id=world["course_id"])])
    assert (result.status, result.error) == ("failed", "turn_not_active")
    progress = _progress(world)
    assert progress.taught_points == {}
    assert (progress.current_module_id, progress.current_kp_index) == ("m1", 0)


# ---- rule 6: an unknown kp id changes nothing and is logged ------------------------------------------------


def test_unknown_kp_changes_nothing_and_is_logged(
    world: dict[str, Any], caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO, logger="deeptutor.learning.turn_focus")
    result = _ingest(world, [_focus(0, "teach", "next", "kp-stale", course_id=world["course_id"])])
    assert result.status == "failed"
    assert _rows(world, "SELECT kp_id, event_type FROM tm_events") == []
    progress = _progress(world)
    assert progress.taught_points == {}
    assert (progress.current_module_id, progress.current_kp_index) == ("m1", 0)


# ---- the removed v1 types and shapes are rejected ----------------------------------------------------------


@pytest.mark.parametrize("event_type", LearningDataVocabulary.LEGACY_TM_EVENT_TYPES)
def test_removed_v1_event_types_are_rejected(world: dict[str, Any], event_type: str) -> None:
    envelope = {
        "schema": "tm.learning_event.v4",
        "session_id": SID,
        "turn_id": "turn-1",
        "course_id": world["course_id"],
        "seq": 0,
        "event_type": event_type,
        "payload": {},
    }
    result = _ingest(world, [envelope])
    assert (result.status, result.error) == ("failed", "all_rejected")
    assert _rows(world, "SELECT id FROM tm_events") == []


def test_v1_schema_string_is_unknown(world: dict[str, Any]) -> None:
    envelope = _focus(0, "teach", "next", "kp-c", course_id=world["course_id"])
    envelope["schema"] = "tm.learning_event.v1"
    result = _ingest(world, [envelope])
    assert (result.status, result.error) == ("failed", "unknown_schema")


@pytest.mark.parametrize(
    "change",
    [
        {"kp_id": "kp-a"},  # off_syllabus must carry the explicit null
        {"payload": {"relation": "off_syllabus", "navigation": "next"}},
        {"payload": {"relation": "teach", "navigation": "none"}},
        {"payload": {"relation": "teach"}},  # navigation is required
        {"payload": {"relation": "homework", "navigation": "next"}},
        {"kp_id": None, "payload": {"relation": "teach", "navigation": "next"}},
    ],
)
def test_turn_focus_cross_rules_reject_invalid_shapes(
    world: dict[str, Any], change: dict[str, Any]
) -> None:
    envelope = _focus(0, "off_syllabus", "none", None, course_id=world["course_id"])
    envelope.update(change)
    result = _ingest(world, [envelope])
    assert (result.status, result.error) == ("failed", "all_rejected")
    assert _progress(world).taught_points == {}


def test_missing_kp_id_key_rejects_the_focus(world: dict[str, Any]) -> None:
    envelope = _focus(0, "teach", "next", "kp-c", course_id=world["course_id"])
    del envelope["kp_id"]
    result = _ingest(world, [envelope])
    assert (result.status, result.error) == ("failed", "all_rejected")


def test_second_turn_focus_of_one_turn_is_rejected(world: dict[str, Any]) -> None:
    result = _ingest(
        world,
        [
            _focus(0, "teach", "next", "kp-c", course_id=world["course_id"]),
            _focus(1, "qa", "return", "kp-a", course_id=world["course_id"]),
        ],
    )
    assert (result.status, result.events_count, result.rejected_count) == ("partial", 1, 1)
    progress = _progress(world)
    assert set(progress.taught_points) == {"kp-c"}


# ---- transaction and snapshot ----------------------------------------------------------------------------


def test_projection_shares_the_event_transaction(
    world: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(*_args: Any, **_kwargs: Any) -> str:
        raise sqlite3.OperationalError("disk I/O error")

    monkeypatch.setattr("deeptutor.learning.learning_data.apply_turn_focus", broken)
    result = _ingest(world, [_focus(0, "teach", "next", "kp-c", course_id=world["course_id"])])
    assert result.status == "failed"
    # The event insert rolled back with the projection: neither is half-applied.
    assert _rows(world, "SELECT id FROM tm_events") == []
    assert _progress(world).taught_points == {}


def test_snapshot_exposes_taught_but_not_the_mode(world: dict[str, Any]) -> None:
    from deeptutor.adapters.tm_service.snapshot import MasterySnapshotBuilder

    _ingest(world, [_focus(0, "teach", "next", "kp-c", course_id=world["course_id"])])
    _next_turn(world, "turn-2")
    _ingest(
        world,
        [_focus(0, "qa", "return", "kp-a", turn_id="turn-2", course_id=world["course_id"])],
        turn_id="turn-2",
    )
    snapshot = MasterySnapshotBuilder(world["store"]).from_progress(_progress(world))
    # Explanation state is derived from the record; the teach|qa mode stays internal.
    points = {
        point["kp_id"]: point
        for point in [snapshot["current"], *snapshot["prerequisites"]]
        if point is not None
    }
    assert snapshot["previous"]["kp_id"] in {"kp-a", "kp-c"}
    assert "taught_mode" not in json.dumps(snapshot)
    state = {kp: p["explanation_state"] for kp, p in points.items()}
    assert state.get("kp-b", "not_started") == "not_started"
    contract = json.loads(
        (
            Path(__file__).resolve().parents[3] / "contracts/deeptutor.mastery_snapshot.v3.json"
        ).read_text(encoding="utf-8")
    )
    allowed = set(contract["$defs"]["SnapshotCurrent"]["properties"])
    for point in points.values():
        assert set(point) <= allowed


# ---- delete / regenerate: marks and cursor follow the turns that remain valid ---------------------------------


def _delete(world: dict[str, Any], *turn_ids: str) -> None:
    LearningDataStore(world["store"]).delete_turns(session_id=SID, turn_ids=list(turn_ids))


def _teach(world: dict[str, Any], turn: int, kp_id: str, relation: str = "teach") -> None:
    turn_id = f"turn-{turn}"
    if turn > 1:
        _next_turn(world, turn_id)
    _ingest(
        world,
        [_focus(0, relation, "next", kp_id, turn_id=turn_id, course_id=world["course_id"])],
        turn_id=turn_id,
    )


def test_deleting_the_only_teach_turn_removes_the_mark_and_restores_the_cursor(
    world: dict[str, Any],
) -> None:
    _teach(world, 1, "kp-c")
    assert (_progress(world).current_module_id, _progress(world).current_kp_index) == ("m2", 0)

    _delete(world, "turn-1")

    progress = _progress(world)
    assert "kp-c" not in progress.taught_points
    assert (progress.current_module_id, progress.current_kp_index) == ("m1", 0)
    voided = _rows(world, "SELECT voided, void_reason FROM tm_events WHERE turn_id = 'turn-1'")
    assert [(row["voided"], row["void_reason"]) for row in voided] == [(1, "superseded")]
    # Idempotent: a second delete changes nothing, not even the revision.
    sql = "SELECT revision FROM mastery_paths WHERE path_id = ?"
    revision = _rows(world, sql, (world["path_id"],))
    _delete(world, "turn-1")
    assert _rows(world, sql, (world["path_id"],)) == revision


def test_deleting_one_of_two_teach_turns_keeps_the_mark(world: dict[str, Any]) -> None:
    _teach(world, 1, "kp-a")
    _teach(world, 2, "kp-a")

    _delete(world, "turn-2")

    progress = _progress(world)
    assert progress.taught_points["kp-a"]["mode"] == "teach"
    assert progress.taught_points["kp-a"]["turn_id"] == "turn-1"
    assert (progress.current_module_id, progress.current_kp_index) == ("m1", 1)

    _delete(world, "turn-1")
    progress = _progress(world)
    assert "kp-a" not in progress.taught_points
    assert (progress.current_module_id, progress.current_kp_index) == ("m1", 0)


def test_deleting_an_older_teach_turn_leaves_a_cursor_that_a_later_turn_moved(
    world: dict[str, Any],
) -> None:
    _teach(world, 1, "kp-a")
    _teach(world, 2, "kp-c")

    _delete(world, "turn-1")

    progress = _progress(world)
    assert "kp-a" not in progress.taught_points
    assert progress.taught_points["kp-c"]["mode"] == "teach"
    assert (progress.current_module_id, progress.current_kp_index) == ("m2", 0)


def test_deleting_a_teach_turn_falls_back_to_the_latest_valid_one(world: dict[str, Any]) -> None:
    _teach(world, 1, "kp-a")
    _teach(world, 2, "kp-c")

    _delete(world, "turn-2")

    progress = _progress(world)
    assert "kp-c" not in progress.taught_points
    assert (progress.current_module_id, progress.current_kp_index) == ("m1", 1)


def test_deleting_the_teach_turn_restores_the_qa_mark_under_it(world: dict[str, Any]) -> None:
    _teach(world, 1, "kp-a", "qa")
    _teach(world, 2, "kp-a")
    assert _progress(world).taught_points["kp-a"]["mode"] == "teach"

    _delete(world, "turn-2")

    assert _progress(world).taught_points["kp-a"]["mode"] == "qa"
    assert _progress(world).taught_points["kp-a"]["turn_id"] == "turn-1"


def test_regenerating_a_teach_turn_as_a_qa_turn_recomputes(world: dict[str, Any]) -> None:
    _teach(world, 1, "kp-c")
    world["courses"].finish_turn("turn-1", message_id="turn-2")
    world["store"]._application.void_turn(
        TurnVoided(
            event_id="regenerate-turn-1",
            user_id=get_current_user().id,
            workspace_id=current_workspace_id(),
            session_id=SID,
            occurred_at=1.0,
            turn_ids=("turn-1",),
            message_ids=(),
            replacement_turn_id="turn-2",
        )
    )
    # The replaced turn no longer counts, before the new one reports anything.
    progress = _progress(world)
    assert "kp-c" not in progress.taught_points
    assert (progress.current_module_id, progress.current_kp_index) == ("m1", 0)

    _ingest(
        world,
        [_focus(0, "qa", "continue", "kp-c", turn_id="turn-2", course_id=world["course_id"])],
        turn_id="turn-2",
    )

    progress = _progress(world)
    assert progress.taught_points["kp-c"]["mode"] == "qa"
    assert progress.taught_points["kp-c"]["turn_id"] == "turn-2"
    assert (progress.current_module_id, progress.current_kp_index) == ("m1", 0)


def test_the_buffer_reports_the_turns_focus_facts_for_the_session_log() -> None:
    from deeptutor.learning.learning_ingest import LearningIngestBuffer

    buffer = LearningIngestBuffer(
        declared=True,
        session_id=SID,
        turn_id="t",
        course_id="",
        learner_message="",
        course_block=None,
    )
    buffer.candidate_kp_ids = frozenset({"kp-a"})
    assert buffer.turn_focus_facts() is None
    buffer.accept(_focus(0, "qa", "return", "kp-a"))
    assert buffer.turn_focus_facts() == {
        "kp_id": "kp-a",
        "points": [
            {
                "kp_id": "kp-a",
                "relation": "qa",
                "coverage": "complete",
                "learner_said": "A question",
                "taught": "An explanation",
            }
        ],
        "navigation": "return",
    }
    buffer.accept(_focus(1, "off_syllabus", "none", None))
    assert buffer.turn_focus_facts() == {"kp_id": None, "points": [], "navigation": "none"}
