# Modified by the Gradus project, 2026.
"""The mode decides what a mastery conversation may do — and can change.

Enforcement lives at call time rather than at mount time (see
``deeptutor.capabilities.mastery.mode``), so these drive the tools directly:
that is exactly where the guarantee now is.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from deeptutor.capabilities.mastery.mode import (
    MODES,
    OUTLINE,
    REVIEW,
    STUDY,
    enforced_mode,
    normalize_mode,
    owning_modes,
    tool_is_allowed,
)
from deeptutor.capabilities.mastery.tools import MASTERY_TOOL_NAMES
from deeptutor.learning.storage import LearningStore
from deeptutor.learning.tests.quiz_registration import register_quiz
from deeptutor.tools.mastery_tool import (
    MasteryBuildTool,
    MasteryModeTool,
    MasteryReviseTool,
    MasteryStatusTool,
)


@pytest.fixture
def path_id(tmp_path, monkeypatch):
    def _init(self, root_arg=None):
        from pathlib import Path

        from tests.account_fixtures import current_learning_scope

        self._scope = current_learning_scope()
        self._root = Path(tmp_path) / "learning"
        self._root.mkdir(parents=True, exist_ok=True)

    monkeypatch.setattr(LearningStore, "__init__", _init)
    return "test_path"


async def _build(path_id, mode=OUTLINE):
    return await MasteryBuildTool().execute(
        _mastery_path_id=path_id,
        _mastery_session_mode=mode,
        path_name="扩散模型",
        modules=[
            {
                "name": "前向过程",
                "objective": "说清楚噪声是怎么一步步加上去的",
                "knowledge_points": [
                    {
                        "name": "加噪调度",
                        "type": "concept",
                        "kind": "concept",
                        "weight": "normal",
                        "learning_objective": "Explain this idea in your own words.",
                    },
                    {
                        "name": "重参数化技巧",
                        "type": "concept",
                        "kind": "concept",
                        "weight": "normal",
                        "learning_objective": "Explain this idea in your own words.",
                    },
                ],
            }
        ],
    )


# ── the table itself ───────────────────────────────────────────────────────


def test_changing_the_map_belongs_to_outline_alone():
    for tool in ("mastery_build", "mastery_revise"):
        assert owning_modes(tool) == (OUTLINE,), tool
        assert tool_is_allowed(tool, OUTLINE)
        assert not tool_is_allowed(tool, STUDY)
        assert not tool_is_allowed(tool, REVIEW)


def test_grading_and_skipping_tm_cards_belong_to_study_and_review():
    for tool in (
        "mastery_grade",
        "mastery_skip_question",
    ):
        assert owning_modes(tool) == (STUDY, REVIEW), tool
        assert not tool_is_allowed(tool, OUTLINE)




@pytest.mark.asyncio
async def test_book_toc_execute_refuses_non_outline_and_none_modes():
    from deeptutor.tools.builtin import BookTocTool

    for mode in (None, STUDY, REVIEW):
        result = await BookTocTool().execute(
            kb_name="Course",
            doc="lay.pdf",
            _mastery_session_mode=mode,
        )
        assert result.success is False, mode
        assert "outline" in result.content


def test_book_toc_receives_the_mastery_mode_from_the_loop():
    """The gate only works if the KB built-in is told which mode it runs in."""
    from deeptutor.capabilities.mastery.loop import MasteryLoopCapability
    from deeptutor.core.context import UnifiedContext

    context = UnifiedContext(
        metadata={
            "mastery_mode": "path",
            "mastery_path_id": "path-1",
            "mastery_session_mode": STUDY,
        }
    )

    updated = MasteryLoopCapability().augment_kwargs("book_toc", {}, context)

    assert updated["_mastery_session_mode"] == STUDY


def test_everything_else_is_shared_by_every_mode():
    """ "Where am I", "who is learning this", "read that", "change modes" are
    true regardless of what the sitting is for."""
    shared = {
        "mastery_status",
        "mastery_mode",
        "mastery_profile",
        "mastery_paths",
        "mastery_switch",
        "mastery_leave",
    }
    assert shared <= set(MASTERY_TOOL_NAMES)
    for tool in shared:
        for mode in MODES:
            assert tool_is_allowed(tool, mode), (tool, mode)


def test_a_conversation_that_never_recorded_a_mode_is_not_restricted():
    """The CLI, the SDK and every pre-modes conversation pass no mode. Reading
    that as a real mode would forbid things they have always been able to do."""
    assert enforced_mode(None) is None
    assert enforced_mode("") is None
    assert enforced_mode("something_new") is None
    for tool in MASTERY_TOOL_NAMES:
        assert tool_is_allowed(tool, None), tool
    # …while the mode shown and framed with still has to be *something*.
    assert normalize_mode(None) == STUDY


# ── enforcement, driven through the real tools ─────────────────────────────


@pytest.mark.asyncio
async def test_a_study_mode_conversation_cannot_replace_the_agreed_outline(path_id):
    await _build(path_id)
    refused = await MasteryBuildTool().execute(
        _mastery_path_id=path_id,
        _mastery_session_mode=STUDY,
        modules=[
            {
                "name": "别的课",
                "knowledge_points": [
                    {
                        "name": "别的知识点",
                        "kind": "concept",
                        "weight": "normal",
                        "learning_objective": "Explain this idea in your own words.",
                    }
                ],
            }
        ],
    )
    assert refused.success is False
    assert "'outline'" in refused.content
    # …and the agreed outline is untouched.
    status = json.loads(
        (
            await MasteryStatusTool().execute(_mastery_path_id=path_id, _mastery_session_mode=STUDY)
        ).content
    )
    assert [m["name"] for m in status["map"]["modules"]] == ["前向过程"]
    assert status["mode"] == STUDY


@pytest.mark.asyncio
async def test_review_refuses_a_knowledge_point_that_is_not_mastered_yet(path_id):
    """What separates reviewing from studying, now that a due date no longer
    gates the mode: review re-tests proven work, it does not open new ground."""
    await _build(path_id)
    refused = await register_quiz(
        _mastery_path_id=path_id,
        _mastery_session_mode=REVIEW,
        knowledge_point_id=f"{path_id}_m0_kp0",
        question="加噪调度是什么？",
        expected_answer="A",
        question_type="short",
    )
    assert refused.success is False
    assert "study" in refused.content


# ── switching ──────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_studying_a_goal_with_no_outline_is_the_one_refused_switch(path_id):
    refused = await MasteryModeTool().execute(
        _mastery_path_id=path_id, _mastery_session_mode=OUTLINE, mode=STUDY
    )
    assert refused.success is False
    assert "no outline" in refused.content


@pytest.mark.asyncio
async def test_switching_to_review_is_never_refused(path_id):
    """A due date is a passive reminder; active review is always allowed."""
    await _build(path_id)
    result = await MasteryModeTool().execute(
        _mastery_path_id=path_id, _mastery_session_mode=STUDY, mode=REVIEW
    )
    assert result.success is True
    assert json.loads(result.content)["mode"] == REVIEW


@pytest.mark.asyncio
async def test_revising_is_reachable_from_a_lesson_by_switching(path_id):
    await _build(path_id)
    module_id = f"{path_id}_m0"
    assert (
        await MasteryReviseTool().execute(
            _mastery_path_id=path_id,
            _mastery_session_mode=STUDY,
            module_id=module_id,
            remove=[f"{path_id}_m0_kp1"],
        )
    ).success is False

    bound: list[str] = []
    await MasteryModeTool().execute(
        _mastery_path_id=path_id,
        _mastery_session_mode=STUDY,
        _bind_active_mode=bound.append,
        mode=OUTLINE,
    )
    revised = await MasteryReviseTool().execute(
        _mastery_path_id=path_id,
        _mastery_session_mode=bound[-1],
        module_id=module_id,
        remove=[f"{path_id}_m0_kp1"],
    )
    assert revised.success is True
    assert [kp["name"] for kp in json.loads(revised.content)["knowledge_points"]] == ["加噪调度"]


# ── standing inside a goal the learner just created ────────────────────────


async def _create_goal(path_id, *, goal: str, name: str = "中国近代史"):
    """A goal made the way the wizard makes one: named, with a stated goal,
    and deliberately without an outline."""
    from deeptutor.learning.models import TopicMetadata
    from deeptutor.learning.service import LearningService

    store = LearningStore()
    return LearningService(store).create_topic(
        path_id,
        name=name,
        modules=[],
        metadata=TopicMetadata(path_id=path_id, goal=goal, emoji="🧭"),
        sources=[],
    )


@pytest.mark.asyncio
async def test_status_names_the_goal_it_is_standing_in(path_id):
    """The tutor could not see the sentence the learner wrote when they created
    the goal — the map carries a name, and the goal lived only in the
    dashboard. A conversation inside a brand-new goal therefore read as a
    conversation standing nowhere."""
    await _create_goal(path_id, goal="我想学习中国近代史")

    status = json.loads(
        (
            await MasteryStatusTool().execute(
                _mastery_path_id=path_id, _mastery_session_mode=OUTLINE
            )
        ).content
    )
    assert status["status"] == "empty"
    assert status["path_id"] == path_id
    assert status["path_name"] == "中国近代史"
    assert status["goal"] == "我想学习中国近代史"


@pytest.mark.asyncio
async def test_a_freshly_created_goal_is_never_reported_as_belonging_nowhere(path_id):
    """The failure this guards: the tutor read
    "no outline" as "this conversation is not on a path", listed the five goals
    the learner had built before, and asked which one they meant — while
    standing inside the one they had just created."""
    # Two other goals exist, which is what used to trigger the "pick one" path.
    await _build("other_a")
    await _build("other_b")
    await _create_goal(path_id, goal="我想学习中国近代史")

    message = json.loads(
        (
            await MasteryStatusTool().execute(
                _mastery_path_id=path_id, _mastery_session_mode=OUTLINE
            )
        ).content
    )["message"]
    assert "中国近代史" in message
    assert "我想学习中国近代史" in message
    assert "mastery_build" in message
    # …and none of the invitations that sent it wandering.
    assert "mastery_switch" not in message
    assert "which one they mean" not in message


@pytest.mark.asyncio
async def test_a_scratch_conversation_still_offers_the_goals_built_elsewhere(path_id):
    """The other half of the same fork must keep working: a bare chat that
    resolved to its own id is genuinely not on any goal (#909)."""
    await _build("other_a")
    await _build("other_b")

    message = json.loads(
        (await MasteryStatusTool().execute(_mastery_path_id="scratch_session")).content
    )["message"]
    assert "not on a course" in message
    assert "2 courses built elsewhere" in message
    assert "mastery_switch" in message


@pytest.mark.asyncio
async def test_a_built_goal_reports_its_identity_too(path_id):
    """Not only the empty case: the tutor should know which goal it is teaching
    on every round, not just before there is an outline."""
    await _create_goal(path_id, goal="我想学习中国近代史")
    await _build(path_id)

    status = json.loads(
        (
            await MasteryStatusTool().execute(_mastery_path_id=path_id, _mastery_session_mode=STUDY)
        ).content
    )
    assert status["status"] == "active"
    assert status["goal"] == "我想学习中国近代史"
    assert status["path_id"] == path_id


# ── what the prompt has to keep saying ─────────────────────────────────────


def _pack(language: str) -> dict:
    import yaml

    prompts = Path(__file__).resolve().parents[2] / "capabilities" / "mastery" / "prompts"
    return yaml.safe_load((prompts / language / "mastery_loop.yaml").read_text(encoding="utf-8"))


def test_naming_an_activity_is_documented_as_a_mode_request(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    playbook = _pack("en")["playbook"]
    assert "mastery_mode" in playbook
    assert "that is a mode request" in playbook


def test_the_outline_metaphor_is_gone_from_learner_facing_copy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """'Map' was a metaphor the product does not use anywhere the learner can
    see; the word is 'outline'."""
    monkeypatch.chdir(tmp_path)
    pack = _pack("en")
    blob = "\n".join(
        [
            pack["general"],
            pack["playbook"],
            *pack["session"].values(),
            pack["loop"]["system"],
        ]
    )
    assert "地图" not in blob
    assert " map" not in blob


def test_outline_prompt_grounds_modules_in_toc_and_retrieval(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The outline must be based on the books' persisted TOCs and sampled
    chapters, while still being organised around the learner's goal."""
    monkeypatch.chdir(tmp_path)
    outline = _pack("en")["session"]["outline"]
    assert "book_toc" in outline
    assert "rag" in outline
    assert "must state that evidence" in outline
    assert "source_kind=file" in outline and "source_id" in outline
    assert "never transcribe one book" in outline


def test_outline_prompt_finds_books_by_subject_not_file_name(tmp_path: Path, monkeypatch) -> None:
    """A Chinese query must also find an English-titled book."""
    monkeypatch.chdir(tmp_path)
    outline = _pack("en")["session"]["outline"]
    assert "复变函数" in outline and "complex analysis" in outline
    assert "file-name keyword" in outline
    assert "book_toc" in outline
