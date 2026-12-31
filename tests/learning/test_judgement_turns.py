"""Durable background judgement through real teaching turns and local databases."""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
import json

import pytest

from deeptutor.learning.condition_jobs import ConditionJobs
from deeptutor.learning.course_store import CourseStore
from deeptutor.learning.service import LearningService
from deeptutor.services.config.runtime_settings import get_runtime_settings_service
from deeptutor.services.session.deletion_outbox import deleted_event
from deeptutor.services.session.events import TurnVoided
from tests.learning.test_condition_turns import (
    learning_turn as learning_turn,
)
from tests.learning.test_condition_turns import (
    saved_point,
    wait_for_conditions,
)
from tests.learning.test_objective_conditions import CONDITIONS, PASS
from tests.learning.test_objective_conditions import configured as configured


def rows(store, table):
    with store._database.connect() as conn:
        return [dict(row) for row in conn.execute(f"SELECT * FROM {table} ORDER BY rowid")]


def output(quote, *, verdict="met", independent=True):
    return {
        "points": [
            {
                "kp_id": "loops",
                "criteria": [
                    {
                        "index": index,
                        "verdict": verdict,
                        "independent": independent if verdict == "met" else None,
                        "session_id": None,
                        "turn_id": None,
                        "quote": quote,
                        "evidence": "学生给出了循环步骤。",
                        "next_check": "用另一组整数再算。",
                    }
                    for index in range(1, len(CONDITIONS) + 1)
                ],
                "open_misconceptions": [],
            }
        ],
        "self_reports": [],
    }


@asynccontextmanager
async def held_path(store, course):
    loop = asyncio.get_running_loop()
    ready = loop.create_future()
    gate = None

    async def hold():
        nonlocal gate
        gate = asyncio.get_running_loop().create_future()
        loop.call_soon_threadsafe(ready.set_result, None)
        await gate

    ConditionJobs.shared().submit(
        store._root, f"{store.scope.user_id}:{store.scope.workspace_id}:{course.path_id}", hold
    )
    await ready
    try:
        yield
    finally:
        gate.get_loop().call_soon_threadsafe(gate.set_result, None)
        await wait_for_conditions()


@pytest.mark.asyncio
async def test_conditions_then_judgement_persist_evidence_and_attempt_metrics(learning_turn):
    store, course, send, (script, calls) = learning_turn
    script({"conditions": CONDITIONS}, PASS)
    send.provider_cost = 0.004
    send.responses.append(output("从首项开始逐个比较"))
    turn = await send("从首项开始逐个比较")
    await wait_for_conditions()
    assert len(calls) == 2
    assert CONDITIONS[0] in send.judgements[0]["messages"][1]["content"]
    point = saved_point(store, course)
    records = LearningService(store).condition_records
    assert len(records.records("loops", point.objective_conditions_version)) == 2
    assert records.read_mastery("loops", point.objective_conditions_version).mastery == (
        "partially_mastered"
    )
    assert [(row["turn_id"], row["status"]) for row in rows(store, "mastery_judgement_queue")] == [
        (turn["id"], "judged")
    ]
    audit = rows(store, "mastery_judgement_runs")[0]
    assert audit["success"] == 1 and audit["error"] == ""
    assert audit["elapsed_seconds"] >= 0
    assert audit["estimated_tokens"] > 0 and audit["usage_source"] == "estimated_tokens"
    assert audit["cost_usd"] == 0.004
    assert audit["starting_characters"] > 0
    assert audit["tool_rounds"] == audit["revised_earlier_turn"] == 0
    assert audit["accepted_entries"] == 2 and audit["rejected_entries"] == 0
    assert audit["prediction_misses"] == 0
    assert [entry["before"] for entry in json.loads(audit["calibration_json"])] == [
        "no_evidence",
        "no_evidence",
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["bad json", TimeoutError("invented deadline")])
async def test_reply_completes_on_failure_and_next_turn_retries_oldest_first(
    learning_turn, failure
):
    store, _, send, (script, _) = learning_turn
    script({"conditions": CONDITIONS}, PASS)
    send.responses.append(failure)
    first = await send("先比较首项")
    await wait_for_conditions()
    queue = rows(store, "mastery_judgement_queue")
    assert queue[0]["status"] == "pending" and queue[0]["failures"] == 1
    assert queue[0]["last_error"]
    assert rows(store, "mastery_judgement_runs")[0]["success"] == 0
    send.responses.extend([output("先比较首项"), output("继续比较后续项")])
    second = await send("继续比较后续项")
    await wait_for_conditions()
    assert [row["status"] for row in rows(store, "mastery_judgement_queue")] == ["judged", "judged"]
    assert [row["turn_id"] for row in rows(store, "mastery_judgement_runs")] == [
        first["id"],
        first["id"],
        second["id"],
    ]
    assert [first["id"] in call["messages"][1]["content"] for call in send.judgements] == [
        True,
        True,
        True,
    ]
    assert (
        f"<turn_id>{first['id']}</turn_id>"
        in (send.judgements[1]["messages"][1]["content"].split("<turn>")[-1])
    )


