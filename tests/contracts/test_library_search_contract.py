"""The library-search service owns its versioned schemas and generated samples."""

from __future__ import annotations

import json
from pathlib import Path

from jsonschema import Draft202012Validator
from pydantic import ValidationError
import pytest

from library_search_service import export_contracts
from library_search_service.contracts import (
    SCHEMA_MODELS,
    ReadRequest,
    SearchRequest,
    SearchResponse,
)
from library_search_service.export_contracts import build_examples, build_schema_documents, render
from tests.contracts.examples_builder import example_files
from tests.contracts.helpers import CONTRACTS, errors, example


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
    samples = sorted((CONTRACTS / "examples").glob("lib.*.v*/*.json"))
    for path in samples:
        name = path.relative_to(CONTRACTS / "examples").as_posix()
        sample = json.loads(path.read_text(encoding="utf-8"))
        if name.startswith("lib.error.v1/"):
            schema, role = "lib.error.v1.json", "envelope"
        else:
            stem = name.split("/", 1)[0]
            schema, role = f"{stem}.json", name.split("/", 1)[1].split(".", 1)[0]
        assert errors(CONTRACTS / schema, role, sample) == [], name
        model = SCHEMA_MODELS[schema][0 if role in {"request", "envelope"} else 1]
        model.model_validate(sample)


@pytest.mark.parametrize("name", [name for name in build_examples() if "/request." in name])
def test_each_request_requires_an_explicit_schema_version(name: str) -> None:
    body = build_examples()[name]
    schema = name.split("/", 1)[0] + ".json"
    model = SCHEMA_MODELS[schema][0]
    model.model_validate(body)
    assert errors(CONTRACTS / schema, "request", body) == []

    body.pop("schema_version")

    with pytest.raises(ValidationError) as exc:
        model.model_validate(body)
    assert any(
        error["loc"][-1] == "schema_version" and error["type"] == "missing"
        for error in exc.value.errors()
    )
    assert errors(CONTRACTS / schema, "request", body)


def test_search_hits_include_visual_ids_or_an_explicit_empty_list() -> None:
    body = example("lib.search.v2", "response.ready.json")

    response = SearchResponse.model_validate(body)

    assert errors(CONTRACTS / "lib.search.v2.json", "response", body) == []
    assert response.results[0].visual_asset_ids == ["asset-synthetic-001"]
    assert response.results[1].visual_asset_ids == []


@pytest.mark.parametrize("hit_index", [0, 1])
def test_search_rejects_hits_without_visual_asset_ids(hit_index: int) -> None:
    body = example("lib.search.v2", "response.ready.json")
    body["results"][hit_index].pop("visual_asset_ids")

    with pytest.raises(ValidationError, match="visual_asset_ids"):
        SearchResponse.model_validate(body)
    assert errors(CONTRACTS / "lib.search.v2.json", "response", body) == [
        "'visual_asset_ids' is a required property"
    ]


def test_service_failure_categories_are_distinct_from_soft_degradation() -> None:
    error_schema = json.loads((CONTRACTS / "lib.error.v1.json").read_text(encoding="utf-8"))
    error_codes = error_schema["$defs"]["ErrorBody"]["properties"]["code"]["enum"]
    search_schema = json.loads((CONTRACTS / "lib.search.v2.json").read_text(encoding="utf-8"))
    degradation_codes = search_schema["$defs"]["Degradation"]["properties"]["reason_code"]["enum"]
    assert {"library_not_found", "service_loading", "vector_unavailable"} <= set(error_codes)
    assert "permission_denied" not in error_codes
    assert "reranker_unavailable" not in error_codes
    assert {"vector_index_missing", "vector_index_corrupt", "vector_model_mismatch"} <= set(
        degradation_codes
    )


