"""The browser contract excludes retired fields and retains subagent handoff."""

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
    ],
)
@pytest.mark.parametrize("value", [None, "", [], "retired-id"])
def test_removed_fields_are_forbidden_even_when_empty(field, value):
    with pytest.raises(ValidationError, match="Extra inputs are not permitted"):
        TurnRequest.model_validate({"content": "Hello", field: value})


@pytest.mark.parametrize("answer_by", ["partner:p1", "unknown:p1", "subagent:"])
def test_answerer_requires_a_connected_subagent(answer_by):
    with pytest.raises(ValidationError):
        TurnRequest(content="Hello", answer_by=answer_by)


def test_subagent_handoff_and_explicit_clear():
    assert TurnRequest(content="Hello", answer_by="subagent:Codex").answer_by == "subagent:Codex"
    assert TurnRequest(content="Hello", answer_by="").to_payload()["answer_by"] is None


def test_legacy_memory_references_payload_still_validates():
    request = TurnRequest.model_validate(
        {"content": "Hello", "memory_references": ["profile", "summary"]}
    )

    assert request.memory_references == ["profile", "summary"]


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("_regenerate", True),
        ("_persist_user_message", False),
        ("_regenerated_from_message_id", 12),
        ("_superseded_turn_id", "turn-1"),
        ("auto_route", False),
        ("answer_by", "subagent:Codex"),
        ("followup_question_context", {"question": "Q"}),
        ("selection_tutor_context", {"selected_text": "hello"}),
        ("subagent_consult_budget", 2),
    ],
)
def test_runtime_options_in_config_are_rejected(key, value):
    with pytest.raises(ValidationError, match=key):
        TurnRequest.model_validate({"content": "Hello", "config": {key: value}})


def test_composer_hints_in_config_are_kept_for_the_preparer():
    hints = {"_resource_reuse": "keep", "_persistent_knowledge_bases": ["notes"]}

    request = TurnRequest.model_validate({"content": "Hello", "config": hints})

    assert request.config == hints
