"""Unbound tutoring turns through the real buffer, ingest, jobs and databases."""

from __future__ import annotations

import asyncio
import json
import re
import sqlite3
import threading
from types import SimpleNamespace

import pytest
import pytest_asyncio

from deeptutor.access.account import current_principal
from deeptutor.adapters.tm_service.capability import TmMasteryCapability
from deeptutor.adapters.tm_service.client import TmServiceClient
from deeptutor.learning.condition_jobs import ConditionJobs
from deeptutor.learning.course_store import CourseStore
from deeptutor.learning.learning_ingest import LearningIngestBuffer
from deeptutor.learning.models import KnowledgePoint, LearningModule
from deeptutor.learning.path_repository import PathRepository
from deeptutor.learning.service import LearningService
from deeptutor.learning.storage import LearningStore
from deeptutor.learning.trait_store import TraitStore
from deeptutor.runtime.orchestrator import ChatOrchestrator
from deeptutor.services.config.runtime_settings import get_runtime_settings_service
from deeptutor.services.session.deletion_outbox import deleted_event
from deeptutor.services.session.ports import adapt_session_store
from deeptutor.services.session.sqlite_store import SQLiteSessionStore
from deeptutor.services.session.turn_runtime import TurnRuntimeManager
from tests.acceptance.course_identity.harness import _block_external_sockets, configure_tm_env
from tests.learning.test_judgement_turns import rows
from tests.learning.test_objective_conditions import CONDITIONS, PASS
from tests.learning.test_objective_conditions import configured as configured
from tests.services.session.runtime_test_helpers import turn_application_service


