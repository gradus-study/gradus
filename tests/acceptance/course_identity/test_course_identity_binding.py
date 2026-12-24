"""Resolve, correct, switch and decline; turn_running returns 409.

Interface assumptions beyond harness.py A1-A12:
  B1  PUT /api/courses/sessions/{sid} with mode resolve | correct | switch returns 200 with binding,
      backfilled_rows (int) and mastery_rows_left_on_previous_path (int). POST .../decline returns 200 with binding.
  B2  resolve on a pending binding backfills exactly the turn records of that binding whose course_id is ''.
     Other bindings' rows are untouched.
  B3  correct re-keys the same binding (same binding_id) and every tm_turn_records row of that binding.
      Evidence does not move. The count is reported as mastery_rows_left_on_previous_path.
  B4  switch ends the old binding (ended_at set, state 'ended'). A new binding (source user_switch, confirmed 1)
      applies from the next turn. Earlier turn records keep the old course.
  B5  A declined binding raises no proposal and makes no JEV call on later turns. A later resolve backfills
      the declined turns' blank rows.
  B6  A mutation while a turn is running (executing in the orchestrator) returns 409 turn_running and changes
      nothing. The gate holds the turn inside the fake orchestrator.
"""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

import asyncio

import pytest

from tests.acceptance.course_identity.harness import (
    CourseEnv,
    error_code,
    eventually,
    one,
    proposals_of,
)

pytestmark = pytest.mark.asyncio


async def _pending_session(env: CourseEnv):
    """Two candidates at p = 0.6 and 0.5 leave the first turn pending (no auto attach)."""
    env.jev.probs = {"线性代数": 0.6, "概率论": 0.5}
    first = await env.turns.send(None, "线性代数和概率论有什么关系")
    return first


