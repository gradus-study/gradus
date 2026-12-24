"""Boundary checks for the unserved session-source draft; no target lookup implementation."""

from __future__ import annotations

from copy import deepcopy
import json

from pydantic import ValidationError
import pytest

from deeptutor.adapters.tm_service.contracts import (
    SessionSourceRequest,
    build_schema_documents,
    canonical_schema,
    render_schema,
)
from deeptutor.adapters.tm_service.retrieval_grant import GrantError, RetrievalGrantVerifier
from deeptutor.adapters.tm_service.session_source_v2_contract import (
    SessionSourceV2Request,
    SessionSourceV2Response,
    build_draft_schema_documents,
)
from tests.contracts.helpers import CONTRACTS, errors, load_schema
from tests.contracts.session_source_v2_examples import build_session_source_v2_examples

SCHEMA = CONTRACTS / "dt.session_source.v2.json"
EXAMPLES = build_session_source_v2_examples()
CURRENT = EXAMPLES["dt.session_source.v2/request.current_session.json"]
CROSS = EXAMPLES["dt.session_source.v2/request.cross_session.json"]


def test_draft_export_matches_file_and_is_not_a_runtime_registration() -> None:
    document = build_draft_schema_documents()[SCHEMA.name]
    assert SCHEMA.read_text(encoding="utf-8") == render_schema(document)
    assert SCHEMA.name not in build_schema_documents()
    assert "draft pending user review" in document["title"]
    assert errors(CONTRACTS / "dt.session_source.v1.json", "request", CROSS)
    with pytest.raises(ValidationError):
        SessionSourceRequest.model_validate(CROSS)


@pytest.mark.parametrize("name,payload", EXAMPLES.items())
def test_examples_validate(name, payload) -> None:
    schema_name, example_name = name.split("/")
    role = example_name.split(".")[0]
    assert errors(CONTRACTS / f"{schema_name}.json", role, payload) == []
    if role in {"request", "response"}:
        model = SessionSourceV2Request if role == "request" else SessionSourceV2Response
        assert model.model_validate(payload).model_dump(exclude_unset=True) == payload
    if role == "response":
        assert payload["total_chars"] == len(payload["content"])
        assert json.loads(payload["content"])["archive_id"] == payload["archive_id"]


def test_existing_field_schemas_are_preserved() -> None:
    old = load_schema(CONTRACTS / "dt.session_source.v1.json")["$defs"]
    new = load_schema(SCHEMA)["$defs"]
    for role in ("Request", "Response"):
        before = canonical_schema(old[f"SessionSource{role}"])
        after = canonical_schema(new[f"SessionSourceV2{role}"])
        old_props, new_props = before["properties"], after["properties"]
        assert set(new_props) == set(old_props) | ({"source"} if role == "Request" else set())
        for name, field in old_props.items():
            if name != "schema_version":
                assert new_props[name] == field, name
        assert after["additionalProperties"] is False
        expected_required = set(before["required"]) - (
            {"archive_id"} if role == "Request" else set()
        )
        assert set(after["required"]) == expected_required


@pytest.mark.parametrize(
    "changes",
    [
        {"source": None},
        {"source": {}},
        {"source": {"session_id": "s"}},
        {"source": {"turn_id": "t"}},
        {"source": {"session_id": 42, "turn_id": "t"}},
        {"source": {"session_id": "s", "turn_id": "t", "user_id": "other"}},
        {"source": {"session_id": "s", "turn_id": "t", "workspace": "other"}},
        {"archive_id": None},
        {"archive_id": "not-an-archive"},
        {"offset": -1},
        {"offset": True},
        {"offset": 1.5},
        {"workspace": "other"},
        {"schema_version": "dt.session_source.v1"},
    ],
)
def test_malformed_source_and_unauthorized_shape_are_rejected(changes) -> None:
    payload = {**deepcopy(CROSS), **changes}
    assert errors(SCHEMA, "request", payload)
    with pytest.raises(ValidationError):
        SessionSourceV2Request.model_validate(payload)


def test_no_source_requires_archive_and_allows_existing_pagination() -> None:
    payload = {key: value for key, value in CURRENT.items() if key != "archive_id"}
    assert errors(SCHEMA, "request", payload)
    with pytest.raises(ValidationError):
        SessionSourceV2Request.model_validate(payload)
    payload = {**CURRENT, "offset": 32}
    assert errors(SCHEMA, "request", payload) == []
    assert SessionSourceV2Request.model_validate(payload).offset == 32
    # Both locators can be supplied; equality needs the future service's persisted turn lookup.
    both = {**CROSS, "archive_id": "hs-tutor-84"}
    assert errors(SCHEMA, "request", both) == []
    assert SessionSourceV2Request.model_validate(both).archive_id == "hs-tutor-84"


def test_source_does_not_replace_requesting_turn_in_the_grant() -> None:
    verifier = RetrievalGrantVerifier("SYNTH-session-source-secret", clock=lambda: 2_000_000_001)
    request = SessionSourceV2Request.model_validate(CROSS)
    grant = verifier.verify(request.grant)
    verifier.authorize(
        grant,
        user_id=request.user_id,
        workspace=grant.workspace,
        turn_id=request.turn_id,
        kb_names=(),
    )
    with pytest.raises(GrantError, match="does not match"):
        verifier.authorize(
            grant,
            user_id=request.user_id,
            workspace=grant.workspace,
            turn_id=request.source.turn_id,
            kb_names=(),
        )


def test_endpoint_rejects_the_unserved_draft(tmp_path, monkeypatch) -> None:
    from tests.adapters.test_tm_session_source import TOKEN, source_harness

    harness = source_harness(tmp_path, monkeypatch)
    response = harness.client.post(
        "/internal/tm/session/source", headers={"Authorization": f"Bearer {TOKEN}"}, json=CROSS
    )
    assert response.status_code == 400
    assert response.json() == {"error": {"code": "bad_request", "message": "Invalid request"}}