@pytest_asyncio.fixture
async def unbound(configured, explicit_account, monkeypatch, tmp_path):
    from deeptutor.learning import fill_blank_jev, off_course

    _block_external_sockets(monkeypatch)
    configure_tm_env(monkeypatch, "https://tutor.invalid")
    registry = SimpleNamespace(
        get={"tm_mastery": TmMasteryCapability()}.get, list_capabilities=lambda: ["tm_mastery"]
    )
    monkeypatch.setattr(
        "deeptutor.runtime.orchestrator.ChatOrchestrator", lambda: ChatOrchestrator(registry)
    )
    chat = SQLiteSessionStore(tmp_path / "conversations.db")
    runtime = TurnRuntimeManager(chat)
    application = turn_application_service(runtime)
    reader = adapt_session_store(chat).reader
    readers = {current_principal().user_id: reader}
    applications = {current_principal().user_id: application}
    chats = {current_principal().user_id: chat}
    runtimes = {current_principal().user_id: runtime}
    monkeypatch.setattr(
        "deeptutor.adapters.tm_service.turn_attachments.session_reader",
        lambda: readers[current_principal().user_id],
    )
    monkeypatch.setattr(
        "deeptutor.learning.earlier_turns.session_reader",
        lambda: readers[current_principal().user_id],
    )
    scheduled, payloads, extraction, judgement, extract_responses = [], [], [], [], []
    judge_responses = []
    monkeypatch.setattr(
        ConditionJobs.shared(), "submit", lambda _root, _key, work, **_kw: scheduled.append(work)
    )
    script, condition_calls = configured
    script({"conditions": CONDITIONS}, PASS)

    async def extract(_config, **kwargs):
        extraction.append(kwargs)
        response = (
            extract_responses.pop(0)
            if extract_responses
            else {"point_name": "列表求最大值", "scope": "遍历非空整数列表"}
        )
        if isinstance(response, Exception):
            raise response
        if callable(response):
            response = await response()
        return json.dumps(response)

    async def match(_client, _body):
        return {"answers": {"point": {"choice": "p1"}}}

    monkeypatch.setattr(off_course, "complete_with_config", extract)
    monkeypatch.setattr(fill_blank_jev, "default_client", lambda: object())
    monkeypatch.setattr(fill_blank_jev, "call", match)

    async def name_topic(**_kwargs):
        return "编的无课程问题"

    monkeypatch.setattr("deeptutor.services.llm.complete", name_topic)

    class Response:
        def __init__(self, text):
            self.text = text

        def __aiter__(self):
            async def chunks():
                yield SimpleNamespace(
                    choices=[
                        SimpleNamespace(
                            finish_reason="stop",
                            delta=SimpleNamespace(content=self.text, tool_calls=[]),
                        )
                    ]
                )

            return chunks()

        async def close(self):
            pass

    class Completions:
        async def create(self, **kwargs):
            text = kwargs["messages"][1]["content"]
            point_match = re.search(r'<point kp_id="([^"]+)"', text)
            if point_match is None:
                return Response(
                    json.dumps(
                        {
                            "new_traits": [],
                            "counterexamples": [],
                            "confirmed_alternatives": [],
                        }
                    )
                )
            judgement.append(kwargs)
            point_id = point_match[1]
            if judge_responses:
                response = judge_responses.pop(0)
                if callable(response):
                    response = await response(point_id)
                return Response(json.dumps(response))
            return Response(
                json.dumps(
                    {
                        "points": [
                            {
                                "kp_id": point_id,
                                "criteria": [
                                    {
                                        "index": i,
                                        "verdict": "no_evidence",
                                        "independent": None,
                                        "quote": None,
                                        "evidence": None,
                                        "next_check": None,
                                    }
                                    for i in range(1, len(CONDITIONS) + 1)
                                ],
                                "open_misconceptions": [],
                            }
                        ],
                        "self_reports": [],
                    }
                )
            )

    monkeypatch.setattr(
        "deeptutor.learning.mastery_judgement.build_openai_client",
        lambda _: SimpleNamespace(chat=SimpleNamespace(completions=Completions())),
    )
    monkeypatch.setattr(
        "deeptutor.learning.trait_summary.build_openai_client",
        lambda _: SimpleNamespace(chat=SimpleNamespace(completions=Completions())),
    )
    monkeypatch.setattr(
        "deeptutor.learning.mastery_judgement.get_llm_config",
        lambda: SimpleNamespace(model="synthetic-judge", binding="openai"),
    )
    event_override = {}

    async def tutor(_self, payload):
        payloads.append(payload)
        event = {
            "schema": "tm.learning_event.v6",
            "session_id": payload["session_id"],
            "turn_id": payload["turn_id"],
            "course_id": payload["metadata"]["deeptutor"]["course_id"] or None,
            "seq": 0,
            "event_type": "turn_focus",
            "kp_id": None,
            "payload": {"points": [], "navigation": "none"},
            **event_override,
        }
        yield {"type": "content", "data": {"content": "从首项开始，逐个比较。"}}
        yield {"type": "learning_event", "data": event}
        yield {
            "type": "done",
            "data": {"session_id": payload["session_id"], "turn_id": payload["turn_id"]},
        }

    monkeypatch.setattr(TmServiceClient, "stream", tutor)
    store = LearningStore()
    session = await chat.create_session(title="编的无课程对话")

    async def send(*, session_id=None, path_id=None):
        application = applications[current_principal().user_id]
        chat = chats[current_principal().user_id]
        _, turn = await application.start_turn(
            {
                "session_id": session_id or session["id"],
                "content": "请讲遍历列表求最大值。",
                "capability": "tm_mastery",
                "workspace_mode": "mastery_path",
                "mastery_session_mode": "study",
                "language": "zh",
                "auto_route": False,
                **({"mastery_path_id": path_id} if path_id else {}),
            }
        )
        task = runtimes[current_principal().user_id]._executions[turn["id"]].task
        async with asyncio.timeout(15):
            events = [event async for event in application.subscribe_turn(turn["id"], after_seq=0)]
            await task
        saved = await chat.get_turn(turn["id"])
        assert saved["status"] == "completed", events
        assert any(event["type"] == "done" for event in events), events
        return turn

    async def drain():
        while scheduled:
            await scheduled.pop(0)()

    async def add_account():
        user_id = current_principal().user_id
        other_chat = SQLiteSessionStore(tmp_path / f"{user_id}.db")
        chats[user_id] = other_chat
        readers[user_id] = adapt_session_store(other_chat).reader
        other_runtime = TurnRuntimeManager(other_chat)
        runtimes[user_id] = other_runtime
        applications[user_id] = turn_application_service(other_runtime)
        other_session = await other_chat.create_session(title="编的第二账号对话")
        script({"conditions": CONDITIONS}, PASS)
        return LearningStore(), other_session

    return SimpleNamespace(
        store=store,
        chat=chat,
        session=session,
        send=send,
        drain=drain,
        payloads=payloads,
        extraction=extraction,
        judgement=judgement,
        condition_calls=condition_calls,
        event_override=event_override,
        extract_responses=extract_responses,
        application=application,
        add_account=add_account,
        script=script,
        runtime=runtime,
        judge_responses=judge_responses,
    )


