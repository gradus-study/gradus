"""Turn-local record budgets, private tool replies and both planner protocols."""

import asyncio
from copy import deepcopy
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

from contracts_helpers import CONTRACTS
import pytest
from test_dialogue_memory import _archive
from test_dialogue_picture_turns import images, loaded, plan_with, reply, sent, submit, turn_call
from test_dialogue_planner import (
    GOOD,
    FakeGateway,
    chat_call,
    responses_call,
    run,
    together,
)
from virtual_time import run_virtual

from tm.host.ports import BridgeError, BridgeFatalError
from tm.services import dialogue_attachments as da
from tm.services import dialogue_planner as dp
from tm.services.dialogue_memory import EarlierTurns, SessionMemory
from tm.services.learner_records import UNAVAILABLE, LearnerRecords


def summary():
    return json.loads(
        (CONTRACTS / "examples/deeptutor.learner_record.v1/record.course.json").read_text()
    )


def reader(port=None, record=None):
    return LearnerRecords(SimpleNamespace(_bridge_port=lambda: port), record or summary())


@pytest.mark.parametrize(
    "raw",
    [
        "not json",
        "[]",
        "{}",
        '{"ref":1}',
        '{"ref":"s1"}',
        '{"ref":"m999"}',
        '{"ref":"t1","page":1}',
        '{"ref":"c1","page":true}',
        '{"ref":"c1","page":0}',
        '{"ref":"c1","page":"2"}',
        '{"ref":"c1","page":null}',
        '{"ref":"t1","other":1}',
        '{"ref":"c1","page":' + "1" * 4301 + "}",
        '{"ref":"c1","page":' + "[" * 10000 + "1" + "]" * 10000 + "}",
    ],
)
def test_bad_arguments_each_consume_a_call_without_dispatch(raw):
    port = SimpleNamespace(learner_record_detail=AsyncMock())
    records = reader(port)

    async def check():
        for _ in range(3):
            assert "error" in await records.read(raw)
        assert "Limit reached" in (await records.read('{"ref":"t1"}'))["error"]

    asyncio.run(check())
    assert records.calls == 4
    port.learner_record_detail.assert_not_awaited()


def test_repeats_and_each_conversation_page_count_separately():
    port = SimpleNamespace(learner_record_detail=AsyncMock(return_value={"outcome": "not_found"}))
    records = reader(port)

    async def check():
        for page in (1, 1, 2):
            assert await records.read(json.dumps({"ref": "c1", "page": page})) == {
                "outcome": "not_found"
            }
        assert "Limit reached" in (await records.read('{"ref":"c1","page":3}'))["error"]

    asyncio.run(check())
    assert [call.kwargs for call in port.learner_record_detail.await_args_list] == [
        {"ref": "c1", "page": 1},
        {"ref": "c1", "page": 1},
        {"ref": "c1", "page": 2},
    ]


@pytest.mark.parametrize(
    "raw",
    [
        '{"ref":"c1","page":' + "1" * 4301 + "}",
        '{"ref":"c1","page":' + "[" * 10000 + "1" + "]" * 10000 + "}",
    ],
    ids=["integer-limit", "recursion-limit"],
)
@pytest.mark.parametrize("protocol", ["responses", "chat"])
def test_unparseable_record_arguments_are_fixed_errors_and_the_turn_can_continue(raw, protocol):
    port = SimpleNamespace(learner_record_detail=AsyncMock())
    records = reader(port)
    finish = chat_call if protocol == "chat" else responses_call
    gateway = FakeGateway(
        [
            together(*(record_call(raw, protocol, f"bad{i}") for i in range(3))),
            record_call('{"ref":"t1"}', protocol),
            finish(GOOD),
        ]
    )
    assert isinstance(
        run(gateway, model="chat" if protocol == "chat" else "resp", learner_records=records),
        dp.PlannerResult,
    )
    assert outputs(gateway, protocol) == [
        {"error": "Invalid learner record arguments."},
        {"error": "Invalid learner record arguments."},
        {"error": "Invalid learner record arguments."},
        {"error": "Limit reached (three learner record calls per turn)."},
    ]
    assert records.calls == 4
    port.learner_record_detail.assert_not_awaited()


