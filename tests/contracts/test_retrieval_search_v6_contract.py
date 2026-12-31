"""Boundary checks for the served search-outcome contract and approved bytes."""

from __future__ import annotations

from copy import deepcopy
from itertools import product
import json
from typing import Any

from pydantic import ValidationError
import pytest

from deeptutor.adapters.tm_service.retrieval_search_v6_contract import (
    REASONS,
    RetrievalSearchV6Request,
    RetrievalSearchV6Response,
)
from tests.contracts.helpers import CONTRACTS, errors
from tests.contracts.retrieval_search_v6_examples import (
    REQUEST,
    RESPONSE,
)

SCHEMA = CONTRACTS / "dt.retrieval_search.v6.json"
EXAMPLES = {
    f"dt.retrieval_search.v6/{path.name}": json.loads(path.read_text())
    for path in (CONTRACTS / "examples/dt.retrieval_search.v6").glob("*.json")
}


def test_v6_schema_matches_its_model() -> None:
    from deeptutor.adapters.tm_service.contracts import build_schema_documents, render_schema

    generated = render_schema(build_schema_documents()[SCHEMA.name]).encode()
    assert generated == SCHEMA.read_bytes()
    current = json.loads(generated)
    source = current["$defs"]["RetrievalSourceItem"]
    assert {"source_identity", "material_role"} <= set(source["properties"])
    assert (
        "include_answer_material" not in current["$defs"]["RetrievalSearchV6Request"]["properties"]
    )


def test_endpoint_generated_examples_match_checked_in_files() -> None:
    from tests.contracts.retrieval_search_v6_examples import build_retrieval_search_v6_examples

    assert build_retrieval_search_v6_examples() == EXAMPLES


def _reject(payload: dict[str, Any], role: str = "response") -> None:
    assert errors(SCHEMA, role, payload)
    model = RetrievalSearchV6Request if role == "request" else RetrievalSearchV6Response
    with pytest.raises(ValidationError):
        model.model_validate(payload)


@pytest.mark.parametrize(
    "field,value",
    [
        ("page_count", 0),
        ("page_count", -1),
        ("page_count", True),
        ("page_count", "20"),
        ("is_short", "true"),
        ("is_short", 1),
    ],
)
def test_material_metadata_rejects_invalid_types_and_counts(field: str, value: Any) -> None:
    payload = deepcopy(RESPONSE)
    payload["sources"][0][field] = value
    _reject(payload)


@pytest.mark.parametrize("name,payload", EXAMPLES.items())
def test_examples_validate_in_both_validators(name: str, payload: dict[str, Any]) -> None:
    role = name.split("/")[-1].split(".")[0]
    assert errors(SCHEMA, role, payload) == []
    model = RetrievalSearchV6Request if role == "request" else RetrievalSearchV6Response
    model.model_validate(payload)


@pytest.mark.parametrize(
    "outcome,reason",
    list(product(REASONS, [reason for reasons in REASONS.values() for reason in reasons])),
)
def test_outcome_and_reason_pairs(outcome: str, reason: str) -> None:
    payload = deepcopy(RESPONSE)
    payload.update(outcome=outcome, reason_code=reason, notes=["Synthetic limitation."])
    if outcome == "unavailable" or reason in {"no_sources", "no_more_sources"}:
        payload["sources"] = []
    if reason not in REASONS[outcome]:
        _reject(payload)
    else:
        assert errors(SCHEMA, "response", payload) == []
        RetrievalSearchV6Response.model_validate(payload)


@pytest.mark.parametrize("role,base", [("request", REQUEST), ("response", RESPONSE)])
@pytest.mark.parametrize("version", [None, "dt.retrieval_search.v1", "dt.retrieval.v3"])
def test_version_is_explicit_and_exact(
    role: str, base: dict[str, Any], version: str | None
) -> None:
    payload = deepcopy(base)
    if version is None:
        del payload["schema_version"]
    else:
        payload["schema_version"] = version
    _reject(payload, role)


@pytest.mark.parametrize("score", [None, True, -0.1, 1.1])
@pytest.mark.parametrize("outcome,reason", [("results", "retrieved"), ("weak", "low_match")])
def test_results_and_low_match_require_measured_match(
    score: Any, outcome: str, reason: str
) -> None:
    payload = deepcopy(RESPONSE)
    payload.update(outcome=outcome, reason_code=reason)
    payload["sources"][0]["score"] = score
    _reject(payload)


def test_results_cannot_be_empty_or_lack_scores() -> None:
    payload = deepcopy(RESPONSE)
    del payload["sources"][0]["score"]
    _reject(payload)
    payload["sources"] = []
    _reject(payload)


@pytest.mark.parametrize("field", ["outcome", "reason_code", "notes"])
def test_outcome_fields_are_required(field: str) -> None:
    payload = deepcopy(RESPONSE)
    del payload[field]
    _reject(payload)


@pytest.mark.parametrize("field", ["retrieval", "degraded", "fallback", "final", "warnings"])
def test_legacy_status_fields_are_not_accepted(field: str) -> None:
    _reject({**deepcopy(RESPONSE), field: {}})


