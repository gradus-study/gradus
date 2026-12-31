# Modified by the Gradus project, 2026.
"""Tests for the Mastery Path tools — the seam between the chat-loop tutor and
the engine. They drive the full loop the tutor uses: build a path, read the
gate, pose + grade questions, assess qualitative objectives, with the active
path id injected server-side (never by the model)."""

from __future__ import annotations

import json

import pytest

from deeptutor.access.account import get_current_user
from deeptutor.capabilities.mastery.tools import (
    MasteryBuildTool,
    MasteryLeaveTool,
    MasteryPathsTool,
    MasteryStatusTool,
    MasterySwitchTool,
)
from deeptutor.learning.models import PendingQuestion
from deeptutor.learning.storage import LearningStore
from deeptutor.services.session.sqlite_store import SQLiteSessionStore
from deeptutor.services.workspace.context import current_workspace_id


def tool_payload(result):
    """A tool's structured payload, wherever that tool carries it.

    ``mastery_quiz`` now poses the question itself, so its body is prose for
    the tutor and its payload rides in metadata. Every other tool still
    returns it as JSON content.
    """
    payload = (result.metadata or {}).get("mastery_quiz")
    return payload if isinstance(payload, dict) else json.loads(result.content)


def posed_card(result):
    """The learner-facing card ``mastery_quiz`` put in front of them."""
    return (result.metadata or {}).get("mastery_question")


@pytest.fixture
def path_id(tmp_path, monkeypatch):
    """Point the LearningStore at a temp workspace and yield a stable path id."""
    monkeypatch.setattr(LearningStore, "__init__", _store_init_factory(tmp_path))
    return "test_path"


@pytest.fixture
def session_store(tmp_path, monkeypatch):
    store = SQLiteSessionStore(db_path=tmp_path / "chat.db")
    monkeypatch.setattr("deeptutor.services.session.get_sqlite_session_store", lambda: store)
    return store


def _store_init_factory(root):
    def _init(self, root_arg=None):  # mirrors LearningStore.__init__ signature
        from pathlib import Path

        from tests.account_fixtures import current_learning_scope

        self._scope = current_learning_scope()
        self._root = Path(root) / "learning"
        self._root.mkdir(parents=True, exist_ok=True)

    return _init


async def _build_basic(path_id):
    build = MasteryBuildTool()
    return await build.execute(
        _mastery_path_id=path_id,
        mode="replace",
        modules=[
            {
                "name": "Module 1",
                "knowledge_points": [
                    {
                        "name": "Truth tables",
                        "type": "memory",
                        "kind": "concept",
                        "weight": "normal",
                        "learning_objective": "Explain this idea in your own words.",
                    },
                    {
                        "name": "Why XOR matters",
                        "type": "concept",
                        "kind": "concept",
                        "weight": "normal",
                        "learning_objective": "Explain this idea in your own words.",
                    },
                ],
            }
        ],
    )


# ── naming ──────────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_build_names_the_path_and_a_rebuild_keeps_that_name(path_id):
    """A rebuild replaces the map, never the identity.

    Before paths had names, the display name was the first module's — so
    rebuilding renamed the course out from under the learner, and the tutor
    could no longer find "the quadratics path" they asked to switch back to.
    """
    build = MasteryBuildTool()
    first = await build.execute(
        _mastery_path_id=path_id,
        path_name="一元二次方程基础",
        modules=[
            {
                "name": "模块一：定义",
                "knowledge_points": [
                    {
                        "name": "标准形式",
                        "kind": "concept",
                        "weight": "normal",
                        "learning_objective": "Explain this idea in your own words.",
                    }
                ],
            }
        ],
    )
    assert json.loads(first.content)["path_name"] == "一元二次方程基础"

    rebuilt = await build.execute(
        _mastery_path_id=path_id,
        mode="replace",
        path_name="配方法",
        modules=[
            {
                "name": "模块一：配方法",
                "knowledge_points": [
                    {
                        "name": "配方法解方程",
                        "kind": "concept",
                        "weight": "normal",
                        "learning_objective": "Explain this idea in your own words.",
                    }
                ],
            }
        ],
    )
    payload = json.loads(rebuilt.content)
    assert payload["path_name"] == "一元二次方程基础"
    assert payload["map"]["modules"][0]["name"] == "模块一：配方法"
    assert LearningStore().load(path_id).name == "一元二次方程基础"


