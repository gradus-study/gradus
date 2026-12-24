"""Replaced, abandoned and failed turns: which learning events stop counting.

Interface assumptions beyond harness.py B5-B9:
  P1  Fixture rows (tm_events producer 'dt', event_type 'attempt_graded' or 'practice_requested') are inserted directly
      with supersede_keep set as the cascade expects. These tests check the cascade, not the grading point.
  P2  The projection tests record the card answer through record_answered_card(). The DT-produced attempt_graded row for a
      real grading call is covered by the implementation tests, not here.
  P3  The regenerate call is env.turns.runtime.regenerate_last_turn(session_id) returning (session, turn); the new
      turn is drained with env.turns.drain(turn_id).
  P4  The failure test makes the TM stream send an error event after a learning_event. The turn is then a failed turn.
  P5  The fixture misconception error code is the first L1 code of tm_error_tags (the seed).
"""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

import json

import pytest

from tests.acceptance.course_identity.harness import CourseEnv
from tests.acceptance.learning_data.harness import (
    CANARY,
    PROJECTION_FIELDS,
    bound_turn,
    content_line,
    done_line,
    insert_fixture_misconception,
    learning_line,
    projection_sha256,
    q,
    q1,
    record_answered_card,
    run_tm_turn,
    status_line,
)

pytestmark = pytest.mark.asyncio

KP = "kp-eigen"


def _script(sid: str, tid: str, *lines: dict, content: str = "这是我的回答。") -> list[dict]:
    return [status_line(), content_line(content), *lines, done_line(sid, tid)]


def _rows(env: CourseEnv, tid: str) -> list[dict]:
    return q(env, "SELECT * FROM tm_events WHERE turn_id = ? ORDER BY seq", (tid,))


def _insert_event(env: CourseEnv, *, cid: str, sid: str, tid: str, seq: int, event_type: str, producer: str, keep: int) -> int:
    import sqlite3

    con = sqlite3.connect(env.db_path)
    try:
        cur = con.execute(
            """INSERT INTO tm_events (event_id, schema, producer, user_id, workspace_id, course_id, path_id,
                   binding_id, session_id, turn_id, seq, event_type, payload_json, voided, supersede_keep,
                   created_at, ingested_at)
               VALUES (?, 'tm.learning_event.v3', ?, 'student-1', '', ?, '', '', ?, ?, ?, ?, '{}', 0, ?, 1.0, 1.0)""",
            (f"fixture-{tid}-{seq}", producer, cid, sid, tid, seq, event_type, keep),
        )
        con.commit()
        return int(cur.lastrowid)
    finally:
        con.close()


def _misconception_row(env: CourseEnv, mid: int) -> dict:
    row = q1(env, "SELECT status, evidence_count, needs_recompute FROM tm_misconceptions WHERE id = ?", (mid,))
    assert row is not None, "misconception row missing"
    return row


def _l1_code(env: CourseEnv) -> str:
    row = q1(env, "SELECT code FROM tm_error_tags WHERE layer = 'L1' ORDER BY code LIMIT 1")
    assert row is not None, "L1 seed code missing (P5, S2)"
    return row["code"]


async def _regenerate(env: CourseEnv, sid: str) -> str:
    _session, regen = await env.turns.runtime.regenerate_last_turn(sid)
    await env.turns.drain(regen["id"])
    return regen["id"]


