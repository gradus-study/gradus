"""Learning data across re-filing, archiving, deletion and concurrent turns.

Interface assumptions beyond harness.py B9, B13, B14:
  L1  Resolve and correct use the course REST routes: PUT /api/courses/sessions/{sid} with mode resolve or correct.
  L2  Archive uses PATCH /api/courses/{cid} with {revision, status: "archived"}, then back to "active".
  L3  Deleting a conversation removes its learning evidence while preserving mastery levels.
  L4  The concurrency test starts two turns without draining them. The fake orchestrator blocks on env.turns.gate.
      A turn in a second conversation of the same course must start (no mastery_path_busy). A second turn in the
      same conversation must be refused.
  L5  Lost-update check: two threads record card answers on the same path. Each call either succeeds or raises.
      The state must hold exactly the answers that succeeded.
"""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

import asyncio
import json
import threading

import pytest

from deeptutor.access.account import get_current_user
from deeptutor.services.session.protocol import ActiveTurnConflict
from deeptutor.services.workspace.context import current_workspace_id
from tests.acceptance.course_identity.harness import CourseEnv
from tests.acceptance.learning_data.harness import (
    bound_turn,
    content_line,
    done_line,
    eventually_true,
    insert_fixture_misconception,
    l1_code,
    learning_line,
    q,
    q1,
    record_answered_card,
    run_tm_turn,
    status_line,
)

pytestmark = pytest.mark.asyncio

LEARNER = "线性代数的特征值"


def _script(sid: str, tid: str, *lines: dict) -> list[dict]:
    return [status_line(), content_line("好的。"), *lines, done_line(sid, tid)]


def _count(env: CourseEnv, table: str, where: str, params: tuple) -> int:
    return q(env, f"SELECT COUNT(*) AS n FROM {table} WHERE {where}", params)[0]["n"]


@pytest.mark.parametrize("unbound_event", ["legacy_move", "null_focus"])
async def test_unbound_events_are_keyed_by_binding_then_backfilled_on_resolve(
    course_env: CourseEnv, monkeypatch, unbound_event
):
    env = course_env
    env.jev.probs = {}  # no match: the first turn stays pending
    first = await env.turns.send(None, LEARNER)
    sid, tid = first.session_id, first.turn_id
    binding = await env.binding(sid)
    assert binding is not None and binding["state"] == "pending", binding
    bid = binding["binding_id"]
    event = (
        learning_line(sid, tid, "", 0, "move_executed")
        if unbound_event == "legacy_move"
        else learning_line(
            sid,
            tid,
            None,
            0,
            "turn_focus",
            kp_id=None,
            payload={"points": [], "navigation": "none"},
        )
    )
    await run_tm_turn(
        monkeypatch,
        env,
        tid,
        _script(sid, tid, event),
    )
    rows = q(env, "SELECT course_id, binding_id FROM tm_events WHERE turn_id = ?", (tid,))
    assert rows and rows[0]["course_id"] == "", "unbound events carry course_id '' (G8)"
    assert rows[0]["binding_id"] == bid, "binding_id is always set"

    created = await env.create_course("线性代数", "math")
    response = await env.api.put(
        f"/api/courses/sessions/{sid}", json={"course_id": created["course_id"], "mode": "resolve"}
    )
    assert response.status_code == 200, response.text
    after = q(env, "SELECT course_id FROM tm_events WHERE turn_id = ?", (tid,))
    assert after and after[0]["course_id"] == created["course_id"], (
        "resolve backfills the binding's rows"
    )


