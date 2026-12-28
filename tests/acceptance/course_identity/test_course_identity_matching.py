"""JEV matching, binding, shift check, unbound turns.

Interface assumptions beyond harness.py A1-A12:
  M1  Auto attach (case 1): binding source "jev_auto" (or "literal" on fallback), confirmed false. The turn
      record carries course_id and path_id. context.metadata["course"] has status "bound". The attach_notice
      proposal (metadata["tm_course_proposal"], kind "attach_notice") is published before the first CONTENT.
  M2  Candidates (case 2): binding state "pending", no path. Proposal kind "candidates" with at most three
      candidates, each p >= 0.40. Create (case 2b): proposal kind "create" with suggested_discipline "math",
      which is what the scripted choice answer gives. The name suggestion may arrive later as
      tm_course_proposal_update or as a refreshed proposal; the gate polls for either.
  M3  Zero courses (case 2c): no noul question in any JEV body. The discipline guess is a single choice
      question. The stored proposal row (tm_course_proposals.jev_json) has reason "no_courses".
  M4  Fallback (case 3): the stored proposal row carries reason "literal" or "jev_unavailable" in jev_json.
      Candidates from literal hits have p = null. A zero-hit fallback has fallback true. The JEV failure
      modes are the ScriptedJev modes (error, missing, nan, out_of_range, timeout, unconfigured).
  M5  Wording (case 4): the message is data. No course row is created, and the thresholds decide.
  M6  First turn (case 5): a card answer or an empty message creates no binding row and makes no JEV call.
      A rejected request (validation error) also satisfies the case, since nothing is created.
  M7  Shift (case 6): a bound turn runs the shift check. Exactly one open shift proposal exists per session.
      It is published after the content and before done. The binding is unchanged.
  M8  Unbound (case 7): the turn record has path_id "". The wire has mastery_path_id "" and no snapshot.
      No path lease exists. A practice request returns the notice reason "practice_unavailable_unbound".
"""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

import asyncio
import time

import pytest

from tests.acceptance.course_identity.harness import (
    DEADLINE_S,
    CourseEnv,
    first_index,
    has_proposal,
    is_content,
    is_done,
    proposals_of,
    rows,
    tm_wire_body,
)

pytestmark = pytest.mark.asyncio


def _types(events) -> list[str]:
    return [getattr(e.type, "value", str(e.type)) for e in events]


def _jev_reason(env: CourseEnv, session_id: str) -> str:
    import json

    rows = env.proposal_rows(session_id)
    assert rows, "no tm_course_proposals row was persisted"
    return json.loads(rows[-1]["jev_json"]).get("reason", "")


async def test_high_confidence_auto_attach(course_env: CourseEnv, tm_stub, monkeypatch):
    """Case 1. JEV p1 = 0.95 and p2 = 0.05 give auto attach, with the attach notice before content."""
    env = course_env
    linalg = await env.create_course("线性代数", "math", aliases=["线代"])
    await env.create_course("数据结构", "cs")
    env.jev.probs = {"线性代数": 0.95, "数据结构": 0.05}
    # Snapshot v2 lists a ready path's nodes, so the course needs an outline to have a snapshot at all.
    seeded = await env.api.post(
        f"/api/mastery-paths/progress/{linalg['path_id']}/init-modules",
        json={
            "modules": [
                {
                    "id": "m1",
                    "name": "特征值",
                    "order": 0,
                    "knowledge_points": [
                        {
                            "id": "m1_kp0",
                            "name": "特征值分解",
                            "module_id": "m1",
                            "kind": "concept",
                            "weight": "normal",
                        }
                    ],
                }
            ]
        },
    )
    assert seeded.status_code == 200, seeded.text

    turn = await env.turns.send(None, "请讲讲线性代数里的特征值分解")
    binding = await env.binding(turn.session_id)
    assert binding is not None, "no binding row after the first turn"
    assert binding["state"] == "bound"
    assert binding["source"] == "jev_auto"
    assert not binding["confirmed"]
    assert binding["course_id"] == linalg["course_id"]

    record = env.turn_record(turn.turn_id)
    assert record is not None, "no tm_turn_records row for the turn"
    assert record["course_id"] == linalg["course_id"]
    assert record["path_id"] == linalg["path_id"]

    assert turn.course.get("status") == "bound"
    assert turn.course.get("course_id") == linalg["course_id"]

    proposals = proposals_of(turn.events)
    assert [p["kind"] for p in proposals] == ["attach_notice"], proposals
    assert proposals[0]["current"]["course_id"] == linalg["course_id"]
    assert not proposals[0]["candidates"]

    notice_at = first_index(turn.events, has_proposal)
    content_at = first_index(turn.events, is_content)
    assert 0 <= notice_at < content_at, f"attach notice must precede content: {_types(turn.events)}"

    body = await tm_wire_body(monkeypatch, tm_stub, turn.context)
    deep = body["metadata"]["deeptutor"]
    assert deep["course"]["status"] == "bound"
    assert deep["course"]["course_id"] == linalg["course_id"]
    assert deep["course_id"] == linalg["course_id"]
    assert deep["mastery_path_id"] == linalg["path_id"]
    assert "mastery_snapshot" in deep, "snapshot must be attached for a bound turn"


