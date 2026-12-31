"""Condition writes after real learning turns, with only model and network substitutes."""

from __future__ import annotations

import asyncio
import json
import re
import threading
from types import SimpleNamespace

import pytest
import pytest_asyncio

from deeptutor.adapters.tm_service.capability import TmMasteryCapability
from deeptutor.adapters.tm_service.client import TmServiceClient
from deeptutor.learning.condition_jobs import ConditionJobs
from deeptutor.learning.course_store import CourseStore
from deeptutor.learning.models import KnowledgePoint, LearningModule, TopicMetadata
from deeptutor.learning.service import LearningService
from deeptutor.learning.storage import LearningStore
from deeptutor.runtime.orchestrator import ChatOrchestrator
from deeptutor.services.config.runtime_settings import get_runtime_settings_service
from deeptutor.services.session.ports import adapt_session_store
from deeptutor.services.session.sqlite_store import SQLiteSessionStore
from deeptutor.services.session.turn_runtime import TurnRuntimeManager
from tests.learning.test_objective_conditions import CONDITIONS, PASS
from tests.learning.test_objective_conditions import configured as configured
from tests.services.session.runtime_test_helpers import turn_application_service


async def wait_for_conditions():
    jobs = ConditionJobs.shared()
    while True:
        with jobs._lock:
            pending = tuple(jobs._pending)
        if not pending:
            return
        await asyncio.gather(*(asyncio.wrap_future(future) for future in pending))


