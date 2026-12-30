"""Core judgment tests use synthetic students and local learning/session stores."""

from __future__ import annotations

import asyncio
from contextlib import contextmanager
import json
from types import SimpleNamespace

import pytest
import pytest_asyncio

from deeptutor.learning.condition_store import ConditionRecord
from deeptutor.learning.course_store import CourseStore
from deeptutor.learning.earlier_turns import EarlierTurnReader
from deeptutor.learning.mastery_judgement import (
    JudgementFormatError,
    JudgementTimeoutError,
    MasteryJudge,
    TooManyToolRoundsError,
    _ModelResult,
)
from deeptutor.learning.models import KnowledgePoint, LearningModule
from deeptutor.learning.service import LearningService
from deeptutor.learning.storage import LearningStore
from deeptutor.services.session.events import SessionScope
from deeptutor.services.session.ports import adapt_session_store
from deeptutor.services.session.sqlite_store import SQLiteSessionStore

CONDITIONS = ["用自己的步骤比较列表中的整数", "说明为什么最大值不会被漏掉"]


@pytest_asyncio.fixture
async def judgement_world(tmp_path, explicit_account, monkeypatch):
    import deeptutor.learning.earlier_turns as earlier_turns

    monkeypatch.setattr(
        "deeptutor.learning.mastery_judgement.ObjectiveConditions.enabled", lambda: True
    )
    scope = SessionScope(explicit_account.id, "judge-workspace")
    store = LearningStore(tmp_path / "learning", scope=scope)
    chat = SQLiteSessionStore(tmp_path / "conversations.sqlite3")
    reader = adapt_session_store(chat).reader
    monkeypatch.setattr(earlier_turns, "session_reader", lambda: reader)
    session = await chat.create_session(title="编的列表练习")
    course, _, _ = CourseStore(store).create_course(
        discipline="engineering",
        canonical_name="程序设计基础",
        user_id=explicit_account.id,
        session_id=session["id"],
    )
    progress = store.load(course.path_id)
    point = KnowledgePoint(
        id="list-maximum",
        name="遍历列表求最大值",
        type="procedure",
        module_id="chapter",
        objective_conditions=CONDITIONS.copy(),
        objective_conditions_status="ok",
        objective_conditions_version="v1",
        kind="program",
        weight="normal",
    )
    progress.modules = [
        LearningModule(id="chapter", name="列表", order=0, knowledge_points=[point])
    ]
    store.save(progress)
    learning = LearningService(store)

    async def add_turn(student: str, tutor: str = ""):
        turn = await chat.create_turn(session["id"], "tm_mastery")
        if tutor:
            await chat.add_message(session["id"], "assistant", tutor)
        await chat.add_message(
            session["id"],
            "user",
            student,
            metadata={"turn_id": turn["id"]},
        )
        return turn

    yield SimpleNamespace(
        store=store,
        learning=learning,
        chat=chat,
        course=course,
        add_turn=add_turn,
        reader=reader,
    )


def answer(*criteria, self_reports=()):
    return json.dumps(
        {
            "points": [
                {
                    "kp_id": "list-maximum",
                    "criteria": list(criteria),
                    "open_misconceptions": [],
                }
            ],
            "self_reports": list(self_reports),
        },
        ensure_ascii=False,
    )


def criterion(index, verdict, quote=None, *, independent=None, misconception=None):
    return {
        "index": index,
        "verdict": verdict,
        "independent": independent,
        "session_id": None,
        "turn_id": None,
        "quote": quote,
        "evidence": "学生给出了可核对的步骤。" if verdict != "no_evidence" else None,
        "misconception": misconception,
        "corrects": None,
        "next_check": "换一组整数再做一次。" if verdict != "no_evidence" else None,
    }


def turn_entry(turn, index, verdict, quote, *, independent=None, misconception=None, corrects=None):
    entry = criterion(index, verdict, quote, independent=independent, misconception=misconception)
    entry["session_id"] = turn["session_id"]
    entry["turn_id"] = turn["id"]
    entry["corrects"] = corrects
    return entry


async def use_answer(monkeypatch, output, *, read_turns=None):
    async def fake_call(self, *_args, **_kwargs):
        return _ModelResult(output, read_turns or {}, 0, 18)

    monkeypatch.setattr(MasteryJudge, "_call_model", fake_call)