def test_status_reports_each_operation_contract_version() -> None:
    sample = build_examples()["lib.status.v2/response.loading.json"]
    assert sample["contract_versions"] == {
        "search": "lib.search.v2",
        "rerank": "lib.rerank.v1",
        "add_document": "lib.add_document.v1",
        "remove_document": "lib.remove_document.v1",
        "delete_library": "lib.delete_library.v1",
        "move_document": "lib.move_document.v1",
        "rebuild": "lib.rebuild.v1",
        "status": "lib.status.v2",
        "read": "lib.read.v1",
        "error": "lib.error.v1",
    }
    assert errors(CONTRACTS / "lib.status.v2.json", "response", sample) == []


def test_document_move_is_a_generated_contract_with_stable_global_ids() -> None:
    request = example("lib.move_document.v1", "request.basic.json")
    response = example("lib.move_document.v1", "response.moved.json")
    assert response["document_key"] == request["document_key"]
    assert response["source_library_id"] == request["source_library_id"]
    assert response["target_library_id"] == request["target_library_id"]
    assert response["moved"] is True
    assert errors(CONTRACTS / "lib.move_document.v1.json", "request", request) == []
    assert errors(CONTRACTS / "lib.move_document.v1.json", "response", response) == []


def test_read_allows_global_document_lookup_without_library_label() -> None:
    body = example("lib.read.v1", "request.document_text.json")
    body.pop("library_id")
    assert errors(CONTRACTS / "lib.read.v1.json", "request", body) == []
    assert ReadRequest.model_validate(body).root.document_key == "document-synthetic"
    body["library_id"] = "library-synthetic"
    assert errors(CONTRACTS / "lib.read.v1.json", "request", body) == []


def test_status_counts_vector_policy_per_document() -> None:
    status = example("lib.status.v2", "response.disabled.json")["libraries"][0]
    assert status["vector_documents_disabled"] == 1
    assert status["vector_documents_complete"] == 0
    assert status["vector_documents_backfilling"] == 0


def test_read_request_does_not_accept_a_filesystem_path() -> None:
    body = {
        "schema_version": "lib.read.v1",
        "library_id": "library-synthetic",
        "kind": "passages",
        "chunk_ids": ["chunk-synthetic-001"],
        "limit": 10,
        "include_adjacent": True,
        "path": "/tmp/library.sqlite",
    }
    assert errors(CONTRACTS / "lib.read.v1.json", "request", body)
    body.pop("path")
    body["library_id"] = "/tmp/library.sqlite"
    assert errors(CONTRACTS / "lib.read.v1.json", "request", body)


def test_document_inventory_lists_source_versions_without_parse_identity() -> None:
    body = example("lib.read.v1", "response.documents.json")
    body["documents"][0]["versions"].append(
        {"source_digest": "digest-synthetic-v0", "passage_count": 3}
    )
    assert errors(CONTRACTS / "lib.read.v1.json", "response", body) == []
    assert {version["source_digest"] for version in body["documents"][0]["versions"]} == {
        "digest-synthetic-v0",
        "digest-synthetic-v1",
    }
    for field, value in (("parser_signature", "parser-synthetic"), ("current", True)):
        stale = example("lib.read.v1", "response.documents.json")
        stale["documents"][0]["versions"][0][field] = value
        assert errors(CONTRACTS / "lib.read.v1.json", "response", stale), field


def test_document_passages_expose_server_side_exercise_filters() -> None:
    body = example("lib.read.v1", "request.document_passages.json")
    assert body["section_contains"] == ["Exercise"]
    assert body["text_prefix_contains"] == ["Exercise"]
    assert errors(CONTRACTS / "lib.read.v1.json", "request", body) == []


@pytest.mark.parametrize(
    ("kind", "field", "value"),
    [
        ("visual_blocks", "document_keys", ["document-synthetic"] * 101),
        ("visual_blocks", "labels", [{"kind": "figure", "label_key": "1"}] * 101),
        ("document_passages", "section_contains", ["Exercise"] * 21),
        ("document_passages", "text_prefix_contains", ["Exercise"] * 21),
    ],
)
def test_read_filter_lists_have_bounded_lengths(kind: str, field: str, value: list[object]) -> None:
    body = example("lib.read.v1", f"request.{kind}.json")
    body[field] = value
    assert errors(CONTRACTS / "lib.read.v1.json", "request", body)


