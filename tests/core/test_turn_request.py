"""The browser contract excludes retired fields."""

from pydantic import ValidationError
import pytest

from deeptutor.core.turn_request import TurnRequest
from deeptutor.runtime.request_contracts import (
    validate_capability_config,
    validate_chat_request_config,
)


@pytest.mark.parametrize(
    "field",
    [
        "consult_partner_id",
        "partner_discussion_group_id",
        "partner_group_references",
        "answer_by",
        "subagent_consult_budget",
        "_".join(("reply", "language", "override")),
    ],
)
@pytest.mark.parametrize("value", [None, "", [], "retired-id"])
def test_removed_fields_are_forbidden_even_when_empty(field, value):
    with pytest.raises(ValidationError, match="Extra inputs are not permitted"):
        TurnRequest.model_validate({"content": "Hello", field: value})


@pytest.mark.parametrize(
    "config",
    [
        {"subagent_consult_budget": 5},
        {"answer_by": "subagent:Codex"},
        {"totally_unknown_key": 1},
    ],
)
def test_chat_config_rejects_retired_and_unknown_keys(config):
    with pytest.raises(ValueError, match="Extra inputs are not permitted"):
        validate_chat_request_config(config)
    with pytest.raises(ValueError, match="Extra inputs are not permitted"):
        validate_capability_config("chat", config)


def test_legacy_memory_references_payload_still_validates():
    request = TurnRequest.model_validate(
        {"content": "Hello", "memory_references": ["profile", "summary"]}
    )

    assert request.memory_references == ["profile", "summary"]
