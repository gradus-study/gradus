# MIT-licensed project file (not derived from DeepTutor sources).
"""Grading what the student sent from a card or typed in the chat."""

import json


from deeptutor.agents.chat.agentic_pipeline import AgenticChatPipeline
from deeptutor.core.context import UnifiedContext
from deeptutor.runtime.agentic.tool_dispatch import prepare_tool_args




def test_pipeline_augmentation_strips_model_supplied_private_keys():
    pipeline = AgenticChatPipeline.__new__(AgenticChatPipeline)
    augmented = pipeline._augment_tool_kwargs(
        "mastery_status",
        {"question_id": "q1", "_grade_outcome": {"s": 1.0, "counted": True}},
        UnifiedContext(user_message="answer"),
    )
    assert "_grade_outcome" not in augmented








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
