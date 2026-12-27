"""The library-search service owns its versioned schemas and generated samples."""

from __future__ import annotations

import json

from jsonschema import Draft202012Validator

from library_search_service.export_contracts import build_examples, build_schema_documents, render
from tests.contracts.helpers import CONTRACTS, errors


def test_every_generated_schema_is_valid_and_versioned() -> None:
    for name, schema in build_schema_documents().items():
        Draft202012Validator.check_schema(schema)
        assert schema["$id"] == f"urn:gradus:contract:{name.removesuffix('.json')}"
        assert schema["$schema"] == "https://json-schema.org/draft/2020-12/schema"


def test_generated_schemas_and_examples_match_checked_in_files() -> None:
    generated = {
        **{name: render(schema) for name, schema in build_schema_documents().items()},
        **{f"examples/{name}": render(example) for name, example in build_examples().items()},
    }
    for name, expected in generated.items():
        assert (CONTRACTS / name).read_text(encoding="utf-8") == expected, name
    actual_examples = {
        path.relative_to(CONTRACTS).as_posix()
        for path in (CONTRACTS / "examples").glob("lib.*.v*/*.json")
    }
    assert actual_examples == {name for name in generated if name.startswith("examples/")}


def test_schemas_cover_each_degradation_and_success_shape() -> None:
    samples = build_examples()
    for name, sample in samples.items():
        if name.startswith("lib.error.v1/"):
            schema, role = "lib.error.v1.json", "envelope"
        else:
            stem = name.split("/", 1)[0]
            schema, role = f"{stem}.json", name.split("/", 1)[1].split(".", 1)[0]
        assert errors(CONTRACTS / schema, role, sample) == [], name


def test_service_failure_categories_are_distinct_from_soft_degradation() -> None:
    error_schema = json.loads((CONTRACTS / "lib.error.v1.json").read_text(encoding="utf-8"))
    error_codes = error_schema["$defs"]["ErrorBody"]["properties"]["code"]["enum"]
    search_schema = json.loads((CONTRACTS / "lib.search.v1.json").read_text(encoding="utf-8"))
    degradation_codes = search_schema["$defs"]["Degradation"]["properties"]["reason_code"]["enum"]
    assert {"library_not_found", "permission_denied", "service_loading", "vector_unavailable"} <= set(
        error_codes
    )
    assert {"vector_index_missing", "vector_index_corrupt", "vector_model_mismatch"} <= set(
        degradation_codes
    )


def test_status_reports_each_operation_contract_version() -> None:
    sample = build_examples()["lib.status.v1/response.loading.json"]
    assert sample["contract_versions"] == {
        "search": "lib.search.v1",
        "rerank": "lib.rerank.v1",
        "add_document": "lib.add_document.v1",
        "remove_document": "lib.remove_document.v1",
        "rebuild": "lib.rebuild.v1",
        "status": "lib.status.v1",
        "read": "lib.read.v1",
        "error": "lib.error.v1",
    }
    assert errors(CONTRACTS / "lib.status.v1.json", "response", sample) == []


def test_read_request_does_not_accept_a_filesystem_path() -> None:
    body = {
        "schema_version": "lib.read.v1",
        "library_id": "library-synthetic",
        "kind": "passages",
        "chunk_ids": ["chunk-synthetic-001"],
        "document_key": None,
        "start_ordinal": None,
        "limit": 10,
        "include_adjacent": True,
        "path": "/tmp/library.sqlite",
    }
    assert errors(CONTRACTS / "lib.read.v1.json", "request", body)
    body.pop("path")
    body["library_id"] = "/tmp/library.sqlite"
    assert errors(CONTRACTS / "lib.read.v1.json", "request", body)
