"""Student-requested objective edits through the real service and academic registry."""

import json

import pytest

from deeptutor.capabilities.academic.course_tools import ReviseLearningObjectiveTool
from deeptutor.capabilities.academic.reading import AcademicToolRegistry
from deeptutor.capabilities.academic.tools import AcademicStatusTool
from deeptutor.learning import objective_conditions
from deeptutor.learning.condition_store import ConditionRecord, ConditionRecordStore
from deeptutor.learning.course_store import CourseStore
from deeptutor.learning.models import KnowledgePoint, LearningModule
from deeptutor.learning.service import LearningService
from deeptutor.learning.storage import LearningConflictError, LearningStore
from deeptutor.services.config.runtime_settings import get_runtime_settings_service
from tests.learning.test_objective_conditions import CONDITIONS, FINDING, PASS
from tests.learning.test_objective_conditions import configured as configured

pytestmark = pytest.mark.real_llm_resolver

ORIGINAL = ["写出初始化最大值的赋值语句。", "逐轮列出最大值变量的值。"]
REQUEST = "请覆盖含负数的列表。"


@pytest.fixture
def course(configured):
    store = LearningStore()
    course, _, _ = CourseStore(store).create_course(canonical_name="编的程序设计", discipline="cs")
    progress = store.load(course.path_id)
    progress.modules = [
        LearningModule(
            id="chapter",
            name="列表循环",
            order=1,
            knowledge_points=[
                KnowledgePoint(
                    id="loops",
                    name="遍历列表求最大值",
                    module_id="chapter",
                    type="procedure",
                    learning_objective="保留的旧目标。",
                    objective_conditions=ORIGINAL,
                    objective_conditions_status="ok",
                    objective_conditions_version="old-version",
                ),
                KnowledgePoint(id="next", name="列表求和", module_id="chapter", type="procedure"),
            ],
        )
    ]
    store.save(progress)
    return store, course, LearningService(store)


def saved_point(store, course):
    return store.load(course.path_id).modules[0].knowledge_points[0]


async def edit(course, **kwargs):
    store, record, service = course
    return await service.rewrite_point_conditions(
        record.course_id,
        kwargs.pop("kp_id", "loops"),
        kwargs.pop("request", REQUEST),
        expected_revision=kwargs.pop("expected_revision", store.load(record.path_id).version),
    )


@pytest.mark.asyncio
async def test_disabled_edit_refuses_without_changing_conditions_or_legacy_goal(course, configured):
    store, record, _ = course
    _, calls = configured
    before = saved_point(store, record).model_dump()
    get_runtime_settings_service().save_system({"student_model_enabled": False})

    result = await edit(course)

    assert result["status"] == "disabled"
    assert "not open yet" in result["reason"]
    assert saved_point(store, record).model_dump() == before
    assert calls == []


@pytest.mark.asyncio
async def test_mastered_edit_refuses_and_names_the_point(course, configured):
    store, record, service = course
    service.set_learner_mastery_override(record.path_id, "loops", mastered=True)
    before = saved_point(store, record).model_dump()

    result = await edit(course)

    assert result["status"] == "mastered"
    assert "遍历列表求最大值" in result["reason"]
    assert saved_point(store, record).model_dump() == before
    assert configured[1] == []


@pytest.mark.asyncio
async def test_accepted_edit_changes_version_without_deleting_old_evidence(course, configured):
    store, record, _ = course
    script, calls = configured
    script({"conditions": CONDITIONS}, PASS)
    records = ConditionRecordStore(store._db, scope=store._scope)
    old = ConditionRecord(
        knowledge_point_id="loops",
        conditions_version="old-version",
        condition_number="1",
        condition_text=ORIGINAL[0],
        result="met",
        independent="independent",
        learner_quote="最大值先取首项。",
        evidence_description="编的学生给出了初始化。",
        session_id="earlier-session",
        turn_id="earlier-turn",
        turn_date="2026-01-01",
        turn_at=1,
        assessed_at=2,
        next_check="给一个全负列表。",
    )
    records.replace_turn([old], conditions=ORIGINAL)

    result = await edit(course)

    point = saved_point(store, record)
    assert result["status"] == "ok"
    assert result["objective_conditions"] == point.objective_conditions == CONDITIONS
    assert point.objective_conditions_status == "ok"
    assert point.objective_conditions_version != "old-version"
    assert result["objective_conditions_version"] == point.objective_conditions_version
    assert point.learning_objective == "保留的旧目标。"
    assert records.records("loops", point.objective_conditions_version) == []
    assert records.records("loops", "old-version") == [old]
    assert REQUEST in calls[0][1]["prompt"]


@pytest.mark.parametrize("failure", ["needs_rewrite", "not_written"])
@pytest.mark.asyncio
async def test_failed_edit_preserves_the_original_point_and_revision(course, configured, failure):
    store, record, _ = course
    script, calls = configured
    script(
        *(
            [{"conditions": CONDITIONS}, FINDING] * 4
            if failure == "needs_rewrite"
            else [TimeoutError("synthetic writer failure")]
        )
    )
    before = saved_point(store, record).model_dump()
    revision = store.load(record.path_id).version

    result = await edit(course)

    assert saved_point(store, record).model_dump() == before
    assert store.load(record.path_id).version == revision
    assert result["status"] == failure
    assert "nothing was changed" in result["reason"]
    assert len(calls) == (8 if failure == "needs_rewrite" else 1)


