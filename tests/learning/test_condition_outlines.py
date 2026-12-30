"""Both outline modes keep their prompt, validation and persisted shape in agreement."""

import json

import pytest

from deeptutor.capabilities.academic.course_tools import WriteOutlineTool
from deeptutor.capabilities.academic.outline_parsing import parse_outline
from deeptutor.capabilities.mastery.tools import MasteryBuildTool, MasteryReviseTool
from deeptutor.learning import topic_generation
from deeptutor.learning.course_draft import CourseDraft
from deeptutor.learning.models import LearningProgress
from deeptutor.learning.point_objective import PointObjective
from deeptutor.learning.prompts import get_learning_prompts, topic_generation_prompts
from deeptutor.learning.service import LearningService
from deeptutor.learning.storage import LearningStore
from deeptutor.services.config.runtime_settings import get_runtime_settings_service


def sections(objective=True):
    return [
        {
            "name": "列表循环",
            "objective": "能处理含负数的整数列表",
            "knowledge_points": [
                {
                    "ref": "first",
                    "name": "遍历求最大值",
                    "type": "procedure",
                    "kind": "program",
                    "weight": "normal",
                    **({"learning_objective": "写出遍历列表求最大值的循环。"} if objective else {}),
                }
            ],
        }
    ]


@pytest.mark.parametrize("enabled", [False, True])
@pytest.mark.asyncio
async def test_generation_prompt_schema_and_saved_outline_obey_the_switch(
    monkeypatch, tmp_path, enabled
):
    get_runtime_settings_service().save_system({"student_model_enabled": enabled})
    seen = []

    async def complete(**kwargs):
        seen.append(kwargs)
        return json.dumps({"description": "编的课程", "modules": sections(not enabled)})

    monkeypatch.setattr(topic_generation, "complete", complete)
    draft = await topic_generation.generate_topic_draft(
        name="程序设计", goal="处理整数列表", sources=[], language="en"
    )
    system = seen[0]["system_prompt"]
    paragraph = get_learning_prompts()["topic"]["learning_objective_block"]
    assert (paragraph in system) is (not enabled)
    assert ("learning_objective" in system) is (not enabled)
    store = LearningStore(tmp_path / "outlines")
    modules = topic_generation.materialize_modules("course", draft["modules"])
    store.save(LearningProgress(book_id="course", modules=modules))
    point = store.load("course").modules[0].knowledge_points[0]
    assert point.learning_objective == (None if enabled else "写出遍历列表求最大值的循环。")
    assert point.objective_conditions == []
    assert point.objective_conditions_version is None
    snapshot = CourseDraft.outline_snapshot(store.load("course"))
    assert ("learning_objective" in snapshot[0]["knowledge_points"][0]) is (not enabled)

    for tool in (WriteOutlineTool(), MasteryBuildTool(), MasteryReviseTool()):
        schema = json.dumps(tool.get_definition().to_openai_schema())
        assert ("learning_objective" in schema) is (not enabled)
    modules, _, problem = parse_outline(sections(not enabled), "agent-course")
    assert problem is None
    assert modules[0].knowledge_points[0].learning_objective == point.learning_objective
    missing = PointObjective.problem("遍历求最大值", {})
    assert (missing is None) is enabled
    if not enabled:
        assert "needs a learning_objective" in missing


def test_enabled_materialization_ignores_a_stale_models_sentence(tmp_path):
    get_runtime_settings_service().save_system({"student_model_enabled": True})
    modules = topic_generation.materialize_modules("course", sections(), strict=True)
    store = LearningStore(tmp_path / "outlines")
    store.save(LearningProgress(book_id="course", modules=modules))
    assert store.load("course").modules[0].knowledge_points[0].learning_objective is None
    system, _ = topic_generation_prompts("en", name="编程", goal="", sources_json="[]")
    assert "{learning_objective_block}" not in system


@pytest.mark.parametrize("enabled", [False, True])
def test_outline_rewrite_resets_only_the_enabled_conditions(tmp_path, enabled):
    from deeptutor.learning.models import KnowledgePoint, LearningModule

    get_runtime_settings_service().save_system({"student_model_enabled": enabled})
    point = KnowledgePoint(
        id="point",
        module_id="module",
        name="列表循环",
        type="procedure",
        kind="program",
        weight="normal",
        learning_objective="写出一个循环。",
        objective_conditions=["写出比较首项的语句。", "逐轮列出最大值。"],
        objective_conditions_status="ok",
        objective_conditions_version="previous-version",
    )
    modules = [LearningModule(id="module", name="列表", order=0, knowledge_points=[point])]
    store = LearningStore(tmp_path / "outlines")
    store.save(LearningProgress(book_id="course", modules=modules))
    service = LearningService(store)
    rewritten = service.replace_modules_for_path("course", modules)
    current = rewritten.modules[0].knowledge_points[0]
    if enabled:
        assert current.objective_conditions == []
        assert current.objective_conditions_status is None
        assert current.objective_conditions_version != "previous-version"
        assert current.learning_objective is None
    else:
        assert current.objective_conditions_version == "previous-version"
        assert current.objective_conditions == point.objective_conditions
        assert current.learning_objective == "写出一个循环。"


def test_preview_and_confirmation_keep_the_same_new_conditions_version(tmp_path):
    get_runtime_settings_service().save_system({"student_model_enabled": True})
    store = LearningStore(tmp_path / "outlines")
    service = LearningService(store)
    original = service.get_or_create("course")
    modules = topic_generation.materialize_modules("course", sections(False))
    preview, proposed = service.preview_module_revision(
        "course", modules, expected_revision=original.version, session_id="synthetic-session"
    )
    saved, _ = service.commit_module_revision(
        "course", preview["preview_id"], session_id="synthetic-session"
    )
    assert saved.modules == proposed.modules
    version = saved.modules[0].knowledge_points[0].objective_conditions_version
    assert isinstance(version, str) and version