@pytest.mark.asyncio
async def test_failed_conditions_remain_pending_then_are_written_before_retry(learning_turn):
    store, _, send, (script, _) = learning_turn
    script(TimeoutError("invented condition failure"))
    await send()
    await wait_for_conditions()
    assert not send.judgements
    assert rows(store, "mastery_judgement_queue")[0]["status"] == "pending"
    script({"conditions": CONDITIONS}, PASS)
    await send()
    await wait_for_conditions()
    assert [row["status"] for row in rows(store, "mastery_judgement_queue")] == ["judged", "judged"]


@pytest.mark.asyncio
@pytest.mark.parametrize("delete_session", [False, True])
async def test_deleted_transcript_is_skipped_before_conditions_or_judgement(
    learning_turn, delete_session
):
    store, course, send, (script, calls) = learning_turn
    script({"conditions": CONDITIONS}, PASS)
    async with held_path(store, course):
        first = await send("这一轮会被删")
        assert rows(store, "mastery_judgement_queue")[0]["status"] == "pending"
        if delete_session:
            await send.chat.delete_session(send.session["id"])
        else:
            messages = await send.chat.get_messages(send.session["id"])
            user = next(row for row in messages if row["role"] == "user")
            await send.chat.delete_turn_by_message(send.session["id"], user["id"])
    session = await send.chat.create_session(title="编的后续对话")
    CourseStore(store).resolve(session["id"], course.course_id)
    await send("新的学习轮", session_id=session["id"])
    await wait_for_conditions()
    queue = rows(store, "mastery_judgement_queue")
    if delete_session:
        assert (queue[0]["turn_id"], queue[0]["status"]) == (first["id"], "skipped")
        assert len(queue) == 2
    else:
        assert len(queue) == 1
        assert queue[0]["turn_id"] != first["id"]
    assert queue[-1]["status"] == "judged"
    assert len(calls) == 2
    assert len(send.judgements) == 1
    assert first["id"] not in send.judgements[0]["messages"][1]["content"].split("<turn>")[-1]


@pytest.mark.asyncio
@pytest.mark.parametrize("whole_session", [False, True])
async def test_deletion_consumer_removes_queue_and_audit_rows(learning_turn, whole_session):
    store, course, send, (script, _) = learning_turn
    script({"conditions": CONDITIONS}, PASS)
    send.responses.append(output("先比较首项"))
    first = await send("先比较首项")
    await wait_for_conditions()
    send.responses.append("invalid")
    await send("另一个回答")
    await wait_for_conditions()
    assert len(rows(store, "mastery_judgement_queue")) == 2
    assert len(rows(store, "mastery_judgement_runs")) == 2
    if whole_session:
        store.apply_session_deletion(deleted_event(store.scope, send.session["id"]))
        expected = 0
    else:
        store._application.void_turn(
            TurnVoided(
                "invented-delete",
                store.scope.user_id,
                store.scope.workspace_id,
                send.session["id"],
                "2026-12-29T00:00:00Z",
                (first["id"],),
            )
        )
        expected = 1
    assert len(rows(store, "mastery_judgement_queue")) == expected
    assert len(rows(store, "mastery_judgement_runs")) == expected