@pytest.mark.asyncio
async def test_unbound_turn_reaches_records_conditions_judgement_and_trait_indexes(unbound):
    env = unbound
    store = env.store
    first = await env.send()
    assert rows(store, "tm_courses") == []
    assert all(not r["course_id"] for r in rows(store, "tm_session_courses"))
    pending = rows(store, "student_off_course_turns")
    assert [
        (r["turn_id"], r["status"], r["source_course_id"], r["source_path_id"]) for r in pending
    ] == [(first["id"], "pending", None, None)]
    assert [r["turn_id"] for r in rows(store, "learning_trait_pending_turns")] == [first["id"]]
    await env.drain()
    record = rows(store, "off_course_learning_records")[0]
    assert record["turn_id"] == first["id"]
    assert record["learner_said"] == "请讲遍历列表求最大值。"
    assert record["kp_id"].startswith("off-course-")
    with store._database.connect() as conn:
        hidden = PathRepository(conn).load(record["path_id"], project=False)
    assert hidden.off_course
    assert hidden.modules[0].knowledge_points[0].objective_conditions == CONDITIONS
    assert [(r["turn_id"], r["status"]) for r in rows(store, "mastery_judgement_queue")] == [
        (first["id"], "judged")
    ]
    assert rows(store, "mastery_judgement_runs")[0]["success"] == 1
    assert env.judgement and first["id"] in env.judgement[0]["messages"][1]["content"]
    from deeptutor.learning.mastery_judgement import MasteryJudge

    history = MasteryJudge(LearningService(store))._learning_records(
        record["path_id"], record["kp_id"]
    )
    assert [(r["turn_id"], r["course_id"]) for r in history] == [(first["id"], None)]
    index = TraitStore(store._database, scope=store.scope).summary_context(record_limit=80)["index"]
    assert [(r["turn_id"], r["knowledge_points"]) for r in index] == [
        (first["id"], ["列表求最大值"])
    ]
    assert "<course_name>\n\n</course_name>" in env.extraction[0]["prompt"]
    assert "<course_name>\n\n" in env.condition_calls[0][1]["prompt"]
    # Without a chapter or course goal, the scope named with the point sets the conditions' depth.
    assert "<point_scope>\n遍历非空整数列表\n</point_scope>" in env.condition_calls[0][1]["prompt"]
    system = env.extraction[0]["system_prompt"]
    assert "When the course name is empty, the conversation has no course" in system
    assert "<!--" not in system and "src:" not in system
    await env.send()
    await env.drain()
    assert {r["kp_id"] for r in rows(store, "off_course_learning_records")} == {record["kp_id"]}
    assert len(rows(store, "off_course_learning_records")) == 2
    for table in (
        "point_learning_records",
        "point_learning_navigation_facts",
        "mastery_off_course_queue",
        "tm_courses",
    ):
        assert rows(store, table) == [], table
    assert not any(r["event_type"].startswith("progress.") for r in rows(store, "mastery_events"))
    assert store.list_all() == []
    assert all(not r["course_id"] and not r["path_id"] for r in rows(store, "tm_turn_records"))


