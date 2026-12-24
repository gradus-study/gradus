"""FROZEN gate, provider side: the contracts of source retrieval (I2) and figure retrieval (I3).

Only public behaviour is asserted: the two real routes, the published contract JSON, and the
examples. Names are imported inside the tests, so a missing one fails only the tests that need it.
See README.md.
"""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

import importlib
import json
from pathlib import Path
from typing import Any

from jsonschema import Draft202012Validator
import pytest

ROOT = Path(__file__).resolve().parents[3]
CONTRACTS = ROOT / "contracts"
EXAMPLES = CONTRACTS / "examples"
SEARCH_SCHEMA = CONTRACTS / "dt.retrieval_search.v5.json"
FIGURES_SCHEMA = CONTRACTS / "dt.retrieval_figures.v4.json"
ERROR_SCHEMA = CONTRACTS / "dt.error.v1.json"
UNSUPPORTED_EXAMPLE = EXAMPLES / "dt.error.v1" / "envelope.400_unsupported_schema_version.json"

SEARCH = "/internal/tm/retrieval/search"
FIGURES = "/internal/tm/retrieval/figures"

WIRE = {
    "search": {
        "path": SEARCH,
        "schema": SEARCH_SCHEMA,
        "version": "dt.retrieval_search.v5",
        "unknown": "dt.retrieval_search.v1",
        "body": "search_body",
    },
    "figures": {
        "path": FIGURES,
        "schema": FIGURES_SCHEMA,
        "version": "dt.retrieval_figures.v4",
        "unknown": "dt.retrieval_figures.v9",
        "body": "figures_body",
    },
}


# ---- helpers ---------------------------------------------------------------------------------------------


