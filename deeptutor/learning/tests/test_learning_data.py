"""Implementation-side tests for the teaching-data layer (schema, validator, store, cascades, reader)."""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

import json
from pathlib import Path
import sqlite3
from types import SimpleNamespace
from typing import Any

import pytest

from deeptutor.access.account import get_current_user
from deeptutor.learning.course_store import BindingDraft, CourseStore
from deeptutor.learning.learning_data import (
    AbandonedBranch,
    AttemptRecord,
    DtEvent,
    DtLearningEvents,
    LearningDataReader,
    LearningDataStore,
)
from deeptutor.learning.learning_data_schema import LearningDataSchema
from deeptutor.learning.learning_ingest import (
    IngestRequest,
    LearningEventValidator,
    LearningIngestBuffer,
    LearningPayloadFilter,
)
from deeptutor.learning.models import (
    KnowledgePoint,
    KnowledgeType,
    LearningModule,
    LearningProgress,
)
from deeptutor.learning.storage import LearningStore
from deeptutor.services.session.events import TurnVoided
from deeptutor.services.workspace.context import current_workspace_id

SID = "session-1"


def _envelope(seq: int, event_type: str = "move_executed", **fields: Any) -> dict[str, Any]:
    data = {
        "schema": "tm.learning_event.v3",
        "session_id": SID,
        "turn_id": fields.pop("turn_id", "turn-1"),
        "course_id": fields.pop("course_id", ""),
        "seq": seq,
        "event_type": event_type,
        "phase": "performance",
        "move": "explain_concept",
        "move_subtype": "",
        "move_vocab_version": "d44.v1",
        "kp_id": "",
        "payload": {},
        "created_at": 1.0,
    }
    data.update(fields)
    return data


def _request(events: list[Any], **overrides: Any) -> IngestRequest:
    values: dict[str, Any] = {
        "session_id": SID,
        "turn_id": "turn-1",
        "course_id": "",
        "learner_message": "我觉得特征值就是特征向量",
        "user_id": get_current_user().id,
        "workspace_id": "",
        "events": events,
    }
    values.update(overrides)
    return IngestRequest(**values)


def _rows(db: Path, sql: str, params: tuple = ()) -> list[dict[str, Any]]:
    con = sqlite3.connect(db)
    con.row_factory = sqlite3.Row
    try:
        return [dict(row) for row in con.execute(sql, params).fetchall()]
    finally:
        con.close()


def _exec(db: Path, sql: str, params: tuple = ()) -> int:
    con = sqlite3.connect(db)
    try:
        cursor = con.execute(sql, params)
        con.commit()
        return int(cursor.lastrowid or 0)
    finally:
        con.close()


@pytest.fixture
def store(tmp_path: Path) -> LearningStore:
    return LearningStore(tmp_path / "learning")


@pytest.fixture
def bound(store: LearningStore) -> dict[str, Any]:
    """A course with a one-objective outline and a bound turn record."""
    courses = CourseStore(store)
    course, _binding, _rows_moved = courses.create_course(canonical_name="线性代数", discipline="math")
    progress = store.load(course.path_id)
    assert progress is not None
    progress.modules = [
        LearningModule(
            id="m1",
            name="特征值",
            order=1,
            knowledge_points=[
                KnowledgePoint(
                    id="kp-eigen", name="特征值", type=KnowledgeType.CONCEPT, module_id="m1"
                )
            ],
        )
    ]
    store.save(progress)
    commit = courses.commit_turn(
        session_id=SID,
        turn_id="turn-1",
        mode="study",
        draft=BindingDraft(state="bound", source="user_pick", course_id=course.course_id, confirmed=True),
        proposal=None,
        jev=None,
    )
    assert commit.binding is not None
    return {
        "courses": courses,
        "course_id": course.course_id,
        "path_id": course.path_id,
        "binding_id": commit.binding.binding_id,
    }


# ---- schema ------------------------------------------------------------------------------------------


def test_schema_is_idempotent_and_seeds_fifteen_tags(store: LearningStore) -> None:
    LearningStore(store.db_path.parent)
    names = {row["name"] for row in _rows(store.db_path, "SELECT name FROM sqlite_master")}
    assert set(LearningDataSchema.TABLES) <= names
    assert LearningDataSchema.VIEW in names
    assert _rows(store.db_path, "SELECT COUNT(*) AS n FROM tm_error_tags")[0]["n"] == 15
    con = sqlite3.connect(store.db_path)
    try:
        LearningDataSchema.ensure(con)
        LearningDataSchema.ensure(con)
        con.commit()
    finally:
        con.close()
    markers = _rows(
        store.db_path,
        "SELECT name FROM mastery_schema_migrations WHERE name LIKE 'tm_%' ORDER BY name",
    )
    assert [m["name"] for m in markers].count(LearningDataSchema.MIGRATION) == 1
    assert _rows(store.db_path, "SELECT COUNT(*) AS n FROM tm_error_tags")[0]["n"] == 15
    versions = {row["dict_version"] for row in _rows(store.db_path, "SELECT dict_version FROM tm_error_tags")}
    assert versions == {"tm_error_tags.v1"}