async def test_regeneration_voids_ai_events_and_keeps_answered_card_rows(course_env: CourseEnv, monkeypatch):
    env = course_env
    bound = await bound_turn(env)
    sid, tid, cid, pid = bound["session_id"], bound["turn_id"], bound["course_id"], bound["path_id"]
    outcome = await run_tm_turn(
        monkeypatch,
        env,
        tid,
        _script(
            sid,
            tid,
            learning_line(sid, tid, cid, 0, "move_executed"),
            learning_line(sid, tid, cid, 1, "hint_given"),
            learning_line(sid, tid, cid, 2, "move_executed", payload={"kind": "worked_example", "source": "jev"}),
        ),
    )
    assert outcome.error is None, outcome.error
    seq0 = _rows(env, tid)[0]
    assert {r["seq"] for r in _rows(env, tid)} == {0, 1, 2}, "the first turn must have three events"

    import sqlite3

    con = sqlite3.connect(env.db_path)
    try:
        con.execute(
            "INSERT INTO tm_notation (course_id, binding_id, topic, kind, symbol, meaning, norm_key, first_event_id, first_turn_id, voided) "
            "VALUES (?, '', 't', 'symbol', 'lambda', 'eigenvalue', 'lambda', ?, ?, 0)",
            (cid, str(seq0["id"]), tid),
        )
        con.commit()
    finally:
        con.close()
    mid = insert_fixture_misconception(env, cid, pid, KP, _l1_code(env), str(seq0["id"]))

    regen_id = await _regenerate(env, sid)

    for row in _rows(env, tid):
        if row["seq"] in (0, 1, 2):
            assert row["voided"] == 1, f"seq {row['seq']} must be superseded"
            assert row["void_reason"] == "superseded", row
            assert row["voided_by_turn_id"] == regen_id, row
    notation = q1(env, "SELECT voided, void_reason FROM tm_notation WHERE course_id = ?", (cid,))
    assert notation is not None and notation["voided"] == 1 and notation["void_reason"] == "superseded", notation
    assert _misconception_row(env, mid)["needs_recompute"] == 1, "misconception citing a voided event (O1(iii))"


async def test_view_excludes_superseded_rows_even_if_the_cascade_was_lost(course_env: CourseEnv, monkeypatch):
    env = course_env
    bound = await bound_turn(env)
    sid, tid, cid = bound["session_id"], bound["turn_id"], bound["course_id"]
    await run_tm_turn(monkeypatch, env, tid, _script(sid, tid, learning_line(sid, tid, cid, 0, "move_executed")))
    await _regenerate(env, sid)
    import sqlite3

    con = sqlite3.connect(env.db_path)
    try:  # simulate a commit failure that lost the cascade
        con.execute("UPDATE tm_events SET voided = 0, void_reason = '', voided_by_turn_id = '' WHERE turn_id = ?", (tid,))
        con.commit()
    finally:
        con.close()
    effective = q(env, "SELECT COUNT(*) AS n FROM tm_events_effective WHERE turn_id = ?", (tid,))[0]["n"]
    assert effective == 0, "the derived view must exclude superseded rows"


async def test_regeneration_leaves_answered_card_and_projection_byte_identical(course_env: CourseEnv, monkeypatch):
    env = course_env
    bound = await bound_turn(env)
    sid, tid, cid, pid = bound["session_id"], bound["turn_id"], bound["course_id"], bound["path_id"]
    await run_tm_turn(monkeypatch, env, tid, _script(sid, tid, learning_line(sid, tid, cid, 0, "move_executed")))
    record_answered_card(env, pid, "q-1", KP, is_correct=True)  # B8
    import sqlite3

    con = sqlite3.connect(env.db_path)
    try:
        con.execute(
            "INSERT INTO tm_events (event_id, schema, producer, user_id, workspace_id, course_id, path_id, binding_id, "
            "session_id, turn_id, seq, event_type, payload_json, voided, supersede_keep, created_at, ingested_at) "
            "VALUES ('fx-graded', 'tm.learning_event.v3', 'dt', 'student-1', '', ?, ?, '', ?, ?, 90, 'attempt_graded', '{}', 0, 1, 1.0, 1.0)",
            (cid, pid, sid, tid),
        )
        con.execute(
            "INSERT INTO tm_events (event_id, schema, producer, user_id, workspace_id, course_id, path_id, binding_id, "
            "session_id, turn_id, seq, event_type, payload_json, voided, supersede_keep, created_at, ingested_at) "
            "VALUES ('fx-unanswered', 'tm.learning_event.v3', 'dt', 'student-1', '', ?, ?, '', ?, ?, 91, 'practice_requested', '{}', 0, 0, 1.0, 1.0)",
            (cid, pid, sid, tid),
        )
        con.commit()
    finally:
        con.close()
    before = projection_sha256(env, pid)
    state = json.loads(q1(env, "SELECT state_json FROM mastery_paths WHERE path_id = ?", (pid,))["state_json"])
    assert state.get("quiz_attempts"), "the projection must contain the answered card (non-vacuous)"
    assert set(PROJECTION_FIELDS) <= set(state), "projection fields must exist in state_json (B7)"

    await _regenerate(env, sid)

    assert projection_sha256(env, pid) == before, "mastery projection must be byte-identical"
    graded = q1(env, "SELECT voided FROM tm_events WHERE event_id = 'fx-graded'")
    assert graded is not None and graded["voided"] == 0, "answered card's attempt_graded stays"
    unanswered = q1(env, "SELECT voided, void_reason FROM tm_events WHERE event_id = 'fx-unanswered'")
    assert unanswered is not None and unanswered["voided"] == 1, "unanswered card does not count"


