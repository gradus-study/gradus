"""The live v5 request replaces v4 and retains open metadata."""

import json
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator
from pydantic import ValidationError

from service.tm_service.schemas import StreamEvent, TurnRequest

CONTRACTS = Path(__file__).resolve().parents[3] / "contracts"


def request_body():
    return json.loads((CONTRACTS / "examples/tm.turn_request.v5/request.minimal.json").read_text())


def test_retired_metadata_is_dropped_and_style_card_address_is_rejected():
    body = request_body()
    body["metadata"] = {"mastery_tier": "high", "explanation_prefs": {"secret": "old"}}
    document = json.loads((CONTRACTS / "tm.turn_request.v5.json").read_text())
    schema = {**document, "$ref": "#/$defs/TurnRequest"}
    Draft202012Validator(schema).validate(body)
    parsed = TurnRequest.model_validate(body)
    from service.tm_service.app import _RequestMetadata
    assert not {"mastery_tier", "explanation_prefs"} & set(_RequestMetadata.of(parsed))
    with pytest.raises(ValidationError):
        TurnRequest.model_validate({**body, "style_card": {"description": "", "example": "", "address": "old"}})
    assert "address" not in document["$defs"]["StyleCard"]["properties"]


def test_v4_request_is_rejected_by_the_existing_literal_version_check():
    with pytest.raises(ValidationError) as error:
        TurnRequest.model_validate({**request_body(), "schema_version": "tm.turn_request.v4"})
    assert error.value.errors()[0]["type"] == "literal_error"
    assert error.value.errors()[0]["loc"] == ("schema_version",)


def test_current_stream_contains_only_the_remaining_event_types():
    assert set(StreamEvent.model_json_schema()["properties"]["type"]["enum"]) == {
        "status", "content", "sources", "practice_request", "learning_event", "handoff", "error", "done",
    }


def ref(ident="a", turns_ago=0, **extra):
    return {"attachment_id": ident, "kind": "image", "filename": "", "mime_type": "", "turns_ago": turns_ago, **extra}


@pytest.mark.parametrize("attachments, kind", [
    (None, "missing"),
    ([ref("a"), ref("a")], "attachments_repeated"),
    ([ref("a", 1), ref("b", 0)], "attachments_order"),
    ([ref(str(i)) for i in range(21)], "too_long"),
    ([ref("")], "string_too_short"),
    ([ref(turns_ago=-1)], "greater_than_equal"),
    ([ref(kind="quote")], "literal_error"),
    ([ref(content="AAAA")], "extra_forbidden"),
])
def test_attachments_are_references_once_each_newest_first(attachments, kind):
    body = {**request_body(), "attachments": attachments}
    if attachments is None:
        del body["attachments"]
    with pytest.raises(ValidationError) as error:
        TurnRequest.model_validate(body)
    assert error.value.errors()[0]["type"] == kind


def test_the_order_within_a_message_is_the_senders():
    refs = [ref("z"), ref("a"), ref("m", 3), ref("b", 3)]
    parsed = TurnRequest.model_validate({**request_body(), "attachments": refs})
    assert [item.attachment_id for item in parsed.attachments] == ["z", "a", "m", "b"]
