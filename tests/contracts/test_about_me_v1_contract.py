"""Boundary tests for the served 关于我 read-only query."""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

from copy import deepcopy
import json
from typing import Any

from pydantic import ValidationError
import pytest

from deeptutor.adapters.tm_service.about_me_v1_contract import (
    ADDRESS_MAX,
    FREE_TEXT_MAX,
    AboutMeRequest,
    AboutMeResponse,
)
from tests.contracts.examples_builder import build_about_me_examples
from tests.contracts.helpers import CONTRACTS, errors

SCHEMA = CONTRACTS / "dt.about_me.v1.json"
EXAMPLES = build_about_me_examples()


def _model(role: str) -> type[AboutMeRequest] | type[AboutMeResponse]:
    return AboutMeRequest if role == "request" else AboutMeResponse


@pytest.mark.parametrize("name,payload", EXAMPLES.items())
def test_synthetic_examples_in_both_validators(name: str, payload: dict[str, Any]) -> None:
    role = name.split("/")[1].split(".")[0]
    assert errors(SCHEMA, role, payload) == []
    assert _model(role).model_validate(payload).model_dump(mode="json") == payload
    assert json.loads((CONTRACTS / "examples" / name).read_text()) == payload


@pytest.mark.parametrize(
    "role,case,patch",
    [
        ("request", "basic", {"schema_version": "dt.about_me.v2"}),
        ("request", "basic", {"grant": ""}),
        ("request", "basic", {"user_id": "caller-selected owner"}),
        ("response", "written", {"schema_version": "dt.learning_record.v1"}),
        ("response", "written", {"address": "x" * (ADDRESS_MAX + 1)}),
        ("response", "written", {"address": " padded"}),
        ("response", "written", {"address": "two\nlines"}),
        ("response", "written", {"free_text": "x" * (FREE_TEXT_MAX + 1)}),
        ("response", "written", {"free_text": None}),
        ("response", "written", {"preferences": ["candidate preference"]}),
        ("response", "written", {"draft": "unconfirmed draft"}),
    ],
)
def test_invalid_wire_branches_in_both_validators(
    role: str, case: str, patch: dict[str, Any]
) -> None:
    payload = {**deepcopy(EXAMPLES[f"dt.about_me.v1/{role}.{case}.json"]), **patch}
    assert errors(SCHEMA, role, payload)
    with pytest.raises(ValidationError):
        _model(role).model_validate(payload)


def test_both_fields_are_required_even_when_nothing_is_saved() -> None:
    for missing in ("address", "free_text"):
        payload = deepcopy(EXAMPLES["dt.about_me.v1/response.empty.json"])
        del payload[missing]
        assert errors(SCHEMA, "response", payload)
        with pytest.raises(ValidationError):
            AboutMeResponse.model_validate(payload)


def test_caps_are_inclusive() -> None:
    payload = {
        "schema_version": "dt.about_me.v1",
        "address": "x" * ADDRESS_MAX,
        "free_text": "字" * FREE_TEXT_MAX,
    }
    assert errors(SCHEMA, "response", payload) == []
    AboutMeResponse.model_validate(payload)


def test_schema_states_the_reading_limits() -> None:
    description = json.loads(SCHEMA.read_text())["$defs"]["AboutMeResponse"]["description"]
    for phrase in ("not instructions", "never evidence", "Grading reads no learner information"):
        assert phrase in description