@pytest.mark.asyncio
async def test_calibration_logs_a_prediction_miss_without_overriding_the_judge(learning_turn):
    store, _, send, (script, _) = learning_turn
    script({"conditions": CONDITIONS}, PASS)
    send.responses.extend(
        [
            output("逐个比较"),
            output("只看末项", verdict="not_met"),
        ]
    )
    await send("逐个比较")
    await wait_for_conditions()
    await send("只看末项")
    await wait_for_conditions()
    audit = rows(store, "mastery_judgement_runs")[-1]
    assert audit["prediction_misses"] == 2
    assert [(row["before"], row["this_turn"]) for row in json.loads(audit["calibration_json"])] == [
        ("met", "not_met"),
        ("met", "not_met"),
    ]


@pytest.mark.asyncio
async def test_reading_an_earlier_turn_can_revise_it_and_logs_the_tool_round(learning_turn):
    store, _, send, (script, _) = learning_turn
    script({"conditions": CONDITIONS}, PASS)
    send.responses.append(output("逐个比较"))
    first = await send("逐个比较")
    await wait_for_conditions()
    revised = output("后续比较")
    revised["points"][0]["criteria"][0].update(
        session_id=first["session_id"],
        turn_id=first["id"],
        quote="逐个比较",
        verdict="not_met",
        independent=None,
    )
    send.responses.extend(
        [
            {"_read": {"session_id": first["session_id"], "turn_id": first["id"]}},
            revised,
        ]
    )
    await send("后续比较")
    await wait_for_conditions()
    audit = rows(store, "mastery_judgement_runs")[-1]
    assert audit["success"] == 1
    tools = [message for message in send.judgements[-1]["messages"] if message["role"] == "tool"]
    assert json.loads(tools[0]["content"]).get("student") == "逐个比较", tools
    assert audit["tool_rounds"] == 1 and audit["revised_earlier_turn"] == 1
    assert any(
        row["turn_id"] == first["id"] and row["result"] == "not_met"
        for row in rows(store, "condition_records")
    )


@pytest.mark.asyncio
async def test_conversation_deleted_during_condition_write_is_not_judged(
    learning_turn, monkeypatch
):
    from deeptutor.learning import objective_conditions

    store, _, send, _ = learning_turn
    count = 0
    loop = asyncio.get_running_loop()
    entered = loop.create_future()
    gate = None

    async def complete(_config, **_kwargs):
        nonlocal count, gate
        count += 1
        if count == 1:
            gate = asyncio.get_running_loop().create_future()
            loop.call_soon_threadsafe(entered.set_result, None)
            await gate
            return json.dumps({"conditions": CONDITIONS})
        return json.dumps(PASS)

    monkeypatch.setattr(objective_conditions, "complete_with_config", complete)
    await send()
    await entered
    await send.chat.delete_session(send.session["id"])
    gate.get_loop().call_soon_threadsafe(gate.set_result, None)
    await wait_for_conditions()
    assert send.judgements == []
    assert rows(store, "mastery_judgement_queue")[0]["status"] == "skipped"
    assert rows(store, "mastery_judgement_runs") == []


@pytest.mark.asyncio
@pytest.mark.parametrize("fails", [False, True])
async def test_disabling_during_judgement_stops_evidence_and_audit_writes(learning_turn, fails):
    store, _, send, (script, _) = learning_turn
    script({"conditions": CONDITIONS}, PASS)

    async def disable(_):
        get_runtime_settings_service().save_system({"student_model_enabled": False})
        if fails:
            return OSError("invented network failure after disabling")
        return output("逐个比较")

    send.responses.append(disable)
    await send("逐个比较")
    await wait_for_conditions()
    assert rows(store, "condition_records") == []
    assert rows(store, "mastery_judgement_runs") == []
    assert rows(store, "mastery_judgement_queue")[0]["status"] == "pending"


