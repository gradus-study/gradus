"""A delivered dialogue turn reports its 本轮焦点 on the wire; no other turn does."""

from __future__ import annotations

import dataclasses
import json
from typing import Any
from unittest.mock import patch

from contracts_helpers import CONTRACTS, errors
import pytest
import snapshot_v4 as V3
from test_dialogue_turn import Script, _dialogue, _record, _turn, plan
from test_tm_bridge import model_backend, service_files  # noqa: F401

from tm.services import dialogue_turn

INGEST = {"learning_ingest": {"schema": "tm.learning_event.v5"}, "course_id": "crs-syn"}


def _course(state: str = "in_progress") -> dict[str, Any]:
    return {
        **INGEST,
        "mastery_snapshot": V3.snapshot(
            V3.current("kp-b", "SYNTH 顶点式", state=state),
            [V3.prerequisite("kp-a", "SYNTH 配方法")],
        ),
    }


def _point(label: str = "kp_1", **changes: Any) -> dict[str, Any]:
    return {
        "label": label,
        "relation": "teach",
        "coverage": "partial",
        "learner_said": "问二次函数是什么。",
        "taught": "二次函数的一般形式。",
        **changes,
    }


def _plan(*points: dict[str, Any], navigation: str = "stay", **changes: Any) -> dict[str, Any]:
    return plan(turn_focus={"points": list(points), "navigation": navigation}, **changes)


def _run(
    service_files, raw: Any, *, deeptutor: Any = None, **options: Any
) -> tuple[Any, list[Any], Script]:
    script = options.pop("script", None) or Script([raw], search=False)
    turn = _turn(
        service_files,
        script,
        valves=_dialogue(),
        deeptutor=_course() if deeptutor is None else deeptutor,
        **options,
    )
    events = [e["data"] for e in turn.events if e["type"] == "learning_event"]
    for event in events:
        assert errors(CONTRACTS / "tm.learning_event.v5.json", "event", event) == []
    return turn, [e for e in events if e["event_type"] == "turn_focus"], script


@pytest.mark.parametrize(
    "points,navigation,rows,wire",
    [
        ([_point()], "stay", [("kp-b", "teach", "partial")], "continue"),
        ([_point(coverage="complete")], "stay", [("kp-b", "teach", "complete")], "continue"),
        ([_point(relation="qa")], "stay", [("kp-b", "qa", "partial")], "continue"),
        (
            [_point("kp_0", relation="qa"), _point()],
            "stay",
            [("kp-b", "teach", "partial"), ("kp-a", "qa", "partial")],
            "continue",
        ),
        ([], "next", [("kp-b", "teach", "partial")], "next"),
        ([], "skip", [("kp-b", "teach", "partial")], "next"),
        ([_point("kp_0")], "back", [("kp-a", "teach", "partial")], "return"),
        ([], "stay", [], "none"),
    ],
    ids=[
        "teach_partial",
        "teach_complete",
        "qa",
        "two_points",
        "next",
        "skip",
        "jump",
        "off_syllabus",
    ],
)
def test_a_delivered_turn_reports_once(service_files, points, navigation, rows, wire) -> None:  # noqa: F811
    judged = len(service_files.backend.judge_requests())
    turn, (event,), script = _run(service_files, _plan(*points, navigation=navigation))
    assert [(p["kp_id"], p["relation"], p["coverage"]) for p in event["payload"]["points"]] == rows
    assert event["payload"]["navigation"] == wire
    assert event["kp_id"] == (rows[0][0] if rows else None)
    # Last before done, and paid for by no further call.
    assert turn.types[-2:] == ["learning_event", "done"]
    assert script.kinds() == ["planner", "writer"]
    assert "SYNTH 顶点式" not in json.dumps(
        [r["body"] for r in service_files.backend.judge_requests()[judged:]], ensure_ascii=False
    )
    # The report is the planner's; the writer and the logs never carry its sentences.
    assert "二次函数的一般形式。" not in script.bodies("writer")[0]
    assert "二次函数的一般形式。" not in json.dumps(turn.logs, ensure_ascii=False)


def test_asking_the_same_again_reports_the_new_plan_only(service_files) -> None:  # noqa: F811
    first = _run(service_files, _plan(_point(coverage="complete")))[1]
    second = _run(service_files, _plan(_point()))[1]
    assert [e["payload"]["points"][0]["coverage"] for e in first + second] == [
        "complete",
        "partial",
    ]


@pytest.mark.parametrize("deeptutor", [
    {"learning_ingest": {"schema": "tm.learning_event.v5"}},
    {"learning_ingest": {"schema": "tm.learning_event.v5"}, "mastery_snapshot": V3.unavailable()},
])
def test_without_a_course_a_delivered_turn_reports_an_empty_focus(service_files, deeptutor) -> None:  # noqa: F811
    turn, (event,), script = _run(service_files, plan(), deeptutor=deeptutor)
    assert turn.text and event["course_id"] is None
    assert event["event_type"] == "turn_focus"
    assert event["kp_id"] is None
    assert event["payload"] == {"points": [], "navigation": "none"}
    body = script.bodies("planner")[0]
    assert "course_points" not in body and "turn_focus" not in body


