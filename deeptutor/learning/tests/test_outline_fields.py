"""The outline agent writes ``kind`` and ``weight``.

A node written without them is kept as it is (the path then reads ``replan_required``); a value outside the
enum is refused, never repaired. A rewrite keeps the stored fields unless it names new ones.
"""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

from pathlib import Path

import pytest

from deeptutor.capabilities.academic.outline_parsing import _parse_modules
from deeptutor.capabilities.mastery.tools import MasteryBuildTool, MasteryReviseTool
from deeptutor.learning.models import KnowledgeKind, KnowledgeWeight
from deeptutor.learning.storage import LearningStore
from deeptutor.learning.topic_generation import TopicGenerationError, materialize_modules


def _node(name: str, **fields: str) -> dict:
    return {"name": name, "type": "concept", **fields}


FULL = {"kind": "theorem", "weight": "heavy", "learning_objective": "Explain this idea in your own words."}


@pytest.fixture
def path_id(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> str:
    def _init(self, root_arg=None):  # mirrors LearningStore.__init__ signature
        from tests.account_fixtures import current_learning_scope

        self._scope = current_learning_scope()
        self._root = tmp_path / "learning"
        self._root.mkdir(parents=True, exist_ok=True)

    monkeypatch.setattr(LearningStore, "__init__", _init)
    return "outline_path"


class TestBuildParsing:
    def test_fields_are_read_into_the_node(self) -> None:
        modules, error = _parse_modules([{"name": "M", "knowledge_points": [_node("Mean value", **FULL)]}], "p", 0)
        assert error is None
        point = modules[0].knowledge_points[0]
        assert (point.kind, point.weight) == (
            KnowledgeKind.THEOREM,
            KnowledgeWeight.HEAVY,
        )

    def test_missing_fields_are_refused(self) -> None:
        modules, error = _parse_modules([{"name": "M", "knowledge_points": [_node("Mean value")]}], "p", 0)
        assert modules == []
        assert error is not None and "kind" in error and "weight" in error

    def test_a_value_outside_the_enum_is_refused_with_the_allowed_values(self) -> None:
        modules, error = _parse_modules(
            [{"name": "M", "knowledge_points": [_node("Mean value", kind="theory", weight="heavy")]}],
            "p",
            0,
        )
        assert modules == []
        assert error is not None and "kind" in error and "theorem" in error

    def test_the_tool_schema_lists_the_fields_with_their_enums(self) -> None:
        definition = MasteryBuildTool().get_definition()
        modules = next(p for p in definition.parameters if p.name == "modules")
        point = modules.items["properties"]["knowledge_points"]["items"]
        assert point["properties"]["kind"]["enum"] == [k.value for k in KnowledgeKind]
        assert point["properties"]["weight"]["enum"] == ["light", "normal", "heavy"]
        assert "mode" not in point["properties"]
        assert "mode" not in point["required"]
        assert {"kind", "weight"} <= set(point["required"])

    def test_revise_schema_has_no_point_mode(self) -> None:
        definition = MasteryReviseTool().get_definition()
        for name in ("rewrite", "add"):
            items = next(p for p in definition.parameters if p.name == name).items
            assert "mode" not in items["properties"]
            assert "mode" not in items["required"]


@pytest.mark.asyncio
async def test_build_persists_the_fields_and_a_complete_path_is_not_marked(path_id: str) -> None:
    result = await MasteryBuildTool().execute(
        _mastery_path_id=path_id,
        path_name="Calculus",
        modules=[{"name": "M", "objective": "Use the mean value theorem", "knowledge_points": [_node("Mean value", **FULL)]}],
    )
    assert result.success, result.content
    progress = LearningStore().load(path_id)
    assert progress is not None and progress.replan_required is False
    assert progress.modules[0].knowledge_points[0].kind is KnowledgeKind.THEOREM


@pytest.mark.asyncio
async def test_build_without_fields_is_refused_and_writes_nothing(path_id: str) -> None:
    result = await MasteryBuildTool().execute(
        _mastery_path_id=path_id,
        path_name="Calculus",
        modules=[{"name": "M", "objective": "Use the mean value theorem", "knowledge_points": [_node("Mean value")]}],
    )
    assert not result.success and "kind" in result.content
    assert LearningStore().load(path_id) is None


@pytest.mark.asyncio
async def test_revise_keeps_stored_fields_unless_it_names_new_ones(path_id: str) -> None:
    built = await MasteryBuildTool().execute(
        _mastery_path_id=path_id,
        path_name="Calculus",
        modules=[
            {
                "name": "M",
                "objective": "Use the mean value theorem",
                "knowledge_points": [_node("Mean value", **FULL), _node("Rolle", kind="map", weight="light", learning_objective="State Rolle's theorem and its conditions.")],
            }
        ],
    )
    assert built.success, built.content
    module = LearningStore().load(path_id).modules[0]  # type: ignore[union-attr]
    first, second = (kp.id for kp in module.knowledge_points)
    revised = await MasteryReviseTool().execute(
        _mastery_path_id=path_id,
        module_id=module.id,
        rewrite=[
            {"knowledge_point_id": first, "name": "Mean value theorem"},
            {"knowledge_point_id": second, "name": "Rolle theorem", "kind": "theorem"},
        ],
    )
    assert revised.success, revised.content
    points = LearningStore().load(path_id).modules[0].knowledge_points  # type: ignore[union-attr]
    by_name = {kp.name: kp for kp in points}
    kept = by_name["Mean value theorem"]
    assert (kept.kind, kept.weight) == (KnowledgeKind.THEOREM, KnowledgeWeight.HEAVY)
    changed = by_name["Rolle theorem"]
    assert (changed.kind, changed.weight) == (KnowledgeKind.THEOREM, KnowledgeWeight.LIGHT)


@pytest.mark.asyncio
async def test_revise_of_a_point_without_objective_must_state_one(path_id: str) -> None:
    """A rewrite replaces the point, so the replacement needs an objective even
    when the source (a legacy or hand-added point) had none; an inherited one is fine."""
    built = await MasteryBuildTool().execute(
        _mastery_path_id=path_id,
        path_name="Calculus",
        modules=[{"name": "M", "objective": "Use the mean value theorem", "knowledge_points": [_node("Mean value", **FULL), _node("Rolle", **FULL)]}],
    )
    assert built.success, built.content
    store = LearningStore()
    progress = store.load(path_id)
    legacy, inherited = progress.modules[0].knowledge_points  # type: ignore[union-attr]
    legacy.learning_objective = None
    store.save(progress)  # type: ignore[arg-type]
    module_id = progress.modules[0].id  # type: ignore[union-attr]

    refused = await MasteryReviseTool().execute(
        _mastery_path_id=path_id,
        module_id=module_id,
        rewrite=[{"knowledge_point_id": legacy.id, "name": "Mean value theorem"}],
    )
    assert not refused.success and "learning_objective" in refused.content
    stated = await MasteryReviseTool().execute(
        _mastery_path_id=path_id,
        module_id=module_id,
        rewrite=[
            {
                "knowledge_point_id": legacy.id,
                "name": "Mean value theorem",
                "learning_objective": "Apply the mean value theorem to bound a difference.",
            },
            {"knowledge_point_id": inherited.id, "name": "Rolle theorem"},
        ],
    )
    assert stated.success, stated.content
    points = {kp.name: kp for kp in LearningStore().load(path_id).modules[0].knowledge_points}  # type: ignore[union-attr]
    assert points["Mean value theorem"].learning_objective.startswith("Apply")
    assert points["Rolle theorem"].learning_objective == FULL["learning_objective"]


@pytest.mark.asyncio
async def test_revise_refuses_a_bad_value_and_changes_nothing(path_id: str) -> None:
    built = await MasteryBuildTool().execute(
        _mastery_path_id=path_id,
        path_name="Calculus",
        modules=[{"name": "M", "objective": "Use the mean value theorem", "knowledge_points": [_node("Mean value", **FULL)]}],
    )
    assert built.success, built.content
    module = LearningStore().load(path_id).modules[0]  # type: ignore[union-attr]
    result = await MasteryReviseTool().execute(
        _mastery_path_id=path_id,
        module_id=module.id,
        add=[{"name": "Another one", "kind": "nonsense"}],
    )
    assert not result.success
    assert len(LearningStore().load(path_id).modules[0].knowledge_points) == 1  # type: ignore[union-attr]


class TestRouteMaterialisation:
    def test_generated_route_carries_the_fields(self) -> None:
        modules = materialize_modules(
            "draft", [{"name": "Region", "knowledge_points": [_node("Limits", **FULL)]}]
        )
        point = modules[0].knowledge_points[0]
        assert (point.kind, point.weight) == (
            KnowledgeKind.THEOREM,
            KnowledgeWeight.HEAVY,
        )

    def test_a_bad_value_in_a_draft_is_refused_not_normalised(self) -> None:
        with pytest.raises(TopicGenerationError, match="invalid kind"):
            materialize_modules(
                "draft",
                [{"name": "Region", "knowledge_points": [_node("Limits", kind="weird", weight="light")]}],
            )

    def test_a_confirmed_route_with_a_bad_value_is_refused(self) -> None:
        with pytest.raises(TopicGenerationError, match="invalid kind"):
            materialize_modules(
                "p",
                [{"name": "Region", "knowledge_points": [_node("Limits", kind="weird", weight="light")]}],
                strict=True,
            )

    def test_a_confirmed_route_may_omit_the_fields(self) -> None:
        modules = materialize_modules("p", [{"name": "Region", "knowledge_points": [_node("Limits")]}], strict=True)
        assert modules[0].knowledge_points[0].kind is None


def test_a_map_edit_that_omits_the_fields_keeps_the_stored_ones() -> None:
    from deeptutor.api.routers.mastery_path import ModuleInput, _keep_omitted_node_settings
    from deeptutor.learning.models import (
        KnowledgePoint,
        KnowledgeType,
        LearningModule,
        LearningProgress,
    )

    stored = KnowledgePoint(
        id="m1_kp0", name="Limits", type=KnowledgeType.CONCEPT, module_id="m1",
        kind=KnowledgeKind.MODEL, weight=KnowledgeWeight.LIGHT,
    )
    progress = LearningProgress(book_id="p")
    progress.modules = [LearningModule(id="m1", name="M", order=0, knowledge_points=[stored])]
    inputs = [ModuleInput(id="m1", name="M", knowledge_points=[{"id": "m1_kp0", "name": "Limits"}])]
    edited = [
        LearningModule(
            id="m1", name="M", order=0,
            knowledge_points=[KnowledgePoint(id="m1_kp0", name="Limits", type=KnowledgeType.CONCEPT, module_id="m1")],
        )
    ]
    _keep_omitted_node_settings(progress, inputs, edited)
    point = edited[0].knowledge_points[0]
    assert (point.kind, point.weight) == (KnowledgeKind.MODEL, KnowledgeWeight.LIGHT)