@pytest_asyncio.fixture
async def learning_turn(configured, explicit_account, monkeypatch, tmp_path):
    from tests.acceptance.course_identity.harness import configure_tm_env

    configure_tm_env(monkeypatch, "https://tutor.invalid")
    # A source checkout has no installed entry point for the capability.
    registry = SimpleNamespace(
        get={"tm_mastery": TmMasteryCapability()}.get, list_capabilities=lambda: ["tm_mastery"]
    )
    monkeypatch.setattr(
        "deeptutor.runtime.orchestrator.ChatOrchestrator", lambda: ChatOrchestrator(registry)
    )
    chat = SQLiteSessionStore(tmp_path / "conversations.db")
    runtime = TurnRuntimeManager(chat)
    application = turn_application_service(runtime)
    # The wire looks up a turn's files in the store that holds the turn.
    reader = adapt_session_store(chat).reader
    monkeypatch.setattr(
        "deeptutor.adapters.tm_service.turn_attachments.session_reader", lambda: reader
    )
    monkeypatch.setattr("deeptutor.learning.earlier_turns.session_reader", lambda: reader)
    judgements = []
    responses = []

    class Response:
        def __init__(self, text):
            self.text = text

        def __aiter__(self):
            async def chunks():
                tools = []
                if isinstance(self.text, dict):
                    tools = [
                        SimpleNamespace(
                            index=0,
                            id="invented-read",
                            function=SimpleNamespace(
                                name="read_turn", arguments=json.dumps(self.text["_read"])
                            ),
                        )
                    ]
                yield SimpleNamespace(
                    usage=SimpleNamespace(cost=send.provider_cost)
                    if hasattr(send, "provider_cost")
                    else None,
                    choices=[
                        SimpleNamespace(
                            finish_reason="stop",
                            delta=SimpleNamespace(
                                content=None if tools else self.text, tool_calls=tools
                            ),
                        )
                    ],
                )

            return chunks()

        async def close(self):
            pass

    class Completions:
        async def create(self, **kwargs):
            judgements.append(kwargs)
            reply = (
                responses.pop(0)
                if responses
                else {
                    "points": [
                        {
                            "kp_id": next(
                                iter(
                                    re.findall(
                                        r'<point kp_id="([^"]+)"',
                                        kwargs["messages"][1]["content"],
                                    )
                                ),
                            ),
                            "criteria": [
                                {
                                    "index": index,
                                    "verdict": "no_evidence",
                                    "independent": None,
                                    "quote": None,
                                    "evidence": None,
                                    "next_check": None,
                                }
                                for index in range(
                                    1,
                                    len(
                                        re.findall(
                                            r"<criterion index=", kwargs["messages"][1]["content"]
                                        )
                                    )
                                    + 1,
                                )
                            ],
                            "open_misconceptions": [],
                        }
                    ],
                    "self_reports": [],
                }
            )
            if callable(reply):
                reply = await reply(kwargs)
            if isinstance(reply, Exception):
                raise reply
            return Response(
                reply if isinstance(reply, str) or "_read" in reply else json.dumps(reply)
            )

    monkeypatch.setattr(
        "deeptutor.learning.mastery_judgement.build_openai_client",
        lambda _: SimpleNamespace(chat=SimpleNamespace(completions=Completions())),
    )
    monkeypatch.setattr(
        "deeptutor.learning.mastery_judgement.get_llm_config",
        lambda: SimpleNamespace(model="synthetic-judge", binding="openai"),
    )
    async with asyncio.timeout(10):
        session = await chat.create_session(title="编的列表循环对话")
    store = LearningStore()
    course, _, _ = CourseStore(store).create_course(
        discipline="engineering",
        canonical_name="程序设计",
        user_id=explicit_account.id,
        session_id=session["id"],
    )
    progress = store.load(course.path_id)
    progress.modules = [
        LearningModule(
            id="chapter",
            name="列表循环",
            order=0,
            knowledge_points=[
                KnowledgePoint(
                    id="loops",
                    name="遍历列表求最大值",
                    type="procedure",
                    module_id="chapter",
                    prerequisite_ids=["compare"],
                    kind="program",
                    weight="normal",
                ),
                KnowledgePoint(
                    id="compare",
                    name="整数比较",
                    type="concept",
                    module_id="chapter",
                    kind="concept",
                    weight="normal",
                ),
            ],
        )
    ]
    progress.current_module_id = "chapter"
    store.save(progress)
    store.put_topic(TopicMetadata(path_id=course.path_id, goal="能编写处理整数列表的程序"), [])

    async def tutor(_self, payload):
        sid, tid = payload["session_id"], payload["turn_id"]
        yield {"type": "content", "data": {"content": "从首项开始，逐个比较列表中的数。"}}
        yield {
            "type": "learning_event",
            "data": {
                "schema": "tm.learning_event.v6",
                "session_id": sid,
                "turn_id": tid,
                "course_id": course.course_id,
                "seq": 0,
                "event_type": "turn_focus",
                "kp_id": "loops",
                "payload": {
                    "navigation": "continue",
                    "points": [
                        {
                            "kp_id": "loops",
                            "relation": "teach",
                            "coverage": "partial",
                            "learner_said": "想知道怎样处理负数。",
                            "taught": "从列表首项开始比较。",
                        }
                    ],
                },
            },
        }
        yield {"type": "done", "data": {"session_id": sid, "turn_id": tid}}

    monkeypatch.setattr(TmServiceClient, "stream", tutor)

    async def send(content="请讲列表求最大值。", *, session_id=None):
        sid = session_id or session["id"]
        _, turn = await application.start_turn(
            {
                "session_id": sid,
                "content": content,
                "capability": "tm_mastery",
                "workspace_mode": "mastery_path",
                "mastery_session_mode": "study",
                "mastery_path_id": course.path_id,
                "language": "zh",
                "auto_route": False,
            }
        )
        task = runtime._executions[turn["id"]].task
        async with asyncio.timeout(15):
            events = [event async for event in application.subscribe_turn(turn["id"], after_seq=0)]
            await task
        saved = await chat.get_turn(turn["id"])
        assert saved["status"] == "completed", events
        messages = await chat.get_messages(sid)
        assert any("逐个比较" in message["content"] for message in messages)
        return turn

    send.chat = chat
    send.session = session
    send.responses = responses
    send.judgements = judgements
    yield store, course, send, configured
    await wait_for_conditions()


def saved_point(store, course):
    return next(
        point
        for point in store.load(course.path_id).modules[0].knowledge_points
        if point.id == "loops"
    )