def test_check_constraints_reject_unknown_values(store: LearningStore) -> None:
    with pytest.raises(sqlite3.IntegrityError):
        _exec(
            store.db_path,
            "INSERT INTO tm_events (event_id, schema, producer, turn_id, seq, event_type) "
            "VALUES ('x', 's', 'tm', 't', 0, 'not_a_type')",
        )
    with pytest.raises(sqlite3.IntegrityError):
        _exec(
            store.db_path,
            "INSERT INTO tm_events (event_id, schema, producer, turn_id, seq, event_type, void_reason) "
            "VALUES ('y', 's', 'tm', 't', 0, 'move_executed', 'bogus')",
        )
    with pytest.raises(sqlite3.IntegrityError):
        _exec(
            store.db_path,
            "INSERT INTO tm_turn_records (session_id, turn_id, created_at, ingest_status) "
            "VALUES ('s', 't', 1, 'weird')",
        )


# ---- validator -----------------------------------------------------------------------------------------


def test_validator_whole_batch_rejections() -> None:
    mismatch = LearningEventValidator(_request([_envelope(0), _envelope(1, course_id="c-x")]), None).validate()
    assert (mismatch.error, mismatch.rows, mismatch.rejected) == ("identity_mismatch", [], 2)
    # v1 is gone without a transition; any other major version is unknown too.
    unknown = LearningEventValidator(_request([_envelope(0, schema="tm.learning_event.v1")]), None).validate()
    assert unknown.error == "unknown_schema"
    minor = LearningEventValidator(_request([_envelope(0, schema="tm.learning_event.v3.1")]), None).validate()
    assert minor.error == "unknown_schema" and not minor.rows


def test_validator_per_event_rules() -> None:
    events = [
        _envelope(0, kp_id="kp-eigen"),  # kept, kp in outline
        _envelope(1, kp_id="kp-elsewhere"),  # kp nulled: 1
        _envelope(2, event_type="attempt_graded"),  # DT type from the wire: rejected
        _envelope(3, move="has space"),  # bad move format: rejected
        _envelope(4, phase="dreaming", step_index=3),  # phase blanked + removed envelope key: 2
        _envelope(5, payload={"content": "AI", "relation": "teach", "note": "x"}),  # 3 dropped
        _envelope(6, payload={"failure_codes": ["ok_code", "not ok", 3]}),  # nested: 2
        _envelope(7, extra="field"),  # extra envelope key: 1
        _envelope(7),  # duplicate seq: rejected
        _envelope(8, payload={"x": "y" * 2001}),  # string limit: rejected
        _envelope(1_000_000),  # DT seq range: rejected
        "not-an-object",  # rejected
    ]
    batch = LearningEventValidator(_request(events), frozenset({"kp-eigen"})).validate()
    by_seq = {row["seq"]: row for row in batch.rows}
    assert sorted(by_seq) == [0, 1, 4, 5, 6, 7]
    assert by_seq[0]["kp_id"] == "kp-eigen" and by_seq[1]["kp_id"] is None
    assert by_seq[4]["phase"] == ""
    assert json.loads(by_seq[5]["payload_json"]) == {}
    assert json.loads(by_seq[6]["payload_json"]) == {"failure_codes": ["ok_code"]}
    assert batch.rejected == 1 + 1 + 1 + 2 + 3 + 2 + 1 + 1 + 1 + 1 + 1


def test_removed_v1_payload_keys_are_dropped() -> None:
    """The dead v1 payload fields have no compatibility path; they are dropped and counted."""
    flt = LearningPayloadFilter()
    assert flt.apply(
        {
            "learner_quote": "特征值就是特征向量",
            "result": "correct",
            "confidence": 0.7,
            "candidates": [{"code": "slip", "p": 0.4}],
            "topic": "特征值",
            "source_book": "线性代数",
        }
    ) == {}
    assert flt.dropped == 6


def test_turn_focus_closed_sets_are_typed_by_the_filter() -> None:
    flt = LearningPayloadFilter()
    assert flt.apply({"points": [], "navigation": "next"}) == {
        "points": [],
        "navigation": "next",
    }
    assert flt.apply({"relation": "homework", "navigation": "sideways"}) == {}
    assert flt.dropped == 2


def test_payload_size_limit_rejects_the_event() -> None:
    big = {"failure_codes": ["x" * 1500 for _ in range(6)]}
    batch = LearningEventValidator(_request([_envelope(0, payload=big)]), None).validate()
    assert batch.rows == [] and batch.rejected == 1


# ---- ingest --------------------------------------------------------------------------------------------


