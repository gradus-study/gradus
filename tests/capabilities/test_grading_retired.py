"""Retiring grading must not retire the course outline tool surface."""

from pydantic import ValidationError
import pytest

from deeptutor.core.turn_request import TurnRequest
from deeptutor.runtime.registry.tool_registry import ToolRegistry


def test_grading_and_skipping_are_not_registered_but_outline_tools_remain():
    registry = ToolRegistry()
    registry.load_builtins()
    names = set(registry.list_tools())
    assert {"mastery_grade", "mastery_skip_question"}.isdisjoint(names)
    assert {"mastery_status", "mastery_build", "mastery_revise"} <= names
    assert registry.get("mastery_status") is not None


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("mastery_answer", {"question_id": "old", "text": "B"}),
        ("mastery_skip", {"question_id": "old"}),
        ("mastery_answer", None),
        ("mastery_skip", None),
        ("masteryAnswer", None),
        ("masterySkip", None),
    ],
)
def test_old_card_requests_are_refused_while_normal_messages_remain(key, value):
    assert TurnRequest(content="Explain this").to_payload() == {"content": "Explain this"}
    with pytest.raises(ValidationError) as rejected:
        TurnRequest.model_validate({"content": "B", key: value})
    assert any(
        error["loc"] == (key,) and error["type"] == "extra_forbidden"
        for error in rejected.value.errors()
    )


def test_old_ordinary_double_null_keys_are_rejected_by_http_and_ws_models():
    from deeptutor.api.contracts.turn_protocol import StartTurnCommand
    from deeptutor.api.routers.sessions import SubmissionRetryRequest

    old = {"content": "ordinary", "mastery_answer": None, "mastery_skip": None}
    for model, payload in [
        (StartTurnCommand, {**old, "type": "start_turn", "protocol_version": "9.0"}),
        (SubmissionRetryRequest, {"original_submission_id": "old", "request": old}),
    ]:
        with pytest.raises(ValidationError) as error:
            model.model_validate(payload)
        rejected = {entry["loc"][-1] for entry in error.value.errors()}
        assert {"mastery_answer", "mastery_skip"} <= rejected


@pytest.mark.parametrize("key", ["mastery_answer", "mastery_skip", "masteryAnswer", "masterySkip"])
def test_untyped_options_reject_retired_keys_even_when_null(key):
    from deeptutor.runtime.unsupported_options import validate_supported_options

    with pytest.raises(RuntimeError, match=key):
        validate_supported_options({key: None})