def test_unavailable_cannot_carry_text_sources() -> None:
    payload = deepcopy(EXAMPLES["dt.retrieval_search.v6/response.unavailable_search_timeout.json"])
    payload["sources"] = deepcopy(RESPONSE["sources"])
    _reject(payload)


@pytest.mark.parametrize(
    "outcome,reason", [("results", "retrieved"), ("unavailable", "search_timeout")]
)
def test_text_outcome_does_not_constrain_figures(outcome: str, reason: str) -> None:
    payload = deepcopy(RESPONSE)
    payload.update(
        outcome=outcome,
        reason_code=reason,
        notes=["Synthetic text timeout."] if outcome == "unavailable" else [],
        sources=[] if outcome == "unavailable" else payload["sources"],
        figures=[{"figure_id": "SYNTH-figure-1", "status": "selected"}],
    )
    assert errors(SCHEMA, "response", payload) == []
    RetrievalSearchV6Response.model_validate(payload)


@pytest.mark.parametrize("reason", ["low_match", "match_unmeasured"])
def test_candidate_reasons_require_candidates(reason: str) -> None:
    _reject({**deepcopy(RESPONSE), "outcome": "weak", "reason_code": reason, "sources": []})


def test_no_sources_cannot_carry_candidates() -> None:
    _reject({**deepcopy(RESPONSE), "outcome": "weak", "reason_code": "no_sources"})


@pytest.mark.parametrize("case", ["weak_match_unmeasured", "unavailable_search_timeout"])
def test_failure_or_unmeasured_match_requires_note(case: str) -> None:
    payload = deepcopy(EXAMPLES[f"dt.retrieval_search.v6/response.{case}.json"])
    payload["notes"] = []
    _reject(payload)


def test_unknown_outcome_reason_and_partial_result_fields_are_rejected() -> None:
    _reject({**deepcopy(RESPONSE), "outcome": "partial"})
    _reject({**deepcopy(RESPONSE), "reason_code": "unknown_reason"})
    _reject({**deepcopy(RESPONSE), "partial": True})
    _reject({**deepcopy(REQUEST), "deadline_seconds": 10}, "request")


@pytest.mark.parametrize("value", ["from_student", "reference"])
def test_a_request_says_which_kind_of_material_it_wants(value: str) -> None:
    payload = {**REQUEST, "material_kind": value}
    assert errors(SCHEMA, "request", payload) == []
    assert RetrievalSearchV6Request.model_validate(payload).material_kind == value


@pytest.mark.parametrize("value", [None, "", "library", ["reference"]])
def test_another_kind_is_refused_and_none_is_assumed(value: Any) -> None:
    _reject({**REQUEST, "material_kind": value}, "request")
    _reject({key: item for key, item in REQUEST.items() if key != "material_kind"}, "request")


def test_a_scope_limits_references_only() -> None:
    scope = {"document_ids": ["SYNTH-document-id-calculus"]}
    _reject({**REQUEST, "material_kind": "from_student", "scope": scope}, "request")
    for payload in (
        {**REQUEST, "scope": scope},
        {**REQUEST, "material_kind": "from_student", "scope": None},
    ):
        assert errors(SCHEMA, "request", payload) == []
        RetrievalSearchV6Request.model_validate(payload)


@pytest.mark.parametrize(
    "identity", ["from_student", "course_material", "own_material", "public_reference", "web"]
)
def test_a_source_names_its_relation_to_the_student(identity: str) -> None:
    payload = deepcopy(RESPONSE)
    payload["sources"][0]["source_identity"] = identity
    assert errors(SCHEMA, "response", payload) == []
    RetrievalSearchV6Response.model_validate(payload)
    for old in ("chat_attachment", "public_library", None):
        payload["sources"][0]["source_identity"] = old
        _reject(payload)


def test_the_contract_does_not_declare_where_a_material_is_stored() -> None:
    schema = json.loads(SCHEMA.read_text())["$defs"]
    row = schema["RetrievalSourceItem"]["properties"]
    assert not {"origin", "source_type", "kb_name"} & set(row)
    assert "provider" not in schema["RetrievalSearchV6Response"]["properties"]


def test_v6_rejects_the_removed_document_key_field() -> None:
    row = {**RESPONSE["sources"][0], "document_key": "old/path/book.pdf"}
    assert errors(SCHEMA, "response", {**RESPONSE, "sources": [row]})
    with pytest.raises(ValidationError, match="document_key"):
        RetrievalSearchV6Response.model_validate({**RESPONSE, "sources": [row]})


def test_no_more_sources_is_a_weak_answer_without_sources() -> None:
    payload = {**RESPONSE, "outcome": "weak", "reason_code": "no_more_sources", "sources": []}
    assert errors(SCHEMA, "response", payload) == []
    RetrievalSearchV6Response.model_validate(payload)
    _reject({**payload, "sources": RESPONSE["sources"]})
    _reject({**payload, "outcome": "results"})