@pytest.mark.asyncio
@pytest.mark.parametrize("whole_session", [False, True])
@pytest.mark.parametrize("enabled", [False, True])
async def test_deleting_unbound_source_removes_both_tables_and_prevents_replay(
    unbound, whole_session, enabled
):
    env = unbound
    turn = await env.send()
    await env.drain()
    assert len(rows(env.store, "off_course_learning_records")) == 1
    get_runtime_settings_service().save_system({"student_model_enabled": enabled})
    if whole_session:
        env.store.apply_session_deletion(deleted_event(env.store.scope, env.session["id"]))
    else:
        env.store._application.delete_turns(session_id=env.session["id"], turn_ids=[turn["id"]])
    for table in (
        "student_off_course_turns",
        "off_course_learning_records",
        "mastery_judgement_queue",
        "mastery_judgement_runs",
        "learning_trait_pending_turns",
    ):
        assert rows(env.store, table) == [], table
    with env.store._database.connect() as conn:
        path = rows(env.store, "mastery_off_course_paths")[0]["path_id"]
        hidden = PathRepository(conn).load(path, project=False)
    assert all(not m.knowledge_points for m in hidden.modules)
    payload = env.payloads[0]
    buffer = LearningIngestBuffer.for_request(payload, {}, "")
    buffer.accept(
        {
            "schema": "tm.learning_event.v6",
            "session_id": env.session["id"],
            "turn_id": turn["id"],
            "course_id": None,
            "seq": 0,
            "event_type": "turn_focus",
            "kp_id": None,
            "payload": {"points": [], "navigation": "none"},
        }
    )
    await buffer.flush("done")
    assert rows(env.store, "student_off_course_turns") == []
    assert rows(env.store, "off_course_learning_records") == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "override",
    [
        {"course_id": ""},
        {"event_type": "move_executed", "move": "explain_concept", "payload": {}},
        {"kp_id": "foreign"},
        {"payload": {"points": [], "navigation": "continue"}},
    ],
)
async def test_null_course_nonempty_or_other_event_is_identity_mismatch(unbound, override):
    env = unbound
    env.event_override.update(override)
    await env.send()
    turn = rows(env.store, "tm_turn_records")[0]
    assert turn["ingest_status"] == "failed"
    assert turn["ingest_error"] == "identity_mismatch"
    assert rows(env.store, "student_off_course_turns") == []
    assert rows(env.store, "tm_events") == []


@pytest.mark.asyncio
async def test_disabled_unbound_turn_does_not_write_student_records(unbound):
    get_runtime_settings_service().save_system({"student_model_enabled": False})
    await unbound.send()
    await unbound.drain()
    for table in (
        "student_off_course_turns",
        "off_course_learning_records",
        "learning_trait_pending_turns",
        "mastery_off_course_paths",
    ):
        assert rows(unbound.store, table) == [], table
    assert unbound.extraction == unbound.condition_calls == unbound.judgement == []


@pytest.mark.asyncio
async def test_unbound_small_talk_is_skipped_without_creating_a_point(unbound):
    env = unbound
    env.extract_responses.append({"point_name": "", "scope": ""})
    await env.send()
    await env.drain()
    assert [(r["status"], r["kp_id"]) for r in rows(env.store, "student_off_course_turns")] == [
        ("skipped", None)
    ]
    assert rows(env.store, "off_course_learning_records") == []
    assert env.judgement == env.condition_calls == []


@pytest.mark.asyncio
async def test_unbound_failed_extraction_retries_before_the_next_turn(unbound):
    env = unbound
    env.extract_responses.append(TimeoutError("synthetic extraction timeout"))
    first = await env.send()
    await env.drain()
    assert [(r["turn_id"], r["status"]) for r in rows(env.store, "student_off_course_turns")] == [
        (first["id"], "pending")
    ]
    second = await env.send()
    await env.drain()
    assert [(r["turn_id"], r["status"]) for r in rows(env.store, "student_off_course_turns")] == [
        (first["id"], "done"),
        (second["id"], "done"),
    ]
    assert len({r["kp_id"] for r in rows(env.store, "off_course_learning_records")}) == 1


@pytest.mark.asyncio
async def test_deletion_during_unbound_extraction_does_not_restore_evidence(unbound):
    env = unbound
    first = await env.send()

    async def delete_while_extracting():
        env.store._application.delete_turns(session_id=env.session["id"], turn_ids=[first["id"]])
        return {"point_name": "列表求最大值", "scope": "遍历非空整数列表"}

    env.extract_responses.append(delete_while_extracting)
    await env.drain()
    assert rows(env.store, "student_off_course_turns") == []
    assert rows(env.store, "off_course_learning_records") == []
    assert rows(env.store, "mastery_judgement_queue") == []


