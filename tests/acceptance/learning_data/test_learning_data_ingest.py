"""Ingest of learning events: replay, identity checks, write failure, limits and late events.

Interface assumptions beyond harness.py B1-B4 and B12:
  I1  Each event row is written to tm_events with its published columns. Rows of one turn are read with
      SELECT ... WHERE turn_id = ? ORDER BY seq.
  I2  A rejected or dropped item is never written. Its count goes to tm_turn_records.rejected_count.
  I3  Without the declaration: the harness removes metadata.deeptutor.learning_ingest from the wire body by
      wrapping the module-level build_turn_request in the capability module. Ingest must then write no tm_events
      row for that stream, whatever the TM sends.
  I4  Write failure: every INSERT into tm_events raises sqlite3.OperationalError, injected at the sqlite3
      level by harness.inject_tm_events_insert_failure. All other writes (ingest_status, ingest_error) succeed.
"""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

from pathlib import Path

import pytest

from tests.acceptance.course_identity.harness import CourseEnv, table_names
from tests.acceptance.learning_data.harness import (
    CANARY,
    CANARY_WHITELIST,
    ENVELOPE_SCHEMA,
    MAX_EVENTS_PER_TURN,
    MAX_PAYLOAD_BYTES,
    TM_TABLES,
    bound_turn,
    callback_route_registered,
    columns,
    content_line,
    done_line,
    inject_tm_events_insert_failure,
    learning_line,
    published_learning_line,
    q,
    q1,
    require,
    run_tm_turn,
    status_line,
)

pytestmark = pytest.mark.asyncio

LEARNER_UTTERANCE = "线性代数的特征值"  # the first user message of bound_turn


def _script(
    sid: str, tid: str, *lines: dict, content: str = "好的，我们来看特征值。"
) -> list[dict]:
    return [status_line(), content_line(content), *lines, done_line(sid, tid)]


def _events(env: CourseEnv, tid: str) -> list[dict]:
    return q(env, "SELECT * FROM tm_events WHERE turn_id = ? ORDER BY seq", (tid,))


def _turn(env: CourseEnv, tid: str) -> dict:
    row = env.turn_record(tid)
    assert row is not None, "turn record missing"
    return row


async def test_replay_of_the_same_batch_is_idempotent_and_new_seq_appends(
    course_env: CourseEnv, monkeypatch
):
    env = course_env
    bound = await bound_turn(env, LEARNER_UTTERANCE)
    sid, tid, cid = bound["session_id"], bound["turn_id"], bound["course_id"]
    batch = [
        learning_line(sid, tid, cid, 0, "move_executed"),
        learning_line(sid, tid, cid, 1, "hint_given"),
    ]
    await run_tm_turn(monkeypatch, env, tid, _script(sid, tid, *batch))
    first = len(_events(env, tid))
    assert first == 2, f"two valid events expected (B1), got {first}"

    await run_tm_turn(monkeypatch, env, tid, _script(sid, tid, *batch))
    assert len(_events(env, tid)) == first, "replay of the same batch must not add rows"

    await run_tm_turn(
        monkeypatch,
        env,
        tid,
        _script(sid, tid, *batch, learning_line(sid, tid, cid, 2, "move_executed")),
    )
    assert len(_events(env, tid)) == first + 1, "a new seq must append one row"


async def test_identity_mismatch_rejects_the_whole_batch(course_env: CourseEnv, monkeypatch):
    env = course_env
    bound = await bound_turn(env, LEARNER_UTTERANCE)
    sid, tid, cid = bound["session_id"], bound["turn_id"], bound["course_id"]
    await run_tm_turn(
        monkeypatch,
        env,
        tid,
        _script(
            sid,
            tid,
            learning_line(sid, tid, cid, 0, "move_executed"),
            learning_line("other-session", tid, cid, 1, "hint_given"),
        ),
    )
    assert _events(env, tid) == [], "a mismatched session_id must reject the batch"
    turn = _turn(env, tid)
    assert turn["ingest_status"] == "failed", turn
    assert "identity_mismatch" in turn["ingest_error"], turn