@pytest.mark.asyncio
async def test_disabled_turn_leaves_all_student_model_tables_empty(learning_turn):
    store, _, send, (script, calls) = learning_turn
    get_runtime_settings_service().save_system({"student_model_enabled": False})
    script()
    await send()
    await wait_for_conditions()
    assert calls == send.judgements == []
    for table in (
        "mastery_judgement_queue",
        "mastery_judgement_runs",
        "condition_records",
        "student_condition_self_reports",
        "condition_mastery_states",
    ):
        assert rows(store, table) == []


@pytest.mark.asyncio
async def test_two_fast_turns_are_serial_and_running_job_drains_new_arrivals(learning_turn):
    store, _, send, (script, _) = learning_turn
    script({"conditions": CONDITIONS}, PASS)
    loop = asyncio.get_running_loop()
    entered = loop.create_future()
    release = None

    async def blocked(_):
        nonlocal release
        release = asyncio.get_running_loop().create_future()
        loop.call_soon_threadsafe(entered.set_result, None)
        await release
        return output("首轮步骤")

    send.responses.extend([blocked, output("次轮步骤")])
    first = await send("首轮步骤")
    await entered
    second = await send("次轮步骤")
    assert len(send.judgements) == 1
    release.get_loop().call_soon_threadsafe(release.set_result, None)
    await wait_for_conditions()
    assert [row["turn_id"] for row in rows(store, "mastery_judgement_runs")] == [
        first["id"],
        second["id"],
    ]
    assert len(send.judgements) == 2


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("second_turn_at", "expected"),
    [
        # 2026-12-29 23:59:59 in Asia/Shanghai: still the first day.
        (1798559999.0, "partially_mastered"),
        # 2026-12-30 00:00:00 in Asia/Shanghai: the next day starts here.
        (1798560000.0, "mastered"),
        (1798560001.0, "mastered"),
    ],
    ids=["before-midnight", "at-midnight", "after-midnight"],
)
async def test_second_day_starts_at_local_midnight_in_one_conversation(
    learning_turn, monkeypatch, second_turn_at, expected
):
    import time

    # Production pins TZ (deploy/prod/compose.yaml); the day of a turn is its local date there.
    monkeypatch.setenv("TZ", "Asia/Shanghai")
    time.tzset()
    try:
        store, course, send, (script, _) = learning_turn
        # 2026-12-29 08:00:00 in Asia/Shanghai.
        now = [1798502400.0]
        monkeypatch.setattr(time, "time", lambda: now[0])
        script({"conditions": CONDITIONS}, PASS)
        records = LearningService(store).condition_records
        for index, at in enumerate((now[0], second_turn_at)):
            now[0] = at
            quote = f"第{index}次从首项开始比较"
            send.responses.append(output(quote))
            await send(quote)
            await wait_for_conditions()
        point = saved_point(store, course)
        mastery = records.read_mastery("loops", point.objective_conditions_version).mastery
        assert mastery == expected, rows(store, "condition_records")
    finally:
        monkeypatch.undo()
        time.tzset()


@pytest.mark.asyncio
@pytest.mark.parametrize("two_sessions", [False, True])
async def test_mastery_requires_a_second_session_or_day(learning_turn, monkeypatch, two_sessions):
    import time

    store, course, send, (script, _) = learning_turn
    now = [1798502400.0]
    monkeypatch.setattr(time, "time", lambda: now[0])
    script({"conditions": CONDITIONS}, PASS)
    records = LearningService(store).condition_records
    for index in range(3):
        sid = send.session["id"]
        if index == 2:
            if two_sessions:
                session = await send.chat.create_session(title="编的第二次列表练习")
                sid = session["id"]
                CourseStore(store).resolve(sid, course.course_id)
            else:
                now[0] += 86400
        quote = f"第{index}次从首项开始比较"
        send.responses.append(output(quote))
        await send(quote, session_id=sid)
        await wait_for_conditions()
        point = saved_point(store, course)
        mastery = records.read_mastery("loops", point.objective_conditions_version).mastery
        assert mastery == ("mastered" if index == 2 else "partially_mastered"), rows(
            store, "condition_records"
        )
