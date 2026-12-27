# Modified by the Gradus project, 2026.
"""Regression coverage for typed per-turn subagent consult budgets."""

from __future__ import annotations

import pytest

from deeptutor.core.turn_request import TurnRequest
from deeptutor.runtime.request_contracts import (
    validate_capability_config,
    validate_chat_request_config,
)


def test_turn_request_translates_legacy_subagent_consult_budget() -> None:
    with pytest.warns(DeprecationWarning):
        request = TurnRequest(
            content="delegate this",
            config={"subagent_consult_budget": 5},
        )
    assert request.subagent_consult_budget == 5
    assert request.config == {}


def test_chat_config_rejects_runtime_subagent_consult_budget() -> None:
    with pytest.raises(ValueError, match="Extra inputs are not permitted"):
        validate_chat_request_config({"subagent_consult_budget": 5})
    with pytest.raises(ValueError, match="Extra inputs are not permitted"):
        validate_capability_config("chat", {"subagent_consult_budget": 5})


def test_chat_config_still_rejects_unknown_keys() -> None:
    with pytest.raises(ValueError, match="Extra inputs are not permitted"):
        validate_chat_request_config({"totally_unknown_key": 1})