async def test_user_and_workspace_come_from_the_turn_not_the_envelope(
    course_env: CourseEnv, monkeypatch
):
    env = course_env
    bound = await bound_turn(env, LEARNER_UTTERANCE)
    sid, tid, cid = bound["session_id"], bound["turn_id"], bound["course_id"]
    await run_tm_turn(
        monkeypatch,
        env,
        tid,
        _script(
            sid,
            tid,
            learning_line(
                sid, tid, cid, 0, "move_executed", user_id="student-2", workspace_id="ws-other"
            ),
        ),
    )
    rows = _events(env, tid)
    assert len(rows) == 1, rows
    assert rows[0]["user_id"] == "student-1", "user_id must come from the turn context"
    assert rows[0]["workspace_id"] != "ws-other", "workspace_id must come from the turn context"
    assert str(env.db_path).startswith(str(env.workspace)), (
        "the table lives in the caller's own store only"
    )


async def test_database_write_failure_does_not_fail_the_turn(course_env: CourseEnv, monkeypatch):
    env = course_env
    bound = await bound_turn(env, LEARNER_UTTERANCE)
    sid, tid, cid = bound["session_id"], bound["turn_id"], bound["course_id"]
    inject_tm_events_insert_failure(
        monkeypatch
    )  # I4: tm_events INSERT raises; everything else writes
    outcome = await run_tm_turn(
        monkeypatch, env, tid, _script(sid, tid, learning_line(sid, tid, cid, 0, "move_executed"))
    )
    assert outcome.error is None, (
        f"the turn must complete despite the write failure: {outcome.error!r}"
    )
    assert _events(env, tid) == [], "no tm_events row may exist for the turn when its insert failed"
    turn = _turn(env, tid)
    assert turn["ingest_status"] == "failed", turn
    assert turn["ingest_error"], "ingest_error must say what failed"


async def test_backend_rejects_a_tutor_learning_event_v3_at_the_real_receive_entry(
    course_env: CourseEnv, monkeypatch
):
    env = course_env
    bound = await bound_turn(env, LEARNER_UTTERANCE)
    sid, tid, cid = bound["session_id"], bound["turn_id"], bound["course_id"]
    outcome = await run_tm_turn(
        monkeypatch,
        env,
        tid,
        _script(
            sid,
            tid,
            learning_line(
                sid,
                tid,
                cid,
                0,
                "move_executed",
                schema="tm.learning_event.v3",
                difficulty="medium",
            ),
        ),
    )
    assert outcome.error is None, (
        f"an invalid learning event does not fail the answer: {outcome.error!r}"
    )
    assert _events(env, tid) == [], "the old v3 event must not be persisted"
    turn = _turn(env, tid)
    assert turn["ingest_status"] == "failed", turn
    assert "unknown_schema" in turn["ingest_error"], turn


async def test_assistant_text_never_reaches_tm_tables_except_whitelist(
    course_env: CourseEnv, monkeypatch
):
    env = course_env
    bound = await bound_turn(env, LEARNER_UTTERANCE)
    sid, tid, cid = bound["session_id"], bound["turn_id"], bound["course_id"]
    assert "tm_events" in table_names(env.db_path), (
        "the tm_* tables must exist for this scan to mean anything (B1)"
    )
    await run_tm_turn(
        monkeypatch,
        env,
        tid,
        _script(
            sid,
            tid,
            learning_line(
                sid,
                tid,
                cid,
                0,
                "move_executed",
                payload={"kind": "worked_example", "source": "jev"},
            ),
            learning_line(
                sid, tid, cid, 1, "move_executed", payload={"content": CANARY, "reply": CANARY}
            ),
            content=f"助手回复 {CANARY}",
        ),
    )
    hits = []
    for table in TM_TABLES:
        cols = columns(env.db_path, table)
        allowed = set(CANARY_WHITELIST.get(table, ()))
        for col in cols:
            if col in allowed:
                continue
            found = q(
                env,
                f"SELECT COUNT(*) AS n FROM {table} WHERE CAST({col} AS TEXT) LIKE ?",
                (f"%{CANARY}%",),
            )
            if found and found[0]["n"]:
                hits.append(f"{table}.{col}")
    assert not hits, f"assistant canary found outside the whitelist (G7): {hits}"


