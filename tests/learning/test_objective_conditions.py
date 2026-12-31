"""Conditions are checked independently and survive the existing learning-store round trip."""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from deeptutor.learning import objective_conditions
from deeptutor.learning.models import KnowledgePoint, LearningModule, LearningProgress
from deeptutor.learning.point_objective import PointObjective
from deeptutor.learning.storage import LearningStore
from deeptutor.services.config.model_catalog import get_model_catalog_service
from deeptutor.services.config.runtime_settings import (
    RuntimeSettingsService,
    get_runtime_settings_service,
)

pytestmark = pytest.mark.real_llm_resolver

CONDITIONS = ["给定非空整数列表，写出返回最大值的循环。", "逐轮列出循环变量的值，说明返回结果。"]
PASS = {"found": False, "findings": []}
FINDING = {
    "found": True,
    "findings": [
        {
            "condition": 1,
            "performance_a": "只对正整数从零开始累积最大值。",
            "performance_b": "从列表首项开始，能处理全为负数的列表。",
            "why_both_satisfy": "没有说明整数列表是否包含负数。",
        }
    ],
}


@pytest.fixture
def configured(mu_isolated_root, explicit_account, monkeypatch):
    settings = get_runtime_settings_service()
    settings.save_system({"student_model_enabled": True})
    service = get_model_catalog_service()
    catalog = service.load()
    task = catalog["services"]["task"]
    task.update(
        {
            "profiles": [
                {
                    "id": "conditions",
                    "name": "Synthetic provider",
                    "binding": "custom",
                    "base_url": "https://model.invalid/v1",
                    "api_key": "synthetic-key",
                    "models": [
                        {"id": "write", "model": "synthetic-writer", "reasoning_effort": "low"},
                        {"id": "check", "model": "synthetic-checker", "reasoning_effort": "high"},
                    ],
                }
            ],
            "active_profile_id": "conditions",
            "active_model_id": "write",
            "overrides": {
                f"objective_conditions_{step}": {
                    "mode": "profiles",
                    "active_profile_id": "conditions",
                    "active_model_id": model,
                }
                for step, model in [("write", "write"), ("check", "check")]
            },
        }
    )
    service.save(catalog)
    calls = []

    def script(*responses):
        remaining = iter(responses)

        async def complete(config, **kwargs):
            calls.append((config, kwargs))
            response = next(remaining)
            if isinstance(response, Exception):
                raise response
            return (
                response if isinstance(response, str) else json.dumps(response, ensure_ascii=False)
            )

        monkeypatch.setattr(objective_conditions, "complete_with_config", complete)

    return script, calls


def point(**values):
    return KnowledgePoint(
        id="loops", name="遍历列表求最大值", type="procedure", module_id="chapter", **values
    )


async def write(target):
    return await objective_conditions.ObjectiveConditions.write(
        target,
        course_name="程序设计",
        chapter="列表循环",
        prerequisites=["变量赋值", "整数比较"],
        course_goal="能编写处理整数列表的程序",
        book_excerpt="编的课本片段：列表可以包含负整数。",
    )


def round_trip(tmp_path, target):
    store = LearningStore(tmp_path / "learning")
    store.save(
        LearningProgress(
            book_id="course",
            modules=[
                LearningModule(id="chapter", name="列表循环", order=0, knowledge_points=[target])
            ],
        )
    )
    return store.load("course").modules[0].knowledge_points[0]


@pytest.mark.asyncio
async def test_bad_format_is_returned_with_previous_conditions_then_accepted(configured, tmp_path):
    script, calls = configured
    script(
        {"conditions": ["分成两句。第二句。", "列出循环变量。"]}, {"conditions": CONDITIONS}, PASS
    )
    target = point()

    assert await write(target) == "ok"

    saved = round_trip(tmp_path, target)
    assert saved.objective_conditions == CONDITIONS
    assert saved.objective_conditions_status == "ok"
    revision = calls[1][1]["prompt"]
    assert "第 1 条条件" in revision
    assert "分成两句。第二句。" in revision
    assert [config.model for config, _ in calls] == [
        "synthetic-writer",
        "synthetic-writer",
        "synthetic-checker",
    ]
    assert [config.reasoning_effort for config, _ in calls] == ["low", "low", "high"]
    assert "编的课本片段" in calls[0][1]["prompt"]
    assert "整数比较" in calls[0][1]["prompt"]
    assert "<prerequisites>\n变量赋值\n整数比较\n</prerequisites>" in calls[0][1]["prompt"]
    assert "能编写处理整数列表的程序" in calls[0][1]["prompt"]
    # A course point is bounded by its chapter, so it is sent no scope of its own.
    assert "<point_scope>\n\n</point_scope>" in calls[0][1]["prompt"]
    assert 'Return JSON only: {"conditions": ["...", "..."]}' in calls[0][1]["prompt"]
    assert '{"found": true|false, "findings": [' in calls[-1][1]["prompt"]
    assert all("messages" not in arguments for _, arguments in calls)


