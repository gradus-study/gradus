"""Model context-window metadata used by dialogue planning."""

from tm.services.conversation_context import (
    ContextBudget,
)


def test_context_window_uses_a_positive_model_limit_or_the_default():
    assert ContextBudget.window({"context_window": 32_000}) == 32_000
    assert ContextBudget.window(None) == ContextBudget.window({}) == 128_000