def test_ingest_counts_replay_and_failed_turn(store: LearningStore, bound: dict[str, Any]) -> None:
    data = LearningDataStore(store)
    cid = bound["course_id"]
    request = _request(
        [_envelope(0, course_id=cid, kp_id="kp-eigen"), _envelope(1, course_id=cid, payload={"reply": "x"})],
        course_id=cid,
        late=1,
    )
    first = data.ingest(request)
    assert (first.status, first.events_count, first.rejected_count) == ("partial", 2, 2)
    again = data.ingest(request)
    assert again.events_count == 2
    rows = _rows(store.db_path, "SELECT * FROM tm_events WHERE turn_id = 'turn-1' ORDER BY seq")
    assert [r["event_id"] for r in rows] == ["tm:turn-1:0", "tm:turn-1:1"]
    assert {r["course_id"] for r in rows} == {cid}
    assert {r["binding_id"] for r in rows} == {bound["binding_id"]}
    assert {r["path_id"] for r in rows} == {bound["path_id"]}
    record = _rows(store.db_path, "SELECT * FROM tm_turn_records WHERE turn_id = 'turn-1'")[0]
    assert (record["events_count"], record["rejected_count"], record["ingest_status"]) == (2, 2, "partial")

    failed = data.ingest(_request([_envelope(2, course_id=cid)], course_id=cid, outcome="cancelled"))
    assert (failed.status, failed.error) == ("none", "turn_cancelled")
    assert len(_rows(store.db_path, "SELECT id FROM tm_events WHERE turn_id = 'turn-1'")) == 2