async def test_correct_rekeys_by_binding_and_moves_no_mastery_evidence(
    course_env: CourseEnv, monkeypatch
):
    env = course_env
    bound = await bound_turn(env, LEARNER)
    sid, tid, cid, pid = bound["session_id"], bound["turn_id"], bound["course_id"], bound["path_id"]
    await run_tm_turn(
        monkeypatch, env, tid, _script(sid, tid, learning_line(sid, tid, cid, 0, "move_executed"))
    )
    record_answered_card(env, pid, "q-1", "kp-eigen", is_correct=True)
    evidence_before = _count(env, "mastery_learning_evidence", "path_id = ?", (pid,))

    other = await env.create_course("线性代数进阶", "math")
    response = await env.api.put(
        f"/api/courses/sessions/{sid}", json={"course_id": other["course_id"], "mode": "correct"}
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body.get("mastery_rows_left_on_previous_path") is not None, body
    rekeyed = q(env, "SELECT course_id FROM tm_events WHERE turn_id = ?", (tid,))
    assert rekeyed and rekeyed[0]["course_id"] == other["course_id"], (
        "correct re-keys tm_events (G8, L5)"
    )
    assert _count(env, "mastery_learning_evidence", "path_id = ?", (pid,)) == evidence_before, (
        "evidence does not move"
    )


async def test_misconception_follows_the_binding_on_correct_without_recompute(
    course_env: CourseEnv, monkeypatch
):
    env = course_env
    bound = await bound_turn(env, LEARNER)
    sid, tid, cid, pid = bound["session_id"], bound["turn_id"], bound["course_id"], bound["path_id"]
    await run_tm_turn(
        monkeypatch, env, tid, _script(sid, tid, learning_line(sid, tid, cid, 0, "move_executed"))
    )
    anchor = q1(env, "SELECT id FROM tm_events WHERE turn_id = ? ORDER BY seq LIMIT 1", (tid,))
    assert anchor is not None
    mid = insert_fixture_misconception(env, cid, pid, "kp-eigen", l1_code(env), str(anchor["id"]))
    before = q1(env, "SELECT status, evidence_count FROM tm_misconceptions WHERE id = ?", (mid,))

    other = await env.create_course("线性代数进阶", "math")
    response = await env.api.put(
        f"/api/courses/sessions/{sid}", json={"course_id": other["course_id"], "mode": "correct"}
    )
    assert response.status_code == 200, response.text
    row = q1(
        env, "SELECT course_id, status, evidence_count FROM tm_misconceptions WHERE id = ?", (mid,)
    )
    assert row is not None and row["course_id"] == other["course_id"], (
        "misconception re-keyed to the new course"
    )
    assert (row["status"], row["evidence_count"]) == (before["status"], before["evidence_count"]), (
        "no recompute"
    )


async def test_archived_course_rows_are_unchanged_and_ingest_continues(
    course_env: CourseEnv, monkeypatch
):
    env = course_env
    bound = await bound_turn(env, LEARNER)
    sid, tid, cid = bound["session_id"], bound["turn_id"], bound["course_id"]
    await run_tm_turn(
        monkeypatch, env, tid, _script(sid, tid, learning_line(sid, tid, cid, 0, "move_executed"))
    )
    snapshot = q(env, "SELECT * FROM tm_events WHERE course_id = ? ORDER BY id", (cid,))
    course = q1(env, "SELECT revision FROM tm_courses WHERE course_id = ?", (cid,))
    assert course is not None

    response = await env.api.patch(
        f"/api/courses/{cid}", json={"revision": course["revision"], "status": "archived"}
    )
    assert response.status_code == 200, response.text
    assert q(env, "SELECT * FROM tm_events WHERE course_id = ? ORDER BY id", (cid,)) == snapshot, (
        "archive changes no tm_* row"
    )

    # The still-bound conversation keeps writing
    second = await env.turns.send(sid, "再讲一下特征多项式")
    await run_tm_turn(
        monkeypatch,
        env,
        second.turn_id,
        _script(sid, second.turn_id, learning_line(sid, second.turn_id, cid, 0, "move_executed")),
    )
    assert _count(env, "tm_events", "turn_id = ?", (second.turn_id,)) == 1, (
        "ingest continues for an archived course"
    )

    now = q1(env, "SELECT revision FROM tm_courses WHERE course_id = ?", (cid,))
    restored = await env.api.patch(
        f"/api/courses/{cid}", json={"revision": now["revision"], "status": "active"}
    )
    assert restored.status_code == 200, restored.text
    assert q(
        env, "SELECT * FROM tm_events WHERE course_id = ? AND turn_id = ? ORDER BY id", (cid, tid)
    ) == [row for row in snapshot if row["turn_id"] == tid], "restore gives the same data (G10)"


async def test_deleting_a_conversation_removes_learning_evidence_but_keeps_mastery(
    course_env: CourseEnv, monkeypatch
):
    env = course_env
    bound = await bound_turn(env, LEARNER)
    sid, tid, cid, pid = bound["session_id"], bound["turn_id"], bound["course_id"], bound["path_id"]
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
        ),
    )
    anchor = q1(env, "SELECT id FROM tm_events WHERE turn_id = ? ORDER BY seq LIMIT 1", (tid,))
    assert anchor is not None
    mid = insert_fixture_misconception(env, cid, pid, "kp-eigen", l1_code(env), str(anchor["id"]))
    record_answered_card(env, pid, "q-1", "kp-eigen", is_correct=False)
    mastery_before = json.loads(
        q1(env, "SELECT state_json FROM mastery_paths WHERE path_id = ?", (pid,))["state_json"]
    )["mastery_levels"]

    from deeptutor.learning.storage import LearningStore

    LearningStore().detach_session(
        user_id=get_current_user().id, workspace_id=current_workspace_id(), session_id=sid
    )

    assert _count(env, "tm_session_courses", "session_id = ?", (sid,)) == 0, "bindings deleted"
    assert _count(env, "tm_turn_records", "session_id = ?", (sid,)) == 0, "turn records deleted"
    assert _count(env, "tm_deleted_sessions", "session_id = ?", (sid,)) == 1, "tombstone written"
    assert _count(env, "tm_events", "session_id = ?", (sid,)) == 1, "teaching event structure kept"
    assert _count(env, "mastery_events", "session_id = ?", (sid,)) == 0, (
        "no mastery event rows were created"
    )
    assert _count(env, "mastery_learning_evidence", "session_id = ?", (sid,)) == 0, (
        "mastery evidence removed"
    )
    assert _count(env, "point_learning_records", "session_id = ?", (sid,)) == 0, (
        "no point record rows were created"
    )
    assert _count(env, "tm_misconception_evidence", "event_id = ?", (str(anchor["id"]),)) == 0
    assert q1(env, "SELECT id FROM tm_misconceptions WHERE id = ?", (mid,)) is None
    mastery_after = json.loads(
        q1(env, "SELECT state_json FROM mastery_paths WHERE path_id = ?", (pid,))["state_json"]
    )["mastery_levels"]
    assert mastery_after == mastery_before, "deleting a conversation does not roll back mastery"


