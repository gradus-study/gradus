# MIT-licensed project file (not derived from DeepTutor sources).
"""Points of a turn: what the service lets through in each direction, and when they are sent."""
import asyncio
import copy
import json

import pytest

from service.tm_service.schemas import TurnRequest
from service.tm_service.turn_points import TurnPointsRelay, readable_earlier_turns
from contracts_examples import TURN_POINTS
from test_turn_request_v6 import request_body
from tm.services import dialogue_turn, turn_points


def relayed(data):
    relay = TurnPointsRelay()
    relay.add({"type": "turn_points", "data": data})
    return [event.data for event in relay.flush()]


def changed(**fields):
    return {**copy.deepcopy(TURN_POINTS), **fields}


def item(**fields):
    return {"id": "1", "say": "a point", "basis": "", "check": {"run": [], "judge": ""}, **fields}


def test_valid_points_pass_unchanged_and_once():
    relay = TurnPointsRelay()
    assert relay.add({"type": "turn_points", "data": TURN_POINTS})
    assert not relay.add({"type": "turn_points", "data": changed(points=[item()])})
    assert [event.data for event in relay.flush()] == [TURN_POINTS]
    assert relay.flush() == []


#: What the planner's ``stored_points()`` gives for a turn that teaches, and for one that only asks.
STORED = {
    "teaches": {
        "student": [{"id": "s1", "say": "会展开平方", "basis": "猜的：题目没有写",
                     "check": {"run": [], "judge": "他问为什么展开，就是猜错了"}}],
        "points": [
            {"id": "1", "say": "平方不小于零 [2]", "basis": "[student s1]；[material 2]；[wiki T7]",
             "check": {"run": [{"lhs": "(x-1)**2", "op": ">=", "rhs": "0", "vars": {"x": "real"}}], "judge": ""}},
            {"id": "2", "say": "所以和不小于积的两倍", "basis": "[point 1]",
             "check": {"run": [], "judge": "把第 1 条展开"}}],
        "question": None},
    "only asks": {
        "student": [], "points": [],
        "question": {"id": "q1", "say": "你卡在哪一步？", "basis": "",
                     "check": {"run": [], "judge": "他指出一步"}}},
}


@pytest.mark.parametrize("stored", STORED.values(), ids=STORED)
def test_what_the_planner_stores_passes_in_both_directions(stored):
    data = {"schema": "tm.turn_points.v1", **stored, "materials": TURN_POINTS["materials"]}
    assert relayed(data) == [data]
    turn = TurnRequest.model_validate({**request_body(), "earlier_turns": [
        {"turns_ago": 1, "archive_id": "hs-tutor-1", "reply_index": None, "student": "Q", "points": data}]})
    assert [entry["points"] for entry in readable_earlier_turns(turn)] == [data]


@pytest.mark.parametrize("data", [
    None,
    "text",
    changed(schema="tm.turn_points.v2"),
    changed(points=[]),
    changed(points=[item(kind="definition")]),
    changed(points=[{"id": "1", "say": "no check", "basis": ""}]),
    changed(materials=[{**TURN_POINTS["materials"][0], "chunk_ids": []}]),
    changed(points=[item(say="字" * 11000)]),
    changed(points=[item(say="\ud800")]),
])
def test_points_that_cannot_be_kept_are_dropped(data):
    assert relayed(data) == []


def test_the_log_of_dropped_points_repeats_no_content(caplog):
    relayed(changed(points=[item(say="what the student said", extra=1)]))
    assert "dropped" in caplog.text and "student said" not in caplog.text


def test_points_in_an_unknown_format_are_left_out_of_the_turn():
    def row(turns_ago, points):
        return {"turns_ago": turns_ago, "archive_id": "hs-tutor-1", "reply_index": None, "student": "Q", "points": points}
    turn = TurnRequest.model_validate({**request_body(), "earlier_turns": [
        row(3, {"schema": "tm.turn_points.v0"}), row(2, {}), row(1, TURN_POINTS)]})
    kept = readable_earlier_turns(turn)
    assert json.loads(json.dumps(kept)) == [row(1, TURN_POINTS)]
    [entry] = turn_points.earlier_turns(kept)
    assert (entry.turns_ago, entry.student, entry.points) == (1, "Q", TURN_POINTS)


def test_the_pipe_reads_no_earlier_turns_from_a_host_without_them():
    assert turn_points.earlier_turns(None) == ()


def test_a_plan_without_points_sends_nothing():
    sent = []

    async def emitter(event):
        sent.append(event)
    asyncio.run(turn_points.emit(emitter, None))
    assert sent == []
    asyncio.run(turn_points.emit(emitter, TURN_POINTS))
    assert sent == [{"type": "turn_points", "data": TURN_POINTS}]
    assert dialogue_turn.DialogueReply.__dataclass_fields__["points"].default is None
