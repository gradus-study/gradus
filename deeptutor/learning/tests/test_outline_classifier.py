"""Nodes saved without kind / weight are classified by one outline-agent call (classification mocked)."""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from deeptutor.api.routers import mastery_path as router
from deeptutor.capabilities.mastery.tools import MasteryBuildTool, MasteryReviseTool
from deeptutor.learning.models import (
    KnowledgePoint,
    KnowledgeType,
    LearningModule,
    LearningProgress,
)
from deeptutor.learning.outline_classifier import OutlineClassifier
from deeptutor.learning.storage import LearningStore

GOOD = {"kind": "concept", "weight": "normal", "learning_objective": "Explain this idea in your own words."}


class FakeModel:
    """Stands in for ``complete``: classification calls pop scripted answers, other calls get ``other``."""

    def __init__(self, answers: list[Any], other: str = "") -> None:
        self.answers = list(answers)
        self.other = other
        self.classifications = 0

    async def __call__(self, *, prompt: str, system_prompt: str = "", **_: Any) -> str:
        if system_prompt != OutlineClassifier.SYSTEM:
            return self.other
        self.classifications += 1
        answer = self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer


def _answer(ids: list[str], **override: str) -> str:
    return json.dumps({"nodes": [{"id": i, **GOOD, **override} for i in ids]})


def _install(monkeypatch: pytest.MonkeyPatch, fake: FakeModel) -> None:
    monkeypatch.setattr("deeptutor.learning.outline_classifier.complete", fake)
    monkeypatch.setattr("deeptutor.services.llm.complete", fake)