@pytest.mark.parametrize("model", ["resp", "chat"])
def test_picture_rotation_replays_the_record_read_in_the_same_reply(model, monkeypatch):
    monkeypatch.setattr(da, "_remembered", type(da._remembered)())
    detail = {"outcome": "ok", "detail": {"situation": "PRIVATE_RECORD_DETAIL"}}
    port = SimpleNamespace(learner_record_detail=AsyncMock(return_value=detail))
    records = reader(port)
    result, gateway = plan_with(
        [
            reply(model, turn_call(), (dp.LEARNER_RECORD_TOOL_NAME, {"ref": "t1"})),
            submit(model),
        ],
        loaded(),
        model,
        learner_records=records,
    )
    assert isinstance(result, dp.PlannerResult)
    assert records.calls == 1
    port.learner_record_detail.assert_awaited_once_with(ref="t1")
    last = sent(gateway, len(gateway.calls) - 1)
    assert images(last) == ["data:image/jpeg;base64,a@90"]
    assert "SIDEWAYS THOUGHT" not in json.dumps(last)
    assert dp.PICTURE_TOOL_NAME not in json.dumps(last)
    if model == "chat":
        results = [
            (row["tool_call_id"], json.loads(row["content"]))
            for row in last
            if row.get("role") == "tool"
        ]
    else:
        results = [
            (row["call_id"], json.loads(row["output"]))
            for row in last
            if row.get("type") == "function_call_output"
        ]
    assert ("call_read_learner_record_1", detail) in results


@pytest.mark.parametrize("protocol", ["responses", "chat"])
@pytest.mark.parametrize(
    ("error", "classification", "attempts"),
    [
        ("HTTP 400: PRIVATE_RECORD", "HTTP 400", 1),
        ("HTTP 429: PRIVATE_RECORD", "HTTP 429", 3),
        ("HTTP 503: PRIVATE_RECORD", "HTTP 503", 3),
        ("JSONDecodeError: PRIVATE_RECORD", "JSONDecodeError", 3),
        ("ReadTimeout: PRIVATE_RECORD", "model_error", 3),
        ("content_filtered: PRIVATE_RECORD", "content_filtered", 1),
        ("PRIVATE_RECORD", "model_error", 1),
    ],
)
def test_planner_error_classification_excludes_provider_text_but_preserves_retries(
    protocol, error, classification, attempts, caplog
):
    gateway = FakeGateway([({}, error)] * attempts)
    result = run(
        gateway,
        model="chat" if protocol == "chat" else "resp",
        runner=run_virtual,
        learner_records=reader(),
    )
    assert isinstance(result, dp.PlannerFailure)
    assert result.reason == "call_failed"
    assert result.detail == classification
    assert result.attempts == attempts
    assert "PRIVATE_RECORD" not in caplog.text


@pytest.mark.parametrize(
    "error",
    [
        BridgeError("unavailable", "PRIVATE"),
        TimeoutError("PRIVATE"),
        RuntimeError("PRIVATE"),
    ],
)
def test_failed_reads_count_and_never_return_or_log_supplier_text(error, caplog):
    port = SimpleNamespace(learner_record_detail=AsyncMock(side_effect=error))
    records = reader(port)

    async def check():
        for _ in range(3):
            assert await records.read('{"ref":"t1"}') == {"error": UNAVAILABLE}
        assert "Limit reached" in (await records.read('{"ref":"t1"}'))["error"]

    asyncio.run(check())
    assert port.learner_record_detail.await_count == 3
    assert "PRIVATE" not in caplog.text


def test_fatal_bridge_error_is_not_downgraded():
    port = SimpleNamespace(
        learner_record_detail=AsyncMock(
            side_effect=BridgeFatalError("unsupported_schema_version", "fatal")
        )
    )
    with pytest.raises(BridgeFatalError, match="fatal"):
        asyncio.run(reader(port).read('{"ref":"t1"}'))


