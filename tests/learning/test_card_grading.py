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
