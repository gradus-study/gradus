"""Boundary tests of the draft retrieval contract."""

from __future__ import annotations

import base64
from copy import deepcopy
import json
from typing import Any

from pydantic import ValidationError
import pytest

from tests.contracts.helpers import CONTRACTS, errors, load_schema
from tests.contracts.retrieval_v3_examples import (
    BOOK_DOCUMENT_KEY,
    REQUEST,
    RESPONSE,
    build_retrieval_v3_examples,
)

SCHEMA = CONTRACTS / "dt.retrieval.v3.json"


def _model(role: str) -> Any:
    from deeptutor.adapters.tm_service.retrieval_v3_contract import (
        RetrievalV3Request,
        RetrievalV3Response,
    )

    return {"request": RetrievalV3Request, "response": RetrievalV3Response}[role]


@pytest.mark.parametrize("name,payload", build_retrieval_v3_examples().items())
def test_examples_validate_in_both_validators(name: str, payload: dict[str, Any]) -> None:
    role = name.split("/")[-1].split(".")[0]
    assert errors(SCHEMA, role, payload) == []
    assert _model(role).model_validate(payload).model_dump(mode="json")
    assert json.loads((CONTRACTS / "examples" / name).read_text()) == payload


def _reject(role: str, payload: dict[str, Any]) -> None:
    assert errors(SCHEMA, role, payload)
    with pytest.raises(ValidationError):
        _model(role).model_validate(payload)