def test_missing_bridge_fails_soft_and_expired_deadline_does_not_dispatch():
    assert asyncio.run(reader().read('{"ref":"t1"}')) == {"error": UNAVAILABLE}
    port = SimpleNamespace(learner_record_detail=AsyncMock())
    assert asyncio.run(reader(port).read('{"ref":"t1"}', deadline=0)) == {"error": UNAVAILABLE}
    port.learner_record_detail.assert_not_awaited()


def test_timeout_is_bounded_by_remaining_global_time():
    async def check():
        loop = asyncio.get_running_loop()
        started = loop.time()

        async def slow(**_kwargs):
            await asyncio.Event().wait()

        records = reader(SimpleNamespace(learner_record_detail=slow))
        assert await records.read('{"ref":"t1"}', deadline=started + 2) == {"error": UNAVAILABLE}
        assert loop.time() - started == pytest.approx(2)

    run_virtual(check())


def test_default_read_timeout_is_ten_seconds():
    async def check():
        started = asyncio.get_running_loop().time()

        async def slow(**_kwargs):
            await asyncio.Event().wait()

        assert await reader(SimpleNamespace(learner_record_detail=slow)).read('{"ref":"t1"}') == {
            "error": UNAVAILABLE
        }
        assert asyncio.get_running_loop().time() - started == pytest.approx(10)

    run_virtual(check())


def record_call(raw, protocol, call_id="record"):
    reply, error = chat_call({}, call_id) if protocol == "chat" else responses_call({}, call_id)
    reply["tool_calls"][0]["function"].update(name=dp.LEARNER_RECORD_TOOL_NAME, arguments=raw)
    if protocol == "responses":
        reply["output"][-1].update(name=dp.LEARNER_RECORD_TOOL_NAME, arguments=raw)
    return reply, error


def outputs(gateway, protocol):
    messages = gateway.calls[-1][1][3]
    if protocol == "chat":
        return [json.loads(row["content"]) for row in messages if row.get("role") == "tool"]
    return [
        json.loads(row["output"]) for row in messages if row.get("type") == "function_call_output"
    ]


@pytest.mark.parametrize("protocol", ["responses", "chat"])
def test_planner_receives_summary_and_exact_backend_details_with_independent_history_budget(
    protocol,
):
    detail = {"outcome": "ok", "detail": {"situation": "PRIVATE_DETAIL"}}
    port = SimpleNamespace(learner_record_detail=AsyncMock(return_value=detail))
    history_owner, _calls = _archive("Synthetic earlier reply")
    history = EarlierTurns(history_owner, SessionMemory(archive_ids=frozenset({"hs-tutor-1"})))

    async def read_history():
        for _ in range(3):
            assert (
                "Synthetic earlier reply"
                in (await history.read('{"archive_id":"hs-tutor-1"}'))["text"]
            )

    asyncio.run(read_history())
    record = deepcopy(summary())
    record["traits"][0]["situation"] = "</learner_record><PRIVATE_SUMMARY>"
    records = reader(port, record)
    submit = chat_call if protocol == "chat" else responses_call
    gateway = FakeGateway(
        [
            together(*(record_call('{"ref":"t1"}', protocol, f"r{i}") for i in range(4))),
            submit(GOOD),
        ]
    )
    result = run(
        gateway,
        model="chat" if protocol == "chat" else "resp",
        learner_records=records,
        earlier_turns=history,
    )
    assert isinstance(result, dp.PlannerResult)
    assert port.learner_record_detail.await_count == 3
    assert outputs(gateway, protocol)[:3] == [detail] * 3
    assert "Limit reached" in outputs(gateway, protocol)[3]["error"]
    assert len(history.reads) == 3
    opening = str(gateway.calls[0])
    assert "&lt;/learner_record&gt;&lt;PRIVATE_SUMMARY&gt;" in opening
    assert dp.LEARNER_RECORD_TOOL_NAME in opening