@pytest.mark.asyncio
async def test_build_without_a_name_still_reports_the_derived_one(path_id):
    result = await MasteryBuildTool().execute(
        _mastery_path_id=path_id,
        modules=[
            {
                "name": "Module 1",
                "knowledge_points": [
                    {
                        "name": "Truth tables",
                        "kind": "concept",
                        "weight": "normal",
                        "learning_objective": "Explain this idea in your own words.",
                    }
                ],
            }
        ],
    )
    assert json.loads(result.content)["path_name"] == "Module 1"
    assert LearningStore().load(path_id).name == ""


@pytest.mark.asyncio
async def test_paths_listing_shows_the_stable_name(path_id):
    """What the tutor matches against when the learner names a path."""
    await MasteryBuildTool().execute(
        _mastery_path_id=path_id,
        path_name="Quadratics",
        modules=[
            {
                "name": "Module 1",
                "knowledge_points": [
                    {
                        "name": "Standard form",
                        "kind": "concept",
                        "weight": "normal",
                        "learning_objective": "Explain this idea in your own words.",
                    }
                ],
            }
        ],
    )
    await MasteryBuildTool().execute(
        _mastery_path_id=path_id,
        mode="replace",
        modules=[
            {
                "name": "Completing the square",
                "knowledge_points": [
                    {
                        "name": "Method",
                        "kind": "concept",
                        "weight": "normal",
                        "learning_objective": "Explain this idea in your own words.",
                    }
                ],
            }
        ],
    )

    payload = json.loads((await MasteryPathsTool().execute(_mastery_path_id=path_id)).content)
    assert [p["name"] for p in payload["paths"]] == ["Quadratics"]


# ── build ───────────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_build_creates_path(path_id):
    result = await _build_basic(path_id)
    assert result.success
    payload = json.loads(result.content)
    assert payload["knowledge_points_added"] == 2
    assert payload["map"]["counts"]["total"] == 2


@pytest.mark.asyncio
async def test_build_rejects_empty_modules(path_id):
    result = await MasteryBuildTool().execute(_mastery_path_id=path_id, modules=[])
    assert result.success is False


@pytest.mark.asyncio
async def test_build_append_keeps_existing(path_id):
    await _build_basic(path_id)
    result = await MasteryBuildTool().execute(
        _mastery_path_id=path_id,
        mode="append",
        modules=[
            {
                "name": "Module 2",
                "knowledge_points": [
                    {
                        "name": "Adders",
                        "type": "procedure",
                        "kind": "concept",
                        "weight": "normal",
                        "learning_objective": "Explain this idea in your own words.",
                    }
                ],
            }
        ],
    )
    payload = json.loads(result.content)
    assert payload["map"]["counts"]["total"] == 3  # 2 existing + 1 appended


@pytest.mark.asyncio
async def test_build_unknown_type_defaults_to_concept(path_id):
    result = await MasteryBuildTool().execute(
        _mastery_path_id=path_id,
        modules=[
            {
                "name": "M",
                "knowledge_points": [
                    {
                        "name": "Thing",
                        "kind": "concept",
                        "weight": "normal",
                        "type": "nonsense",
                        "learning_objective": "Explain this idea in your own words.",
                    }
                ],
            }
        ],
    )
    kp = json.loads(result.content)["map"]["modules"][0]["knowledge_points"][0]
    assert kp["type"] == "concept"


# ── status ───────────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_status_empty_path_asks_for_build(path_id):
    payload = json.loads((await MasteryStatusTool().execute(_mastery_path_id=path_id)).content)
    assert payload["status"] == "empty"


@pytest.mark.asyncio
async def test_status_points_at_first_objective(path_id):
    await _build_basic(path_id)
    payload = json.loads((await MasteryStatusTool().execute(_mastery_path_id=path_id)).content)
    assert payload["status"] == "active"
    assert payload["next"]["action"] == "probe"
    assert payload["next"]["knowledge_point_type"] == "memory"


@pytest.mark.asyncio
async def test_no_path_id_fails_closed():
    result = await MasteryStatusTool().execute(_mastery_path_id="")
    assert result.success is False


# ── quiz + grade: the deterministic objective gate ───────────────────────────