async def test_resolve_backfills_only_this_binding(course_env: CourseEnv):
    env = course_env
    linalg = await env.create_course("线性代数", "math")
    prob = await env.create_course("概率论", "math")

    first = await _pending_session(env)
    sid = first.session_id
    proposal_id = proposals_of(first.events)[0]["proposal_id"]

    jev_before_second = len(env.jev.bodies)
    second = await env.turns.send(sid, "继续讲讲")
    assert len(env.jev.bodies) == jev_before_second, "a pending conversation must not re-run JEV"
    # A later turn has an academic record only once it ingests a learning event.
    assert env.turn_record(second.turn_id) is None

    other = await _pending_session(env)  # another conversation, still pending
    other_turn = other.turn_id

    response = await env.api.put(
        f"/api/courses/sessions/{sid}",
        json={"course_id": linalg["course_id"], "mode": "resolve", "proposal_id": proposal_id},
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["backfilled_rows"] == 1, body
    assert isinstance(body["mastery_rows_left_on_previous_path"], int)
    assert body["binding"]["state"] == "bound"
    assert body["binding"]["confirmed"] in (True, 1)
    assert body["binding"]["source"] == "user_pick"

    record = env.turn_record(first.turn_id)
    assert record["course_id"] == linalg["course_id"], "every blank row of the binding must be backfilled"
    assert record["path_id"] == linalg["path_id"]

    untouched = env.turn_record(other_turn)
    assert untouched["course_id"] == "", "rows of another binding must not change"
    assert untouched["path_id"] == ""

    view = await env.session_view(sid)
    accepted = [p for p in view["proposals"] if p.get("proposal_id") == proposal_id]
    assert accepted and accepted[0]["status"] == "accepted", view["proposals"]
    assert prob["course_id"] != linalg["course_id"]


async def test_correct_rekeys_the_binding_and_keeps_its_binding_id(course_env: CourseEnv):
    env = course_env
    linalg = await env.create_course("线性代数", "math")
    prob = await env.create_course("概率论", "math")
    env.jev.probs = {"线性代数": 0.95, "概率论": 0.02}
    turn = await env.turns.send(None, "线性代数的特征值")
    before = await env.binding(turn.session_id)
    assert before["course_id"] == linalg["course_id"]

    response = await env.api.put(
        f"/api/courses/sessions/{turn.session_id}",
        json={"course_id": prob["course_id"], "mode": "correct"},
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["binding"]["binding_id"] == before["binding_id"]
    assert body["binding"]["course_id"] == prob["course_id"]
    assert body["binding"]["confirmed"] in (True, 1)
    assert isinstance(body["mastery_rows_left_on_previous_path"], int)

    record = env.turn_record(turn.turn_id)
    assert record["course_id"] == prob["course_id"]
    assert record["path_id"] == prob["path_id"], "a correction re-binds the path and lease"


async def test_switch_ends_the_old_binding_and_applies_next_turn(course_env: CourseEnv):
    env = course_env
    linalg = await env.create_course("线性代数", "math")
    other = await env.create_course("数据结构", "cs")
    env.jev.probs = {"线性代数": 0.95}
    first = await env.turns.send(None, "线性代数的特征值")
    old = await env.binding(first.session_id)

    response = await env.api.put(
        f"/api/courses/sessions/{first.session_id}",
        json={"course_id": other["course_id"], "mode": "switch"},
    )
    assert response.status_code == 200, response.text
    new = response.json()["binding"]
    assert new["binding_id"] != old["binding_id"]
    assert new["source"] == "user_switch"
    assert new["confirmed"] in (True, 1)
    assert new["course_id"] == other["course_id"]

    ended = one(env.db_path, "SELECT state, ended_at FROM tm_session_courses WHERE binding_id = ?", (old["binding_id"],))
    assert ended is not None and ended["state"] == "ended" and ended["ended_at"] is not None

    assert env.turn_record(first.turn_id)["course_id"] == linalg["course_id"], "history keeps the old course"

    env.jev.probs = {"数据结构": 0.95}
    second = await env.turns.send(first.session_id, "数据结构里的树")
    assert second.course["course_id"] == other["course_id"]
    assert second.course["binding_id"] == new["binding_id"]


async def test_decline_silences_later_turns_and_resolve_backfills_later(course_env: CourseEnv):
    env = course_env
    linalg = await env.create_course("线性代数", "math")
    await env.create_course("概率论", "math")
    first = await _pending_session(env)
    sid = first.session_id
    proposal_id = proposals_of(first.events)[0]["proposal_id"]

    response = await env.api.post(f"/api/courses/sessions/{sid}/decline", json={"proposal_id": proposal_id})
    assert response.status_code == 200, response.text
    assert response.json()["binding"]["state"] == "declined"

    jev_before = len(env.jev.bodies)
    env.jev.probs = {"线性代数": 0.99}
    second = await env.turns.send(sid, "线性代数的特征值")
    assert proposals_of(second.events) == [], "a declined conversation is not prompted again"
    assert len(env.jev.bodies) == jev_before, "a declined conversation makes no JEV call"

    response = await env.api.put(
        f"/api/courses/sessions/{sid}", json={"course_id": linalg["course_id"], "mode": "resolve"}
    )
    assert response.status_code == 200, response.text
    # Only the first turn has a record (no learning event was ingested later).
    assert response.json()["backfilled_rows"] == 1, "the declined first turn is blank and must be backfilled"
    assert env.turn_record(first.turn_id)["course_id"] == linalg["course_id"]
    assert env.turn_record(second.turn_id) is None


async def test_mutations_during_a_running_turn_return_409(course_env: CourseEnv):
    env = course_env
    linalg = await env.create_course("线性代数", "math")
    prob = await env.create_course("概率论", "math")

    # A bound conversation.
    env.jev.probs = {"线性代数": 0.95, "概率论": 0.02}
    bound_turn = await env.turns.send(None, "线性代数的特征值")
    bound_sid = bound_turn.session_id

    # A pending conversation.
    env.jev.probs = {"线性代数": 0.6, "概率论": 0.5}
    pending_turn = await env.turns.send(None, "线性代数和概率论")
    pending_sid = pending_turn.session_id
    pending_proposal = proposals_of(pending_turn.events)[0]["proposal_id"]

    env.turns.gate = asyncio.Event()
    entered_before = env.turns.entered
    running_bound_sid, running_bound_turn = await env.turns.start(bound_sid, "再问一次线性代数")
    running_pending_sid, running_pending_turn = await env.turns.start(pending_sid, "再问一次")

    assert await eventually(lambda: env.turns.entered >= entered_before + 2, timeout=3.0), (
        "both turns must reach the orchestrator before the mutations are tried"
    )

    try:
        for method, path, payload in [
            ("PUT", f"/api/courses/sessions/{bound_sid}", {"course_id": prob["course_id"], "mode": "correct"}),
            ("PUT", f"/api/courses/sessions/{bound_sid}", {"course_id": prob["course_id"], "mode": "switch"}),
            (
                "PUT",
                f"/api/courses/sessions/{pending_sid}",
                {"course_id": linalg["course_id"], "mode": "resolve", "proposal_id": pending_proposal},
            ),
            ("POST", f"/api/courses/sessions/{pending_sid}/decline", {"proposal_id": pending_proposal}),
        ]:
            response = await env.api.request(method, path, json=payload)
            assert response.status_code == 409, (path, payload, response.text)
            assert error_code(response) == "turn_running", response.text
    finally:
        env.turns.gate.set()
        await env.turns.drain(running_bound_turn)
        await env.turns.drain(running_pending_turn)
        env.turns.gate = None

    assert env.binding_rows(bound_sid)[-1]["course_id"] == linalg["course_id"], "the bound conversation is unchanged"
    assert env.binding_rows(pending_sid)[-1]["state"] == "pending", "the pending conversation is unchanged"