@pytest.mark.asyncio
@pytest.mark.parametrize("delete_bound", [False, True])
async def test_bound_and_unbound_sources_share_a_point_and_surviving_source_is_kept(
    unbound, delete_bound
):
    env = unbound
    first = await env.send()
    await env.drain()
    original = rows(env.store, "off_course_learning_records")[0]
    other = await env.chat.create_session(title="编的挂课对话")
    course, _, _ = CourseStore(env.store).create_course(
        canonical_name="编的程序设计课",
        discipline="engineering",
        user_id=env.store.scope.user_id,
        session_id=other["id"],
    )
    progress = env.store.load(course.path_id)
    progress.modules = [
        LearningModule(
            id="chapter",
            name="编的课程大纲",
            order=0,
            knowledge_points=[
                KnowledgePoint(
                    id="course-point",
                    name="编的课内知识点",
                    type="concept",
                    kind="concept",
                    weight="normal",
                    module_id="chapter",
                )
            ],
        )
    ]
    env.store.save(progress)
    CourseStore(env.store).confirm_path(course.course_id)
    second = await env.send(session_id=other["id"], path_id=course.path_id)
    assert env.payloads[-1]["metadata"]["deeptutor"]["course_id"] == course.course_id
    await env.drain()
    bound_records = rows(env.store, "point_learning_records")
    assert [(r["turn_id"], r["course_id"], r["kp_id"]) for r in bound_records] == [
        (second["id"], course.course_id, original["kp_id"])
    ]
    history = env.store._application.read_off_course_point_records(
        original["path_id"], original["kp_id"]
    )
    assert {r["turn_id"] for r in history} == {first["id"], second["id"]}
    index = TraitStore(env.store._database, scope=env.store.scope).summary_context(record_limit=80)
    assert {r["turn_id"] for r in index["index"]} == {first["id"], second["id"]}
    candidates = env.store._application.off_course_candidates(original["path_id"])
    assert [r["id"] for r in candidates] == [original["kp_id"]]
    assert float(candidates[0]["updated_at"]) == max(r["occurred_at"] for r in history)
    env.store._application.delete_turns(
        session_id=other["id"] if delete_bound else env.session["id"],
        turn_ids=[second["id"] if delete_bound else first["id"]],
    )
    assert len(rows(env.store, "off_course_learning_records")) == int(delete_bound)
    with env.store._database.connect() as conn:
        hidden = PathRepository(conn).load(original["path_id"], project=False)
    assert [p.id for m in hidden.modules for p in m.knowledge_points] == [original["kp_id"]]
    assert len(rows(env.store, "point_learning_records")) == int(not delete_bound)
    assert [
        r["turn_id"]
        for r in env.store._application.read_off_course_point_records(
            original["path_id"], original["kp_id"]
        )
    ] == [first["id"] if delete_bound else second["id"]]
    assert env.store._application.learning_job_progress("unknown-path") is None


@pytest.mark.asyncio
async def test_early_wakeup_before_answer_save_is_reawakened_after_save(unbound, monkeypatch):
    env = unbound
    original_add = env.chat.add_message
    early = []

    async def add_message(*args, **kwargs):
        if kwargs.get("role") == "assistant":
            turn_id = env.payloads[-1]["turn_id"]
            assert rows(env.store, "student_off_course_turns")[0]["status"] == "pending"
            env.store._application.schedule_turn_learning_jobs(turn_id)
            await env.drain()
            assert env.extraction == []
            early.append(turn_id)
        return await original_add(*args, **kwargs)

    monkeypatch.setattr(env.chat, "add_message", add_message)
    turn = await env.send()
    assert early == [turn["id"]]
    await env.drain()
    assert [r["status"] for r in rows(env.store, "student_off_course_turns")] == ["done"]
    assert [r["status"] for r in rows(env.store, "mastery_judgement_queue")] == ["judged"]
    assert rows(env.store, "mastery_judgement_runs")[0]["success"] == 1