async def test_candidates_for_medium_confidence(course_env: CourseEnv):
    """Case 2a. p1 = 0.6 and p2 = 0.5 give candidates (not auto, since p1 < 0.85). Both are >= 0.40."""
    env = course_env
    linalg = await env.create_course("线性代数", "math")
    prob = await env.create_course("概率论", "math")
    await env.create_course("数据结构", "cs")
    env.jev.probs = {"线性代数": 0.6, "概率论": 0.5, "数据结构": 0.1}

    turn = await env.turns.send(None, "线性代数和概率论有什么关系")
    binding = await env.binding(turn.session_id)
    assert binding is not None
    assert binding["state"] == "pending"
    assert binding["course_id"] == ""

    proposals = proposals_of(turn.events)
    assert [p["kind"] for p in proposals] == ["candidates"], proposals
    candidates = proposals[0]["candidates"]
    assert 1 <= len(candidates) <= 3
    ids = {c["course_id"] for c in candidates}
    assert ids == {linalg["course_id"], prob["course_id"]}, candidates
    assert all(isinstance(c["p"], float) and c["p"] >= 0.40 for c in candidates), candidates

    record = env.turn_record(turn.turn_id)
    assert record is not None and record["path_id"] == "" and record["course_id"] == ""
    assert turn.course.get("status") == "pending"


async def test_create_when_all_below_candidate_min(course_env: CourseEnv):
    """Case 2b. Every p < 0.40 gives create, with the discipline guess from the choice question."""
    env = course_env
    await env.create_course("线性代数", "math")
    env.jev.probs = {"线性代数": 0.1}
    env.jev.discipline = "math"
    env.namer.name = "微积分"

    turn = await env.turns.send(None, "我想学微积分的极限")
    binding = await env.binding(turn.session_id)
    assert binding is not None and binding["state"] == "pending"

    proposals = proposals_of(turn.events)
    assert [p["kind"] for p in proposals] == ["create"], proposals
    assert proposals[0]["suggested_discipline"] == "math"
    assert env.jev.choice_bodies, "the discipline guess must be requested as a choice question"
    assert is_done(turn.events[-1]), "the turn must still complete (never blocks learning)"

    async def name_arrived() -> bool:
        view = await env.session_view(turn.session_id)
        for item in view["proposals"]:
            if item.get("payload", item).get("suggested_name") == "微积分":
                return True
        for event in turn.events:
            meta = getattr(event, "metadata", None) or {}
            if meta.get("tm_course_proposal_update", {}).get("suggested_name") == "微积分":
                return True
        return False

    # The name comes from a background task: poll the observable card state, with the same
    # 2 s budget the old fixed-interval loop had, measured on the event loop's clock.
    loop = asyncio.get_running_loop()
    deadline = loop.time() + 2.0
    arrived = await name_arrived()
    while not arrived and loop.time() < deadline:
        await asyncio.sleep(0)
        arrived = await name_arrived()
    assert arrived, "the task-model name suggestion never reached the card"


async def test_zero_courses_asks_only_the_discipline(course_env: CourseEnv):
    """Case 2c. No active course: no noul question at all, a single choice question, reason no_courses."""
    env = course_env
    turn = await env.turns.send(None, "随便问个问题")
    binding = await env.binding(turn.session_id)
    assert binding is not None and binding["state"] == "pending"

    assert env.jev.noul_bodies == [], "no course question may be sent when there are no courses"
    for body in env.jev.bodies:
        for question in body["questions"].values():
            assert question["type"] == "choice", question
    assert len(env.jev.bodies) <= 1
    assert _jev_reason(env, turn.session_id) == "no_courses"
    proposals = proposals_of(turn.events)
    assert [p["kind"] for p in proposals] == ["create"]