# ── assess: the qualitative gate ─────────────────────────────────────────────


# ── path switching: a conversation is not bound to one path ───────────────


async def _build_named(path_id: str, module_name: str) -> None:
    await MasteryBuildTool().execute(
        _mastery_path_id=path_id,
        mode="replace",
        modules=[
            {
                "name": module_name,
                "knowledge_points": [
                    {
                        "name": f"{module_name} basics",
                        "type": "concept",
                        "kind": "concept",
                        "weight": "normal",
                        "learning_objective": "Explain this idea in your own words.",
                    }
                ],
            }
        ],
    )


@pytest.mark.asyncio
async def test_paths_tool_reports_every_path_and_marks_the_active_one(path_id):
    await _build_named("calculus", "Calculus")
    await _build_named("algebra", "Algebra")

    payload = json.loads((await MasteryPathsTool().execute(_mastery_path_id="algebra")).content)

    assert payload["active_path_id"] == "algebra"
    by_id = {entry["path_id"]: entry for entry in payload["paths"]}
    assert by_id.keys() == {"calculus", "algebra"}
    assert by_id["algebra"]["active"] is True
    assert by_id["calculus"]["active"] is False
    assert by_id["calculus"]["objectives"] == 1
    assert by_id["calculus"]["mastered"] == 0


@pytest.mark.asyncio
async def test_paths_tool_hides_paths_with_nothing_to_teach(path_id):
    await _build_named("calculus", "Calculus")
    # A conversation-owned scratch path exists as soon as a mastery turn runs,
    # long before anyone builds objectives into it.
    with LearningStore().transaction("empty_scratch", create=True):
        pass

    payload = json.loads((await MasteryPathsTool().execute(_mastery_path_id="calculus")).content)

    assert [entry["path_id"] for entry in payload["paths"]] == ["calculus"]


@pytest.mark.asyncio
async def test_switch_rebinds_the_running_turn_and_the_conversation(path_id, session_store):
    await _build_named("calculus", "Calculus")
    await _build_named("algebra", "Algebra")
    store = LearningStore()
    store.bind_session("calculus", "session-1")
    bound: list[str] = []

    result = await MasterySwitchTool().execute(
        path_id="algebra",
        _mastery_path_id="calculus",
        _session_id="session-1",
        _turn_id="turn-1",
        _bind_active_path=bound.append,
    )

    assert result.success
    payload = json.loads(result.content)
    assert payload["previous_path_id"] == "calculus"
    assert payload["active_path_id"] == "algebra"
    # The rest of THIS turn must operate on the new path...
    assert bound == ["algebra"]
    # ...and the conversation's one membership moves with it.
    assert store.path_id_for_session("session-1") == "algebra"
    assert store.list_session_ids("calculus") == []


@pytest.mark.asyncio
async def test_switch_to_an_unknown_path_changes_nothing(path_id):
    await _build_named("calculus", "Calculus")
    store = LearningStore()
    store.bind_session("calculus", "session-1")
    bound: list[str] = []

    result = await MasterySwitchTool().execute(
        path_id="not_a_path",
        _mastery_path_id="calculus",
        _session_id="session-1",
        _turn_id="turn-1",
        _bind_active_path=bound.append,
    )

    assert not result.success
    assert "mastery_paths" in result.content
    assert bound == []
    assert store.path_id_for_session("session-1") == "calculus"


@pytest.mark.asyncio
async def test_switch_into_a_path_another_conversation_is_on(path_id, session_store):
    """No cross-conversation guard beyond academic transactions."""
    await _build_named("calculus", "Calculus")
    await _build_named("algebra", "Algebra")
    store = LearningStore()
    store.bind_session("calculus", "session-1")
    store.bind_session("algebra", "session-2")
    bound: list[str] = []

    result = await MasterySwitchTool().execute(
        path_id="algebra",
        _mastery_path_id="calculus",
        _session_id="session-1",
        _turn_id="turn-1",
        _bind_active_path=bound.append,
    )

    assert result.success
    assert bound == ["algebra"]
    assert sorted(store.list_session_ids("algebra")) == ["session-1", "session-2"]