def _reject_model(role: str, payload: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        _model(role).model_validate(payload)


@pytest.mark.parametrize(
    "location",
    [
        "envelope",
        "request",
        "criteria",
        "discipline",
        "anchor",
        "anchor_location",
    ],
)
def test_learner_hint_is_rejected_at_every_request_depth(location: str) -> None:
    payload = deepcopy(REQUEST)
    request = payload["retrieval_request"]
    anchor_source = {
        "document_key": "SYNTH-calculus.pdf",
        "location": {
            "chunk_id": "SYNTH-chunk-a",
            "window_members": ["SYNTH-chunk-b"],
        },
    }
    request["criteria"]["anchor_materials"] = [anchor_source]
    targets = {
        "envelope": payload,
        "request": request,
        "criteria": request["criteria"],
        "discipline": request["criteria"]["discipline"],
        "anchor": request["criteria"]["anchor_materials"][0],
        "anchor_location": request["criteria"]["anchor_materials"][0]["location"],
    }
    target = targets[location]
    target["learner_hint"] = {"learned_disciplines": ["medical"]}
    _reject("request", payload)


@pytest.mark.parametrize(
    "location",
    [
        "response",
        "material",
        "source",
        "location",
        "books",
        "book",
        "bibliography",
        "match",
        "measure",
        "source_discipline",
        "image_content",
    ],
)
def test_learner_hint_is_rejected_at_every_response_depth(location: str) -> None:
    payload = deepcopy(RESPONSE)
    material = payload["materials"][0]
    figure = payload["materials"][1]
    book = payload["books"][BOOK_DOCUMENT_KEY]
    targets = {
        "response": payload,
        "material": material,
        "source": material["source"],
        "location": material["source"]["location"],
        "books": payload["books"],
        "book": book,
        "bibliography": book["bibliography"],
        "match": material["match_strength"],
        "measure": material["match_strength"]["measure"],
        "source_discipline": material["match_strength"]["source_discipline"],
        "image_content": figure["image_content"],
    }
    targets[location]["learner_hint"] = {"learned_disciplines": ["medical"]}
    if location == "bibliography":
        _reject_model("response", payload)
    else:
        _reject("response", payload)


def test_request_discipline_source_is_not_part_of_the_glossary() -> None:
    payload = deepcopy(REQUEST)
    payload["retrieval_request"]["criteria"]["discipline"]["source"] = "keyword"
    _reject("request", payload)


@pytest.mark.parametrize(
    "discipline",
    [
        {"main": "math", "sub": "clinical"},
        {"main": "medical", "sub": "cardiology"},
    ],
)
def test_request_subdiscipline_keeps_medical_enum_and_main_constraint(
    discipline: dict[str, Any],
) -> None:
    payload = deepcopy(REQUEST)
    payload["retrieval_request"]["criteria"]["discipline"] = discipline
    _reject("request", payload)


def test_material_subdiscipline_keeps_medical_enum_and_main_constraint() -> None:
    payload = deepcopy(RESPONSE)
    payload["materials"][0]["match_strength"]["source_discipline"] = {
        "main": "physics",
        "sub": "clinical",
    }
    _reject("response", payload)


def test_material_source_discipline_fine_is_rejected() -> None:
    payload = deepcopy(RESPONSE)
    payload["materials"][0]["match_strength"]["source_discipline"] = {
        "main": "math",
        "fine": "linear_algebra",
    }
    _reject("response", payload)


@pytest.mark.parametrize("bound", ["page", "page_index_start", "page_index_end"])
def test_restricted_books_cannot_carry_page_bounds(bound: str) -> None:
    payload = deepcopy(REQUEST)
    payload["retrieval_request"]["criteria"]["restricted_books"] = [
        {"document_key": "book", bound: 4}
    ]
    _reject("request", payload)


def test_restricted_and_preferred_books_are_document_keys_not_kb_references() -> None:
    payload = deepcopy(REQUEST)
    criteria = payload["retrieval_request"]["criteria"]
    criteria["preferred_books"] = [{"kb_name": "another-kb", "document_key": "book"}]
    _reject("request", payload)
    criteria["preferred_books"] = ["book"]
    criteria["restricted_books"] = [{"kb_name": "another-kb", "document_key": "book"}]
    _reject("request", payload)


def test_request_anchor_materials_do_not_carry_per_book_kb_identity() -> None:
    payload = deepcopy(REQUEST)
    payload["retrieval_request"]["criteria"]["anchor_materials"] = [
        {
            "document_key": "book",
            "location": {"chunk_id": "chunk"},
            "kb_name": "unauthorized-kb",
        }
    ]
    _reject("request", payload)


def test_unrestricted_book_defaults_and_grant_bound_transport_fields() -> None:
    request = _model("request").model_validate(REQUEST)
    criteria = request.retrieval_request.criteria
    assert criteria.restricted_books == []
    assert criteria.anchor_materials == []
    assert request.kb_names == ["SYNTH-textbooks"]
    assert request.include_image_content is False


@pytest.mark.parametrize("location", ["envelope", "retrieval_request", "criteria"])
def test_sufficiency_verdict_is_not_a_request_field(location: str) -> None:
    payload = deepcopy(REQUEST)
    target = {
        "envelope": payload,
        "retrieval_request": payload["retrieval_request"],
        "criteria": payload["retrieval_request"]["criteria"],
    }[location]
    target["sufficient"] = False
    _reject("request", payload)


@pytest.mark.parametrize(
    "field", ["sufficient", "sufficiency", "learner_hint", "provider", "requested_top_k"]
)
@pytest.mark.parametrize("location", ["response", "material", "match", "source", "book"])
def test_response_has_no_debug_or_verdict_bags(field: str, location: str) -> None:
    payload = deepcopy(RESPONSE)
    material = payload["materials"][0]
    targets = {
        "response": payload,
        "material": material,
        "match": material["match_strength"],
        "source": material["source"],
        "book": payload["books"][BOOK_DOCUMENT_KEY],
    }
    targets[location][field] = True
    _reject("response", payload)


@pytest.mark.parametrize("field", ["sufficient", "learner_hint", "provider"])
def test_bibliography_contract_rejects_unrecognized_fields(field: str) -> None:
    payload = deepcopy(RESPONSE)
    payload["books"][BOOK_DOCUMENT_KEY]["bibliography"][field] = True
    _reject_model("response", payload)


@pytest.mark.parametrize("kind", ["table_text", "figure", "unknown"])
def test_exactly_two_material_kinds(kind: str) -> None:
    payload = deepcopy(RESPONSE)
    payload["materials"][1]["kind"] = kind
    _reject("response", payload)


@pytest.mark.parametrize("role,index", [("response", 0), ("response", 1)])
def test_material_kind_is_required_in_the_json_schema_and_model(role: str, index: int) -> None:
    payload = deepcopy(RESPONSE)
    del payload["materials"][index]["kind"]
    _reject(role, payload)
    definitions = load_schema(SCHEMA)["$defs"]
    assert "kind" in definitions["TextMaterial"]["required"]
    assert "kind" in definitions["FigureTableMaterial"]["required"]


@pytest.mark.parametrize("kind", ["book", "web"])
def test_source_kind_is_required_in_both_validators(kind: str) -> None:
    payload = deepcopy(RESPONSE)
    source = payload["materials"][0]["source"]
    if kind == "web":
        source = {"url": "https://example.org/SYNTH-theorem"}
        payload["materials"][0]["source"] = source
    else:
        del source["kind"]
    _reject("response", payload)


def test_table_requires_image_reference_and_optional_image_content_slot() -> None:
    payload = deepcopy(RESPONSE)
    table = payload["materials"][1]
    del table["image_reference"]
    _reject("response", payload)
    table["image_reference"] = "SYNTH-table-image"
    del table["image_content"]
    assert errors(SCHEMA, "response", payload) == []
    assert _model("response").model_validate(payload)


@pytest.mark.parametrize(
    "reference",
    [
        "data:image/png;base64,aGVsbG8=",
        "https://example.org/image.png",
    ],
)
def test_image_reference_is_opaque_and_rejects_urls(reference: str) -> None:
    payload = deepcopy(RESPONSE)
    payload["materials"][1]["image_reference"] = reference
    _reject("response", payload)


@pytest.mark.parametrize("width,height", [(0, 1), (1569, 1), (1, 1569)])
def test_image_side_limits_are_enforced(width: int, height: int) -> None:
    payload = deepcopy(RESPONSE)
    payload["materials"][1]["image_content"]["width"] = width
    payload["materials"][1]["image_content"]["height"] = height
    _reject("response", payload)


def test_image_byte_limit_is_enforced_by_schema_and_model() -> None:
    from deeptutor.adapters.tm_service.retrieval_v3_contract import (
        MAX_IMAGE_BASE64_CHARS,
        MAX_IMAGE_BYTES,
        ImageContent,
    )

    payload = deepcopy(RESPONSE)
    payload["materials"][1]["image_content"]["data_base64"] = "A" * (MAX_IMAGE_BASE64_CHARS + 4)
    _reject("response", payload)
    image = deepcopy(RESPONSE["materials"][1]["image_content"])
    image["data_base64"] = base64.b64encode(b"\x00" * (MAX_IMAGE_BYTES + 1)).decode("ascii")
    with pytest.raises(ValidationError):
        ImageContent.model_validate(image)


def test_visual_match_value_is_a_probability() -> None:
    payload = deepcopy(RESPONSE)
    payload["materials"][1]["match_strength"]["measure"]["value"] = 1.01
    _reject("response", payload)


@pytest.mark.parametrize("material_index", [0, 1])
def test_match_strength_requires_a_numeric_measure_with_basis(material_index: int) -> None:
    payload = deepcopy(RESPONSE)
    del payload["materials"][material_index]["match_strength"]["measure"]
    _reject("response", payload)


def test_figure_cannot_represent_an_unjudged_probability_as_null() -> None:
    payload = deepcopy(RESPONSE)
    payload["materials"][1]["match_strength"]["measure"]["value"] = None
    _reject("response", payload)


@pytest.mark.parametrize("location", [{}, {"page": 4}])
def test_anchor_requires_chunk_id_in_schema_and_model(location: dict[str, Any]) -> None:
    payload = deepcopy(REQUEST)
    payload["retrieval_request"]["criteria"]["anchor_materials"] = [
        {"document_key": BOOK_DOCUMENT_KEY, "location": location}
    ]
    _reject("request", payload)


@pytest.mark.parametrize(
    "key,value",
    [("", {}), (" ", {}), (" ", 1), ("x" * 257, {}), ("valid-key", 1)],
)
def test_books_map_validates_keys_and_values_in_both_validators(key: str, value: Any) -> None:
    payload = deepcopy(RESPONSE)
    payload["books"][key] = value
    _reject("response", payload)


@pytest.mark.parametrize("value", [-1, True, "48"])
def test_physical_page_index_is_a_nonnegative_integer(value: Any) -> None:
    payload = deepcopy(RESPONSE)
    payload["materials"][0]["source"]["location"]["page_index"] = value
    _reject("response", payload)


def test_book_source_requires_a_reader_or_physical_page_locator() -> None:
    payload = deepcopy(RESPONSE)
    source = payload["materials"][0]["source"]
    del source["location"]["page"]
    del source["location"]["page_index"]
    _reject("response", payload)


def test_citation_anchor_and_window_members_are_distinct_and_bounded() -> None:
    from deeptutor.adapters.tm_service.retrieval_v3_contract import BookSource

    payload = deepcopy(RESPONSE)
    source = payload["materials"][0]["source"]
    location = source["location"]
    assert location["chunk_id"] == "SYNTH-chunk-a"
    assert location["window_members"] == ["SYNTH-chunk-b"]
    location["window_members"] = [location["chunk_id"]]
    # Draft 2020-12 cannot compare arbitrary sibling values; document the model-only rule.
    assert errors(SCHEMA, "response", payload) == []
    assert (
        "chunk_id must not occur in window_members"
        in load_schema(SCHEMA)["$defs"]["Location"]["description"]
    )
    with pytest.raises(ValidationError):
        BookSource.model_validate(source)
    location["window_members"] = ["x" * 257]
    _reject("response", payload)
    location["window_members"] = [f"chunk-{index}" for index in range(129)]
    _reject("response", payload)


def test_collection_limits_for_book_keys_anchors_and_notes() -> None:
    payload = deepcopy(REQUEST)
    criteria = payload["retrieval_request"]["criteria"]
    criteria["restricted_books"] = [f"book-{index}" for index in range(51)]
    _reject("request", payload)

    payload = deepcopy(REQUEST)
    criteria = payload["retrieval_request"]["criteria"]
    criteria["anchor_materials"] = [
        {
            "document_key": BOOK_DOCUMENT_KEY,
            "location": deepcopy(RESPONSE["materials"][0]["source"]["location"]),
        }
        for _ in range(17)
    ]
    _reject("request", payload)

    response = deepcopy(RESPONSE)
    response["notes"] = ["note"] * 33
    _reject("response", response)


@pytest.mark.parametrize("role", ["request", "response"])
def test_schema_version_is_required_and_not_v1(role: str) -> None:
    payload = deepcopy(REQUEST if role == "request" else RESPONSE)
    del payload["schema_version"]
    _reject(role, payload)
    payload["schema_version"] = "dt.retrieval_search.v1"
    _reject(role, payload)


def test_all_contract_objects_are_closed_and_field_names_are_frozen() -> None:
    definitions = load_schema(SCHEMA)["$defs"]
    expected = {
        "Discipline": {"main", "sub"},
        "Location": {"chunk_id", "page", "page_index", "section", "window_members"},
        "BookSource": {"kind", "document_key", "location"},
        "WebSource": {"kind", "url", "title"},
        "AnchorMaterial": {"document_key", "location"},
        "RequestCriteria": {
            "content_types",
            "discipline",
            "preferred_books",
            "restricted_books",
            "anchor_materials",
        },
        "RetrievalNeed": {"content_to_explain", "criteria"},
        "MatchMeasure": {"basis", "value"},
        "MatchStrength": {
            "description",
            "measure",
            "source_discipline",
            "cross_discipline",
        },
        "TextMaterial": {
            "kind", "text", "source", "source_identity", "material_role", "content_types", "match_strength"
        },
        "ImageContent": {"format", "data_base64", "width", "height"},
        "FigureTableMaterial": {
            "kind",
            "image_reference",
            "image_content",
            "figure_title",
            "caption",
            "source",
            "source_identity",
            "material_role",
            "match_strength",
        },
        "UncoveredContent": {"content", "content_types"},
        "BookRecord": {"title", "bibliography"},
        "RetrievalV3Request": {
            "schema_version",
            "grant",
            "turn_id",
            "user_id",
            "kb_names",
            "include_image_content",
            "retrieval_request",
        },
        "RetrievalV3Response": {
            "schema_version",
            "books",
            "materials",
            "notes",
            "uncovered_content",
        },
    }
    assert set(definitions) == set(expected)
    for name, fields in expected.items():
        assert set(definitions[name]["properties"]) == fields
        assert definitions[name]["additionalProperties"] is False


def test_optional_values_are_omitted_and_schema_has_no_nullable_unions() -> None:
    schema = load_schema(SCHEMA)
    serialized = (
        _model("request")
        .model_validate(REQUEST)
        .model_dump(
            mode="json",
            exclude_none=True,
        )
    )
    assert not _contains_null(serialized)
    assert not _contains_null(schema)
    from deeptutor.adapters.tm_service.contracts import render_schema

    assert len(render_schema(schema).splitlines()) <= 500
    assert len(SCHEMA.read_text(encoding="utf-8").splitlines()) <= 500

    payload = deepcopy(REQUEST)
    payload["retrieval_request"]["criteria"]["discipline"] = None
    _reject("request", payload)
    payload = deepcopy(RESPONSE)
    payload["materials"][1]["image_content"] = None
    _reject("response", payload)


def _contains_null(value: Any) -> bool:
    if value is None:
        return True
    if isinstance(value, dict):
        return any(_contains_null(item) for item in value.values())
    if isinstance(value, list):
        return any(_contains_null(item) for item in value)
    return False


def test_schema_uses_one_discipline_and_location_and_no_generated_titles() -> None:
    definitions = load_schema(SCHEMA)["$defs"]
    assert "Discipline" in definitions
    assert "RequestDiscipline" not in definitions
    assert "MaterialDiscipline" not in definitions
    assert "Location" in definitions
    assert set(definitions["Location"]["properties"]) == {
        "chunk_id",
        "page",
        "page_index",
        "section",
        "window_members",
    }
    for definition in definitions.values():
        assert "title" not in definition
        for field_schema in definition.get("properties", {}).values():
            assert "title" not in field_schema


def test_every_book_source_has_one_root_book_record() -> None:
    payload = deepcopy(RESPONSE)
    del payload["books"][BOOK_DOCUMENT_KEY]
    _reject_model("response", payload)
