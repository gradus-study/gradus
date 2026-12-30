"""The current request rejects undeclared fields and older versions."""

import json
from pathlib import Path

from jsonschema import Draft202012Validator
from pydantic import ValidationError
import pytest

from service.tm_service.schemas import StreamEvent, TurnRequest

CONTRACTS = Path(__file__).resolve().parents[3] / "contracts"


def request_body():
    return json.loads((CONTRACTS / "examples/tm.turn_request.v10/request.minimal.json").read_text())


@pytest.mark.parametrize(
    "key", ["mastery_tier", "explanation_prefs", "about_me", "unknown_metadata"]
)
def test_unknown_metadata_is_rejected_by_schema_and_model(key):
    body = request_body()
    body["metadata"] = {key: "private-value"}
    document = json.loads((CONTRACTS / "tm.turn_request.v10.json").read_text())
    schema = {**document, "$ref": "#/$defs/TurnRequest"}
    assert list(Draft202012Validator(schema).iter_errors(body))
    with pytest.raises(ValidationError) as error:
        TurnRequest.model_validate(body)
    assert error.value.errors()[0]["loc"] == ("metadata", key)
    assert error.value.errors()[0]["type"] == "extra_forbidden"


def test_style_card_address_is_rejected():
    body = request_body()
    with pytest.raises(ValidationError):
        TurnRequest.model_validate(
            {**body, "style_card": {"description": "", "example": "", "address": "old"}}
        )


def test_previous_request_version_is_rejected():
    with pytest.raises(ValidationError) as error:
        TurnRequest.model_validate({**request_body(), "schema_version": "tm.turn_request.v9"})
    assert error.value.errors()[0]["type"] == "literal_error"
    assert error.value.errors()[0]["loc"] == ("schema_version",)


def test_every_v10_request_example_passes_the_receiver_model():
    directory = CONTRACTS / "examples/tm.turn_request.v10"
    for path in sorted(directory.glob("request.*.json")):
        TurnRequest.model_validate(json.loads(path.read_text(encoding="utf-8")))


@pytest.mark.parametrize(
    ("field", "value", "error_type"),
    [("handoff_allowed", None, "missing"), ("handoff_allowed", "true", "bool_type")],
)
def test_handoff_allowed_is_required_and_strict(field, value, error_type):
    body = request_body()
    if value is None:
        del body[field]
    else:
        body[field] = value
    with pytest.raises(ValidationError) as error:
        TurnRequest.model_validate(body)
    assert error.value.errors()[0]["loc"] == (field,)
    assert error.value.errors()[0]["type"] == error_type


def test_v10_schema_requires_handoff_allowed_and_rejects_strings():
    document = json.loads((CONTRACTS / "tm.turn_request.v10.json").read_text())
    schema = {**document, "$ref": "#/$defs/TurnRequest"}
    body = request_body()
    del body["handoff_allowed"]
    errors = list(Draft202012Validator(schema).iter_errors(body))
    assert any(
        error.validator == "required" and "handoff_allowed" in error.message for error in errors
    )

    body["handoff_allowed"] = "true"
    errors = list(Draft202012Validator(schema).iter_errors(body))
    assert any(
        error.validator == "type" and error.path[-1] == "handoff_allowed" for error in errors
    )


def test_current_stream_contains_only_the_remaining_event_types():
    assert set(StreamEvent.model_json_schema()["properties"]["type"]["enum"]) == {
        "status",
        "content",
        "sources",
        "learning_event",
        "turn_points",
        "handoff",
        "error",
        "done",
    }


def ref(ident="a", turns_ago=0, **extra):
    return {
        "attachment_id": ident,
        "kind": "image",
        "filename": "",
        "mime_type": "",
        "turns_ago": turns_ago,
        **extra,
    }


@pytest.mark.parametrize(
    "attachments, kind",
    [
        (None, "missing"),
        ([ref("a"), ref("a")], "attachments_repeated"),
        ([ref("a", 1), ref("b", 0)], "attachments_order"),
        ([ref(str(i)) for i in range(21)], "too_long"),
        ([ref("")], "string_too_short"),
        ([ref(turns_ago=-1)], "greater_than_equal"),
        ([ref(kind="quote")], "literal_error"),
        ([ref(content="AAAA")], "extra_forbidden"),
    ],
)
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


def earlier(turns_ago=1, reply_index=1, **extra):
    return {
        "turns_ago": turns_ago,
        "archive_id": f"hs-tutor-{turns_ago}",
        "reply_index": reply_index,
        "student": "",
        "points": {},
        **extra,
    }


@pytest.mark.parametrize(
    "rows, kind",
    [
        (None, "missing"),
        ([earlier(), earlier()], "earlier_turns_order"),
        ([earlier(1), earlier(2)], "earlier_turns_order"),
        ([earlier(reply_index=0)], "earlier_turns_reply"),
        ([earlier(reply_index=7)], "earlier_turns_reply"),
        ([earlier(student="also quoted")], "earlier_turns_student"),
        ([earlier(0)], "greater_than_equal"),
        ([earlier(archive_id="other-1")], "string_pattern_mismatch"),
        ([earlier(reply_index=None, student="x" * 4001)], "string_too_long"),
        ([earlier(answer="the text")], "extra_forbidden"),
    ],
)
def test_earlier_turns_are_oldest_first_and_name_their_reply(rows, kind):
    body = {
        **request_body(),
        "earlier_turns": rows,
        "messages": [
            {"role": "user", "content": "Q"},
            {"role": "assistant", "content": "A"},
            {"role": "user", "content": "Next"},
        ],
    }
    TurnRequest.model_validate(
        {**body, "earlier_turns": [earlier(2, None, student="old"), earlier()]}
    )
    if rows is None:
        del body["earlier_turns"]
    with pytest.raises(ValidationError) as error:
        TurnRequest.model_validate(body)
    assert error.value.errors()[0]["type"] == kind