@pytest.mark.asyncio
async def test_leave_falls_back_to_the_conversation_scratch_path(path_id, session_store):
    await _build_named("calculus", "Calculus")
    store = LearningStore()
    store.bind_session("calculus", "session-1")
    bound: list[str] = []

    result = await MasteryLeaveTool().execute(
        _mastery_path_id="calculus",
        _session_id="session-1",
        _turn_id="turn-1",
        _bind_active_path=bound.append,
    )

    assert result.success
    payload = json.loads(result.content)
    assert payload["previous_path_id"] == "calculus"
    assert payload["active_path_id"] == "session-1"
    assert bound == ["session-1"]
    # The course keeps everything and stays resumable.
    assert store.load("calculus") is not None
    assert store.path_id_for_session("session-1") == "session-1"


@pytest.mark.asyncio
async def test_leave_makes_the_conversation_own_its_scratch_path(path_id, session_store):
    """Otherwise leaving strews empty orphan paths that nothing cleans up."""
    await _build_named("calculus", "Calculus")
    store = LearningStore()
    store.bind_session("calculus", "session-1")

    await MasteryLeaveTool().execute(
        _mastery_path_id="calculus",
        _session_id="session-1",
        _turn_id="turn-1",
        _bind_active_path=lambda _path_id: None,
    )
    removed = store.detach_session(
        user_id=get_current_user().id,
        workspace_id=current_workspace_id(),
        session_id="session-1",
        delete_owned_orphans=True,
    )

    assert removed == ["session-1"]
    assert store.exists("session-1") is False
    assert store.exists("calculus") is True


@pytest.mark.asyncio
async def test_pending_question_without_explanation_still_deserializes(path_id):
    """Paths persisted before the field existed must load unchanged."""
    legacy = PendingQuestion.model_validate(
        {
            "question_id": "q1",
            "knowledge_point_id": "kp1",
            "prompt": "old question",
            "expected_answer": "yes",
        }
    )
    assert legacy.explanation == ""
    assert legacy.difficulty == ""


# ── revising one module's waypoints ─────────────────────────────────────────


async def _build_with_objective(path_id):
    build = MasteryBuildTool()
    return await build.execute(
        _mastery_path_id=path_id,
        path_name="命题逻辑",
        modules=[
            {
                "name": "布尔基础",
                "objective": "读懂一个真值表并判断两个命题是否等价",
                "knowledge_points": [
                    {
                        "name": "真值表",
                        "type": "memory",
                        "kind": "concept",
                        "weight": "normal",
                        "learning_objective": "Explain this idea in your own words.",
                    },
                    {
                        "name": "XOR 的意义",
                        "type": "concept",
                        "kind": "concept",
                        "weight": "normal",
                        "learning_objective": "Explain this idea in your own words.",
                    },
                ],
            }
        ],
    )


@pytest.mark.asyncio
async def test_build_keeps_the_module_objective(path_id):
    """The objective is the contract a revision is later measured against, so
    it has to survive the build that wrote it."""
    payload = json.loads((await _build_with_objective(path_id)).content)
    module = payload["map"]["modules"][0]
    assert module["objective"] == "读懂一个真值表并判断两个命题是否等价"


@pytest.mark.asyncio
async def test_revise_rewrites_a_waypoint_and_resets_only_its_progress(path_id):
    from deeptutor.capabilities.mastery.tools import MasteryReviseTool

    built = json.loads((await _build_with_objective(path_id)).content)
    module = built["map"]["modules"][0]
    target = module["knowledge_points"][1]

    revised = await MasteryReviseTool().execute(
        _mastery_path_id=path_id,
        module_id=module["id"],
        rewrite=[
            {
                "knowledge_point_id": target["id"],
                "name": "用 XOR 判断两个命题何时等价",
                "type": "procedure",
                "kind": "concept",
                "weight": "normal",
            }
        ],
    )
    payload = json.loads(revised.content)
    assert payload["status"] == "revised"
    # The promise the revision had to stay inside is echoed back with it.
    assert payload["module_objective"] == "读懂一个真值表并判断两个命题是否等价"
    names = [kp["name"] for kp in payload["knowledge_points"]]
    assert names == ["真值表", "用 XOR 判断两个命题何时等价"]
    # A restated waypoint is a different waypoint: fresh id, progress reset,
    # and the tutor is told so it can say so.
    assert payload["knowledge_points"][1]["id"] != target["id"]
    assert payload["knowledge_points"][1]["type"] == "procedure"
    assert payload["progress_reset"] == ["XOR 的意义"]
    # The untouched waypoint keeps its identity, and so its evidence.
    assert payload["knowledge_points"][0]["id"] == module["knowledge_points"][0]["id"]