def test_add_document_rejects_more_than_the_passage_batch_limit() -> None:
    body = example("lib.add_document.v1", "request.basic.json")
    body["passages"] = body["passages"] * 10001
    assert errors(CONTRACTS / "lib.add_document.v1.json", "request", body)


def test_document_text_max_chars_has_a_hard_upper_bound() -> None:
    body = example("lib.read.v1", "request.document_text.json")
    body["max_chars"] = 1_000_001
    assert errors(CONTRACTS / "lib.read.v1.json", "request", body)
    with pytest.raises(ValidationError, match="max_chars"):
        ReadRequest.model_validate(body)


def test_backend_exporter_leaves_other_providers_examples_alone() -> None:
    owned = example_files(CONTRACTS)
    assert "dt.error.v1/envelope.400_bad_request.json" in owned
    assert not any(name.startswith(("lib.", "tm.")) for name in owned)


@pytest.mark.parametrize(
    "library_id", ["..", ".", "\x00", "with space", "C:evil", "a/b", "a\\b", "", "a" * 129]
)
def test_library_identifier_rejects_non_whitelisted_values(library_id: str) -> None:
    body = {
        "schema_version": "lib.read.v1",
        "library_id": library_id,
        "kind": "documents",
        "limit": 10,
    }
    assert errors(CONTRACTS / "lib.read.v1.json", "request", body)
    with pytest.raises(ValidationError, match="library_id"):
        ReadRequest.model_validate(body)


@pytest.mark.parametrize("library_id", ["a", "library-synthetic", "A_12", "a" * 128])
def test_library_identifier_accepts_service_ids(library_id: str) -> None:
    body = {
        "schema_version": "lib.read.v1",
        "library_id": library_id,
        "kind": "documents",
        "limit": 10,
    }
    assert not errors(CONTRACTS / "lib.read.v1.json", "request", body)
    assert ReadRequest.model_validate(body).root.library_id == library_id


def test_all_degradations_have_independent_behavior_examples() -> None:
    cases = {
        "vector_missing": "vector_index_missing",
        "vector_index_corrupt": "vector_index_corrupt",
        "vector_model_mismatch": "vector_model_mismatch",
        "vector_service_unavailable": "vector_service_unavailable",
        "service_loading": "service_loading",
        "rerank_failed": "rerank_service_unavailable",
    }
    for filename, reason in cases.items():
        body = example("lib.search.v2", f"response.{filename}.json")
        assert len(body["degradations"]) == 1
        diagnostic = body["degradations"][0]
        assert diagnostic["reason_code"] == reason
        result = body["results"][0]
        assert result["vector_rank"] is None
        if reason == "rerank_service_unavailable":
            assert result["match_score"] is None
            assert diagnostic == {
                "library_id": None,
                "stage": "rerank",
                "reason_code": reason,
                "behavior": "keyword_only",
            }
        else:
            assert result["match_score"] == 0.82
            assert diagnostic["library_id"] == "library-synthetic"
            assert diagnostic["behavior"] == "keyword_and_rerank"
    backfilling = example("lib.search.v2", "response.backfilling.json")
    assert backfilling["degradations"] == []
    assert backfilling["results"][0]["vector_rank"] == 2
    assert backfilling["results"][0]["match_score"] == 0.82
    assert backfilling["results"][1]["vector_rank"] is None
    assert backfilling["results"][1]["keyword_rank"] == 2
    assert backfilling["results"][1]["match_score"] == 0.7


def test_keyword_library_is_intentional_and_does_not_queue_vectors() -> None:
    request = example("lib.add_document.v1", "request.keyword.json")
    assert request["vector_enabled"] is False
    assert (
        example("lib.add_document.v1", "response.keyword.json")["vector_backfill"]
        == "not_applicable"
    )
    status = example("lib.status.v2", "response.disabled.json")["libraries"][0]
    assert (status["vector_state"], status["reason_code"]) == ("disabled", "none")
    result = example("lib.search.v2", "response.disabled.json")
    assert result["degradations"] == []
    assert result["results"][0]["vector_rank"] is None
    assert result["results"][0]["match_score"] == 0.82


