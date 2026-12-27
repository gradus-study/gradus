"""The browser contract excludes retired fields."""

from pydantic import ValidationError
import pytest

from deeptutor.core.turn_request import TurnRequest


@pytest.mark.parametrize(
    "field",
    [
        "consult_partner_id",
        "partner_discussion_group_id",
        "partner_group_references",
        "_".join(("reply", "language", "override")),
        "answer_by",
        "subagent_consult_budget",
    ],
)
@pytest.mark.parametrize("value", [None, "", [], "retired-id"])
def test_removed_fields_are_forbidden_even_when_empty(field, value):
    with pytest.raises(ValidationError, match="Extra inputs are not permitted"):
        TurnRequest.model_validate({"content": "Hello", field: value})


def test_legacy_memory_references_payload_still_validates():
    request = TurnRequest.model_validate(
        {"content": "Hello", "memory_references": ["profile", "summary"]}
    )

    assert request.memory_references == ["profile", "summary"]