def test_without_a_course_a_failed_turn_reports_no_focus(service_files) -> None:  # noqa: F811
    deeptutor = {"learning_ingest": {"schema": "tm.learning_event.v5"}}
    script = Script([plan()], search=False, writer=[""])
    turn, events, _ = _run(service_files, None, script=script, deeptutor=deeptutor)
    assert events == [] and "error" in turn.types


def test_without_a_course_a_cancelled_turn_reports_no_focus(service_files) -> None:  # noqa: F811
    import teaching_pipe

    deeptutor = {"learning_ingest": {"schema": "tm.learning_event.v5"}}
    write_turn, original = dialogue_turn.write_turn, teaching_pipe.Pipe._check_cancelled
    state = {"cancelled": False}

    async def writing(*args: Any) -> Any:
        result = await write_turn(*args)
        state["cancelled"] = True
        return result

    def check(self: Any) -> None:
        if state["cancelled"]:
            raise teaching_pipe.asyncio.CancelledError()
        original(self)

    turn, events, _ = _run(service_files, plan(), deeptutor=deeptutor, patches=(
        patch.object(dialogue_turn, "write_turn", writing),
        patch.object(teaching_pipe.Pipe, "_check_cancelled", check)))
    assert events == [] and _record(turn)["cancelled"] is True


def test_a_point_outside_the_candidates_reports_nothing(service_files) -> None:  # noqa: F811
    turn, events, script = _run(service_files, _plan(_point("kp_7")))
    assert events == [] and turn.text and script.kinds() == ["planner", "writer"]
    assert _record(turn)["turn_focus"] == {"rejected": "unknown_label"}


def test_a_failed_turn_reports_nothing(service_files) -> None:  # noqa: F811
    script = Script([_plan(_point())], search=False, writer=[""])
    turn, events, _ = _run(service_files, None, script=script)
    assert events == [] and "error" in turn.types


def test_a_cancelled_turn_reports_nothing(service_files) -> None:  # noqa: F811
    import teaching_pipe

    write_turn, original = dialogue_turn.write_turn, teaching_pipe.Pipe._check_cancelled
    state = {"cancelled": False}

    async def writing(*args: Any) -> Any:
        result = await write_turn(*args)
        state["cancelled"] = True
        return result

    def check(self: Any) -> None:
        if state["cancelled"]:
            raise teaching_pipe.asyncio.CancelledError()
        original(self)

    turn, events, _ = _run(
        service_files,
        _plan(_point()),
        patches=(
            patch.object(dialogue_turn, "write_turn", writing),
            patch.object(teaching_pipe.Pipe, "_check_cancelled", check),
        ),
    )
    assert events == [] and _record(turn)["cancelled"] is True


def test_a_handoff_reports_nothing(service_files) -> None:  # noqa: F811
    turn, events, script = _run(
        service_files, _plan(_point(), handoff="academic_affairs"), handoff_allowed=True
    )
    assert events == [] and turn.types[-2:] == ["handoff", "done"] and script.kinds() == ["planner"]


@pytest.mark.parametrize(
    "flags",
    [
        {"finish_missing": 1},
        {"open_ending_delivered": True, "retry_problem": "timeout: writer budget exhausted"},
    ],
    ids=["no_finish_mark", "unfinished_first_draft"],
)
def test_a_reply_that_may_be_cut_off_completes_no_point(service_files, flags) -> None:  # noqa: F811
    write_turn = dialogue_turn.write_turn

    async def writing(*args: Any) -> Any:
        return dataclasses.replace(await write_turn(*args), **flags)

    _turn_, (event,), _ = _run(
        service_files,
        _plan(_point(coverage="complete")),
        patches=(patch.object(dialogue_turn, "write_turn", writing),),
    )
    assert event["payload"]["points"][0]["coverage"] == "partial"


def test_points_are_sent_between_sources_and_the_report(service_files) -> None:  # noqa: F811
    planned = _plan(_point())
    turn, (_event,), _ = _run(service_files, None, script=Script([planned]))
    assert turn.types[-4:] == ["sources", "turn_points", "learning_event", "done"]
    (data,) = [e["data"] for e in turn.events if e["type"] == "turn_points"]
    assert [[row["note"] for row in p["notes"]] for p in data["points"]] == [
        [row["note"] for row in p["notes"]] for p in planned["points"]
    ] and "turn_focus" not in data


def test_a_reply_broken_off_in_the_middle_reports_nothing(service_files) -> None:  # noqa: F811
    import teaching_pipe
    from tm.services.turn_focus import TurnFocus

    original, emitted = teaching_pipe.Pipe.pipe, []

    async def broken(self: Any, *args: Any, **kwargs: Any) -> Any:
        body = original(self, *args, **kwargs)
        yield await anext(body)
        await body.aclose()  # what a closed connection does to the pipe
        raise ConnectionError("synthetic")

    async def emit(self: Any, emitter: Any, data: Any) -> bool:
        emitted.append(data)
        return True

    turn, events, _ = _run(
        service_files,
        _plan(_point(coverage="complete")),
        patches=(
            patch.object(teaching_pipe.Pipe, "pipe", broken),
            patch.object(TurnFocus, "emit_data", emit),
        ),
    )
    assert turn.text and _record(turn)["turn_focus"]["points"] == ["teach:complete"]
    assert events == [] and emitted == [] and "error" in turn.types