@pytest.mark.asyncio
async def test_bad_quote_is_rejected_while_other_condition_is_saved(judgement_world, monkeypatch):
    world = judgement_world
    turn = await world.add_turn("先把 8 设为最大值，再比较后面的每个数。")
    await use_answer(
        monkeypatch,
        answer(
            criterion(1, "met", "先把 8 设为最大值", independent=True),
            criterion(2, "met", "凭空补出的原话", independent=True),
        ),
    )
    outcome = await MasteryJudge(world.learning).judge_turn(
        path_id=world.course.path_id,
        session_id=turn["session_id"],
        turn_id=turn["id"],
        kp_ids=["list-maximum"],
    )
    assert outcome.points[0].accepted_entries == 1
    assert outcome.points[0].rejected_entries == 1
    records = world.learning.condition_records.records("list-maximum", "v1")
    assert [(row.condition_number, row.learner_quote) for row in records] == [
        ("1", "先把 8 设为最大值")
    ]


@pytest.mark.asyncio
async def test_invalid_json_and_missing_point_do_not_write(judgement_world, monkeypatch):
    world = judgement_world
    turn = await world.add_turn("我会比较整数。")
    for output in ("not json", json.dumps({"points": [], "self_reports": []})):
        await use_answer(monkeypatch, output)
        with pytest.raises(JudgementFormatError):
            await MasteryJudge(world.learning).judge_turn(
                path_id=world.course.path_id,
                session_id=turn["session_id"],
                turn_id=turn["id"],
                kp_ids=["list-maximum"],
            )
    assert world.learning.condition_records.records("list-maximum", "v1") == []


@pytest.mark.asyncio
async def test_timeout_has_distinct_error_and_writes_nothing(judgement_world, monkeypatch):
    world = judgement_world
    turn = await world.add_turn("先比较每个整数。")

    async def timeout(*_args, **_kwargs):
        raise asyncio.TimeoutError

    monkeypatch.setattr(MasteryJudge, "_call_model", timeout)
    with pytest.raises(JudgementTimeoutError):
        await MasteryJudge(world.learning).judge_turn(
            path_id=world.course.path_id,
            session_id=turn["session_id"],
            turn_id=turn["id"],
            kp_ids=["list-maximum"],
        )
    assert world.learning.condition_records.records("list-maximum", "v1") == []


@pytest.mark.asyncio
async def test_self_report_is_saved_without_changing_mastery(judgement_world, monkeypatch):
    world = judgement_world
    turn = await world.add_turn("这两种比较我以前都学过。")
    await use_answer(
        monkeypatch,
        answer(
            criterion(1, "no_evidence"),
            criterion(2, "no_evidence"),
            self_reports=[
                {"kp_id": "list-maximum", "index": None, "quote": "这两种比较我以前都学过。"}
            ],
        ),
    )
    result = await MasteryJudge(world.learning).judge_turn(
        path_id=world.course.path_id,
        session_id=turn["session_id"],
        turn_id=turn["id"],
        kp_ids=["list-maximum"],
    )
    assert result.points[0].mastery_before == result.points[0].mastery_after == "unassessed"
    from tests.learning.test_condition_records import saved_reports

    assert saved_reports(world.learning.condition_records, "list-maximum")[0]["learner_quote"] == (
        "这两种比较我以前都学过。"
    )


@pytest.mark.asyncio
async def test_disabled_switch_does_not_call_judgement_model(judgement_world, monkeypatch):
    world = judgement_world
    turn = await world.add_turn("我会比较整数。")
    monkeypatch.setattr(
        "deeptutor.learning.mastery_judgement.ObjectiveConditions.enabled", lambda: False
    )

    async def forbidden(*_args, **_kwargs):
        pytest.fail("model must not run while the student-model switch is off")

    monkeypatch.setattr(MasteryJudge, "_call_model", forbidden)
    outcome = await MasteryJudge(world.learning).judge_turn(
        path_id=world.course.path_id,
        session_id=turn["session_id"],
        turn_id=turn["id"],
        kp_ids=["list-maximum"],
    )
    assert outcome.usage_source == "disabled"
    assert world.learning.condition_records.records("list-maximum", "v1") == []