@pytest.mark.parametrize("when", ["before_write", "during_write", "disabled_during_write"])
@pytest.mark.asyncio
async def test_edit_does_not_overwrite_a_changed_outline_or_disabled_switch(
    course, configured, monkeypatch, when
):
    store, record, _ = course
    revision = store.load(record.path_id).version
    before = saved_point(store, record).model_dump()
    calls = []

    def change():
        if when == "disabled_during_write":
            get_runtime_settings_service().save_system({"student_model_enabled": False})
        elif when == "before_write":
            progress = store.load(record.path_id)
            progress.modules[0].name = "别处修改后的章节"
            store.save(progress)
        else:
            # Another writer replaced this point's conditions while the model was working.
            progress = store.load(record.path_id)
            progress.modules[0].knowledge_points[0].objective_conditions_version = "elsewhere"
            store.save(progress)

    async def complete(_config, **kwargs):
        calls.append(kwargs)
        if len(calls) == 1:
            change()
            return json.dumps({"conditions": CONDITIONS})
        return json.dumps(PASS)

    monkeypatch.setattr(objective_conditions, "complete_with_config", complete)
    if when == "before_write":
        change()
    if when == "disabled_during_write":
        assert (await edit(course, expected_revision=revision))["status"] == "disabled"
        assert saved_point(store, record).model_dump() == before
    elif when == "before_write":
        with pytest.raises(LearningConflictError):
            await edit(course, expected_revision=revision)
        assert store.load(record.path_id).modules[0].name == "别处修改后的章节"
        assert saved_point(store, record).model_dump() == before
    else:
        with pytest.raises(LearningConflictError):
            await edit(course, expected_revision=revision)
        assert saved_point(store, record).model_dump() == {
            **before,
            "objective_conditions_version": "elsewhere",
        }
    if when == "before_write":
        assert calls == []


@pytest.mark.parametrize(
    "inputs,reason",
    [({"kp_id": "missing"}, "No knowledge point"), ({"request": " "}, "student request")],
)
@pytest.mark.asyncio
async def test_invalid_edit_is_rejected_without_writing(course, inputs, reason):
    store, record, _ = course
    before = saved_point(store, record).model_dump()
    with pytest.raises(ValueError, match=reason):
        await edit(course, **inputs)
    assert saved_point(store, record).model_dump() == before


@pytest.mark.asyncio
async def test_edit_refuses_a_missing_course(course):
    with pytest.raises(ValueError, match="no such course"):
        await course[2].rewrite_point_conditions("missing", "loops", REQUEST, expected_revision=1)


@pytest.mark.parametrize("enabled", [True, False])
@pytest.mark.asyncio
async def test_academic_registry_requires_reading_and_shows_conditions_only_when_enabled(
    course, configured, enabled
):
    _, record, _ = course
    script, _ = configured
    script({"conditions": CONDITIONS}, PASS)
    get_runtime_settings_service().save_system({"student_model_enabled": enabled})
    registry = AcademicToolRegistry(guides={})
    registry.register(AcademicStatusTool())
    registry.register(ReviseLearningObjectiveTool())
    arguments = dict(course_id=record.course_id, kp_id="loops", request=REQUEST)

    refused = await registry.execute("revise_learning_objective", **arguments)
    assert not refused.success
    assert "academic_status first" in refused.content
    read = await registry.execute("academic_status", course_ids=[record.course_id])
    points = json.loads(read.content)["courses"][0]["outline_groups"][0]["knowledge_points"]
    assert points[0] == {
        "id": "loops",
        "name": "遍历列表求最大值",
        **({"objective_conditions": ORIGINAL} if enabled else {}),
    }
    assert "objective_conditions" not in points[1]
    registry.begin_round()

    result = await registry.execute("revise_learning_objective", **arguments)

    assert result.success is enabled
    assert json.loads(result.content)["status"] == ("ok" if enabled else "disabled")
    if enabled:
        assert json.loads(result.content)["objective_conditions"] == CONDITIONS


@pytest.mark.asyncio
async def test_academic_tool_reports_invalid_point_and_stale_reading(course):
    store, record, _ = course
    registry = AcademicToolRegistry(guides={})
    registry.register(AcademicStatusTool())
    registry.register(ReviseLearningObjectiveTool())
    await registry.execute("academic_status", course_ids=[record.course_id])
    registry.begin_round()
    invalid = await registry.execute(
        "revise_learning_objective", course_id=record.course_id, kp_id="missing", request=REQUEST
    )
    assert not invalid.success
    assert "No knowledge point" in invalid.content
    progress = store.load(record.path_id)
    progress.modules[0].name = "另一个页面改过的章节"
    store.save(progress)
    conflict = await registry.execute(
        "revise_learning_objective", course_id=record.course_id, kp_id="loops", request=REQUEST
    )
    assert not conflict.success
    assert "course changed" in conflict.content
    assert saved_point(store, record).objective_conditions == ORIGINAL


@pytest.mark.asyncio
async def test_an_unrelated_save_during_the_rewrite_does_not_block_it(
    course, configured, monkeypatch
):
    store, record, _ = course
    revision = store.load(record.path_id).version
    calls = []

    async def complete(_config, **kwargs):
        calls.append(kwargs)
        if len(calls) == 1:
            # For example a background judgement saving the path while the model works.
            progress = store.load(record.path_id)
            progress.modules[0].name = "别处修改后的章节"
            store.save(progress)
            return json.dumps({"conditions": CONDITIONS})
        return json.dumps(PASS)

    monkeypatch.setattr(objective_conditions, "complete_with_config", complete)
    result = await edit(course, expected_revision=revision)

    assert result["status"] == "ok"
    saved = store.load(record.path_id)
    assert saved.modules[0].name == "别处修改后的章节"
    assert saved.modules[0].knowledge_points[0].objective_conditions == CONDITIONS