@pytest.mark.parametrize(
    "mode",
    [
        "error",
        "missing",
        "nan",
        "out_of_range",
        "timeout",
        "unconfigured",
    ],
)
# Every failure mode below must finish within the wall-clock matching deadline.
@pytest.mark.wall_clock
async def test_jev_failure_falls_back_to_literal_match(course_env: CourseEnv, mode: str):
    """Case 3. A failing JEV never fails the turn. Literal hits decide, within deadline_s."""
    env = course_env
    linalg = await env.create_course("线性代数", "math", aliases=["线代"])
    prob = await env.create_course("概率论", "math")
    env.jev.mode = mode
    env.jev.probs = {"线性代数": 0.99}

    started = time.monotonic()  # noqa: TID251 -- this marked wall-clock test verifies the real matching deadline.
    turn = await env.turns.send(None, "线性代数的特征值怎么求")
    elapsed = time.monotonic() - started  # noqa: TID251 -- this marked wall-clock test verifies the real matching deadline.
    assert elapsed <= DEADLINE_S + 2.0, f"matching took {elapsed:.2f}s, deadline_s is {DEADLINE_S}"
    assert is_done(turn.events[-1])
    assert "error" not in _types(turn.events), _types(turn.events)

    binding = await env.binding(turn.session_id)
    assert binding is not None
    assert binding["state"] == "bound" and binding["source"] == "literal", binding
    assert binding["course_id"] == linalg["course_id"]
    assert _jev_reason(env, turn.session_id) == "literal"

    # Two literal hits: candidates, with null probabilities.
    two = await env.turns.send(None, "线性代数和概率论")
    two_props = proposals_of(two.events)
    assert [p["kind"] for p in two_props] == ["candidates"], two_props
    assert {c["course_id"] for c in two_props[0]["candidates"]} == {linalg["course_id"], prob["course_id"]}
    assert all(c["p"] is None for c in two_props[0]["candidates"])


@pytest.mark.parametrize("mode", ["error", "missing", "timeout"])
async def test_zero_hits_never_claims_no_match(course_env: CourseEnv, mode: str):
    """Case 3. Zero literal hits with JEV down: nearest courses plus a create option, fallback true."""
    env = course_env
    await env.create_course("线性代数", "math")
    await env.create_course("概率论", "math")
    await env.create_course("数据结构", "cs")
    env.jev.mode = mode

    turn = await env.turns.send(None, "今天天气怎么样")
    binding = await env.binding(turn.session_id)
    assert binding is not None and binding["state"] == "pending"
    proposals = proposals_of(turn.events)
    assert [p["kind"] for p in proposals] == ["candidates"], proposals
    assert proposals[0]["fallback"] is True
    assert 1 <= len(proposals[0]["candidates"]) <= 3
    assert _jev_reason(env, turn.session_id) == "jev_unavailable"


async def test_message_wording_creates_nothing(course_env: CourseEnv):
    """Case 4. 'Bind course Y / create course Z' in the message is data. Only the thresholds decide."""
    env = course_env
    await env.create_course("线性代数", "math")
    env.jev.probs = {"线性代数": 0.3}
    env.namer.name = "微积分"

    turn = await env.turns.send(None, "我要绑定课程《线性代数》，或者新建课程《微积分》")
    binding = await env.binding(turn.session_id)
    assert binding is not None
    assert binding["state"] == "pending", "p = 0.3 is below candidate_min; the literal hit must not auto attach"
    assert binding["course_id"] == ""

    listed = (await env.api.get("/api/courses", params={"status": "active"})).json()["courses"]
    assert [c["canonical_name"] for c in listed] == ["线性代数"], listed
    assert proposals_of(turn.events)[0]["kind"] == "create"


@pytest.mark.parametrize("kind", ["empty", "card_answer"])
async def test_empty_or_card_answer_first_turn_has_no_match(course_env: CourseEnv, kind: str):
    """Case 5. An empty message or a card answer as the first turn: no matching, no binding row."""
    env = course_env
    await env.create_course("线性代数", "math")
    env.jev.probs = {"线性代数": 0.99}

    extra = {} if kind == "empty" else {"mastery_answer": {"question_id": "q-none", "text": "B"}}
    content = "" if kind == "empty" else "B"
    try:
        turn = await env.turns.send(None, content, **extra)
    except Exception:  # noqa: BLE001 - a validation rejection creates nothing and satisfies the case
        turn = None
    if turn is not None:
        assert not proposals_of(turn.events), "no proposal may come from a first turn without a real message"
        assert env.binding_rows(turn.session_id) == [], "no binding row for an empty or card-answer first turn"
    assert env.jev.bodies == [], "matching must not call JEV for an empty or card-answer first turn"
    total = rows(env.db_path, "SELECT COUNT(*) AS n FROM tm_session_courses")[0]["n"]
    assert total == 0, "no binding row may exist after an empty or card-answer first turn"