@pytest.mark.asyncio
async def test_both_performances_and_previous_conditions_reach_the_writer(configured):
    script, calls = configured
    revised = ["给定含负数的非空整数列表，从首项开始逐项比较并返回最大值。", CONDITIONS[1]]
    script({"conditions": CONDITIONS}, FINDING, {"conditions": revised}, PASS)
    target = point()

    assert await write(target) == "ok"
    assert target.objective_conditions == revised
    revision = calls[2][1]["prompt"]
    assert CONDITIONS[0] in revision
    for key in ("performance_a", "performance_b", "why_both_satisfy"):
        assert FINDING["findings"][0][key] in revision
    assert [config.model for config, _ in calls] == [
        "synthetic-writer",
        "synthetic-checker",
        "synthetic-writer",
        "synthetic-checker",
    ]


@pytest.mark.parametrize("failure", ["format", "double_standard", "incomplete"])
@pytest.mark.asyncio
async def test_four_writes_are_saved_as_needs_rewrite_and_retried(configured, tmp_path, failure):
    script, calls = configured
    conditions = ["写出循环。"] if failure == "format" else CONDITIONS
    responses = []
    for _ in range(4):
        responses.append({"conditions": conditions})
        if failure != "format":
            responses.append(FINDING if failure == "double_standard" else {"found": False})
    script(*responses)
    target = point()

    assert await write(target) == "needs_rewrite"
    saved = round_trip(tmp_path, target)
    assert saved.objective_conditions == conditions
    assert saved.objective_conditions_status == "needs_rewrite"
    assert sum(config.model == "synthetic-writer" for config, _ in calls) == 4
    if failure == "incomplete":
        assert "检查输出不完整" in calls[2][1]["prompt"]

    script({"conditions": CONDITIONS}, PASS)
    assert await write(saved) == "ok"
    assert saved.objective_conditions_status == "ok"


@pytest.mark.parametrize(
    "checked",
    [
        {},
        [],
        {"found": 0, "findings": []},
        {"found": False, "findings": {}},
        {"found": True, "findings": []},
        {"found": False, "findings": FINDING["findings"]},
        *[
            {"found": True, "findings": [{**FINDING["findings"][0], key: value}]}
            for key, value in [
                ("condition", True),
                ("condition", 0),
                ("condition", 3),
                ("performance_a", ""),
                ("performance_b", None),
                ("why_both_satisfy", " "),
            ]
        ],
        {"found": True, "findings": [{"condition": 1}]},
        {"found": True, "findings": ["not a finding"]},
        "bad JSON",
        TimeoutError("synthetic checker timeout"),
    ],
)
@pytest.mark.asyncio
async def test_incomplete_check_is_returned_for_rewrite(configured, checked):
    script, calls = configured
    script({"conditions": CONDITIONS}, checked, {"conditions": CONDITIONS}, PASS)
    target = point()

    assert await write(target) == "ok"
    assert target.objective_conditions == CONDITIONS
    assert "检查输出不完整" in calls[2][1]["prompt"]


@pytest.mark.parametrize(
    "response",
    [
        TimeoutError("synthetic timeout"),
        RuntimeError("synthetic failure"),
        "bad JSON",
        {},
        [],
        {"conditions": "text"},
        {"conditions": [3, "写出循环。"]},
    ],
)
@pytest.mark.asyncio
async def test_failed_write_preserves_the_previous_point_and_can_retry(configured, response):
    script, _ = configured
    script(response)
    target = point(
        objective_conditions=["原来的条件。"], objective_conditions_status="needs_rewrite"
    )
    before = target.model_dump()

    assert await write(target) == "not_written"
    assert target.model_dump() == before

    script({"conditions": CONDITIONS}, PASS)
    assert await write(target) == "ok"


@pytest.mark.asyncio
async def test_a_failed_rewrite_does_not_replace_preexisting_conditions(configured):
    script, _ = configured
    script({"conditions": CONDITIONS}, FINDING, TimeoutError("rewrite timed out"))
    target = point()

    assert await write(target) == "not_written"
    assert target.objective_conditions == []
    assert target.objective_conditions_status is None