@pytest.mark.asyncio
async def test_read_turn_returns_real_student_text_and_previous_tutor_reply(
    judgement_world,
):
    world = judgement_world
    earlier = await world.add_turn("我先把第一个数当作最大值。", tutor="先从第一个数开始。")
    await world.chat.update_turn_status(earlier["id"], "completed")
    current = await world.add_turn("我会继续比较。")
    await world.chat.update_turn_status(current["id"], "completed")
    tool_reply = await MasteryJudge(world.learning)._read_call(
        {
            "id": "read-previous",
            "name": "read_turn",
            "arguments": json.dumps(
                {"session_id": earlier["session_id"], "turn_id": earlier["id"]}
            ),
        },
        await EarlierTurnReader.read_for_judgement(current["session_id"], current["id"]),
        {(earlier["session_id"], earlier["id"])},
        {},
    )
    payload = json.loads(tool_reply["content"])
    assert payload["student"] == "我先把第一个数当作最大值。"
    assert payload["tutor"] == "先从第一个数开始。"


@pytest.mark.asyncio
async def test_fifth_tool_round_fails_before_any_record_is_written(judgement_world, monkeypatch):
    from types import SimpleNamespace

    import deeptutor.learning.mastery_judgement as module

    world = judgement_world
    turn = await world.add_turn("先比较每个整数。")
    monkeypatch.setattr(
        module,
        "get_llm_config",
        lambda: SimpleNamespace(
            model="test-judge",
            api_key="synthetic",
            base_url=None,
            api_version=None,
            binding="openai",
            extra_headers=None,
            reasoning_effort="low",
            wire_api="auto",
            api_format="auto",
            max_tokens=500,
        ),
    )

    class Stream:
        def __init__(self, index):
            self.index = index

        def __aiter__(self):
            return self

        async def __anext__(self):
            if self.index:
                raise StopAsyncIteration
            self.index += 1
            return SimpleNamespace(
                choices=[
                    SimpleNamespace(
                        delta=SimpleNamespace(
                            content=None,
                            tool_calls=[
                                SimpleNamespace(
                                    index=0,
                                    id=f"tool-{id(self)}",
                                    function=SimpleNamespace(
                                        name="read_turn",
                                        arguments=json.dumps(
                                            {
                                                "session_id": turn["session_id"],
                                                "turn_id": turn["id"],
                                            }
                                        ),
                                    ),
                                )
                            ],
                        )
                    )
                ]
            )

        async def close(self):
            return None

    class Completions:
        async def create(self, **_kwargs):
            return Stream(0)

    monkeypatch.setattr(
        module,
        "build_openai_client",
        lambda _config: SimpleNamespace(chat=SimpleNamespace(completions=Completions())),
    )
    with pytest.raises(TooManyToolRoundsError):
        await MasteryJudge(world.learning).judge_turn(
            path_id=world.course.path_id,
            session_id=turn["session_id"],
            turn_id=turn["id"],
            kp_ids=["list-maximum"],
        )
    assert world.learning.condition_records.records("list-maximum", "v1") == []


@pytest.mark.asyncio
async def test_prompt_strips_source_comments_and_excludes_about_me(judgement_world, monkeypatch):
    world = judgement_world
    turn = await world.add_turn("我能说明最大值的更新过程。")
    seen = {}

    async def capture(self, system, user, *_args, **_kwargs):
        seen["system"] = system
        seen["user"] = user
        return _ModelResult(
            answer(
                criterion(1, "met", "我能说明最大值的更新过程", independent=True),
                criterion(2, "no_evidence"),
            ),
            {},
            0,
            20,
        )

    monkeypatch.setattr(MasteryJudge, "_call_model", capture)
    await MasteryJudge(world.learning).judge_turn(
        path_id=world.course.path_id,
        session_id=turn["session_id"],
        turn_id=turn["id"],
        kp_ids=["list-maximum"],
    )
    assert "<!--" not in seen["system"]
    assert "关于我" not in seen["user"]
    assert "用自己的步骤比较列表中的整数" in seen["user"]