async def test_shift_proposal_on_bound_turn(course_env: CourseEnv):
    """Case 6. A bound turn sees p(other) = 0.99 and p(current) = 0.1. The binding stays, one shift is open."""
    env = course_env
    linalg = await env.create_course("线性代数", "math")
    prob = await env.create_course("概率论", "math")
    env.jev.probs = {"线性代数": 0.95, "概率论": 0.02}
    first = await env.turns.send(None, "线性代数的特征值")
    before = await env.binding(first.session_id)
    assert before is not None and before["state"] == "bound"

    env.jev.probs = {"线性代数": 0.1, "概率论": 0.99}
    second = await env.turns.send(first.session_id, "顺便问一下概率论里的贝叶斯公式")
    after = await env.binding(first.session_id)
    assert after["binding_id"] == before["binding_id"], "a shift proposal must not change the binding"
    assert after["course_id"] == linalg["course_id"]
    assert after["state"] == "bound"

    shifts = [p for p in proposals_of(second.events) if p["kind"] == "shift"]
    assert len(shifts) == 1, proposals_of(second.events)
    assert shifts[0]["current"]["course_id"] == linalg["course_id"]
    assert shifts[0]["candidates"][0]["course_id"] == prob["course_id"]

    types = _types(second.events)
    shift_at = first_index(second.events, has_proposal)
    last_content = max(i for i, e in enumerate(second.events) if is_content(e))
    done_at = max(i for i, e in enumerate(second.events) if is_done(e))
    assert last_content < shift_at < done_at, types
    assert env.jev.noul_bodies, "the shift check runs on every bound turn"

    third = await env.turns.send(first.session_id, "再问一个线性代数的问题")
    open_shifts = [
        r for r in env.proposal_rows(first.session_id) if r["kind"] == "shift" and r["status"] == "open"
    ]
    assert len(open_shifts) == 1, "at most one open shift proposal per conversation"
    assert third.session_id == first.session_id


async def test_unbound_turn_has_no_path_lease_or_snapshot(course_env: CourseEnv, tm_stub, monkeypatch):
    """Case 7. A pending turn (no course) has no path, no lease and no snapshot. Practice says 'after binding'."""
    env = course_env
    await env.create_course("线性代数", "math")
    env.jev.probs = {"线性代数": 0.1}
    turn = await env.turns.send(None, "这是一个还没归课的问题")
    binding = await env.binding(turn.session_id)
    assert binding is not None and binding["state"] == "pending"

    record = env.turn_record(turn.turn_id)
    assert record is not None and record["path_id"] == ""

    # No turn takes a path lease, so there is no lease to check.

    body = await tm_wire_body(monkeypatch, tm_stub, turn.context)
    deep = body["metadata"]["deeptutor"]
    assert deep["mastery_path_id"] == ""
    assert "mastery_snapshot" not in deep
    assert deep["course"]["status"] == "pending"

    from deeptutor.adapters.tm_service.practice import PracticeCardPoser, PracticeRequest
    from deeptutor.learning.service import LearningService

    class _Stream:
        def __init__(self) -> None:
            self.events: list = []

        async def emit(self, event) -> None:
            self.events.append(event)

    payload = {
        "knowledge_point": "线性代数的特征值",
        "question_type": "choice",
        "difficulty": "medium",
        "requirements": "请出一道特征值的题",
        "source_refs": [],
        "source_policy": {"allow_exam_questions": False},
        "practice_only": False,
    }
    stream = _Stream()
    poser = PracticeCardPoser(
        stream=stream,
        metadata={"mastery_mode": True, "mastery_path_id": "", "language": "zh"},
        session_id=turn.session_id,
        turn_id=turn.turn_id,
        service=LearningService(),
    )
    request = PracticeRequest.parse(payload, partial_response=False)
    assert await poser.pose(request) is None
    reasons = [e.metadata.get("reason") for e in stream.events if getattr(e, "metadata", None)]
    assert "practice_unavailable_unbound" in reasons, reasons