@pytest.mark.asyncio
async def test_regeneration_reuses_question_branch_and_only_new_turn_is_judged(unbound):
    env = unbound
    first = await env.send()
    await env.drain()
    env.script({"conditions": CONDITIONS}, PASS)
    _, replacement = await env.application.regenerate_last_turn(env.session["id"])
    task = env.runtime._executions[replacement["id"]].task
    async with asyncio.timeout(15):
        events = [
            event async for event in env.application.subscribe_turn(replacement["id"], after_seq=0)
        ]
        await task
    assert (await env.chat.get_turn(replacement["id"]))["status"] == "completed", events
    await env.drain()
    messages = await env.chat.get_messages(env.session["id"])
    questions = [m for m in messages if m["role"] == "user"]
    assert len(questions) == 1
    assert questions[0]["metadata"]["turn_id"] == first["id"]
    assert [r["turn_id"] for r in rows(env.store, "off_course_learning_records")] == [
        replacement["id"]
    ]
    assert [(r["turn_id"], r["status"]) for r in rows(env.store, "mastery_judgement_queue")] == [
        (replacement["id"], "judged")
    ]
    assert [(r["turn_id"], r["success"]) for r in rows(env.store, "mastery_judgement_runs")] == [
        (replacement["id"], 1)
    ]


@pytest.mark.asyncio
async def test_repeated_buffer_ingest_does_not_duplicate_unbound_records(unbound):
    env = unbound
    turn = await env.send()
    for _ in range(2):
        buffer = LearningIngestBuffer.for_request(env.payloads[0], {}, "")
        buffer.accept(
            {
                "schema": "tm.learning_event.v6",
                "session_id": env.session["id"],
                "turn_id": turn["id"],
                "course_id": None,
                "seq": 0,
                "event_type": "turn_focus",
                "kp_id": None,
                "payload": {"points": [], "navigation": "none"},
            }
        )
        await buffer.flush("done")
    await env.drain()
    assert len(rows(env.store, "student_off_course_turns")) == 1
    assert len(rows(env.store, "off_course_learning_records")) == 1
    assert len(rows(env.store, "learning_trait_pending_turns")) == 1
    assert [(r["turn_id"], r["status"]) for r in rows(env.store, "mastery_judgement_queue")] == [
        (turn["id"], "judged")
    ]


@pytest.mark.asyncio
async def test_failed_unbound_task_survives_binding_backfill_and_retries_without_course_pollution(
    unbound,
):
    env = unbound
    env.extract_responses.append(TimeoutError("synthetic extraction failure"))
    first = await env.send()
    await env.drain()
    assert [r["status"] for r in rows(env.store, "student_off_course_turns")] == ["pending"]
    courses = CourseStore(env.store)
    course, _, _ = courses.create_course(
        canonical_name="编的新绑定课",
        discipline="engineering",
        user_id=env.store.scope.user_id,
    )
    courses.resolve(env.session["id"], course.course_id)
    assert rows(env.store, "tm_turn_records")[0]["course_id"] == course.course_id
    before = env.store.load(course.path_id).model_dump()
    env.store._application.schedule_turn_learning_jobs(first["id"])
    await env.drain()
    assert [r["status"] for r in rows(env.store, "student_off_course_turns")] == ["done"]
    assert [r["turn_id"] for r in rows(env.store, "off_course_learning_records")] == [first["id"]]
    assert rows(env.store, "point_learning_records") == []
    assert rows(env.store, "mastery_off_course_queue") == []
    assert env.store.load(course.path_id).model_dump() == before
    assert all("<course_name>\n\n</course_name>" in call["prompt"] for call in env.extraction)
    assert rows(env.store, "mastery_judgement_runs")[0]["success"] == 1