@pytest.mark.asyncio
async def test_earlier_quote_is_rejected_until_that_turn_was_read(judgement_world, monkeypatch):
    world = judgement_world
    earlier = await world.add_turn("我从 4 开始，每次遇到更大的数就更新。")
    await world.chat.update_turn_status(earlier["id"], "completed")
    current = await world.add_turn("这次我没有给出新的步骤。")
    old_record = ConditionRecord(
        "list-maximum",
        "v1",
        "1",
        CONDITIONS[0],
        "met",
        "independent",
        "我从 4 开始，每次遇到更大的数就更新。",
        "学生给出逐项比较步骤。",
        earlier["session_id"],
        earlier["id"],
        "2026-12-01",
        1.0,
        1.0,
        "换一组数字继续比较。",
    )
    untouched_record = ConditionRecord(
        "list-maximum",
        "v1",
        "2",
        CONDITIONS[1],
        "met",
        "prompted",
        "我从 4 开始，每次遇到更大的数就更新。",
        "学生说明了更新后的比较。",
        earlier["session_id"],
        earlier["id"],
        "2026-12-01",
        1.0,
        1.0,
        "说明遍历结束时的结论。",
    )
    world.learning.condition_records.replace_turn(
        [old_record, untouched_record], conditions=CONDITIONS, now=1.0
    )
    output = answer(
        turn_entry(
            earlier,
            1,
            "not_met",
            "我从 4 开始，每次遇到更大的数就更新。",
        ),
        criterion(2, "no_evidence"),
    )
    await use_answer(monkeypatch, output)
    first = await MasteryJudge(world.learning).judge_turn(
        path_id=world.course.path_id,
        session_id=current["session_id"],
        turn_id=current["id"],
        kp_ids=["list-maximum"],
    )
    assert first.points[0].rejected_entries == 1
    assert world.learning.condition_records.records("list-maximum", "v1")[0].result == "met"

    read = await EarlierTurnReader.read_for_judgement(earlier["session_id"], earlier["id"])
    await use_answer(monkeypatch, output, read_turns={(earlier["session_id"], earlier["id"]): read})
    second = await MasteryJudge(world.learning).judge_turn(
        path_id=world.course.path_id,
        session_id=current["session_id"],
        turn_id=current["id"],
        kp_ids=["list-maximum"],
    )
    assert second.revised_earlier_turn
    changed = world.learning.condition_records.records("list-maximum", "v1")
    assert {row.condition_number: row.result for row in changed} == {
        "1": "not_met",
        "2": "met",
    }


@pytest.mark.asyncio
async def test_misconception_is_opened_then_marked_corrected(judgement_world, monkeypatch):
    world = judgement_world
    first = await world.add_turn("最大值只要看列表最后一个数。")
    idea = "把列表最后一个数当作最大值"
    await use_answer(
        monkeypatch,
        answer(
            criterion(
                1,
                "not_met",
                "最大值只要看列表最后一个数。",
                misconception=idea,
            ),
            criterion(2, "no_evidence"),
        ),
    )
    await MasteryJudge(world.learning).judge_turn(
        path_id=world.course.path_id,
        session_id=first["session_id"],
        turn_id=first["id"],
        kp_ids=["list-maximum"],
    )
    assert (
        world.learning.condition_records.open_misconceptions("list-maximum", "v1")[0]["text"]
        == idea
    )
    await world.chat.update_turn_status(first["id"], "completed")

    second = await world.add_turn("遍历每项，只有更大的数才替换当前最大值。")
    corrected_output = json.loads(
        answer(
            turn_entry(
                second,
                1,
                "met",
                "遍历每项，只有更大的数才替换当前最大值。",
                independent=True,
                corrects=idea,
            ),
            criterion(2, "no_evidence"),
        )
    )
    corrected_output["points"][0]["open_misconceptions"] = [{"text": idea, "status": "corrected"}]
    await use_answer(monkeypatch, json.dumps(corrected_output, ensure_ascii=False))
    await MasteryJudge(world.learning).judge_turn(
        path_id=world.course.path_id,
        session_id=second["session_id"],
        turn_id=second["id"],
        kp_ids=["list-maximum"],
    )
    assert world.learning.condition_records.open_misconceptions("list-maximum", "v1") == []


@pytest.mark.asyncio
async def test_missing_conditions_are_reported_without_model_call(judgement_world, monkeypatch):
    world = judgement_world
    turn = await world.add_turn("我还没有对这个知识点给出答案。")
    progress = world.store.load(world.course.path_id)
    progress.modules[0].knowledge_points[0].objective_conditions = []
    world.store.save(progress)

    async def forbidden(*_args, **_kwargs):
        pytest.fail("missing conditions cannot be judged")

    monkeypatch.setattr(MasteryJudge, "_call_model", forbidden)
    outcome = await MasteryJudge(world.learning).judge_turn(
        path_id=world.course.path_id,
        session_id=turn["session_id"],
        turn_id=turn["id"],
        kp_ids=["list-maximum"],
    )
    assert outcome.points[0].status == "missing_conditions"