async def test_wrong_reply_regenerate_and_understood_leave_mastery_and_misconceptions_unchanged(
    course_env: CourseEnv, monkeypatch
):
    env = course_env
    bound = await bound_turn(env)
    sid, tid, cid, pid = bound["session_id"], bound["turn_id"], bound["course_id"], bound["path_id"]

    # 1. baseline: a card answered, the first turn ingested
    record_answered_card(env, pid, "q-1", KP, is_correct=True)
    p0 = projection_sha256(env, pid)
    await run_tm_turn(
        monkeypatch,
        env,
        tid,
        _script(sid, tid, learning_line(sid, tid, cid, 0, "move_executed"), content=f"错误回复 {CANARY}"),
    )
    anchor = _rows(env, tid)[0]
    mid = insert_fixture_misconception(env, cid, pid, KP, _l1_code(env), str(anchor["id"]))
    m0 = _misconception_row(env, mid)

    # 2. regenerate the wrong reply
    regen_id = await _regenerate(env, sid)
    assert projection_sha256(env, pid) == p0, "regenerate must not move the projection (G9 assertion 1)"
    m1 = _misconception_row(env, mid)
    assert (m1["status"], m1["evidence_count"]) == (m0["status"], m0["evidence_count"]), "status unchanged (G9)"
    assert all(r["voided"] == 1 for r in _rows(env, tid)), "superseded events are marked (G9)"

    # 3. the learner says 懂了 on the regenerated reply
    understood = await env.turns.send(sid, "懂了")
    await run_tm_turn(
        monkeypatch,
        env,
        understood.turn_id,
        _script(
            sid,
            understood.turn_id,
            learning_line(sid, understood.turn_id, cid, 0, "move_executed", payload={"kind": "worked_example"}),
            content="好的。",
        ),
    )
    assert projection_sha256(env, pid) == p0, "懂了 must not change the projection (G9 assertion 1)"
    m2 = _misconception_row(env, mid)
    assert (m2["status"], m2["evidence_count"]) == (m0["status"], m0["evidence_count"]), "懂了 must not change status"
    graded = q(
        env,
        "SELECT id FROM tm_events WHERE turn_id = ? AND event_type = 'attempt_graded'",
        (understood.turn_id,),
    )
    assert graded == [], "懂了 must not produce attempt_graded (G9)"
    evidence = q(
        env,
        "SELECT COUNT(*) AS n FROM tm_misconception_evidence e JOIN tm_events ev ON ev.id = CAST(e.event_id AS INTEGER) "
        "WHERE ev.turn_id = ?",
        (understood.turn_id,),
    )
    assert evidence[0]["n"] == 0, "懂了 must not add misconception evidence (G9)"
    assert regen_id != understood.turn_id


async def test_teaching_trajectory_holds_no_assistant_text(course_env: CourseEnv, monkeypatch):
    env = course_env
    bound = await bound_turn(env)
    sid, tid, cid = bound["session_id"], bound["turn_id"], bound["course_id"]
    await run_tm_turn(
        monkeypatch,
        env,
        tid,
        _script(sid, tid, learning_line(sid, tid, cid, 0, "move_executed", payload={"reply": CANARY}), content=CANARY),
    )
    await _regenerate(env, sid)
    trajectory = q(env, "SELECT payload_json FROM tm_events_effective WHERE session_id = ?", (sid,))
    assert not any(CANARY in (r["payload_json"] or "") for r in trajectory), "trajectory holds learner utterances only (G9 content rule)"