@pytest.mark.asyncio
async def test_build_append_resolves_client_refs_to_final_map_ids(path_id):
    from deeptutor.capabilities.mastery.tools import MasteryBuildTool

    await MasteryBuildTool().execute(
        _mastery_path_id=path_id,
        modules=[
            {
                "name": "Foundations",
                "knowledge_points": [
                    {
                        "name": "Vectors",
                        "kind": "concept",
                        "weight": "normal",
                        "learning_objective": "Explain this idea in your own words.",
                    }
                ],
            }
        ],
    )

    built = await MasteryBuildTool().execute(
        _mastery_path_id=path_id,
        mode="append",
        modules=[
            {
                "name": "Products",
                "knowledge_points": [
                    {
                        "client_ref": "dot-product",
                        "name": "Dot product",
                        "kind": "concept",
                        "weight": "normal",
                        "learning_objective": "Explain this idea in your own words.",
                        "prerequisite_refs": ["test_path_m0_kp0"],
                    }
                ],
            }
        ],
    )

    assert built.success, built.content
    payload = json.loads(built.content)
    modules = payload["map"]["modules"]
    appended = modules[1]["knowledge_points"][0]
    assert appended["id"] == "test_path_m1_kp0"
    assert appended["prerequisite_ids"] == [modules[0]["knowledge_points"][0]["id"]]


@pytest.mark.asyncio
async def test_revise_rewrites_edges_across_modules(path_id):
    from deeptutor.capabilities.mastery.tools import MasteryBuildTool, MasteryReviseTool

    await MasteryBuildTool().execute(
        _mastery_path_id=path_id,
        modules=[
            {
                "name": "Foundations",
                "knowledge_points": [
                    {
                        "name": "Sets",
                        "kind": "concept",
                        "weight": "normal",
                        "learning_objective": "Explain this idea in your own words.",
                    }
                ],
            },
            {
                "name": "Relations",
                "knowledge_points": [
                    {
                        "name": "Functions",
                        "kind": "concept",
                        "weight": "normal",
                        "learning_objective": "Explain this idea in your own words.",
                    }
                ],
            },
        ],
    )
    await MasteryBuildTool().execute(
        _mastery_path_id=path_id,
        mode="append",
        modules=[
            {
                "name": "Applications",
                "knowledge_points": [
                    {
                        "name": "Composition",
                        "kind": "concept",
                        "weight": "normal",
                        "learning_objective": "Explain this idea in your own words.",
                        "prerequisite_refs": ["test_path_m0_kp0"],
                    }
                ],
            }
        ],
    )

    revised = await MasteryReviseTool().execute(
        _mastery_path_id=path_id,
        module_id="test_path_m0",
        rewrite=[{"knowledge_point_id": "test_path_m0_kp0", "name": "Sets and subsets"}],
    )

    payload = json.loads(revised.content)
    rewritten = payload["map"]["modules"][0]["knowledge_points"][0]
    dependent = payload["map"]["modules"][2]["knowledge_points"][0]
    assert rewritten["id"] != "test_path_m0_kp0"
    assert dependent["prerequisite_ids"] == [rewritten["id"]]


@pytest.mark.asyncio
async def test_revise_remove_reports_every_dependent_across_modules(path_id):
    from deeptutor.capabilities.mastery.tools import MasteryBuildTool, MasteryReviseTool

    await MasteryBuildTool().execute(
        _mastery_path_id=path_id,
        modules=[
            {
                "name": "Foundations",
                "knowledge_points": [
                    {
                        "name": "Sets",
                        "kind": "concept",
                        "weight": "normal",
                        "learning_objective": "Explain this idea in your own words.",
                    }
                ],
            },
            {
                "name": "Relations",
                "knowledge_points": [
                    {
                        "name": "Functions",
                        "kind": "concept",
                        "weight": "normal",
                        "learning_objective": "Explain this idea in your own words.",
                    }
                ],
            },
        ],
    )
    await MasteryBuildTool().execute(
        _mastery_path_id=path_id,
        mode="append",
        modules=[
            {
                "name": "Applications",
                "knowledge_points": [
                    {
                        "name": "Composition",
                        "kind": "concept",
                        "weight": "normal",
                        "learning_objective": "Explain this idea in your own words.",
                        "prerequisite_refs": ["test_path_m0_kp0"],
                    },
                    {
                        "name": "Inverses",
                        "kind": "concept",
                        "weight": "normal",
                        "learning_objective": "Explain this idea in your own words.",
                        "prerequisite_refs": ["test_path_m0_kp0"],
                    },
                ],
            }
        ],
    )

    refused = await MasteryReviseTool().execute(
        _mastery_path_id=path_id,
        module_id="test_path_m0",
        remove=["test_path_m0_kp0"],
    )

    assert refused.success is False
    assert "Composition" in refused.content
    assert "Inverses" in refused.content
    assert "Remove or change" in refused.content


