"""Contract tests for static book bibliography records."""

from __future__ import annotations

from copy import deepcopy
from hashlib import sha256
import json
from typing import Any

from pydantic import ValidationError
import pytest

from tests.contracts.helpers import CONTRACTS, errors, load_schema
from tests.contracts.retrieval_v3_examples import (
    BOOK,
    BOOK_DOCUMENT_KEY,
    RESPONSE,
    build_book_bibliography_examples,
)

SCHEMA = CONTRACTS / "dt.book_bibliography.v1.json"
SCHEMA_SHA256 = "93645d0350adedee022082cce57b0f4b4df546264730d2c0c0e1259f4d1d2e85"


def test_bibliography_schema_has_its_own_frozen_hash() -> None:
    assert sha256(SCHEMA.read_bytes()).hexdigest() == SCHEMA_SHA256


def _model() -> Any:
    from deeptutor.adapters.tm_service.book_bibliography_contract import BookBibliography

    return BookBibliography


@pytest.mark.parametrize("name,payload", build_book_bibliography_examples().items())
def test_bibliography_example_validates_in_both_validators(
    name: str,
    payload: dict[str, Any],
) -> None:
    assert errors(SCHEMA, "bibliography", payload) == []
    assert _model().model_validate(payload).model_dump(mode="json", exclude_none=True) == payload
    assert json.loads((CONTRACTS / "examples" / name).read_text()) == payload


@pytest.mark.parametrize(
    "key",
    [
        "display_label",
        "kind",
        "language",
        "discipline",
        "title",
        "subtitle",
        "authors",
        "authors_et_al",
        "translators",
        "edition",
        "edition_num",
        "publisher",
        "publish_place",
        "publish_place_display",
        "year",
        "isbn",
        "doi",
        "container_title",
        "container_short",
        "volume",
        "issue",
        "pages",
        "article_number",
        "type",
    ],
)
def test_bibliography_fields_are_closed_and_optional_without_null(key: str) -> None:
    definition = load_schema(SCHEMA)["$defs"]["BookBibliography"]
    assert key in definition["properties"]
    assert key not in definition.get("required", [])
    assert "null" not in str(definition["properties"][key])

    with pytest.raises(ValidationError):
        _model().model_validate({key: None})


def test_bibliography_rejects_unknown_fields_and_invalid_values() -> None:
    assert errors(SCHEMA, "bibliography", {"unexpected": "value"})
    assert errors(SCHEMA, "bibliography", {"edition_num": 0})
    with pytest.raises(ValidationError):
        _model().model_validate({"unexpected": "value"})
    with pytest.raises(ValidationError):
        _model().model_validate({"edition_num": 0})


def test_raw_bibliography_projects_only_citation_keys_before_validation() -> None:
    from deeptutor.adapters.tm_service.retrieval_v3_contract import RetrievalV3Response
    from deeptutor.services.rag.book_meta_publish import BIB_KEYS

    raw = {**deepcopy(BOOK["bibliography"]), "page_count": 321, "has_text_layer": True}
    assert errors(SCHEMA, "bibliography", raw)
    with pytest.raises(ValidationError):
        _model().model_validate(raw)

    projected = {key: value for key, value in raw.items() if key in BIB_KEYS}
    assert set(_model().model_fields) == set(BIB_KEYS)
    assert projected == BOOK["bibliography"]
    assert errors(SCHEMA, "bibliography", projected) == []
    assert _model().model_validate(projected)
    response = deepcopy(RESPONSE)
    response["books"][BOOK_DOCUMENT_KEY]["bibliography"] = projected
    assert RetrievalV3Response.model_validate(response)


def test_bibliography_schema_has_no_generated_titles_or_nullable_unions() -> None:
    document = load_schema(SCHEMA)
    assert "title" not in document
    for definition in document["$defs"].values():
        for field_schema in definition.get("properties", {}).values():
            assert "title" not in field_schema
            assert "null" not in str(field_schema)