@pytest.mark.asyncio
async def test_first_teaching_writes_conditions_and_second_teaching_reuses_them(learning_turn):
    store, course, send, (script, calls) = learning_turn
    script({"conditions": CONDITIONS}, PASS)
    await send()
    await wait_for_conditions()
    first = saved_point(store, course)
    assert first.objective_conditions == CONDITIONS
    assert first.objective_conditions_status == "ok"
    assert first.objective_conditions_version
    assert "<course_name>\n程序设计\n" in calls[0][1]["prompt"]
    assert "<chapter>\n列表循环\n" in calls[0][1]["prompt"]
    assert "<prerequisites>\n整数比较\n" in calls[0][1]["prompt"]
    assert "<course_goal>\n能编写处理整数列表的程序\n" in calls[0][1]["prompt"]

    await send()
    await wait_for_conditions()
    assert (
        saved_point(store, course).objective_conditions_version
        == first.objective_conditions_version
    )
    assert len(calls) == 2


@pytest.mark.asyncio
async def test_needs_rewrite_is_retried_on_the_next_teaching_turn(learning_turn):
    store, course, send, (script, calls) = learning_turn
    script(*[{"conditions": ["写出循环。"]} for _ in range(4)])
    await send()
    await wait_for_conditions()
    first = saved_point(store, course)
    assert first.objective_conditions_status == "needs_rewrite"
    script({"conditions": CONDITIONS}, PASS)
    await send()
    await wait_for_conditions()
    second = saved_point(store, course)
    assert second.objective_conditions == CONDITIONS
    assert second.objective_conditions_status == "ok"
    assert second.objective_conditions_version != first.objective_conditions_version
    assert len(calls) == 6


@pytest.mark.asyncio
async def test_failed_condition_write_does_not_fail_the_turn_and_next_turn_retries(learning_turn):
    store, course, send, (script, _) = learning_turn
    script(TimeoutError("synthetic timeout"))
    await send()
    await wait_for_conditions()
    assert "objective_conditions_version" not in saved_point(store, course).model_dump()
    script({"conditions": CONDITIONS}, PASS)
    await send()
    await wait_for_conditions()
    assert saved_point(store, course).objective_conditions == CONDITIONS


@pytest.mark.asyncio
async def test_disabled_teaching_leaves_legacy_points_without_new_fields(learning_turn):
    store, course, send, (script, calls) = learning_turn
    get_runtime_settings_service().save_system({"student_model_enabled": False})
    script()
    await send()
    await wait_for_conditions()
    assert calls == []
    assert not any(
        key.startswith("objective_conditions") for key in saved_point(store, course).model_dump()
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["rewrite", "remove", "disable"])
async def test_background_result_cannot_overwrite_a_changed_outline(
    learning_turn, monkeypatch, change
):
    from deeptutor.learning import objective_conditions

    store, course, send, _ = learning_turn
    started, release = threading.Event(), threading.Event()
    calls = []

    async def complete(_config, **kwargs):
        calls.append(kwargs)
        if len(calls) == 1:
            started.set()
            await asyncio.to_thread(release.wait)
            return json.dumps({"conditions": CONDITIONS})
        return json.dumps(PASS)

    monkeypatch.setattr(objective_conditions, "complete_with_config", complete)
    try:
        await send()
        assert await asyncio.to_thread(started.wait, 5)
        # A second completed turn must not start another writer for this point.
        await send()
        assert len(calls) == 1
        if change == "disable":
            get_runtime_settings_service().save_system({"student_model_enabled": False})
        else:
            modules = store.load(course.path_id).modules
            if change == "remove":
                modules[0].knowledge_points = [
                    point for point in modules[0].knowledge_points if point.id != "loops"
                ]
            LearningService(store).replace_modules_for_path(course.path_id, modules)
    finally:
        release.set()
        await wait_for_conditions()
    if change == "remove":
        assert [p.id for p in store.load(course.path_id).modules[0].knowledge_points] == ["compare"]
    else:
        assert saved_point(store, course).objective_conditions == []


@pytest.mark.asyncio
async def test_rewriting_outline_clears_conditions_and_changes_the_version(learning_turn):
    store, course, send, (script, _) = learning_turn
    script({"conditions": CONDITIONS}, PASS)
    await send()
    await wait_for_conditions()
    before = saved_point(store, course)
    LearningService(store).replace_modules_for_path(
        course.path_id, store.load(course.path_id).modules
    )
    after = saved_point(store, course)
    assert after.objective_conditions == []
    assert after.objective_conditions_status is None
    assert after.objective_conditions_version != before.objective_conditions_version