async def test_removed_v1_payload_keys_are_dropped_and_counted(
    course_env: CourseEnv, monkeypatch
):
    """The dead v1 payload fields have no compatibility path; they are dropped and counted."""
    env = course_env
    bound = await bound_turn(env, LEARNER_UTTERANCE)
    sid, tid, cid = bound["session_id"], bound["turn_id"], bound["course_id"]
    await run_tm_turn(
        monkeypatch,
        env,
        tid,
        _script(
            sid,
            tid,
            learning_line(
                sid,
                tid,
                cid,
                0,
                "move_executed",
                payload={"learner_quote": "并不是这句话", "result": "correct"},
            ),
        ),
    )
    for row in _events(env, tid):
        assert "并不是这句话" not in (row["payload_json"] or ""), (
            "a removed v1 key must not be stored"
        )
        assert "result" not in (row["payload_json"] or ""), (
            "a removed v1 key must not be stored"
        )
    assert _turn(env, tid)["rejected_count"] >= 1


async def test_without_declaration_learning_event_is_not_ingested(
    course_env: CourseEnv, monkeypatch
):
    env = course_env
    bound = await bound_turn(env, LEARNER_UTTERANCE)
    sid, tid, cid = bound["session_id"], bound["turn_id"], bound["course_id"]
    capability = require("deeptutor.adapters.tm_service.capability")
    real_builder = capability.build_turn_request

    def without_declaration(context, attachments):  # I3
        payload = real_builder(context, attachments)
        payload.get("metadata", {}).get("deeptutor", {}).pop("learning_ingest", None)
        return payload

    monkeypatch.setattr(capability, "build_turn_request", without_declaration)
    outcome = await run_tm_turn(
        monkeypatch, env, tid, _script(sid, tid, learning_line(sid, tid, cid, 0, "move_executed"))
    )
    assert "learning_ingest" not in outcome.request.get("metadata", {}).get("deeptutor", {}), (
        "no declaration sent"
    )
    assert _events(env, tid) == [], (
        "without the declaration, learning_event is an unknown type"
    )


async def test_with_declaration_learning_event_is_accepted_and_late_events_are_counted(
    course_env: CourseEnv, monkeypatch
):
    env = course_env
    bound = await bound_turn(env, LEARNER_UTTERANCE)
    sid, tid, cid = bound["session_id"], bound["turn_id"], bound["course_id"]
    outcome = await run_tm_turn(
        monkeypatch,
        env,
        tid,
        _script(sid, tid, learning_line(sid, tid, cid, 0, "move_executed"))
        + [learning_line(sid, tid, cid, 9, "move_executed")],  # after done (see below)
    )
    declared = outcome.request.get("metadata", {}).get("deeptutor", {}).get("learning_ingest")
    assert declared == {"schema": ENVELOPE_SCHEMA}, (
        f"the request must declare learning_ingest (B3): {declared!r}"
    )
    seqs = [row["seq"] for row in _events(env, tid)]
    assert seqs == [0], f"only the event before done is ingested: {seqs}"
    turn = _turn(env, tid)
    assert turn["rejected_count"] >= 1, turn
    assert turn["ingest_status"] != "failed", "a late event must not fail the turn"
    assert outcome.error is None