async def test_editing_an_earlier_message_voids_the_abandoned_branch_only(course_env: CourseEnv, monkeypatch):
    env = course_env
    bound = await bound_turn(env)
    sid, cid = bound["session_id"], bound["course_id"]
    first = bound["turn_id"]
    await run_tm_turn(monkeypatch, env, first, _script(sid, first, learning_line(sid, first, cid, 0, "move_executed")))
    second = await env.turns.send(sid, "第二问")
    await run_tm_turn(monkeypatch, env, second.turn_id, _script(sid, second.turn_id, learning_line(sid, second.turn_id, cid, 0, "move_executed")))
    parent = (env.turn_record(first) or {}).get("message_id", "")
    assert parent, "the first turn must have its message id after done"

    replaced = next(
        m for m in await env.turns.store.get_messages(sid) if str(m["parent_message_id"]) == str(parent)
    )
    third = await env.turns.send(sid, "改成第三问", edited_message_id=replaced["id"])  # B9
    await run_tm_turn(monkeypatch, env, third.turn_id, _script(sid, third.turn_id, learning_line(sid, third.turn_id, cid, 0, "move_executed")))

    assert [r["voided"] for r in _rows(env, first)] == [0], "the kept branch is unaffected"
    abandoned = _rows(env, second.turn_id)
    assert abandoned and all(r["voided"] == 1 and r["void_reason"] == "superseded" for r in abandoned), abandoned
    assert all(r["voided_by_turn_id"] == third.turn_id for r in abandoned), "voided_by is the first turn of the new branch"
    assert [r["voided"] for r in _rows(env, third.turn_id)] == [0], "the new branch's events are valid"


async def test_failed_turn_commits_no_ai_events_and_dt_rows_survive(course_env: CourseEnv, monkeypatch):
    env = course_env
    bound = await bound_turn(env)
    sid, tid, cid, pid = bound["session_id"], bound["turn_id"], bound["course_id"], bound["path_id"]
    import sqlite3

    con = sqlite3.connect(env.db_path)
    try:
        con.execute(
            "INSERT INTO tm_events (event_id, schema, producer, user_id, workspace_id, course_id, path_id, binding_id, "
            "session_id, turn_id, seq, event_type, payload_json, voided, supersede_keep, created_at, ingested_at) "
            "VALUES ('fx-dt-on-failed', 'tm.learning_event.v3', 'dt', 'student-1', '', ?, ?, '', ?, ?, 80, 'attempt_graded', '{}', 0, 1, 1.0, 1.0)",
            (cid, pid, sid, tid),
        )
        con.commit()
    finally:
        con.close()
    outcome = await run_tm_turn(
        monkeypatch,
        env,
        tid,
        [
            status_line(),
            learning_line(sid, tid, cid, 0, "move_executed"),
            {"type": "error", "data": {"message": "upstream failure", "code": "upstream_error"}},
        ],
    )
    assert [r for r in _rows(env, tid) if r["producer"] == "tm"] == [], "AI events of a failed turn are not committed"
    turn = env.turn_record(tid) or {}
    assert turn.get("ingest_status") == "none", turn
    assert "turn_failed" in (turn.get("ingest_error") or ""), turn
    dt_row = q1(env, "SELECT voided FROM tm_events WHERE event_id = 'fx-dt-on-failed'")
    assert dt_row is not None and dt_row["voided"] == 0, "DT-produced rows are not affected by L3"
    assert outcome.tm.bodies, "the stream was requested"


async def test_a_regenerated_turn_passed_to_academic_affairs_still_voids_the_old_records(
    course_env: CourseEnv, monkeypatch
):
    """Such a turn brings no learning events, but it replaces the explanation all the same."""
    import sqlite3

    env = course_env
    bound = await bound_turn(env)
    sid, tid, cid = bound["session_id"], bound["turn_id"], bound["course_id"]
    first = await run_tm_turn(
        monkeypatch, env, tid, _script(sid, tid, learning_line(sid, tid, cid, 0, "move_executed"))
    )
    assert first.error is None, first.error
    regen_id = await _regenerate(env, sid)
    # The cascade at the start of the turn can be lost; the flush at its end repeats it.
    con = sqlite3.connect(env.db_path)
    try:
        con.execute("UPDATE tm_events SET voided = 0, void_reason = '' WHERE turn_id = ?", (tid,))
        con.commit()
    finally:
        con.close()

    monkeypatch.setenv("TM_SERVICE_ACCEPT_HANDOFF", "true")
    handoff = {"type": "handoff", "data": {"request": "导出刚才的笔记"}}
    outcome = await run_tm_turn(monkeypatch, env, regen_id, [handoff, done_line(sid, regen_id)])

    assert outcome.error is None, outcome.error
    assert [row["voided"] for row in _rows(env, tid)] == [1]
    assert _rows(env, regen_id) == []