@pytest.mark.asyncio
async def test_revise_relation_omission_inherits_and_empty_clears(path_id):
    from deeptutor.capabilities.mastery.tools import MasteryBuildTool, MasteryReviseTool

    await MasteryBuildTool().execute(
        _mastery_path_id=path_id,
        modules=[
            {
                "name": "Logic",
                "knowledge_points": [
                    {
                        "client_ref": "truth-tables",
                        "name": "Truth tables",
                        "kind": "concept",
                        "weight": "normal",
                        "learning_objective": "Explain this idea in your own words.",
                    },
                    {
                        "name": "Equivalence",
                        "kind": "concept",
                        "weight": "normal",
                        "learning_objective": "Explain this idea in your own words.",
                        "prerequisite_refs": ["truth-tables"],
                    },
                ],
            }
        ],
    )
    inherited = await MasteryReviseTool().execute(
        _mastery_path_id=path_id,
        module_id="test_path_m0",
        rewrite=[{"knowledge_point_id": "test_path_m0_kp1", "name": "Logical equivalence"}],
    )
    assert inherited.success, inherited.content
    inherited_point = json.loads(inherited.content)["knowledge_points"][1]
    assert inherited_point["prerequisite_ids"] == ["test_path_m0_kp0"]

    cleared = await MasteryReviseTool().execute(
        _mastery_path_id=path_id,
        module_id="test_path_m0",
        rewrite=[
            {
                "knowledge_point_id": inherited_point["id"],
                "name": "Logical equivalence without a required prerequisite",
                "kind": "concept",
                "weight": "normal",
                "prerequisite_ids": [],
            }
        ],
    )
    cleared_point = json.loads(cleared.content)["knowledge_points"][1]
    assert cleared_point["prerequisite_ids"] == []


@pytest.mark.asyncio
async def test_revise_adds_and_removes_within_one_module(path_id):
    from deeptutor.capabilities.mastery.tools import MasteryReviseTool

    built = json.loads((await _build_with_objective(path_id)).content)
    module = built["map"]["modules"][0]

    revised = await MasteryReviseTool().execute(
        _mastery_path_id=path_id,
        module_id=module["id"],
        remove=[module["knowledge_points"][0]["id"]],
        add=[
            {
                "name": "德摩根定律",
                "type": "memory",
                "kind": "concept",
                "weight": "normal",
                "learning_objective": "Explain this idea in your own words.",
            }
        ],
    )
    payload = json.loads(revised.content)
    assert [kp["name"] for kp in payload["knowledge_points"]] == ["XOR 的意义", "德摩根定律"]
    assert payload["progress_reset"] == []


@pytest.mark.asyncio
async def test_revise_rejects_an_unknown_module_by_listing_the_real_ones(path_id):
    from deeptutor.capabilities.mastery.tools import MasteryReviseTool

    await _build_with_objective(path_id)
    result = await MasteryReviseTool().execute(
        _mastery_path_id=path_id,
        module_id="not_a_module",
        remove=["whatever"],
    )
    assert result.success is False
    assert "布尔基础" in result.content


# ── intake: who is learning this goal ───────────────────────────────────────


