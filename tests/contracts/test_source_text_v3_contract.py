"""Boundary tests for the source-text contract."""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

import base64
from copy import deepcopy
import json
from typing import Any

from pydantic import ValidationError
import pytest

from deeptutor.adapters.tm_service.source_text_v3_contract import (
    SourceTextRequest,
    SourceTextResponse,
)
from tests.contracts.examples_builder import build_source_text_examples
from tests.contracts.helpers import CONTRACTS, errors

SCHEMA = CONTRACTS / "dt.source_text.v3.json"
EXAMPLES = build_source_text_examples()


@pytest.mark.parametrize("name,payload", EXAMPLES.items())
def test_synthetic_examples_in_both_validators(name: str, payload: dict[str, Any]) -> None:
    role = name.split("/")[1].split(".")[0]
    model = SourceTextRequest if role == "request" else SourceTextResponse
    assert errors(SCHEMA, role, payload) == []
    assert model.model_validate(payload).model_dump(mode="json", exclude_unset=True) == payload
    assert json.loads((CONTRACTS / "examples" / name).read_text()) == payload


@pytest.mark.parametrize(
    "role,case,patch",
    [
        ("request", "all", {"schema_version": "dt.source_text.v2"}),
        ("request", "all", {"grant": ""}),
        ("request", "all", {"max_page_images": 0}),
        ("request", "all", {"max_page_images": 9}),
        ("request", "all", {"image_max_side": 0}),
        ("request", "all", {"image_max_side": 1601}),
        ("request", "all", {"material": {"kind": "library", "document_key": "synthetic"}}),
        ("request", "all", {"range": {"kind": "all", "heading": "synthetic"}}),
        ("request", "pages", {"range": {"kind": "pages", "page_start": -1, "page_end": 2}}),
        ("response", "too_long", {"page_count": 20}),
        ("response", "too_long", {"outcome": "ok"}),
        ("response", "not_readable", {"page_count": 2}),
        ("response", "not_readable", {"material": {"title": "existence leak"}}),
        ("response", "parsing", {"parse_state": "parsed"}),
        ("response", "parse_failed", {"parse_state": "parsing"}),
        ("response", "dependency_unavailable", {"pages": []}),
        ("response", "ok", {"unexpected": True}),
    ],
)
def test_invalid_wire_branches_in_both_validators(
    role: str, case: str, patch: dict[str, Any]
) -> None:
    payload = {**deepcopy(EXAMPLES[f"dt.source_text.v3/{role}.{case}.json"]), **patch}
    assert errors(SCHEMA, role, payload)
    model = SourceTextRequest if role == "request" else SourceTextResponse
    with pytest.raises(ValidationError):
        model.model_validate(payload)


@pytest.mark.parametrize("start,end", [(2, 2), (3, 2)])
def test_page_range_is_nonempty_and_ordered(start: int, end: int) -> None:
    payload = deepcopy(EXAMPLES["dt.source_text.v3/request.pages.json"])
    payload["range"].update(page_start=start, page_end=end)
    with pytest.raises(ValidationError, match="page_end must exceed"):
        SourceTextRequest.model_validate(payload)


def test_long_material_identity_is_closed() -> None:
    payload = deepcopy(EXAMPLES["dt.source_text.v3/response.ok.json"])
    long_material = deepcopy(payload)
    long_material["material"]["page_count"] = 21
    SourceTextResponse.model_validate(long_material)
    for patch in [{"source_type": "unknown"}, {"attachment_id": "x"}]:
        invalid = deepcopy(payload)
        invalid["material"].update(patch)
        assert errors(SCHEMA, "response", invalid)
        with pytest.raises(ValidationError):
            SourceTextResponse.model_validate(invalid)


def test_response_pages_are_unique_and_within_material() -> None:
    payload = deepcopy(EXAMPLES["dt.source_text.v3/response.ok.json"])
    payload["pages"][1]["page_index"] = 0
    with pytest.raises(ValidationError, match="unique physical pages"):
        SourceTextResponse.model_validate(payload)
    payload["pages"][1]["page_index"] = 2
    with pytest.raises(ValidationError, match="within the material"):
        SourceTextResponse.model_validate(payload)


def test_response_enforces_absolute_image_cap_in_both_validators() -> None:
    payload = deepcopy(EXAMPLES["dt.source_text.v3/response.ok_image.json"])
    payload["material"]["page_count"] = 9
    page = payload["pages"][0]
    payload["pages"] = [{**deepcopy(page), "page_index": index} for index in range(9)]
    assert errors(SCHEMA, "response", payload)
    with pytest.raises(ValidationError, match="at most eight"):
        SourceTextResponse.model_validate(payload)


def _photo() -> dict[str, Any]:
    return deepcopy(EXAMPLES["dt.source_text.v3/response.ok_photo.json"])


def test_text_is_required_even_when_there_is_none() -> None:
    payload = _photo()
    del payload["pages"][0]["text"]
    assert errors(SCHEMA, "response", payload)
    with pytest.raises(ValidationError):
        SourceTextResponse.model_validate(payload)


def test_unseen_photo_must_be_counted() -> None:
    payload = _photo()
    del payload["pages"][0]["image"]
    with pytest.raises(ValidationError, match="counted in images_omitted"):
        SourceTextResponse.model_validate(payload)


def test_textbook_page_always_has_text() -> None:
    payload = deepcopy(EXAMPLES["dt.source_text.v3/response.ok_image.json"])
    payload["material"]["source_type"] = "textbook"
    payload["pages"][0]["text"] = None
    with pytest.raises(ValidationError, match="textbook pages"):
        SourceTextResponse.model_validate(payload)


def test_saved_photo_keeps_its_picture_without_inventing_recognized_text() -> None:
    payload = _photo()
    payload["material"]["source_type"] = "my_materials"
    assert (
        SourceTextResponse.model_validate(payload).model_dump(mode="json", exclude_unset=True)
        == payload
    )


@pytest.mark.parametrize("media_type", ["image/heic", "image/webp", "image/svg+xml"])
def test_only_jpeg_and_png_are_returned(media_type: str) -> None:
    payload = _photo()
    payload["pages"][0]["image"]["media_type"] = media_type
    assert errors(SCHEMA, "response", payload)
    with pytest.raises(ValidationError):
        SourceTextResponse.model_validate(payload)


@pytest.mark.parametrize(
    "patch,message",
    [
        ({"media_type": "image/png"}, "are JPEG"),
        ({"data_base64": "not base64!"}, "valid base64"),
        ({"data_base64": base64.b64encode(bytes(1_500_001)).decode()}, "exceeds 1,500,000"),
    ],
)
def test_attachment_image_limits(patch: dict[str, Any], message: str) -> None:
    payload = _photo()
    payload["pages"][0]["image"].update(patch)
    with pytest.raises(ValidationError, match=message):
        SourceTextResponse.model_validate(payload)