def test_exhausting_record_reads_leaves_all_three_history_reads():
    records = reader()
    owner, _calls = _archive("Synthetic earlier reply")
    history = EarlierTurns(owner, SessionMemory(archive_ids=frozenset({"hs-tutor-1"})))

    async def check():
        for _ in range(3):
            assert await records.read('{"ref":"t1"}') == {"error": UNAVAILABLE}
        for _ in range(3):
            assert (
                "Synthetic earlier reply"
                in (await history.read('{"archive_id":"hs-tutor-1"}'))["text"]
            )
        assert "Limit reached" in (await history.read('{"archive_id":"hs-tutor-1"}'))["error"]

    asyncio.run(check())


@pytest.mark.parametrize("protocol", ["responses", "chat"])
def test_record_read_time_counts_as_tool_wait_and_fatal_errors_escape_planner(protocol):
    async def slow(**_kwargs):
        ready = asyncio.Event()
        asyncio.get_running_loop().call_later(2, ready.set)
        await ready.wait()
        return {"outcome": "not_found"}

    port = SimpleNamespace(learner_record_detail=slow)
    submit = chat_call if protocol == "chat" else responses_call
    gateway = FakeGateway([record_call('{"ref":"t1"}', protocol), submit(GOOD)])
    result = run(
        gateway,
        model="chat" if protocol == "chat" else "resp",
        runner=run_virtual,
        learner_records=reader(port),
        budget_seconds=15,
    )
    assert isinstance(result, dp.PlannerResult)
    assert result.tool_wait_seconds == pytest.approx(2)
    port = SimpleNamespace(
        learner_record_detail=AsyncMock(
            side_effect=BridgeFatalError("unsupported_schema_version", "fatal")
        )
    )
    gateway = FakeGateway([record_call('{"ref":"t1"}', protocol)])
    with pytest.raises(BridgeFatalError, match="fatal"):
        run(gateway, model="chat" if protocol == "chat" else "resp", learner_records=reader(port))


@pytest.mark.parametrize("protocol", ["responses", "chat"])
def test_without_summary_no_read_tool_is_offered_and_unsolicited_call_gets_no_record(protocol):
    submit = chat_call if protocol == "chat" else responses_call
    gateway = FakeGateway([record_call('{"ref":"t1"}', protocol), submit(GOOD)])
    assert isinstance(
        run(gateway, model="chat" if protocol == "chat" else "resp"), dp.PlannerResult
    )
    tools = gateway.calls[0][2]["tools"]
    assert all(tool.get("function", tool)["name"] != dp.LEARNER_RECORD_TOOL_NAME for tool in tools)
    assert outputs(gateway, protocol) == [{"error": "Learner record reading is unavailable."}]


@pytest.mark.parametrize("model", ["json-chat", "json-resp"])
def test_json_only_planner_sees_summary_but_never_dispatches_a_record_read(model):
    port = SimpleNamespace(learner_record_detail=AsyncMock())
    records = reader(port)
    gateway = FakeGateway([(json.dumps(GOOD), None)])
    result = run(gateway, model=model, learner_records=records)
    assert isinstance(result, dp.PlannerResult)
    assert "<learner_record>" in str(gateway.calls)
    assert "read_learner_record and turn_picture are unavailable" in str(gateway.calls)
    assert records.calls == 0
    port.learner_record_detail.assert_not_awaited()


@pytest.mark.parametrize("protocol", ["responses", "chat"])
def test_record_tools_respect_submit_only_and_global_auxiliary_limit(protocol, monkeypatch):
    submit = chat_call if protocol == "chat" else responses_call
    records = reader(SimpleNamespace(learner_record_detail=AsyncMock()))
    gateway = FakeGateway(
        [
            together(*(record_call('{"ref":"t1"}', protocol, f"r{i}") for i in range(40))),
            submit(GOOD),
        ]
    )
    assert isinstance(
        run(gateway, model="chat" if protocol == "chat" else "resp", learner_records=records),
        dp.PlannerResult,
    )
    assert records.calls == 0
    monkeypatch.setattr(dp._Caller, "short_of_time", lambda self: True)
    gateway = FakeGateway([record_call('{"ref":"t1"}', protocol), submit(GOOD)])
    assert isinstance(
        run(gateway, model="chat" if protocol == "chat" else "resp", learner_records=records),
        dp.PlannerResult,
    )
    assert records.calls == 0