@pytest.fixture(autouse=True)
def _store(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def _init(self, root_arg=None):  # mirrors LearningStore.__init__ signature
        from tests.account_fixtures import current_learning_scope

        self._scope = current_learning_scope()
        self._root = tmp_path / "learning"
        self._root.mkdir(parents=True, exist_ok=True)

    monkeypatch.setattr(LearningStore, "__init__", _init)


def _module(*points: KnowledgePoint) -> LearningModule:
    return LearningModule(id="m1", name="Module", order=0, knowledge_points=list(points))


def _kp(point_id: str, **extra: Any) -> KnowledgePoint:
    return KnowledgePoint(id=point_id, name=f"Point {point_id}", type=KnowledgeType.CONCEPT, module_id="m1", **extra)


class TestClassifier:
    @pytest.mark.asyncio
    async def test_fills_only_the_nodes_that_lack_fields_in_one_call(self, monkeypatch) -> None:
        fake = FakeModel([_answer(["b"], kind="theorem")])
        _install(monkeypatch, fake)
        complete_node = _kp("a", **GOOD)
        modules = [_module(complete_node, _kp("b"))]
        assert await OutlineClassifier().fill(modules) is True
        assert fake.classifications == 1
        assert modules[0].knowledge_points[1].kind.value == "theorem"

    @pytest.mark.asyncio
    async def test_no_call_when_every_node_is_complete(self, monkeypatch) -> None:
        fake = FakeModel([])
        _install(monkeypatch, fake)
        assert await OutlineClassifier().fill([_module(_kp("a", **GOOD))]) is True
        assert fake.classifications == 0

    @pytest.mark.asyncio
    async def test_an_invalid_answer_is_asked_once_more(self, monkeypatch) -> None:
        fake = FakeModel([_answer(["a"], kind="weird"), _answer(["a"])])
        _install(monkeypatch, fake)
        modules = [_module(_kp("a"))]
        assert await OutlineClassifier().fill(modules) is True
        assert fake.classifications == 2

    @pytest.mark.asyncio
    async def test_two_invalid_answers_leave_the_node_unclassified(self, monkeypatch) -> None:
        fake = FakeModel([_answer(["a"], kind="weird"), "not json"])
        _install(monkeypatch, fake)
        modules = [_module(_kp("a"))]
        assert await OutlineClassifier().fill(modules) is False
        assert modules[0].knowledge_points[0].kind is None

    @pytest.mark.asyncio
    async def test_a_failed_call_is_not_retried(self, monkeypatch) -> None:
        fake = FakeModel([RuntimeError("down")])
        _install(monkeypatch, fake)
        assert await OutlineClassifier().fill([_module(_kp("a"))]) is False
        assert fake.classifications == 1

    @pytest.mark.asyncio
    async def test_a_partial_answer_sets_only_the_valid_nodes(self, monkeypatch) -> None:
        fake = FakeModel([_answer(["a"]), _answer(["a"])])
        _install(monkeypatch, fake)
        modules = [_module(_kp("a"), _kp("b"))]
        assert await OutlineClassifier().fill(modules) is False
        assert modules[0].knowledge_points[0].kind is not None
        assert modules[0].knowledge_points[1].kind is None


def _saved(path_id: str = "p") -> LearningProgress:
    progress = LearningStore().load(path_id)
    assert progress is not None
    return progress


@pytest.mark.asyncio
async def test_import_from_book_is_classified_on_save(monkeypatch) -> None:
    fake = FakeModel([_answer(["bk_ch0_kp0", "bk_ch0_kp1"], kind="map")])
    _install(monkeypatch, fake)
    body = router.ImportFromBookRequest(chapters=[router.ChapterImport(title="Ch", knowledge_points=["Alpha", "Beta"])])
    await router.import_from_book("bk", body)
    progress = _saved("bk")
    assert progress.replan_required is False
    assert {kp.kind.value for kp in progress.modules[0].knowledge_points} == {"map"}


@pytest.mark.asyncio
async def test_import_from_book_with_a_failing_classifier_marks_the_path(monkeypatch) -> None:
    _install(monkeypatch, FakeModel([RuntimeError("down")]))
    body = router.ImportFromBookRequest(chapters=[router.ChapterImport(title="Ch", knowledge_points=["Alpha"])])
    await router.import_from_book("bk", body)
    assert _saved("bk").replan_required is True


@pytest.mark.asyncio
async def test_a_manually_added_waypoint_is_classified_and_kept_ones_keep_their_fields(monkeypatch) -> None:
    built = await _build_complete_path()
    old = built.modules[0].knowledge_points[0]
    asked: list[list[str]] = []

    async def classify_whatever_is_asked(*, prompt: str, system_prompt: str = "", **_: Any) -> str:
        ids = [row["id"] for row in json.loads(prompt.split("<nodes>")[1].split("</nodes>")[0])]
        asked.append(ids)
        return _answer(ids, kind="theorem")

    monkeypatch.setattr("deeptutor.learning.outline_classifier.complete", classify_whatever_is_asked)
    body = router.EditTopicMapRequest(
        modules=[
            router.ModuleInput(
                id=built.modules[0].id,
                name="Module",
                knowledge_points=[
                    router.KnowledgePointInput(id=old.id, name=old.name, type=old.type),
                    router.KnowledgePointInput(name="Brand new", type=KnowledgeType.CONCEPT),
                ],
            )
        ]
    )
    await router.edit_topic_map("p", body)
    progress = _saved("p")
    by_name = {kp.name: kp for kp in progress.modules[0].knowledge_points}
    assert progress.replan_required is False
    assert by_name["Brand new"].kind.value == "theorem"
    assert by_name[old.name].kind.value == "concept"  # kept from the stored node, not re-classified
    assert len(asked) == 1 and old.id not in asked[0]


async def _build_complete_path() -> LearningProgress:
    result = await MasteryBuildTool().execute(
        _mastery_path_id="p",
        path_name="Calculus",
        modules=[{"name": "Module", "objective": "Do calculus", "knowledge_points": [{"name": "Limits", **{"type": "concept"}, **GOOD}]}],
    )
    assert result.success, result.content
    return _saved("p")


def _legacy_path() -> None:
    """A path stored by an older outline: one node without the fields."""
    progress = LearningProgress(book_id="p", name="Old")
    progress.modules = [_module(_kp("p_m0_kp0"), _kp("p_m0_kp1", **GOOD))]
    LearningStore().save(progress)


@pytest.mark.asyncio
async def test_revise_classifies_kept_legacy_nodes(monkeypatch) -> None:
    _legacy_path()
    fake = FakeModel([_answer(["p_m0_kp0"], kind="model")])
    _install(monkeypatch, fake)
    result = await MasteryReviseTool().execute(
        _mastery_path_id="p",
        module_id="m1",
        add=[{"name": "Gamma", "type": "concept", **GOOD}],
    )
    assert result.success, result.content
    progress = _saved("p")
    assert progress.replan_required is False
    legacy = next(kp for kp in progress.modules[0].knowledge_points if kp.name == "Point p_m0_kp0")
    assert legacy.kind.value == "model"
    payload = json.loads(result.content)
    assert payload["map"]["replan_required"] is False
    assert all(kp["kind"] for kp in payload["map"]["modules"][0]["knowledge_points"])


@pytest.mark.asyncio
async def test_revise_requires_the_fields_to_rewrite_a_legacy_node(monkeypatch) -> None:
    _legacy_path()
    fake = FakeModel([])
    _install(monkeypatch, fake)
    refused = await MasteryReviseTool().execute(
        _mastery_path_id="p", module_id="m1", rewrite=[{"knowledge_point_id": "p_m0_kp0", "name": "Renamed"}]
    )
    assert not refused.success and "kind" in refused.content
    assert LearningStore().load("p").modules[0].knowledge_points[0].name == "Point p_m0_kp0"  # type: ignore[union-attr]
    accepted = await MasteryReviseTool().execute(
        _mastery_path_id="p",
        module_id="m1",
        rewrite=[{"knowledge_point_id": "p_m0_kp0", "name": "Renamed", **GOOD}],
    )
    assert accepted.success, accepted.content


@pytest.mark.asyncio
async def test_revise_refuses_an_added_node_without_the_fields(monkeypatch) -> None:
    _legacy_path()
    _install(monkeypatch, FakeModel([]))
    refused = await MasteryReviseTool().execute(_mastery_path_id="p", module_id="m1", add=[{"name": "Gamma"}])
    assert not refused.success