@pytest.mark.asyncio
async def test_disabled_module_leaves_old_and_new_data_untouched(configured, tmp_path):
    script, calls = configured
    script()
    get_runtime_settings_service().save_system({"student_model_enabled": False})
    for index, target in enumerate(
        [
            point(learning_objective="写出求最大值的循环。"),
            point(objective_conditions=CONDITIONS, objective_conditions_status="ok"),
        ]
    ):
        before = target.model_dump()
        assert await write(target) == "disabled"
        assert round_trip(tmp_path / str(index), target).model_dump() == before
    assert calls == []
    legacy = point().model_dump()
    assert "objective_conditions" not in legacy
    assert "objective_conditions_status" not in legacy


@pytest.mark.asyncio
async def test_accepted_conditions_are_not_rewritten(configured):
    script, calls = configured
    script()
    target = point(objective_conditions=CONDITIONS, objective_conditions_status="ok")

    assert await write(target) == "ok"
    assert target.objective_conditions == CONDITIONS
    assert calls == []


@pytest.mark.asyncio
async def test_fenced_json_is_accepted_for_both_models(configured):
    script, _ = configured
    script(
        "```json\n" + json.dumps({"conditions": CONDITIONS}) + "\n```",
        "```json\n" + json.dumps(PASS) + "\n```",
    )
    target = point()
    assert await write(target) == "ok"
    assert target.objective_conditions == CONDITIONS
    assert isinstance(target.objective_conditions_version, str)
    assert target.objective_conditions_version


@pytest.mark.asyncio
async def test_without_task_overrides_both_steps_run_on_the_default_model(configured, monkeypatch):
    script, calls = configured
    service = get_model_catalog_service()
    catalog = service.load()
    catalog["services"]["task"] = {"profiles": [], "mode": "inherit"}
    service.save(catalog)
    default = SimpleNamespace(model="synthetic-default")
    monkeypatch.setattr(objective_conditions, "get_llm_config", lambda: default)
    script({"conditions": CONDITIONS}, PASS)
    target = point()

    assert await write(target) == "ok"
    assert [config.model for config, _ in calls] == ["synthetic-default", "synthetic-default"]


@pytest.mark.asyncio
async def test_a_default_model_without_a_name_writes_nothing(configured, monkeypatch):
    _, calls = configured
    service = get_model_catalog_service()
    catalog = service.load()
    catalog["services"]["task"] = {"profiles": [], "mode": "inherit"}
    service.save(catalog)
    monkeypatch.setattr(objective_conditions, "get_llm_config", lambda: SimpleNamespace(model=" "))
    target = point()

    assert await write(target) == "not_written"
    assert target.objective_conditions == []
    assert calls == []


@pytest.mark.parametrize(
    "conditions",
    [
        None,
        "写出循环",
        [],
        ["写出循环。"],
        ["写出循环。"] * 6,
        ["", "写出循环。"],
        [" ", "写出循环。"],
        [None, "写出循环。"],
        ["写" * 201, "写出循环。"],
        ["写出\n循环。", "写出循环。"],
        ["写出\r循环。", "写出循环。"],
        ["写出循环。再计算结果。", "写出循环。"],
        ["Write a loop. then list its variable values.", "Return the largest integer."],
    ],
)
def test_condition_format_problems_are_one_sentence(conditions):
    problem = PointObjective.conditions_problem(conditions)
    assert problem is not None
    assert problem.endswith("。")
    assert problem.count("。") == 1


@pytest.mark.parametrize("conditions", [CONDITIONS, ["写" * 200, "列出值。"], ["列出值。"] * 5])
def test_well_formed_conditions_pass_without_repair(conditions):
    assert PointObjective.conditions_problem(conditions) is None


@pytest.mark.parametrize("override,expected", [(None, False), ("true", True), ("false", False)])
def test_student_model_setting_defaults_off_and_exports_without_persisting_override(
    tmp_path, override, expected
):
    env = {} if override is None else {"DEEPTUTOR_STUDENT_MODEL_ENABLED": override}
    settings = RuntimeSettingsService(tmp_path / "settings", process_env=env)

    assert settings.load_system()["student_model_enabled"] is expected
    assert settings.render_environment()["DEEPTUTOR_STUDENT_MODEL_ENABLED"] == str(expected).lower()
    assert settings.load_system(include_process_overrides=False)["student_model_enabled"] is False

    settings.save_system({"student_model_enabled": True})
    assert settings.load_system(include_process_overrides=False)["student_model_enabled"] is True
