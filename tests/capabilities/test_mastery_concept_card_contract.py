# Modified by the Gradus project, 2026.
"""Practice cards are allowed for qualitative objectives without opening their gate."""

import pytest

from deeptutor.capabilities.mastery.loop import MasteryLoopCapability
from deeptutor.core.context import UnifiedContext
from deeptutor.learning.models import KnowledgeType
from deeptutor.learning.policy import is_mastered

pytest_plugins = ["tests.capabilities.test_mastery_question_groups"]




def test_practice_discussion_does_not_force_an_assessment():
    instruction = MasteryLoopCapability().finish_instruction(
        UnifiedContext(metadata={"mastery_mode": True}),
        "Answer these two practice questions; I will grade both answers.\n"
        "1. Which change increases the rate?\n2. Explain why it increases?",
    )
    assert instruction is None
