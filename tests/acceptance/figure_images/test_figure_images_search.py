"""Search v2 keeps concept-plan diagnostics inside the provider."""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

import pytest

from tests.acceptance.figure_images.helpers import (
    SEARCH_ROUTE,
    auth_headers,
    search_client,
    search_request_body,
    valid_grant,
)
from tests.adapters.test_tm_retrieval_endpoint import purpose_kb  # noqa: F401 - autouse fixture

COVERAGE = [
    {"concept": "甲", "qualified": 2, "returned": 1},
    {"concept": "乙", "qualified": 0, "returned": 0},
]


@pytest.mark.parametrize("status", ["used", "fallback_split", "skipped", None])
def test_concept_coverage_is_internal_for_every_plan_status(status: str | None) -> None:
    result = {
        "provider": "library_search",
        "sources": [{"chunk_id": "c1", "text": "Synthetic text.", "score": 0.8}],
        "retrieval": {
            "degraded": False,
            "warnings": [],
            "qgate": {"status": "passed"},
            "concept_coverage": COVERAGE,
            **({"concept_plan": {"status": status}} if status is not None else {}),
        },
    }
    response = search_client(result).post(
        SEARCH_ROUTE, headers=auth_headers(), json=search_request_body(valid_grant())
    )
    assert response.status_code == 200
    body = response.json()
    assert body["schema_version"] == "dt.retrieval_search.v6"
    assert (body["outcome"], body["reason_code"]) == ("results", "retrieved")
    assert body["sources"][0]["chunk_id"] == "c1"
    assert {"retrieval", "trace", "concept_coverage"}.isdisjoint(body)