def test_ingest_write_failure_is_retried_then_reported(
    store: LearningStore, bound: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    data = LearningDataStore(store)
    calls = {"n": 0}

    def broken(_request: IngestRequest) -> None:
        calls["n"] += 1
        raise sqlite3.OperationalError("disk I/O error")

    monkeypatch.setattr(data, "_ingest_once", broken)
    result = data.ingest(_request([_envelope(0, course_id=bound["course_id"])], course_id=bound["course_id"]))
    assert calls["n"] == 2
    assert result.status == "failed"
    record = _rows(store.db_path, "SELECT * FROM tm_turn_records WHERE turn_id = 'turn-1'")[0]
    assert record["ingest_status"] == "failed"
    assert record["ingest_error"] == "write_failed:OperationalError"


# ---- DT-produced events and tm_attempt_meta ------------------------------------------------------------


def test_attempt_graded_keeps_its_practice_request_and_is_idempotent(
    store: LearningStore, bound: dict[str, Any]
) -> None:
    data = LearningDataStore(store)
    data.record_dt_events(
        session_id=SID,
        turn_id="turn-1",
        events=[
            DtEvent(event_type="practice_requested", key="request", payload={"question_id": "q-1"}),
            DtEvent(event_type="practice_requested", key="other", payload={"question_id": "q-2"}),
        ],
        user_id="student-1",
        workspace_id="",
    )
    attempt = AttemptRecord(question_id="q-1", interaction_id="int-1", kp_id="kp-eigen", result="correct")
    for _ in range(2):
        data.record_attempts(
            session_id=SID,
            turn_id="turn-1",
            path_id=bound["path_id"],
            attempts=[attempt],
            user_id="student-1",
            workspace_id="",
        )
    meta = _rows(store.db_path, "SELECT * FROM tm_attempt_meta")
    assert len(meta) == 1
    assert meta[0]["attempt_ref"] == f"{bound['path_id']}:int-1:q-1:turn-1"
    assert (meta[0]["binding_id"], meta[0]["course_id"]) == (bound["binding_id"], bound["course_id"])
    graded = _rows(store.db_path, "SELECT * FROM tm_events WHERE event_type = 'attempt_graded'")
    assert len(graded) == 1 and graded[0]["supersede_keep"] == 1 and graded[0]["producer"] == "dt"
    assert graded[0]["seq"] >= 1_000_000
    keep = {
        json.loads(r["payload_json"])["question_id"]: r["supersede_keep"]
        for r in _rows(store.db_path, "SELECT * FROM tm_events WHERE event_type = 'practice_requested'")
    }
    assert keep == {"q-1": 1, "q-2": 0}


def test_attempts_from_a_group_grade_never_copy_answer_keys() -> None:
    question = SimpleNamespace(
        question_id="g-1",
        questions=[
            SimpleNamespace(
                question_id="leaf-1",
                knowledge_point_id="kp-a",
                question_type="choice",
                prompt="选出正确项",
                options=[SimpleNamespace(label="A", body="1"), SimpleNamespace(label="B", body="2")],
                provenance={},
                expected_answer="B",
            ),
            SimpleNamespace(question_id="leaf-2", provenance={"exercise_id": "ex-9"}, options=[]),
        ],
    )
    fake_store = SimpleNamespace(get_interaction=lambda _p, _i: SimpleNamespace(question=question))
    grade = {
        "question_id": "g-1",
        "result": {
            "results": [
                {"question_id": "leaf-1", "knowledge_point_id": "kp-a", "result": "correct", "independent": True},
                {"question_id": "leaf-2", "knowledge_point_id": "kp-b", "is_correct": False},
            ]
        },
    }
    records = DtLearningEvents.attempts_from_grade(fake_store, "path-1", grade, "g-1")
    assert [(r.question_id, r.kp_id, r.result) for r in records] == [
        ("leaf-1", "kp-a", "correct"),
        ("leaf-2", "kp-b", "incorrect"),
    ]
    assert "expected_answer" not in json.dumps(records[0].question_snapshot)
    assert records[0].question_snapshot["options"] == [{"label": "A", "body": "1"}, {"label": "B", "body": "2"}]
    assert records[1].question_snapshot is None and records[1].exercise_id == "ex-9"


# ---- supersede, re-key, back-fill ------------------------------------------------------------------------


def test_regeneration_cascade_keeps_answered_rows_and_flags_dependents(
    store: LearningStore, bound: dict[str, Any]
) -> None:
    data = LearningDataStore(store)
    cid = bound["course_id"]
    data.ingest(_request([_envelope(0, course_id=cid), _envelope(1, course_id=cid)], course_id=cid))
    data.record_attempts(
        session_id=SID,
        turn_id="turn-1",
        path_id=bound["path_id"],
        attempts=[AttemptRecord(question_id="q-1", interaction_id="int-1", kp_id="kp-eigen", result="correct")],
        user_id="student-1",
        workspace_id="",
    )
    anchor = _rows(store.db_path, "SELECT id FROM tm_events WHERE seq = 0")[0]["id"]
    _exec(
        store.db_path,
        "INSERT INTO tm_notation (course_id, kind, symbol, norm_key, first_event_id, first_turn_id) "
        "VALUES (?, 'symbol', 'λ', 'λ', ?, 'turn-1')",
        (cid, str(anchor)),
    )
    mid = _exec(
        store.db_path,
        "INSERT INTO tm_misconceptions (course_id, path_id, kp_id, error_code, status) "
        "VALUES (?, ?, 'kp-eigen', 'understanding', 'active')",
        (cid, bound["path_id"]),
    )
    _exec(
        store.db_path,
        "INSERT INTO tm_misconception_evidence (misconception_id, event_id, role, source) VALUES (?, ?, 'support', 'inference')",
        (mid, str(anchor)),
    )
    store._application.void_turn(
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
    events = _rows(store.db_path, "SELECT * FROM tm_events WHERE turn_id = 'turn-1' ORDER BY seq")
    tm_rows = [r for r in events if r["producer"] == "tm"]
    assert all((r["voided"], r["void_reason"], r["voided_by_turn_id"]) == (1, "superseded", "turn-2") for r in tm_rows)
    kept = [r for r in events if r["event_type"] == "attempt_graded"]
    assert kept and kept[0]["voided"] == 0
    assert _rows(store.db_path, "SELECT voided FROM tm_notation")[0]["voided"] == 1
    misconception = _rows(store.db_path, "SELECT * FROM tm_misconceptions WHERE id = ?", (mid,))[0]
    assert (misconception["needs_recompute"], misconception["status"]) == (1, "active")
    assert _rows(store.db_path, "SELECT COUNT(*) AS n FROM tm_misconception_evidence")[0]["n"] == 1
    assert len(_rows(store.db_path, "SELECT attempt_ref FROM tm_attempt_meta")) == 1
    effective = _rows(store.db_path, "SELECT event_type FROM tm_events_effective WHERE turn_id = 'turn-1'")
    assert [r["event_type"] for r in effective] == ["attempt_graded"]
    # a second supersede of the same turn changes no mark
    con = sqlite3.connect(store.db_path)
    con.row_factory = sqlite3.Row
    try:
        assert LearningDataStore.supersede_turns(con, session_id=SID, turn_ids=["turn-1"], by_turn_id="turn-3") == 0
        con.commit()
    finally:
        con.close()
    assert {r["voided_by_turn_id"] for r in _rows(store.db_path, "SELECT * FROM tm_events WHERE voided = 1")} == {"turn-2"}


def test_correct_merges_misconception_into_the_new_course_row(
    store: LearningStore, bound: dict[str, Any]
) -> None:
    data = LearningDataStore(store)
    courses: CourseStore = bound["courses"]
    cid = bound["course_id"]
    data.ingest(_request([_envelope(0, course_id=cid)], course_id=cid))
    courses.finish_turn("turn-1", message_id="m-1")
    anchor = str(_rows(store.db_path, "SELECT id FROM tm_events")[0]["id"])
    other, _binding, _moved = courses.create_course(canonical_name="线性代数进阶", discipline="math")
    old_id = _exec(
        store.db_path,
        "INSERT INTO tm_misconceptions (course_id, path_id, kp_id, error_code, status, evidence_count) "
        "VALUES (?, ?, 'kp-eigen', 'understanding', 'active', 1)",
        (cid, bound["path_id"]),
    )
    target_id = _exec(
        store.db_path,
        "INSERT INTO tm_misconceptions (course_id, path_id, kp_id, error_code, status, evidence_count) "
        "VALUES (?, ?, 'kp-eigen', 'understanding', 'suspected', 4)",
        (other.course_id, other.path_id),
    )
    _exec(
        store.db_path,
        "INSERT INTO tm_misconception_evidence (misconception_id, event_id, role, source) VALUES (?, ?, 'support', 'inference')",
        (old_id, anchor),
    )
    change = courses.correct(SID, other.course_id)
    assert change.mastery_rows_left_on_previous_path == 0
    assert _rows(store.db_path, "SELECT course_id FROM tm_events")[0]["course_id"] == other.course_id
    evidence = _rows(store.db_path, "SELECT misconception_id FROM tm_misconception_evidence")
    assert [e["misconception_id"] for e in evidence] == [target_id]
    rows = {r["id"]: r for r in _rows(store.db_path, "SELECT * FROM tm_misconceptions")}
    assert rows[target_id]["status"] == "suspected" and rows[target_id]["evidence_count"] == 4
    assert rows[target_id]["needs_recompute"] == 1
    # The old row lost all its evidence to the merge and is removed
    assert old_id not in rows


def test_resolve_backfills_unfiled_rows(store: LearningStore) -> None:
    courses = CourseStore(store)
    commit = courses.commit_turn(
        session_id=SID, turn_id="turn-1", mode="study",
        draft=BindingDraft(state="pending", source="jev_auto"), proposal=None, jev=None,
    )
    assert commit.binding is not None
    LearningDataStore(store).ingest(_request([_envelope(0)]))
    courses.finish_turn("turn-1", message_id="m-1")
    course, _binding, _moved = courses.create_course(canonical_name="概率论", discipline="math")
    courses.resolve(SID, course.course_id)
    row = _rows(store.db_path, "SELECT course_id, path_id, binding_id FROM tm_events")[0]
    assert row == {"course_id": course.course_id, "path_id": course.path_id, "binding_id": commit.binding.binding_id}


def test_branch_supersede_marks_only_the_abandoned_turns(store: LearningStore, bound: dict[str, Any]) -> None:
    courses: CourseStore = bound["courses"]
    cid = bound["course_id"]
    data = LearningDataStore(store)
    data.ingest(_request([_envelope(0, course_id=cid)], course_id=cid))
    courses.finish_turn("turn-1", message_id="2")
    courses.commit_turn(session_id=SID, turn_id="turn-2", mode="study", draft=None, proposal=None, jev=None)
    data.ingest(_request([_envelope(0, course_id=cid, turn_id="turn-2")], course_id=cid, turn_id="turn-2"))
    courses.finish_turn("turn-2", message_id="4")
    messages = [
        {"id": 1, "parent_message_id": None, "metadata": {"turn_id": "turn-1"}},
        {"id": 2, "parent_message_id": 1},
        {"id": 3, "parent_message_id": 2, "metadata": {"turn_id": "turn-2"}},
        {"id": 4, "parent_message_id": 3},
    ]
    message_ids, turn_ids = AbandonedBranch.below(messages, 2)
    assert (message_ids, turn_ids) == ({"3", "4"}, {"turn-2"})
    assert AbandonedBranch.below(messages, 4) == (set(), set())
    found = courses.supersede_branch(SID, message_ids=sorted(message_ids), turn_ids=sorted(turn_ids), by_turn_id="turn-3")
    assert found == ["turn-2"]
    states = {r["turn_id"]: r for r in _rows(store.db_path, "SELECT * FROM tm_turn_records")}
    assert states["turn-2"]["status"] == "superseded" and states["turn-1"]["status"] == "active"
    voided = {r["turn_id"]: r["voided"] for r in _rows(store.db_path, "SELECT turn_id, voided FROM tm_events")}
    assert voided == {"turn-1": 0, "turn-2": 1}


# ---- read projection and deletion ------------------------------------------------------------------------


def test_reader_labels_rows_of_a_deleted_conversation(store: LearningStore, bound: dict[str, Any]) -> None:
    cid = bound["course_id"]
    LearningDataStore(store).ingest(
        _request(
            [_envelope(0, course_id=cid, payload={"kind": "worked_example", "source": "jev"})],
            course_id=cid,
        )
    )
    bound["courses"].finish_turn("turn-1", message_id="m-1")
    reader = LearningDataReader(store)
    assert reader.events(course_id=cid)[0]["provenance_label"] == ""
    store.detach_session(user_id=get_current_user().id, workspace_id=current_workspace_id(), session_id=SID)
    rows = reader.events(course_id=cid)
    assert len(rows) == 1 and rows[0]["session_deleted"] is True
    assert rows[0]["provenance_label"] == "来自已删除对话"
    assert rows[0]["payload"] == {"kind": "worked_example", "source": "jev"}


# ---- the per-turn buffer --------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_buffer_needs_the_declaration_and_a_course_block() -> None:
    payload = {
        "session_id": SID,
        "turn_id": "turn-1",
        "metadata": {"deeptutor": {"course_id": "", "learning_ingest": {"schema": "tm.learning_event.v3"}}},
    }
    declared = LearningIngestBuffer.for_request(payload, {"learner_message": "原话"}, "包装后的消息")
    assert declared.declared and declared.event_types == frozenset({"learning_event"})
    for seq in range(260):
        declared.accept({"seq": seq})
    assert (len(declared.events), declared.overflow) == (256, 4)  # Raw buffer is 4 x 64
    # no course block: nothing is written, even with events (a non-teaching turn has no turn record)
    await declared.flush("done")
    silent = LearningIngestBuffer.for_request(
        {"session_id": SID, "turn_id": "t", "metadata": {"deeptutor": {}}}, {}, "x"
    )
    assert not silent.declared and silent.event_types == frozenset()
    assert silent.request("done").learner_message == "x"
    assert declared.request("done").learner_message == "原话"


# ---- edge cases ---------------------------------------------------------------------------------------


def _turn(db: Path, turn_id: str) -> dict[str, Any]:
    return _rows(db, "SELECT * FROM tm_turn_records WHERE turn_id = ?", (turn_id,))[0]


def test_huge_integers_are_dropped_not_fatal(store: LearningStore, bound: dict[str, Any]) -> None:
    cid = bound["course_id"]
    result = LearningDataStore(store).ingest(
        _request(
            [
                _envelope(0, course_id=cid, step_index=10**30, created_at=10**400),
                _envelope(1, course_id=cid, payload={"hint_level": 10**30, "attempt_index": -(10**30)}),
            ],
            course_id=cid,
        )
    )
    # step_index is a removed v1 envelope key (dropped); created_at and the two payload ints are dropped.
    assert (result.status, result.events_count, result.rejected_count) == ("partial", 2, 4)
    row = _rows(store.db_path, "SELECT * FROM tm_events WHERE seq = 0")[0]
    # A dropped created_at falls back to the ingest time, never the unusable wire value.
    assert row["created_at"] == row["ingested_at"]


def test_any_exception_is_retried_then_recorded(
    store: LearningStore, bound: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    data = LearningDataStore(store)
    calls = {"n": 0}

    def broken(_request: IngestRequest) -> None:
        calls["n"] += 1
        raise RecursionError("deep payload")

    monkeypatch.setattr(data, "_ingest_once", broken)
    result = data.ingest(_request([_envelope(0, course_id=bound["course_id"])], course_id=bound["course_id"]))
    assert calls["n"] == 2 and result.status == "failed"
    record = _turn(store.db_path, "turn-1")
    assert (record["ingest_status"], record["ingest_error"]) == ("failed", "write_failed:RecursionError")
    deep: Any = {"note": "x"}
    for _ in range(5000):
        deep = {"failure_codes": [deep]}
    batch = LearningEventValidator(_request([_envelope(0, payload=deep)]), None).validate()
    assert batch.rows == [] and batch.rejected == 1


def test_payload_values_are_typed_at_every_level() -> None:
    flt = LearningPayloadFilter()
    kept = flt.apply(
        {
            "reason": "practice_bank_empty",
            "term_zh": "特征值",
            "term_en": "x" * 201,  # over 200 (notation text): dropped
            "symbol": "λ\n",  # control character: dropped
            "failure_codes": ["ok_code", "not ok", 3],  # two dropped
            "passed": "yes",  # not a bool: dropped
            "hint_level": 10**30,  # outside the 32-bit range: dropped
            "attempt_index": 2,
            "relation": "teach",
            "navigation": "next",
            "learner_quote": "特征值",  # removed v1 key: dropped
        }
    )
    assert kept == {
        "reason": "practice_bank_empty",
        "term_zh": "特征值",
        "failure_codes": ["ok_code"],
        "attempt_index": 2,
        "navigation": "next",
    }
    assert flt.dropped == 1 + 1 + 2 + 1 + 1 + 1 + 1


def test_envelope_strings_are_code_like() -> None:
    batch = LearningEventValidator(
        _request(
            [
                _envelope(
                    0, "hint_given", move="", task_id="task 1", move_subtype="子类型", move_vocab_version="v" * 65
                ),
                _envelope(1, move_subtype="mechanism", move_vocab_version="d44.v1"),
            ]
        ),
        None,
    ).validate()
    rows = {row["seq"]: row for row in batch.rows}
    # task_id is a removed v1 envelope key: dropped, not stored.
    assert (rows[0]["move_subtype"], rows[0]["move_vocab_version"]) == ("", "")
    assert (rows[1]["move_subtype"], rows[1]["move_vocab_version"]) == ("mechanism", "d44.v1")
    assert batch.rejected == 3


def test_production_moves_are_stored_with_the_performance_phase(
    store: LearningStore, bound: dict[str, Any]
) -> None:
    """d44.v2's new production moves ingest, stored with the phase the published vocabulary declares."""
    cid = bound["course_id"]
    data = LearningDataStore(store)
    events = [
        _envelope(0, course_id=cid, move="complete_step", move_vocab_version="d44.v2"),
        _envelope(1, course_id=cid, move="near_transfer", move_vocab_version="d44.v2"),
        # A d44.v1 move keeps the same ingest path and stored fields.
        _envelope(2, course_id=cid, move="think_aloud_demo", move_vocab_version="d44.v1"),
    ]
    result = data.ingest(_request(events, course_id=cid))
    assert (result.status, result.rejected_count) == ("ok", 0)
    rows = _rows(store.db_path, "SELECT move, phase, move_vocab_version FROM tm_events ORDER BY seq")
    assert [(row["move"], row["phase"], row["move_vocab_version"]) for row in rows] == [
        ("complete_step", "performance", "d44.v2"),
        ("near_transfer", "performance", "d44.v2"),
        ("think_aloud_demo", "performance", "d44.v1"),
    ]


def test_finish_turn_failed_voids_ai_rows_only(store: LearningStore, bound: dict[str, Any]) -> None:
    cid = bound["course_id"]
    data = LearningDataStore(store)
    data.ingest(_request([_envelope(0, course_id=cid)], course_id=cid))
    data.record_dt_events(
        session_id=SID,
        turn_id="turn-1",
        events=[DtEvent(event_type="card_skipped", key="q-1", payload={"question_id": "q-1"})],
        user_id="student-1",
        workspace_id="",
    )
    bound["courses"].finish_turn("turn-1", status="cancelled")
    rows = {r["producer"]: r for r in _rows(store.db_path, "SELECT * FROM tm_events")}
    assert (rows["tm"]["voided"], rows["tm"]["void_reason"]) == (1, "turn_cancelled")
    assert rows["dt"]["voided"] == 0
    record = _turn(store.db_path, "turn-1")
    assert (record["status"], record["ingest_status"], record["ingest_error"]) == (
        "cancelled",
        "none",
        "turn_cancelled",
    )


def _active_turn(courses: CourseStore, turn_id: str) -> None:
    courses.commit_turn(session_id=SID, turn_id=turn_id, mode="study", draft=None, proposal=None, jev=None)


def test_ingest_reapplies_a_lost_regeneration_cascade(store: LearningStore, bound: dict[str, Any]) -> None:
    cid = bound["course_id"]
    data = LearningDataStore(store)
    data.ingest(_request([_envelope(0, course_id=cid)], course_id=cid))
    bound["courses"].finish_turn("turn-1", message_id="2")
    _active_turn(bound["courses"], "turn-2")  # commit_turn ran without the cascade (lost transaction)
    data.ingest(
        _request(
            [_envelope(0, course_id=cid, turn_id="turn-2")],
            course_id=cid,
            turn_id="turn-2",
            superseded_turn_id="turn-1",
        )
    )
    old = _rows(store.db_path, "SELECT * FROM tm_events WHERE turn_id = 'turn-1'")[0]
    assert (old["voided"], old["voided_by_turn_id"]) == (1, "turn-2")
    record = _turn(store.db_path, "turn-1")
    assert (record["status"], record["superseded_by_turn_id"]) == ("superseded", "turn-2")


def test_dt_writer_and_ingest_reapply_a_lost_branch_supersede(
    store: LearningStore, bound: dict[str, Any]
) -> None:
    cid = bound["course_id"]
    data = LearningDataStore(store)
    data.ingest(_request([_envelope(0, course_id=cid)], course_id=cid))
    bound["courses"].finish_turn("turn-1", message_id="4")
    _active_turn(bound["courses"], "turn-3")
    data.record_dt_events(
        session_id=SID,
        turn_id="turn-3",
        events=[DtEvent(event_type="card_skipped", key="q", payload={"question_id": "q"})],
        user_id="student-1",
        workspace_id="",
        supersession={"message_ids": ["4"], "turn_ids": []},
    )
    assert _rows(store.db_path, "SELECT voided FROM tm_events WHERE turn_id = 'turn-1'")[0]["voided"] == 1
    assert _turn(store.db_path, "turn-1")["status"] == "superseded"


def test_ingest_into_a_superseded_turn_is_rejected_and_delete_keeps_voids(
    store: LearningStore, bound: dict[str, Any]
) -> None:
    cid = bound["course_id"]
    data = LearningDataStore(store)
    data.ingest(_request([_envelope(0, course_id=cid)], course_id=cid))
    _exec(
        store.db_path,
        "UPDATE tm_turn_records SET status = 'superseded', superseded_by_turn_id = 'turn-2' WHERE turn_id = 'turn-1'",
    )
    late = data.ingest(_request([_envelope(1, course_id=cid)], course_id=cid))
    assert (late.status, late.error, late.rejected_count) == ("failed", "turn_not_active", 1)
    assert len(_rows(store.db_path, "SELECT id FROM tm_events WHERE turn_id = 'turn-1'")) == 1
    # the cascade was lost: the row is only hidden by the view, until the record is deleted
    assert _rows(store.db_path, "SELECT voided FROM tm_events")[0]["voided"] == 0
    store.detach_session(user_id=get_current_user().id, workspace_id=current_workspace_id(), session_id=SID)
    row = _rows(store.db_path, "SELECT * FROM tm_events")[0]
    assert (row["voided"], row["void_reason"], row["voided_by_turn_id"]) == (1, "superseded", "turn-2")
    assert _rows(store.db_path, "SELECT COUNT(*) AS n FROM tm_events_effective")[0]["n"] == 0


class _NoColumnsProxy:
    """A connection whose PRAGMA table_info reports no columns, as another process saw it a moment ago."""

    def __init__(self, conn: sqlite3.Connection) -> None:
        self._conn = conn

    def execute(self, sql: str, *args: Any) -> Any:
        if sql.startswith("PRAGMA table_info"):
            return iter(())
        return self._conn.execute(sql, *args)


def test_concurrent_column_add_is_tolerated(store: LearningStore) -> None:
    con = sqlite3.connect(store.db_path)
    try:
        LearningDataSchema._extend_turn_records(_NoColumnsProxy(con))  # type: ignore[arg-type]
    finally:
        con.close()


def test_group_card_attempt_index_counts_prior_attempts_and_leaf_order(
    store: LearningStore, bound: dict[str, Any]
) -> None:
    from deeptutor.learning.models import QuizAttempt

    progress = store.load(bound["path_id"])
    assert progress is not None
    for question_id in ("old-1", "leaf-1", "leaf-2"):  # one earlier attempt, then this card's two leaves
        progress.quiz_attempts.append(
            QuizAttempt(question_id=question_id, knowledge_point_id="kp-eigen", is_correct=True, user_answer="A")
        )
    store.save(progress)
    LearningDataStore(store).record_attempts(
        session_id=SID,
        turn_id="turn-1",
        path_id=bound["path_id"],
        attempts=[
            AttemptRecord(question_id="leaf-1", interaction_id="g-1", kp_id="kp-eigen", result="correct"),
            AttemptRecord(question_id="leaf-2", interaction_id="g-1", kp_id="kp-eigen", result="correct"),
        ],
        user_id="student-1",
        workspace_id="",
    )
    meta = {r["question_id"]: r for r in _rows(store.db_path, "SELECT * FROM tm_attempt_meta")}
    assert (meta["leaf-1"]["attempt_index"], meta["leaf-2"]["attempt_index"]) == (2, 3)
    assert (meta["leaf-1"]["independent"], meta["leaf-2"]["independent"]) == (0, 0)


def test_mixed_copy_drops_foreign_pointers_and_vanishes_when_corrected_back(
    store: LearningStore, bound: dict[str, Any]
) -> None:
    courses: CourseStore = bound["courses"]
    cid = bound["course_id"]
    data = LearningDataStore(store)
    data.ingest(_request([_envelope(0, course_id=cid)], course_id=cid))
    courses.finish_turn("turn-1", message_id="m-1")
    anchor = str(_rows(store.db_path, "SELECT id FROM tm_events")[0]["id"])
    mid = _exec(
        store.db_path,
        "INSERT INTO tm_misconceptions (course_id, path_id, kp_id, error_code, status, first_event_id, last_event_id) "
        "VALUES (?, ?, 'kp-eigen', 'understanding', 'active', 'foreign-1', 'foreign-2')",
        (cid, bound["path_id"]),
    )
    for event_id in (anchor, "foreign-1"):
        _exec(
            store.db_path,
            "INSERT INTO tm_misconception_evidence (misconception_id, event_id, role, source) VALUES (?, ?, 'support', 'inference')",
            (mid, event_id),
        )
    other, _b, _m = courses.create_course(canonical_name="线性代数进阶", discipline="math")
    courses.correct(SID, other.course_id)
    copy = _rows(store.db_path, "SELECT * FROM tm_misconceptions WHERE course_id = ?", (other.course_id,))[0]
    assert (copy["first_event_id"], copy["last_event_id"], copy["needs_recompute"]) == (None, None, 1)
    courses.correct(SID, cid)
    assert _rows(store.db_path, "SELECT id FROM tm_misconceptions WHERE course_id = ?", (other.course_id,)) == []
    evidence = _rows(store.db_path, "SELECT event_id FROM tm_misconception_evidence WHERE misconception_id = ?", (mid,))
    assert sorted(e["event_id"] for e in evidence) == sorted([anchor, "foreign-1"])


def test_all_rejected_is_failed(store: LearningStore, bound: dict[str, Any]) -> None:
    cid = bound["course_id"]
    result = LearningDataStore(store).ingest(
        _request([_envelope(0, course_id=cid, event_type="mystery"), _envelope(1, course_id=cid, move="")], course_id=cid)
    )
    assert (result.status, result.error, result.rejected_count) == ("failed", "all_rejected", 2)
    record = _turn(store.db_path, "turn-1")
    assert (record["ingest_status"], record["ingest_error"]) == ("failed", "all_rejected")


def test_cap_counts_valid_distinct_events_only() -> None:
    invalid = [_envelope(seq, event_type="mystery") for seq in range(100, 170)]
    duplicates = [_envelope(0) for _ in range(5)]
    valid = [_envelope(seq) for seq in range(0, 66)]
    batch = LearningEventValidator(_request(invalid + duplicates + valid), None).validate()
    assert len(batch.rows) == 64
    assert sorted(row["seq"] for row in batch.rows) == list(range(64))
    # 70 invalid + 4 extra duplicates of seq 0 + seq 0 again among the valid ones + 2 over the cap
    assert batch.rejected == 70 + 4 + 1 + 2


def test_only_the_latest_live_request_is_kept(store: LearningStore, bound: dict[str, Any]) -> None:
    data = LearningDataStore(store)
    for key in ("first", "second"):
        data.record_dt_events(
            session_id=SID,
            turn_id="turn-1",
            events=[DtEvent(event_type="practice_requested", key=key, payload={"question_id": "q-1"})],
            user_id="student-1",
            workspace_id="",
        )
    data.record_attempts(
        session_id=SID,
        turn_id="turn-1",
        path_id=bound["path_id"],
        attempts=[AttemptRecord(question_id="q-1", interaction_id="int-1", kp_id="kp-eigen", result="correct")],
        user_id="student-1",
        workspace_id="",
    )
    keep = [
        r["supersede_keep"]
        for r in _rows(store.db_path, "SELECT * FROM tm_events WHERE event_type = 'practice_requested' ORDER BY id")
    ]
    assert keep == [0, 1]
