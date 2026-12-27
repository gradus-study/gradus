# MIT-licensed project file (not derived from DeepTutor sources).
"""The semantic judge's model for the tests of grading."""

import pytest

from tests.learning.grading_support import JudgeModel


@pytest.fixture
def judge(monkeypatch):
    """The model provider of the semantic judge, answering from memory."""
    model = JudgeModel()
    monkeypatch.setattr(
        "deeptutor.services.llm.provider_core.openai_compat_provider.AsyncOpenAI", model.client
    )
    return model