async def test_two_conversations_of_one_course_run_concurrently(course_env: CourseEnv):
    env = course_env
    created = await env.create_course("线性代数", "math")
    env.jev.probs = {"线性代数": 0.95}
    first = await env.turns.send(None, LEARNER)
    env.jev.probs = {"线性代数": 0.95}
    second = await env.turns.send(None, LEARNER)
    assert first.session_id != second.session_id
    env.turns.gate = asyncio.Event()
    try:
        _s1, t1 = await env.turns.start(first.session_id, "问题 A")
        error: Exception | None = None
        try:
            _s2, t2 = await env.turns.start(second.session_id, "问题 B")
        except Exception as exc:  # the old behaviour: mastery_path_busy
            error = exc
        assert error is None, f"a second conversation of the same course must start: {error!r}"
        assert await eventually_true(lambda: env.turns.entered >= 2), (
            "both turns must reach the orchestrator"
        )
        with pytest.raises(ActiveTurnConflict, match="already has an active turn"):
            await env.turns.start(first.session_id, "同一对话的第二个并发轮次")  # Still refused
    finally:
        env.turns.gate.set()
    assert created["course_id"]


async def test_concurrent_card_answers_on_one_path_do_not_lose_updates(course_env: CourseEnv):
    env = course_env
    bound = await bound_turn(env, LEARNER)
    pid = bound["path_id"]
    results: dict[str, bool] = {}
    lock = threading.Lock()

    def worker(question_id: str) -> None:
        try:
            record_answered_card(env, pid, question_id, "kp-eigen", is_correct=True)
            ok = True
        except Exception:
            ok = False
        with lock:
            results[question_id] = ok

    threads = [threading.Thread(target=worker, args=(f"q-{i}",)) for i in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=30)
    state = json.loads(
        q1(env, "SELECT state_json FROM mastery_paths WHERE path_id = ?", (pid,))["state_json"]
    )
    stored = {a.get("question_id") for a in state.get("quiz_attempts", [])}
    succeeded = {qid for qid, ok in results.items() if ok}
    assert succeeded <= stored, f"a successful answer was lost: {succeeded - stored}"
    assert len(results) == 4, results