async def test_counts_match_written_and_dropped_items(course_env: CourseEnv, monkeypatch):
    env = course_env
    bound = await bound_turn(env, LEARNER_UTTERANCE)
    sid, tid, cid = bound["session_id"], bound["turn_id"], bound["course_id"]
    batch = [
        learning_line(sid, tid, cid, 0, "move_executed"),
        learning_line(
            sid, tid, cid, 1, "move_executed", payload={"reply": "不该保存"}
        ),  # field dropped: 1
        learning_line(sid, tid, cid, 2, "mystery_type"),  # event dropped: 1
        learning_line(
            sid, tid, cid, 3, "move_executed", payload={"learner_quote": "不是原话"}
        ),  # removed v1 key: 1
        learning_line(sid, tid, cid, 4, "move_executed"),
    ]
    await run_tm_turn(monkeypatch, env, tid, _script(sid, tid, *batch))
    turn = _turn(env, tid)
    written = len(_events(env, tid))
    assert turn["events_count"] == written == 4, (turn, written)
    assert turn["rejected_count"] == 3, turn
    assert turn["ingest_status"] == "partial", turn


async def test_per_turn_limit_and_payload_limit(course_env: CourseEnv, monkeypatch):
    env = course_env
    bound = await bound_turn(env, LEARNER_UTTERANCE)
    sid, tid, cid = bound["session_id"], bound["turn_id"], bound["course_id"]
    batch = [
        learning_line(sid, tid, cid, seq, "move_executed") for seq in range(MAX_EVENTS_PER_TURN + 1)
    ]
    await run_tm_turn(monkeypatch, env, tid, _script(sid, tid, *batch))
    assert len(_events(env, tid)) == MAX_EVENTS_PER_TURN, (
        "events beyond 64 per turn are rejected"
    )
    assert _turn(env, tid)["rejected_count"] >= 1


async def test_oversize_payload_is_rejected(course_env: CourseEnv, monkeypatch):
    env = course_env
    bound = await bound_turn(env, LEARNER_UTTERANCE)
    sid, tid, cid = bound["session_id"], bound["turn_id"], bound["course_id"]
    big = {"note": "x" * (MAX_PAYLOAD_BYTES + 1)}
    await run_tm_turn(
        monkeypatch,
        env,
        tid,
        _script(sid, tid, learning_line(sid, tid, cid, 0, "move_executed", payload=big)),
    )
    for row in _events(env, tid):
        assert len(row["payload_json"] or "") <= MAX_PAYLOAD_BYTES, (
            "payload above 8 KB must not be stored"
        )
    assert _turn(env, tid)["rejected_count"] >= 1


async def test_callback_route_is_not_registered(course_env: CourseEnv):
    assert not callback_route_registered(), "there is no callback channel"


async def test_move_must_be_empty_free_short_and_inside_the_vocabulary(
    course_env: CourseEnv, monkeypatch
):
    env = course_env
    bound = await bound_turn(env, LEARNER_UTTERANCE)
    sid, tid, cid = bound["session_id"], bound["turn_id"], bound["course_id"]
    batch = [
        learning_line(sid, tid, cid, 0, "move_executed", move="legacy:explain"),
        learning_line(sid, tid, cid, 3, "move_executed", move="explain_concept"),
        learning_line(sid, tid, cid, 1, "move_executed", move=""),
        learning_line(sid, tid, cid, 2, "move_executed", move="m" * 65),
    ]
    await run_tm_turn(monkeypatch, env, tid, _script(sid, tid, *batch))
    rows = _events(env, tid)
    assert [r["seq"] for r in rows] == [3], (
        "only a move of the published vocabulary is stored; legacy, empty and over-long are rejected"
    )
    assert rows[0]["move"] == "explain_concept"
    assert rows[0]["move_vocab_version"] == "d44.v1", "vocabulary version is stored with the move"


async def test_kp_outside_outline_is_nulled_and_counted(course_env: CourseEnv, monkeypatch):
    env = course_env
    bound = await bound_turn(env, LEARNER_UTTERANCE)
    sid, tid, cid = bound["session_id"], bound["turn_id"], bound["course_id"]
    await run_tm_turn(
        monkeypatch,
        env,
        tid,
        _script(sid, tid, learning_line(sid, tid, cid, 0, "move_executed", kp_id="kp-zzz")),
    )
    rows = _events(env, tid)
    assert len(rows) == 1, rows
    assert rows[0]["kp_id"] in (None, ""), "a kp outside the path outline is nulled"
    assert _turn(env, tid)["rejected_count"] >= 1