def _doc(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def _definition(path: Path, role: str) -> dict[str, Any]:
    document = _doc(path)
    return document["$defs"][document["x-roles"][role]]


def _errors(path: Path, role: str, instance: Any) -> list[str]:
    document = _doc(path)
    root = {key: value for key, value in document.items() if key != "x-roles"}
    root["$ref"] = f"#/$defs/{document['x-roles'][role]}"
    Draft202012Validator.check_schema(root)
    return [error.message for error in Draft202012Validator(root).iter_errors(instance)]


def _wire_versions() -> tuple[str, str]:
    contracts = importlib.import_module("deeptutor.adapters.tm_service.contracts")
    return contracts.SEARCH_SCHEMA_VERSION, contracts.FIGURES_SCHEMA_VERSION


def _body(request: pytest.FixtureRequest, kind: str) -> dict[str, Any]:
    return request.getfixturevalue(WIRE[kind]["body"])


def _post(harness: Any, kind: str, body: dict[str, Any]) -> Any:
    return harness.post(WIRE[kind]["path"], body)


# ---- I3 carries its version --------------------------------------------------------------------------------


def test_i3_real_response_carries_the_figures_version(
    harness: Any, figures_body: dict[str, Any]
) -> None:
    _, figures_version = _wire_versions()
    assert figures_version == "dt.retrieval_figures.v4"
    response = harness.post(FIGURES, figures_body)
    assert response.status_code == 200, response.text
    assert response.json()["schema_version"] == figures_version


def test_i3_default_response_key_set_is_exactly_the_contract_key_set(
    harness: Any, figures_body: dict[str, Any]
) -> None:
    response = harness.post(FIGURES, figures_body)
    assert response.status_code == 200, response.text
    assert set(response.json()) == {
        "schema_version",
        "status",
        "figures",
        "discipline",
        "viz_suggested",
        "unresolved_refs",
    }


@pytest.mark.parametrize("name", ["response.basic.json"])
def test_i3_response_examples_carry_the_version_and_match_the_schema(name: str) -> None:
    _, figures_version = _wire_versions()
    example = _doc(EXAMPLES / "dt.retrieval_figures.v4" / name)
    assert example["schema_version"] == figures_version
    assert _errors(FIGURES_SCHEMA, "response", example) == []


def test_i3_real_response_matches_the_published_response_schema(
    harness: Any, figures_body: dict[str, Any]
) -> None:
    _, figures_version = _wire_versions()
    payload = harness.post(FIGURES, figures_body).json()
    assert payload.get("schema_version") == figures_version
    assert payload["figures"], "the stub must produce figures for this assertion to mean anything"
    assert _errors(FIGURES_SCHEMA, "response", payload) == []


def test_i2_real_response_still_carries_the_search_version(
    harness: Any, search_body: dict[str, Any]
) -> None:
    search_version, _ = _wire_versions()
    response = harness.post(SEARCH, search_body)
    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["schema_version"] == search_version == "dt.retrieval_search.v5"
    assert _errors(SEARCH_SCHEMA, "response", payload) == []


# ---- version acceptance on both routes --------------------------------------------------------------------


@pytest.mark.parametrize("kind", ["search", "figures"])
def test_missing_version_is_required_for_search_and_defaulted_for_figures(
    request: pytest.FixtureRequest, harness: Any, kind: str
) -> None:
    body = dict(_body(request, kind))
    body.pop("schema_version", None)
    assert "schema_version" not in body
    response = _post(harness, kind, body)
    if kind == "search":
        assert response.status_code == 400
        assert response.json()["error"]["code"] == "bad_request"
    else:
        assert response.status_code == 200, response.text
        assert response.json()["schema_version"] == WIRE[kind]["version"]


@pytest.mark.parametrize("kind", ["search", "figures"])
def test_the_explicit_contract_version_is_accepted(
    request: pytest.FixtureRequest, harness: Any, kind: str
) -> None:
    body = {**_body(request, kind), "schema_version": WIRE[kind]["version"]}
    response = _post(harness, kind, body)
    assert response.status_code == 200, response.text


@pytest.mark.parametrize("kind", ["search", "figures"])
def test_an_unknown_string_version_is_unsupported_schema_version(
    request: pytest.FixtureRequest, harness: Any, kind: str
) -> None:
    body = {**_body(request, kind), "schema_version": WIRE[kind]["unknown"]}
    response = _post(harness, kind, body)
    assert response.status_code == 400
    payload = response.json()
    assert payload["error"]["code"] == "unsupported_schema_version"
    message = payload["error"]["message"]
    assert "schema_version" in message and "is not supported" in message
    assert _errors(ERROR_SCHEMA, "envelope", payload) == []


@pytest.mark.parametrize("kind", ["search", "figures"])
@pytest.mark.parametrize("wire_value", [None, 1, 2.5, [], {}])
def test_a_non_string_version_is_still_bad_request(
    request: pytest.FixtureRequest, harness: Any, kind: str, wire_value: Any
) -> None:
    body = {**_body(request, kind), "schema_version": wire_value}
    response = _post(harness, kind, body)
    assert response.status_code == 400
    payload = response.json()
    assert payload["error"]["code"] == "bad_request"
    assert _errors(ERROR_SCHEMA, "envelope", payload) == []


# ---- I2 intent: the named wire object ----------------------------------------------------------------------


def test_i2_intent_three_fields_reach_the_pipeline_unchanged(
    harness: Any, search_body: dict[str, Any]
) -> None:
    response = harness.post(SEARCH, search_body)
    assert response.status_code == 200, response.text
    intent = harness.searcher.calls[0]["intent"]
    expected = {
        "intent_id": "proof",
        "intent_text": "find the theorem",
        "required_types": ["定理陈述"],
    }
    assert intent.to_public() == expected
    assert "trace" not in response.json()
    assert _errors(SEARCH_SCHEMA, "response", response.json()) == []


def test_i2_intent_unknown_keys_are_accepted_and_ignored(
    harness: Any, search_body: dict[str, Any]
) -> None:
    body = {
        **search_body,
        "intent": {
            **search_body["intent"],
            "intent_label": "not part of the contract",
            "confidence": 0.9,
        },
    }
    response = harness.post(SEARCH, body)
    assert response.status_code == 200, response.text
    expected = {
        "intent_id": "proof",
        "intent_text": "find the theorem",
        "required_types": ["定理陈述"],
    }
    assert harness.searcher.calls[0]["intent"].to_public() == expected
    assert "trace" not in response.json()
    assert _errors(SEARCH_SCHEMA, "response", response.json()) == []


@pytest.mark.parametrize(
    "bad_intent",
    [
        {"intent_text": "no id"},
        {"intent_id": "proof", "intent_text": 5},
        {"intent_id": "proof", "intent_text": "t", "required_types": "定理陈述"},
        {"intent_id": "proof", "required_types": ["不存在的类型"]},
        {"intent_id": "Proof With Spaces"},
    ],
)
def test_i2_intent_structural_and_semantic_errors_are_bad_intent(
    harness: Any, search_body: dict[str, Any], bad_intent: Any
) -> None:
    response = harness.post(SEARCH, {**search_body, "intent": bad_intent})
    assert response.status_code == 400
    payload = response.json()
    assert payload["error"]["code"] == "bad_intent"
    assert _errors(ERROR_SCHEMA, "envelope", payload) == []
    assert harness.searcher.calls == []


def test_the_intent_wire_model_projects_exactly_the_three_fields() -> None:
    module = importlib.import_module("deeptutor.adapters.tm_service.intent_wire")
    wire = module.RetrievalIntentWire.model_validate(
        {
            "intent_id": "proof",
            "intent_text": "find the theorem",
            "required_types": ["定理陈述"],
            "intent_label": "ignored",
            "confidence": 0.9,
        }
    )
    assert wire.to_pipeline_mapping() == {
        "intent_id": "proof",
        "intent_text": "find the theorem",
        "required_types": ["定理陈述"],
    }


def test_the_intent_schema_is_a_named_object_with_exactly_three_properties() -> None:
    document = _doc(SEARCH_SCHEMA)
    intent = _definition(SEARCH_SCHEMA, "request")["properties"]["intent"]
    candidates = [intent] + list(intent.get("anyOf") or [])
    refs = [candidate["$ref"] for candidate in candidates if "$ref" in candidate]
    assert refs == ["#/$defs/RetrievalIntentWire"], (
        "intent must be the named wire object, not a free-form object"
    )

    wire = document["$defs"]["RetrievalIntentWire"]
    assert set(wire["properties"]) == {"intent_id", "intent_text", "required_types"}
    assert wire.get("additionalProperties") is True, "unknown keys are accepted"
    assert wire["required"] == ["intent_id"]
    assert wire["properties"]["intent_text"].get("default") == ""
    assert wire["properties"]["required_types"].get("default") == []
    assert wire["properties"]["required_types"]["items"].get("type") == "string"
    # Deliberate: the pipeline regex stays in the dataclass, never in the published schema.
    assert "pattern" not in wire["properties"]["intent_id"]


def test_i3_request_has_no_intent_field_and_rejects_one(
    harness: Any, figures_body: dict[str, Any]
) -> None:
    assert "intent" not in _definition(FIGURES_SCHEMA, "request")["properties"]
    response = harness.post(FIGURES, {**figures_body, "intent": {"intent_id": "proof"}})
    assert response.status_code == 400
    assert response.json()["error"]["code"] == "bad_request"


# ---- the error example ------------------------------------------------------------------------------------


def test_the_unsupported_version_error_example_matches_the_i4_envelope() -> None:
    assert UNSUPPORTED_EXAMPLE.is_file(), (
        "contracts/examples/dt.error.v1/envelope.400_unsupported_schema_version.json is missing"
    )
    example = _doc(UNSUPPORTED_EXAMPLE)
    assert _errors(ERROR_SCHEMA, "envelope", example) == []
    assert example["error"]["code"] == "unsupported_schema_version"
    assert "is not supported" in example["error"]["message"]