def test_read_variants_reject_missing_keys_and_unrelated_fields() -> None:
    body = {
        "schema_version": "lib.read.v1",
        "library_id": "library-synthetic",
        "kind": "document_text",
        "limit": 1,
        "max_chars": 100,
    }
    assert errors(CONTRACTS / "lib.read.v1.json", "request", body)
    body["document_key"] = "document-synthetic"
    assert not errors(CONTRACTS / "lib.read.v1.json", "request", body)
    body.pop("max_chars")
    assert errors(CONTRACTS / "lib.read.v1.json", "request", body)
    body.update(max_chars=100, chunk_ids=["unrelated"])
    assert errors(CONTRACTS / "lib.read.v1.json", "request", body)


@pytest.mark.parametrize("kind", ["document_passages", "document_text", "visual_blocks", "search"])
def test_reversed_page_range_is_rejected_at_request_validation(kind: str) -> None:
    if kind == "search":
        model = SearchRequest
        body = example("lib.search.v2", "request.basic.json")
    else:
        model = ReadRequest
        body = {
            "schema_version": "lib.read.v1",
            "library_id": "library-synthetic",
            "kind": kind,
            "limit": 10,
        }
        if kind != "visual_blocks":
            body["document_key"] = "document-synthetic"
        if kind == "document_text":
            body["max_chars"] = 100
    body.update(page_index_start=2, page_index_end=2)
    model.model_validate(body)
    body["page_index_start"] = 3
    with pytest.raises(ValidationError, match="must not exceed"):
        model.model_validate(body)


@pytest.mark.parametrize("score", [-0.01, 1.01])
def test_match_score_rejects_values_outside_unit_interval(score: float) -> None:
    body = example("lib.search.v2", "response.ready.json")
    body["results"][0]["match_score"] = score
    assert errors(CONTRACTS / "lib.search.v2.json", "response", body)


def test_wrong_schema_version_is_rejected() -> None:
    body = {
        "schema_version": "lib.search.v0",
        "library_ids": ["library-synthetic"],
        "plan": example("lib.search.v2", "request.basic.json")["plan"],
        "limit": 1,
    }
    assert errors(CONTRACTS / "lib.search.v2.json", "request", body)
    with pytest.raises(ValidationError, match="schema_version"):
        SearchRequest.model_validate(body)


def test_search_plan_accepts_multiple_weighted_queries_and_backend_filters() -> None:
    body = example("lib.search.v2", "request.basic.json")

    request = SearchRequest.model_validate(body)

    assert [query.lane for query in request.plan.keyword_queries] == [
        "language-primary",
        "concept-round",
    ]
    assert request.plan.keyword_queries[0].document_weights == {"document-synthetic": 1.5}
    assert request.plan.backfill is not None
    assert request.plan.vector_recall_count == 100
    assert request.plan.vector_mode == "eligible_documents"


def test_search_plan_rejects_empty_keyword_queries() -> None:
    body = example("lib.search.v2", "request.basic.json")
    body["plan"]["keyword_queries"] = []

    assert errors(CONTRACTS / "lib.search.v2.json", "request", body)
    with pytest.raises(ValidationError, match="keyword_queries"):
        SearchRequest.model_validate(body)


@pytest.mark.parametrize(
    ("path", "value", "field"),
    [
        (("plan", "keyword_queries", 0, "weight"), 0, "weight"),
        (
            ("plan", "keyword_queries", 0, "document_weights", "document-synthetic"),
            0,
            "document_weights",
        ),
        (("plan", "keyword_queries", 0, "recall_count"), 101, "recall_count"),
        (("plan", "vector_recall_count"), 0, "vector_recall_count"),
        (("plan", "candidate_cap"), 301, "candidate_cap"),
        (("plan", "fusion_candidate_cap"), 201, "fusion_candidate_cap"),
    ],
)
def test_search_plan_rejects_out_of_range_weights_recall_counts_and_caps(
    path: tuple[object, ...], value: object, field: str
) -> None:
    body = example("lib.search.v2", "request.basic.json")
    target: object = body
    for key in path[:-1]:
        target = target[key]  # type: ignore[index]
    target[path[-1]] = value  # type: ignore[index]

    assert errors(CONTRACTS / "lib.search.v2.json", "request", body)
    with pytest.raises(ValidationError, match=field):
        SearchRequest.model_validate(body)