def _seed_outline(env: CourseEnv, path_id: str) -> None:
    """Give the bound path a two-point outline; without turn facts its cursor is first."""
    from deeptutor.learning.models import (
        KnowledgeKind,
        KnowledgePoint,
        KnowledgeType,
        KnowledgeWeight,
        LearningModule,
    )
    from deeptutor.learning.storage import LearningStore

    # The outline structure fields a v2 snapshot needs; without them the path reads as replan_required.
    structure = {
        "kind": KnowledgeKind.CONCEPT,
        "weight": KnowledgeWeight.NORMAL,
    }
    store = LearningStore()
    progress = store.load(path_id)
    assert progress is not None
    progress.modules = [
        LearningModule(
            id="m1",
            name="特征值",
            order=1,
            knowledge_points=[
                KnowledgePoint(
                    id="kp-eigen",
                    name="定义",
                    type=KnowledgeType.CONCEPT,
                    module_id="m1",
                    **structure,
                ),
                KnowledgePoint(
                    id="kp-second",
                    name="计算",
                    type=KnowledgeType.PROCEDURE,
                    module_id="m1",
                    **structure,
                ),
            ],
        )
    ]
    store.save(progress)


def _state(env: CourseEnv, path_id: str) -> dict:
    import json

    row = q1(env, "SELECT state_json FROM mastery_paths WHERE path_id = ?", (path_id,))
    assert row is not None
    return json.loads(row["state_json"])


def _learner_progress(path_id: str):
    from deeptutor.learning.storage import LearningStore
    from tests.acceptance.course_identity.harness import current_user

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr("deeptutor.access.account.get_current_user", current_user)
        return LearningStore().load(path_id)


async def test_turn_focus_teach_marks_taught_and_moves_the_cursor(
    course_env: CourseEnv, monkeypatch
):
    """A complete v3 main turn marks the point taught and navigates to the next point."""
    env = course_env
    bound = await bound_turn(env, LEARNER_UTTERANCE)
    sid, tid, cid = bound["session_id"], bound["turn_id"], bound["course_id"]
    _seed_outline(env, bound["path_id"])
    await run_tm_turn(
        monkeypatch,
        env,
        tid,
        _script(
            sid,
            tid,
            published_learning_line(
                sid,
                tid,
                cid,
                0,
                "event.turn_focus_teach_complete.json",
                kp_ids={"kp-synthetic": "kp-eigen"},
            ),
        ),
    )
    rows = _events(env, tid)
    assert len(rows) == 1 and rows[0]["event_type"] == "turn_focus", rows
    assert _turn(env, tid)["ingest_status"] == "ok"
    state = _state(env, bound["path_id"])
    progress = _learner_progress(bound["path_id"])
    assert progress.point_learning_states["kp-eigen"] == "taught"
    assert (progress.current_module_id, progress.current_kp_index) == ("m1", 1)
    assert "current_module_id" not in state and "current_kp_index" not in state
    assert state.get("mastery_theta", {}) == {}, "the focus fact never touches mastery"


async def test_turn_focus_qa_marks_taught_qa_and_leaves_the_cursor(
    course_env: CourseEnv, monkeypatch
):
    """Qa marks 已讲(答疑) and the cursor stays, whatever the navigation."""
    env = course_env
    bound = await bound_turn(env, LEARNER_UTTERANCE)
    sid, tid, cid = bound["session_id"], bound["turn_id"], bound["course_id"]
    _seed_outline(env, bound["path_id"])
    await run_tm_turn(
        monkeypatch,
        env,
        tid,
        _script(
            sid,
            tid,
            published_learning_line(
                sid,
                tid,
                cid,
                0,
                "event.turn_focus_qa.json",
                kp_ids={"kp-synthetic": "kp-eigen"},
            ),
        ),
    )
    assert _turn(env, tid)["ingest_status"] == "ok"
    state = _state(env, bound["path_id"])
    progress = _learner_progress(bound["path_id"])
    assert progress.point_learning_states["kp-eigen"] == "taught_qa"
    assert (progress.current_module_id, progress.current_kp_index) == ("m1", 0)
    assert "current_module_id" not in state and "current_kp_index" not in state