@pytest.mark.asyncio
@pytest.mark.parametrize("has_override", [True, False])
async def test_task_model_override_or_default_is_used_for_agentic_call(
    judgement_world, monkeypatch, has_override
):
    import deeptutor.learning.mastery_judgement as module

    world = judgement_world
    turn = await world.add_turn("我从首项开始逐个比较。")
    chosen = SimpleNamespace(
        model="synthetic-task-model",
        api_key="synthetic-key",
        base_url="https://model.invalid",
        api_version=None,
        binding="openai",
        extra_headers=None,
        reasoning_effort="low",
        wire_api="auto",
        api_format="auto",
        temperature=0.1,
        max_tokens=333,
    )
    observed = {}

    @contextmanager
    def scope(kind):
        from deeptutor.services.model_selection.tasks import TaskKind

        observed["kind"] = kind
        yield chosen if has_override else None

    class Response:
        def __aiter__(self):
            async def chunks():
                yield SimpleNamespace(
                    choices=[
                        SimpleNamespace(
                            finish_reason="stop",
                            delta=SimpleNamespace(
                                content='{"points":[],"self_reports":[]}', tool_calls=None
                            ),
                        )
                    ]
                )

            return chunks()

        async def close(self):
            return None

    class Completions:
        async def create(self, **kwargs):
            observed["request"] = kwargs
            return Response()

    monkeypatch.setattr(module, "task_llm_scope", scope)
    monkeypatch.setattr(module, "get_llm_config", lambda: chosen)
    client = SimpleNamespace(chat=SimpleNamespace(completions=Completions()))

    def build_client(client_config):
        observed["client_config"] = client_config
        return client

    monkeypatch.setattr(module, "build_openai_client", build_client)
    await MasteryJudge(world.learning)._call_model(
        "system",
        "user",
        await EarlierTurnReader.read_for_judgement(turn["session_id"], turn["id"]),
        [],
        world.learning.condition_records,
        world.course.path_id,
    )
    from deeptutor.services.model_selection.tasks import TaskKind

    assert observed["kind"] == TaskKind.MASTERY_JUDGEMENT
    assert observed["request"]["model"] == chosen.model
    assert observed["request"]["tools"] == [module.READ_TURN_SCHEMA]
    assert observed["request"]["tool_choice"] == "auto"
    assert observed["request"]["stream"] is True


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "case,error",
    [
        ("root", "no points list"),
        ("self_reports", "no self_reports list"),
        ("criteria", "Point output is incomplete"),
        ("criterion", "Criterion output is malformed"),
        ("range", "index is out of range"),
        ("verdict", "Unknown criterion verdict"),
        ("independent", "independent boolean"),
        ("session_type", "Invalid session_id"),
        ("turn_type", "Invalid turn_id"),
        ("evidence", "Evidence fields are incomplete"),
        ("empty_with_evidence", "null evidence fields"),
        ("not_met_independent", "Not-met entries cannot"),
        ("empty_independent", "No-evidence entries cannot"),
        ("session_only", "both identifiers"),
        ("turn_only", "both identifiers"),
        ("missing_criterion", "missing a criterion"),
        ("idea", "Misconception status is malformed"),
        ("report", "Self-report is malformed"),
        ("report_point", "Self-report point or index is invalid"),
        ("report_index", "Self-report point or index is invalid"),
        ("open_ideas", "Open misconception list is incomplete"),
    ],
)
async def test_invalid_provider_shapes_fail_without_saving_evidence(
    judgement_world, monkeypatch, case, error
):
    world = judgement_world
    turn = await world.add_turn("我逐个比较整数。")
    payload = json.loads(
        answer(
            criterion(1, "met", "我逐个比较整数。", independent=True),
            criterion(2, "no_evidence"),
        )
    )
    point = payload["points"][0]
    entry = point["criteria"][0]
    if case == "root":
        payload = []
    elif case == "self_reports":
        payload.pop("self_reports")
    elif case == "criteria":
        point["criteria"] = {}
    elif case == "criterion":
        point["criteria"][0] = None
    elif case == "range":
        entry["index"] = 99
    elif case == "verdict":
        entry["verdict"] = "invented"
    elif case == "independent":
        entry["independent"] = "yes"
    elif case == "session_type":
        entry["session_id"] = 3
    elif case == "turn_type":
        entry["turn_id"] = 3
    elif case == "evidence":
        entry["quote"] = ""
    elif case == "empty_with_evidence":
        point["criteria"][1]["quote"] = "nonempty"
    elif case == "not_met_independent":
        entry["verdict"] = "not_met"
    elif case == "empty_independent":
        point["criteria"][1]["independent"] = False
    elif case == "session_only":
        entry["session_id"] = turn["session_id"]
    elif case == "turn_only":
        entry["turn_id"] = turn["id"]
    elif case == "missing_criterion":
        point["criteria"].pop()
    elif case in ("idea", "open_ideas"):
        point["open_misconceptions"] = [
            {
                "text": "编的错误想法",
                "status": "invented" if case == "idea" else "no_evidence",
            }
        ]
    elif case == "report":
        payload["self_reports"] = [None]
    else:
        payload["self_reports"] = [
            {
                "kp_id": "other" if case == "report_point" else "list-maximum",
                "index": 99 if case == "report_index" else None,
                "quote": "我逐个比较整数。",
            }
        ]
    await use_answer(monkeypatch, json.dumps(payload))
    with pytest.raises(JudgementFormatError, match=error):
        await MasteryJudge(world.learning).judge_turn(
            path_id=world.course.path_id,
            session_id=turn["session_id"],
            turn_id=turn["id"],
            kp_ids=["list-maximum"],
        )
    assert world.learning.condition_records.records("list-maximum", "v1") == []