@pytest.mark.asyncio
async def test_status_asks_for_intake_until_the_learner_has_been_asked(path_id):
    """A goal nobody has been asked about must say so, not quietly design a
    route for an average learner who does not exist."""
    from deeptutor.capabilities.mastery.tools import MasteryProfileTool

    before = tool_payload(await MasteryStatusTool().execute(_mastery_path_id=path_id))
    assert before["intake_needed"] is True
    assert before["learner_profile"] is None
    assert "how much time" in before["intake_instruction"]

    await MasteryProfileTool().execute(
        _mastery_path_id=path_id,
        prior_knowledge="矩阵乘法会，特征值忘了",
        time_budget="两周，每天晚上一小时",
    )
    after = tool_payload(await MasteryStatusTool().execute(_mastery_path_id=path_id))
    assert after["intake_needed"] is False
    assert after["learner_profile"]["time_budget"] == "两周，每天晚上一小时"


@pytest.mark.asyncio
async def test_the_profile_travels_with_every_status_call_not_just_the_first(path_id):
    """The failure intake exists to prevent is being forgotten by the thirtieth
    knowledge point — so the profile rides on the built path's status too."""
    from deeptutor.capabilities.mastery.tools import MasteryProfileTool

    await MasteryProfileTool().execute(
        _mastery_path_id=path_id, preferences="中文讲解，术语保留英文"
    )
    await _build_basic(path_id)

    status = tool_payload(await MasteryStatusTool().execute(_mastery_path_id=path_id))
    assert status["status"] == "active"
    assert status["learner_profile"]["preferences"] == "中文讲解，术语保留英文"
    assert status["intake_needed"] is False


@pytest.mark.asyncio
async def test_a_correction_merges_instead_of_wiping_the_other_answers(path_id):
    from deeptutor.capabilities.mastery.tools import MasteryProfileTool

    profile = MasteryProfileTool()
    await profile.execute(
        _mastery_path_id=path_id,
        prior_knowledge="学过一学期线性代数",
        target_level="能看懂论文里的推导",
        time_budget="一个月",
    )
    # Months later: only the time changed.
    corrected = json.loads(
        (await profile.execute(_mastery_path_id=path_id, time_budget="改成两周")).content
    )
    assert corrected["updated_fields"] == ["time_budget"]
    expected_answers = {
        "prior_knowledge": "学过一学期线性代数",
        "target_level": "能看懂论文里的推导",
        "time_budget": "改成两周",
        "preferences": "",
        "teaching_strategy": "probe_first",
        "notes": "",
    }
    # Advisory teaching projections accompany these durable intake answers.
    assert {key: corrected["learner_profile"][key] for key in expected_answers} == expected_answers


@pytest.mark.asyncio
async def test_teach_first_preference_persists_and_changes_next_step(path_id):
    from deeptutor.capabilities.mastery.tools import MasteryProfileTool

    profile = MasteryProfileTool()
    selected = await profile.execute(_mastery_path_id=path_id, teaching_strategy="teach_first")
    assert selected.success is True
    await _build_basic(path_id)
    status = tool_payload(await MasteryStatusTool().execute(_mastery_path_id=path_id))
    assert status["learner_profile"]["teaching_strategy"] == "teach_first"
    assert status["next"]["action"] == "teach"

    restored = await profile.execute(_mastery_path_id=path_id, teaching_strategy="probe_first")
    assert restored.success is True
    status = tool_payload(await MasteryStatusTool().execute(_mastery_path_id=path_id))
    assert status["next"]["action"] == "probe"
    invalid = await profile.execute(_mastery_path_id=path_id, teaching_strategy="skip_all")
    assert invalid.success is False


@pytest.mark.asyncio
async def test_resending_an_unchanged_answer_reports_no_new_information(path_id):
    """Re-sending what is already on file must not read back as the learner
    having said something new."""
    from deeptutor.capabilities.mastery.tools import MasteryProfileTool

    profile = MasteryProfileTool()
    await profile.execute(_mastery_path_id=path_id, target_level="能自己实现一遍")
    again = json.loads(
        (await profile.execute(_mastery_path_id=path_id, target_level="能自己实现一遍")).content
    )
    assert again["updated_fields"] == []


@pytest.mark.asyncio
async def test_an_empty_profile_call_is_refused_with_the_fields_it_wanted(path_id):
    from deeptutor.capabilities.mastery.tools import MasteryProfileTool

    result = await MasteryProfileTool().execute(_mastery_path_id=path_id)
    assert result.success is False
    assert "time_budget" in result.content