async def test_turn_focus_off_syllabus_changes_nothing(course_env: CourseEnv, monkeypatch):
    """The explicit null kp of an off-syllabus turn records no progress."""
    env = course_env
    bound = await bound_turn(env, LEARNER_UTTERANCE)
    sid, tid, cid = bound["session_id"], bound["turn_id"], bound["course_id"]
    _seed_outline(env, bound["path_id"])
    await run_tm_turn(
        monkeypatch,
        env,
        tid,
        _script(
            sid,
            tid,
            published_learning_line(
                sid,
                tid,
                cid,
                0,
                "event.turn_focus_off_syllabus.json",
            ),
        ),
    )
    assert _turn(env, tid)["ingest_status"] == "ok"
    state = _state(env, bound["path_id"])
    assert state.get("taught_points", {}) == {}
    progress = _learner_progress(bound["path_id"])
    assert (progress.current_module_id, progress.current_kp_index) == ("m1", 0)
    assert "current_module_id" not in state and "current_kp_index" not in state


@pytest.mark.parametrize(
    "name,expected",
    [
        ("event.turn_focus_teach_complete.json", "taught"),
        ("event.turn_focus_qa.json", "taught_qa"),
        ("event.turn_focus_off_syllabus.json", "untaught"),
    ],
)
async def test_published_focus_matches_admitted_learner_outline_and_delivery(
    course_env: CourseEnv, monkeypatch, name, expected
):
    from deeptutor.access.account import get_current_user
    from deeptutor.adapters.tm_service.capability import TmMasteryCapability, TmServiceClient
    from tests.acceptance.course_identity.harness import _TmStream, configure_tm_env

    env = course_env
    bound = await bound_turn(env, LEARNER_UTTERANCE)
    sid, tid, cid = bound["session_id"], bound["turn_id"], bound["course_id"]
    _seed_outline(env, bound["path_id"])
    line = published_learning_line(sid, tid, cid, 0, name, kp_ids={"kp-synthetic": "kp-eigen"})
    captured = []

    async def stream(self, payload):
        captured.append(payload)
        for event in _script(sid, tid, line):
            yield event

    # Exercise the capability and real ingest without the loopback transport.
    configure_tm_env(monkeypatch, "http://127.0.0.1:1")
    monkeypatch.setattr(TmServiceClient, "stream", stream)
    await TmMasteryCapability().run(env.turns.contexts[tid], _TmStream())
    snapshot = captured[0]["metadata"]["deeptutor"]["mastery_snapshot"]
    assert snapshot["schema"] == "deeptutor.mastery_snapshot.v3"
    assert snapshot["current"]["kp_id"] == "kp-eigen"
    assert _turn(env, tid)["ingest_status"] == "ok", _turn(env, tid)
    assert _learner_progress(bound["path_id"]).point_learning_states["kp-eigen"] == expected
    assert len(_events(env, tid)) == 1
    records = q(env, "SELECT * FROM point_learning_records WHERE turn_id=?", (tid,))
    if expected == "untaught":
        assert records == []
    else:
        assert len(records) == 1
        assert records[0]["user_id"] == get_current_user().id
        assert records[0]["kp_id"] == "kp-eigen"
        assert records[0]["delivered_at"] is not None
        import json

        assert json.loads(records[0]["delivery_ref_json"])["turn_id"] == tid
    state = _state(env, bound["path_id"])
    progress = _learner_progress(bound["path_id"])
    expected_index = 1 if expected == "taught" else 0
    assert (progress.current_module_id, progress.current_kp_index) == ("m1", expected_index)
    assert "current_module_id" not in state and "current_kp_index" not in state
    assert state.get("mastery_theta", {}) == {}