@pytest.mark.asyncio
@pytest.mark.parametrize("missing", ["turn", "path", "point"])
async def test_unavailable_inputs_are_not_judged(judgement_world, missing):
    world = judgement_world
    turn = await world.add_turn("我逐个比较。")
    with pytest.raises(JudgementFormatError, match="unavailable"):
        await MasteryJudge(world.learning).judge_turn(
            path_id="missing" if missing == "path" else world.course.path_id,
            session_id=turn["session_id"],
            turn_id="missing" if missing == "turn" else turn["id"],
            kp_ids=["missing" if missing == "point" else "list-maximum"],
        )
    assert world.learning.condition_records.records("list-maximum", "v1") == []


@pytest.mark.asyncio
async def test_no_evidence_revision_requires_a_read_turn_and_removes_only_that_condition(
    judgement_world, monkeypatch
):
    world = judgement_world
    earlier = await world.add_turn("我逐个比较。")
    await use_answer(
        monkeypatch,
        answer(
            criterion(1, "met", "我逐个比较。", independent=True),
            criterion(2, "no_evidence"),
        ),
    )
    judge = MasteryJudge(world.learning)
    await judge.judge_turn(
        path_id=world.course.path_id,
        session_id=earlier["session_id"],
        turn_id=earlier["id"],
        kp_ids=["list-maximum"],
    )
    await world.chat.update_turn_status(earlier["id"], "completed")
    current = await world.add_turn("我只是复述了讲解。")
    revision = criterion(1, "no_evidence")
    revision.update(session_id=earlier["session_id"], turn_id=earlier["id"])
    text = answer(revision, criterion(2, "no_evidence"))
    await use_answer(monkeypatch, text)
    first = await judge.judge_turn(
        path_id=world.course.path_id,
        session_id=current["session_id"],
        turn_id=current["id"],
        kp_ids=["list-maximum"],
    )
    assert first.points[0].rejected_entries == 1
    assert len(world.learning.condition_records.records("list-maximum", "v1")) == 1
    await use_answer(
        monkeypatch,
        text,
        read_turns={
            (earlier["session_id"], earlier["id"]): await EarlierTurnReader.read_for_judgement(
                earlier["session_id"], earlier["id"]
            )
        },
    )
    second = await judge.judge_turn(
        path_id=world.course.path_id,
        session_id=current["session_id"],
        turn_id=current["id"],
        kp_ids=["list-maximum"],
    )
    assert second.revised_earlier_turn
    assert world.learning.condition_records.records("list-maximum", "v1") == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "arguments,name",
    [
        ("not json", "read_turn"),
        ("[]", "read_turn"),
        ("{}", "unknown"),
        ("{}", "read_turn"),
        ('{"session_id":"foreign","turn_id":"foreign"}', "read_turn"),
    ],
)
async def test_bad_tool_requests_return_an_error_without_leaking_text(
    judgement_world, arguments, name
):
    world = judgement_world
    turn = await world.add_turn("我逐个比较。")
    reply = await MasteryJudge(world.learning)._read_call(
        {"id": "invented", "name": name, "arguments": arguments},
        await EarlierTurnReader.read_for_judgement(turn["session_id"], turn["id"]),
        set(),
        {},
    )
    assert "error" in json.loads(reply["content"])
    assert "我逐个比较" not in reply["content"]
