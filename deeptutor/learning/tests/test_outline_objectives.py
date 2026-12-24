"""Generated outlines carry one learning objective and prerequisite points per knowledge point.

Synthetic model answers only; no network, no model.
"""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

from copy import deepcopy
import json
from typing import Any

import pytest

from deeptutor.learning import prompts as learning_prompts
from deeptutor.learning import topic_generation
from deeptutor.learning.point_objective import PointObjective
from deeptutor.learning.topic_generation import (
    TopicGenerationError,
    generate_topic_draft,
    generated_outline_problems,
    link_prerequisites,
    materialize_modules,
)

FIELDS = {"type": "concept", "kind": "concept", "weight": "normal"}


def _kp(ref: str, name: str, *prerequisites: str, objective: str | None = None) -> dict[str, Any]:
    point: dict[str, Any] = {
        "ref": ref,
        "name": name,
        "prerequisites": list(prerequisites),
        **FIELDS,
    }
    point["learning_objective"] = (
        objective if objective is not None else f"Explain what {name.lower()} means."
    )
    return point


def _route() -> list[dict[str, Any]]:
    return [
        {
            "name": "Outcomes",
            "objective": "Describe experiments by their outcomes.",
            "knowledge_points": [_kp("p1", "Sample space"), _kp("p2", "Events", "p1")],
        },
        {
            "name": "Probability",
            "objective": "Compute probabilities of events.",
            "knowledge_points": [_kp("p3", "Conditional probability", "p1", "p2")],
        },
    ]


class TestGeneratedOutlineProblems:
    def test_a_valid_route_passes(self) -> None:
        assert generated_outline_problems(_route()) == []

    def test_missing_objective_is_reported(self) -> None:
        route = _route()
        del route[0]["knowledge_points"][0]["learning_objective"]
        problems = generated_outline_problems(route)
        assert len(problems) == 1 and "learning_objective" in problems[0]

    @pytest.mark.parametrize(
        "objective",
        [
            "Do",
            "x" * 201,
            "State the axioms. Use them to rule out an assignment.",
            "说出概率公理。用它们判断赋值是否合理。",
        ],
    )
    def test_objective_must_be_one_bounded_sentence(self, objective: str) -> None:
        route = _route()
        route[0]["knowledge_points"][0]["learning_objective"] = objective
        assert generated_outline_problems(route)

    def test_a_point_that_joins_topics_must_be_split(self) -> None:
        route = _route()
        route[0]["knowledge_points"][0]["name"] = "Sample space + event algebra"
        assert "split" in generated_outline_problems(route)[0]

    def test_unknown_and_self_prerequisites_are_reported(self) -> None:
        route = _route()
        route[0]["knowledge_points"][1]["prerequisites"] = ["p9", "p2"]
        problems = generated_outline_problems(route)
        assert any("'p9'" in problem for problem in problems)
        assert any("itself" in problem for problem in problems)

    def test_a_prerequisite_cycle_is_reported(self) -> None:
        route = _route()
        route[0]["knowledge_points"][0]["prerequisites"] = ["p3"]
        assert any("cycle" in problem for problem in generated_outline_problems(route))

    def test_duplicate_refs_are_reported(self) -> None:
        route = _route()
        route[1]["knowledge_points"][0]["ref"] = "p1"
        assert any("used twice" in problem for problem in generated_outline_problems(route))

    def test_duplicate_point_names_in_a_module_are_reported(self) -> None:
        """Prerequisites link by (module, point) name, so a repeated name would be ambiguous."""
        route = _route()
        route[0]["knowledge_points"][1]["name"] = "Sample space"
        assert any("appears twice" in problem for problem in generated_outline_problems(route))

    def test_a_crowded_module_must_be_split(self) -> None:
        route = _route()
        route[0]["knowledge_points"] = [_kp(f"q{i}", f"Point {i}") for i in range(8)]
        assert any("at most 7" in problem for problem in generated_outline_problems(route))


class TestLinkPrerequisites:
    def test_refs_become_ids_of_the_draft(self) -> None:
        route = _route()
        modules = materialize_modules("draft", route)
        link_prerequisites(route, modules)
        sample, events = modules[0].knowledge_points
        conditional = modules[1].knowledge_points[0]
        assert sample.prerequisite_ids == [] and events.prerequisite_ids == [sample.id]
        assert conditional.prerequisite_ids == [sample.id, events.id]
        assert conditional.learning_objective == "Explain what conditional probability means."

    def test_a_prerequisite_of_a_dropped_point_is_dropped(self) -> None:
        route = _route()
        route[0]["knowledge_points"][0]["name"] = "x"  # too short: the forgiving draft drops it
        modules = materialize_modules("draft", route)
        link_prerequisites(route, modules)
        assert modules[0].knowledge_points[0].prerequisite_ids == []


class TestGenerationRetry:
    @staticmethod
    def _answers(monkeypatch, answers: list[dict[str, Any]]) -> list[str]:
        prompts: list[str] = []

        async def fake_complete(*, prompt: str, system_prompt: str, **_: Any) -> str:
            prompts.append(prompt)
            assert "<!--" not in system_prompt and "GR-" not in system_prompt
            return json.dumps(answers[len(prompts) - 1])

        async def no_grounding(*, name: str, goal: str, sources: list) -> list:
            return []

        monkeypatch.setattr(topic_generation, "complete", fake_complete)
        monkeypatch.setattr(topic_generation, "ground_topic_sources", no_grounding)
        return prompts

    @pytest.mark.asyncio
    async def test_a_failing_route_is_asked_again_with_the_problems(self, monkeypatch) -> None:
        bad = {"modules": deepcopy(_route())}
        del bad["modules"][0]["knowledge_points"][0]["learning_objective"]
        prompts = self._answers(monkeypatch, [bad, {"modules": _route()}])
        draft = await generate_topic_draft(
            name="Probability", goal="Basics", sources=[], language="en"
        )
        assert len(prompts) == 2 and "learning_objective" in prompts[1]
        points = [kp for module in draft["modules"] for kp in module["knowledge_points"]]
        assert all(kp["learning_objective"] for kp in points)
        assert points[2]["prerequisite_ids"] == [points[0]["id"], points[1]["id"]]

    @pytest.mark.asyncio
    async def test_a_route_that_stays_invalid_is_refused(self, monkeypatch) -> None:
        cyclic = {"modules": deepcopy(_route())}
        cyclic["modules"][0]["knowledge_points"][0]["prerequisites"] = ["p3"]
        self._answers(monkeypatch, [cyclic, cyclic])
        with pytest.raises(TopicGenerationError, match="cycle"):
            await generate_topic_draft(name="P", goal="G", sources=[], language="en")


class TestPromptText:
    def test_authoring_comments_never_reach_the_model(self) -> None:
        system, user = learning_prompts.topic_generation_prompts(
            "en", name="Probability", goal="Basics", sources_json="[]", module_limit=6
        )
        for text in (system, user):
            assert "<!--" not in text and "GR-" not in text and "AGENTS.md" not in text
        assert "3-6 modules" in system
        # The one example is kept intact and parses as an outline that passes validation.
        example = system[system.index('{"description"') : system.rindex("}") + 1]
        assert generated_outline_problems(json.loads(example)["modules"]) == []


def test_stored_objective_is_cut_and_absent_stays_none() -> None:
    assert PointObjective.stored({"learning_objective": "  Do   x  well. "}) == "Do x well."
    assert PointObjective.stored({"name": "No objective"}) is None
    assert len(PointObjective.stored({"learning_objective": "y" * 500}) or "") == 200