@pytest.mark.asyncio
async def test_accounts_cannot_read_finish_or_revoke_each_others_unbound_work(unbound, make_user):
    from deeptutor.access.account import account_context
    from deeptutor.learning.earlier_turns import EarlierTurnReader

    env = unbound
    first = await env.send()
    await env.drain()
    original = rows(env.store, "off_course_learning_records")[0]
    foreign_task = {**rows(env.store, "student_off_course_turns")[0], "course_id": None}
    second_user = make_user("synthetic-other-student", role="admin")
    with account_context(second_user.id):
        second_store, second_session = await env.add_account()
        await env.send(session_id=second_session["id"])
        await env.drain()
        assert await EarlierTurnReader.read(env.session["id"], first["id"]) is None
        assert second_store._application.learning_job_progress(original["path_id"]) is None
        assert (
            second_store._application.read_off_course_point_records(
                original["path_id"], original["kp_id"]
            )
            == []
        )
        assert (
            second_store._application.finish_off_course(
                foreign_task, point_name="forged", point_scope="forged"
            )
            is None
        )
        second_store._application.delete_turns(session_id=env.session["id"], turn_ids=[first["id"]])
        own = [
            r
            for r in rows(second_store, "off_course_learning_records")
            if r["user_id"] == second_user.id
        ]
        assert len(own) == 1 and own[0]["user_id"] == second_user.id
        assert own[0]["kp_id"] != original["kp_id"]
        index = TraitStore(second_store._database, scope=second_store.scope).summary_context(
            record_limit=80
        )
        assert {r["session_id"] for r in index["index"]} == {second_session["id"]}
        assert [
            r["success"]
            for r in rows(second_store, "mastery_judgement_runs")
            if r["user_id"] == second_user.id
        ] == [1]
    assert [
        r
        for r in rows(env.store, "off_course_learning_records")
        if r["user_id"] == env.store.scope.user_id
    ] == [original]


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["finish_database", "submit", "background"])
async def test_learning_failures_preserve_saved_answer_and_done(unbound, monkeypatch, failure):
    env = unbound

    def unavailable(*args, **kwargs):
        raise sqlite3.OperationalError("synthetic learning database failure")

    if failure == "finish_database":
        from deeptutor.learning.application import LearningApplication

        monkeypatch.setattr(LearningApplication, "finish_turn", unavailable)
    elif failure == "submit":
        monkeypatch.setattr(ConditionJobs.shared(), "submit", unavailable)
    else:
        env.extract_responses.append(RuntimeError("synthetic background failure"))
    turn = await env.send()
    await env.drain()
    messages = await env.chat.get_messages(env.session["id"])
    assert [(m["role"], m["content"]) for m in messages] == [
        ("user", "请讲遍历列表求最大值。"),
        ("assistant", "从首项开始，逐个比较。"),
    ]
    assert (await env.chat.get_turn(turn["id"]))["status"] == "completed"
    assert rows(env.store, "student_off_course_turns")[0]["status"] == "pending"


@pytest.mark.asyncio
async def test_done_does_not_wait_for_background_recognition(unbound, monkeypatch):
    env = unbound
    jobs = ConditionJobs()
    entered = threading.Event()
    release = threading.Event()
    monkeypatch.setattr(ConditionJobs.shared(), "submit", jobs.submit)

    async def blocked_extract():
        entered.set()
        assert release.wait(10)
        return {"point_name": "列表求最大值", "scope": "遍历非空整数列表"}

    env.extract_responses.append(blocked_extract)
    try:
        turn = await env.send()
        assert await asyncio.to_thread(entered.wait, 10)
        assert not release.is_set()
        assert (await env.chat.get_turn(turn["id"]))["status"] == "completed"
        assert rows(env.store, "student_off_course_turns")[0]["status"] == "pending"
    finally:
        release.set()
        with jobs._lock:
            pending = tuple(jobs._pending)
        await asyncio.gather(*(asyncio.wrap_future(future) for future in pending))
        jobs._pool.shutdown(wait=True)
    assert rows(env.store, "mastery_judgement_runs")[0]["success"] == 1


@pytest.mark.asyncio
async def test_unbound_tables_have_no_workspace_or_course_columns_and_keep_constraints(unbound):
    env = unbound
    await env.send()
    await env.drain()
    with env.store._database.connect() as conn:
        queue = {r["name"] for r in conn.execute("PRAGMA table_info(student_off_course_turns)")}
        assert queue == {
            "id",
            "user_id",
            "session_id",
            "turn_id",
            "path_id",
            "status",
            "kp_id",
            "source_course_id",
            "source_path_id",
            "created_at",
        }
        ordinary = {r["name"] for r in conn.execute("PRAGMA table_info(point_learning_records)")}
        unbound_columns = {
            r["name"] for r in conn.execute("PRAGMA table_info(off_course_learning_records)")
        }
        assert unbound_columns == ordinary - {"course_id", "workspace_id"}
        with pytest.raises(sqlite3.IntegrityError, match="CHECK constraint failed"):
            conn.execute("UPDATE off_course_learning_records SET coverage=NULL")
        with pytest.raises(sqlite3.IntegrityError, match="UNIQUE constraint failed"):
            conn.execute(
                "INSERT INTO student_off_course_turns "
                "(user_id,session_id,turn_id,path_id,created_at) "
                "SELECT user_id,session_id,turn_id,path_id,created_at FROM student_off_course_turns"
            )
