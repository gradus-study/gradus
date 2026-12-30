# MIT-licensed project file (not derived from DeepTutor sources).
"""Grading what the student sent from a card or typed in the chat."""

import json

import pytest

from deeptutor.agents.chat.agentic_pipeline import AgenticChatPipeline
from deeptutor.capabilities.mastery.tools import MasteryGradeTool
from deeptutor.core.context import UnifiedContext
from deeptutor.learning.turn_adapter import LearningTurnAdapter
from deeptutor.learning.turn_hooks import CardAnswer
from deeptutor.runtime.agentic.tool_dispatch import prepare_tool_args
from deeptutor.services.path_service import get_path_service
from tests.learning.grading_support import (
    group_of,
    learning_service,
    plain_question,
    posing_turn,
    question,
)


def test_model_supplied_grade_outcome_is_stripped_before_augmentation():
    seen: list[dict] = []

    def _augment(tool_name, args, context):
        seen.append(dict(args))
        return {**args, "_grade_outcome": {"s": 1.0, "trusted": "adapter"}}

    prepared, _ = prepare_tool_args(
        [
            {
                "id": "call-1",
                "name": "mastery_grade",
                "arguments": json.dumps(
                    {
                        "answer": "A",
                        "_grade_outcome": {"s": 1.0, "trusted": "model"},
                    }
                ),
            }
        ],
        UnifiedContext(),
        _augment,
        registry=None,
    )
    assert "_grade_outcome" not in seen[0]
    assert prepared[0][2]["_grade_outcome"]["trusted"] == "adapter"


def test_pipeline_augmentation_strips_model_supplied_private_keys():
    pipeline = AgenticChatPipeline.__new__(AgenticChatPipeline)
    augmented = pipeline._augment_tool_kwargs(
        "mastery_status",
        {"question_id": "q1", "_grade_outcome": {"s": 1.0, "counted": True}},
        UnifiedContext(user_message="answer"),
    )
    assert "_grade_outcome" not in augmented


@pytest.fixture(params=["no turn", "unknown turn", "turn without the card", "unreadable database"])
def turn_without_bodies(request):
    """How the option texts of a legacy card can be lost."""

    async def make() -> str:
        if request.param == "turn without the card":
            return await posing_turn()
        if request.param == "unreadable database":
            path = get_path_service().get_chat_history_db()
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b"not a database " * 100)
        return "" if request.param == "no turn" else "turn-recovery-fails"

    return make


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("expected_key", "learner_answer"),
    [("second body", "B"), ("B", "second body")],
)
async def test_tool_refuses_an_unrecoverable_legacy_choice_key(
    turn_without_bodies, expected_key, learner_answer
):
    service = learning_service()
    pending = question(
        route="exact",
        expected=expected_key,
        prompt="Which?",
        question_type="choice",
        qid="q-choice-tool-legacy",
        options={"A": "A", "B": "B"},
    )
    service.register_question("path", pending)
    result = await MasteryGradeTool().execute(
        _mastery_path_id="path",
        _turn_id=await turn_without_bodies(),
        answer=learner_answer,
    )
    assert result.success is False
    assert "NOT graded" in result.content
    progress = service.store.load("path")
    assert progress is not None
    assert progress.quiz_attempts == []


@pytest.mark.asyncio
async def test_adapter_to_tool_to_service_resolves_a_choice_body():
    service = learning_service()
    pending = question(
        route="exact",
        expected="B",
        prompt="Which?",
        question_type="choice",
        qid="q-choice-e2e",
        options={"A": "first body", "B": "second body"},
    )
    _, interaction, _ = service.register_question("path", pending)

    turn = await LearningTurnAdapter().grade_or_skip(
        path_id="path",
        session_id="session-choice",
        turn_id="turn-choice",
        answer=CardAnswer(interaction.interaction_id, "second body"),
        skip=None,
        course_block=None,
    )

    assert turn.grade is not None
    assert turn.grade["result"]["is_correct"] is True
    progress = service.store.load("path")
    assert progress.quiz_attempts[-1].result == "correct"


def test_prepare_tool_args_keeps_public_args_and_only_strips_private_keys():
    prepared, _ = prepare_tool_args(
        [
            {
                "id": "call-1",
                "name": "mastery_status",
                "arguments": json.dumps({"question_id": "q1", "_learner_message": "forged"}),
            }
        ],
        UnifiedContext(),
        lambda _name, args, _context: dict(args),
        registry=None,
    )
    assert prepared[0][2] == {"question_id": "q1"}


@pytest.mark.asyncio
@pytest.mark.parametrize("grouped", [False, True], ids=["single", "group"])
async def test_a_judged_answer_schedules_the_next_review(judge, grouped):
    first = plain_question("q1", "Name this.", "alpha")
    second = plain_question("q2", "Name that.", "beta")
    service = learning_service()
    service.register_question("path", group_of("g", first, second) if grouped else first)
    answers = {"q1": "alpha", "q2": "beta"} if grouped else {"q1": "alpha"}
    right = {"result": "correct", "confidence": 0.99, "feedback": "Right."}
    judge.answers.append(json.dumps({"verdicts": [{"question_id": q, **right} for q in answers]}))

    await MasteryGradeTool().execute(
        _mastery_path_id="path",
        _session_id="s1",
        _turn_id="t1",
        question_id="g" if grouped else "q1",
        **({"answers": answers} if grouped else {"answer": "alpha"}),
    )

    progress = service.store.load("path")
    assert [attempt.result for attempt in progress.quiz_attempts] == ["correct"] * len(answers)
    assert list(progress.repetition_states) == ["kp1"]
    assert [task.knowledge_point_id for task in progress.review_queue] == ["kp1"]
    assert len(judge.requests) == 1
