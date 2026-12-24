"""Default figure response and per-figure projections."""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

import pytest

from tests.acceptance.figure_images.helpers import (
    FIG_ROUTE,
    NEW_FIGURE_KEYS,
    NON_EXPLICIT,
    OLD_FIGURE_KEYS,
    auth_headers,
    candidate,
    figure_body,
    figure_client,
    valid_grant,
)
from tests.adapters.test_tm_retrieval_endpoint import purpose_kb  # noqa: F401 - autouse fixture


def _post(chosen, **overrides):
    return figure_client(chosen).post(
        FIG_ROUTE, headers=auth_headers(), json=figure_body(valid_grant(), **overrides)
    )


def test_default_response_keeps_old_keys_and_adds_declared_material_metadata() -> None:
    response = _post((candidate("a1"), candidate("b1", doc="doc-b", label="图 2-1")))
    assert response.status_code == 200
    payload = response.json()
    # The endpoint adds the contract version on top of the projection's keys.
    assert set(payload) == {
        "schema_version",
        "status",
        "figures",
        "discipline",
        "viz_suggested",
        "unresolved_refs",
    }
    assert payload["schema_version"] == "dt.retrieval_figures.v4"
    for figure in payload["figures"]:
        assert set(figure) == OLD_FIGURE_KEYS | NEW_FIGURE_KEYS
        assert figure["source_identity"] == "public_library"
        assert figure["material_role"] == "none"


def test_default_old_values_are_unchanged() -> None:
    response = _post((candidate("a1"),))
    first = response.json()["figures"][0]
    assert first["asset_id"] == "a1"
    assert first["caption"] == "Bound caption"
    assert first["cite_label"] is True
    assert first["book_title"] == ""
    assert first["image_sha256"] == ""


def test_default_request_has_no_image_key_and_no_image_fallbacks() -> None:
    payload = _post((candidate("a1"), candidate("b1"))).json()
    assert "image_fallbacks" not in payload
    assert all("image" not in figure for figure in payload["figures"])


def test_for_chunk_ids_is_candidate_order_intersection_with_refs() -> None:
    chosen = (candidate("a1", for_chunk_ids=["c-other", "c-x", "c-anchor"]),)
    figure = _post(chosen, ref_chunk_ids=["c-anchor", "c-other"]).json()["figures"][0]
    assert figure["for_chunk_ids"] == ["c-other", "c-anchor"]


def test_for_chunk_ids_is_empty_without_overlap() -> None:
    chosen = (candidate("a1", for_chunk_ids=["c-x"]),)
    figure = _post(chosen, ref_chunk_ids=["c-anchor"]).json()["figures"][0]
    assert figure["for_chunk_ids"] == []


def test_page_context_is_truncated_to_300_characters() -> None:
    text = "甲" * 500
    figure = _post((candidate("a1", page_context=text),)).json()["figures"][0]
    assert figure["page_context"] == "甲" * 300


def test_short_page_context_is_returned_exactly() -> None:
    figure = _post((candidate("a1", page_context="短文本"),)).json()["figures"][0]
    assert figure["page_context"] == "短文本"


def test_visual_kind_passes_through() -> None:
    figure = _post((candidate("a1", visual_kind="table"),)).json()["figures"][0]
    assert figure["visual_kind"] == "table"


@pytest.mark.parametrize(
    ("occurrence", "expected"),
    [(NON_EXPLICIT, False), (1, True), (0, True)],
)
def test_explicit_occurrence_is_a_bool_derived_from_the_rank(
    occurrence: int, expected: bool
) -> None:
    figure = _post((candidate("a1", explicit_occurrence=occurrence),)).json()["figures"][0]
    assert figure["explicit_occurrence"] is expected