def test_search_plan_rejects_extra_fields() -> None:
    body = example("lib.search.v2", "request.basic.json")
    body["plan"]["keyword_queries"][0]["unexpected"] = "not part of the plan"

    assert errors(CONTRACTS / "lib.search.v2.json", "request", body)
    with pytest.raises(ValidationError, match="unexpected"):
        SearchRequest.model_validate(body)


def test_read_contract_preserves_fields_needed_by_existing_consumers() -> None:
    body = example("lib.read.v1", "response.passages.json")
    row = body["passages"][0]
    assert row["row_id"] == 1
    expected = {
        "source_digest",
        "file_name",
        "page",
        "page_label",
        "page_index",
        "locator_kind",
        "section",
        "block_ids",
        "page_source",
        "alignment_score",
        "alignment_method",
        "reference_text",
    }
    assert expected <= row["passage"].keys()
    for field in expected:
        incomplete = example("lib.read.v1", "response.passages.json")
        incomplete["passages"][0]["passage"].pop(field)
        assert errors(CONTRACTS / "lib.read.v1.json", "response", incomplete), field
    visual = example("lib.read.v1", "response.visual_blocks.json")["visual_blocks"][0]
    assert visual["document_key"] == "document-synthetic"
    assert visual["visual"]["labels"] == [
        {"kind": "figure", "label_key": "1", "label_display": "Figure 1", "occurrence": 0}
    ]
    assert visual["visual"]["extras"]["front_matter"] is False
    request = ReadRequest.model_validate(
        {
            "schema_version": "lib.read.v1",
            "library_id": "library-synthetic",
            "kind": "document_passages",
            "document_key": "document-synthetic",
            "source_digest": "digest-1",
            "page_index_start": 2,
            "page_index_end": 4,
            "direction": "backward",
            "start_ordinal": 10,
            "limit": 5,
        }
    )
    assert request.root.direction == "backward"
    status = example("lib.status.v2", "response.loading.json")["libraries"][0]
    assert {
        key: status[key]
        for key in (
            "fulltext_available",
            "fulltext_version",
            "fulltext_schema_version",
            "document_count",
        )
    } == {
        "fulltext_available": True,
        "fulltext_version": "generation-synthetic-1",
        "fulltext_schema_version": 1,
        "document_count": 1,
    }


def test_exporter_detects_drift_and_prunes_only_its_own_stale_examples(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(export_contracts, "ROOT", tmp_path)
    monkeypatch.setattr("sys.argv", ["export_contracts", "--check"])
    assert export_contracts.main() == 1
    assert "lib.search.v2.json" in capsys.readouterr().err
    monkeypatch.setattr("sys.argv", ["export_contracts"])
    assert export_contracts.main() == 0
    stale = tmp_path / "contracts/examples/lib.error.v1/envelope.obsolete.json"
    stale.write_text("{}", encoding="utf-8")
    foreign = tmp_path / "contracts/examples/dt.example.v1"
    foreign.mkdir()
    (foreign / "response.basic.json").write_text("{}", encoding="utf-8")
    monkeypatch.setattr("sys.argv", ["export_contracts", "--check"])
    assert export_contracts.main() == 1
    assert "envelope.obsolete.json" in capsys.readouterr().err
    monkeypatch.setattr("sys.argv", ["export_contracts"])
    assert export_contracts.main() == 0
    assert not stale.exists()
    assert (foreign / "response.basic.json").read_text(encoding="utf-8") == "{}"
    monkeypatch.setattr("sys.argv", ["export_contracts", "--check"])
    assert export_contracts.main() == 0
