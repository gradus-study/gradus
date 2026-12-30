"""Provider side of the gradus-app contracts: drift, versioning, real samples."""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from fastapi import FastAPI
from fastapi.testclient import TestClient
from jsonschema import Draft202012Validator
import pytest

from deeptutor.adapters.tm_service.contracts import (
    build_schema_documents,
    canonical_schema,
    render_schema,
)
from deeptutor.adapters.tm_service.retrieval_endpoint import TmRetrievalEndpoint
from deeptutor.adapters.tm_service.retrieval_grant import RetrievalGrantVerifier
from deeptutor.adapters.tm_service.retrieval_service import TmRetrievalService
from deeptutor.adapters.tm_service.snapshot import MasterySnapshotBuilder
from deeptutor.learning.course_models import CourseWireBlock
from tests._support.learning_progress import learning_progress as _progress
from tests.adapters.test_tm_figures_endpoint import (  # noqa: F401 - autouse fixture
    StubFigureSearcher,
)
from tests.adapters.test_tm_figures_endpoint import (
    _body as figures_body,
)
from tests.adapters.test_tm_retrieval_endpoint import (  # noqa: F401 - autouse fixture
    NOW,
    SECRET,
    StubSearcher,
    _headers,
    _settings,
    _ticket,
    purpose_kb,
)
from tests.adapters.test_tm_retrieval_endpoint import (
    _body as search_body,
)
from tests.contracts.examples_builder import (
    SEARCH_RESULT,
    build_examples,
    example_files,
    render_example,
)
from tests.contracts.helpers import CONTRACTS, errors, load_schema

SEARCH = "/internal/tm/retrieval/search"
FIGURES = "/internal/tm/retrieval/figures"
OWNED = sorted(build_schema_documents())


def _client() -> TestClient:
    app = FastAPI()
    service = TmRetrievalService(
        RetrievalGrantVerifier(SECRET, clock=lambda: NOW),
        StubSearcher(result=json.loads(json.dumps(SEARCH_RESULT))),
        clock=lambda: NOW,
        figure_searcher=StubFigureSearcher(),
    )
    app.include_router(TmRetrievalEndpoint(_settings(), service).build_router())
    return TestClient(app)


# ---- files vs models ------------------------------------------------------------------------------------


@pytest.mark.parametrize("name", OWNED)
def test_schema_file_equals_model_export(name: str) -> None:
    expected = build_schema_documents()[name]
    actual = json.loads((CONTRACTS / name).read_text(encoding="utf-8"))
    assert canonical_schema(actual) == canonical_schema(expected), (
        f"contracts/{name} drifted from its pydantic model; run scripts/export_contracts.py"
    )


def test_schema_files_are_written_exactly_as_the_generator_renders_them() -> None:
    for name, document in build_schema_documents().items():
        assert (CONTRACTS / name).read_text(encoding="utf-8") == render_schema(document), name


def test_canonical_compare_ignores_title_cosmetics_only() -> None:
    base = {"a": {"title": "A", "type": "string"}, "properties": {"title": {"type": "string"}}}
    assert canonical_schema(base) == canonical_schema(
        {"a": {"type": "string"}, "properties": base["properties"]}
    )
    assert canonical_schema(base) != canonical_schema(
        {"a": {"type": "integer"}, "properties": base["properties"]}
    )
    assert canonical_schema(base) != canonical_schema({"a": base["a"], "properties": {}})


@pytest.mark.parametrize("name", OWNED)
def test_schema_files_are_draft_2020_12_and_versioned_by_id(name: str) -> None:
    document = load_schema(CONTRACTS / name)
    Draft202012Validator.check_schema(document)
    assert document["$schema"] == "https://json-schema.org/draft/2020-12/schema"
    assert document["$id"] == f"urn:gradus:contract:{name.removesuffix('.json')}"


# ---- I2 / I3 real requests, responses and versioning ------------------------------------------------------


def test_search_request_and_real_response_match_schema_and_carry_version() -> None:
    body = {
        **search_body(_ticket()),
        "schema_version": "dt.retrieval_search.v5",
        "material_kind": "reference",
    }
    assert errors(CONTRACTS / "dt.retrieval_search.v5.json", "request", body) == []
    response = _client().post(SEARCH, headers=_headers(), json=body)
    assert response.status_code == 200
    payload = response.json()
    assert payload["schema_version"] == "dt.retrieval_search.v5"
    assert errors(CONTRACTS / "dt.retrieval_search.v5.json", "response", payload) == []


@pytest.mark.parametrize("version", [None, 1, {}, "dt.retrieval_search.v1", "future"])
def test_search_requires_exact_explicit_version(version: Any) -> None:
    body = search_body(_ticket())
    if version is None:
        body.pop("schema_version")
    else:
        body["schema_version"] = version
    assert errors(CONTRACTS / "dt.retrieval_search.v5.json", "request", body)
    bad = _client().post(SEARCH, headers=_headers(), json=body)
    assert bad.status_code == 400
    assert bad.json()["error"]["code"] == (
        "unsupported_schema_version" if isinstance(version, str) else "bad_request"
    )


def test_figures_request_and_real_response_match_schema() -> None:
    body = {
        **figures_body(_ticket()),
        "schema_version": "dt.retrieval_figures.v4",
        "include_images": False,
    }
    assert errors(CONTRACTS / "dt.retrieval_figures.v4.json", "request", body) == []
    response = _client().post(FIGURES, headers=_headers(), json=body)
    assert response.status_code == 200
    payload = response.json()
    # The I3 response states its own version, exactly like I2.
    assert payload["schema_version"] == "dt.retrieval_figures.v4"
    assert payload["figures"], "sample must contain figures"
    assert errors(CONTRACTS / "dt.retrieval_figures.v4.json", "response", payload) == []


def test_figures_missing_version_is_v1_and_unknown_version_is_rejected() -> None:
    body = figures_body(_ticket())
    ok = _client().post(FIGURES, headers=_headers(), json=body)
    assert ok.status_code == 200
    explicit = _client().post(
        FIGURES, headers=_headers(), json={**body, "schema_version": "dt.retrieval_figures.v4"}
    )
    assert explicit.status_code == 200
    bad = _client().post(
        FIGURES, headers=_headers(), json={**body, "schema_version": "dt.retrieval_figures.v9"}
    )
    assert bad.status_code == 400
    assert bad.json()["error"]["code"] == "unsupported_schema_version"


def test_figures_request_schema_has_include_images_and_image_max_side() -> None:
    """The I3 drift of the issue: the consumer's port must offer what this request schema defines."""
    document = load_schema(CONTRACTS / "dt.retrieval_figures.v4.json")
    properties = document["$defs"]["FigureRetrievalRequest"]["properties"]
    assert {"include_images", "image_max_side", "schema_version"} <= set(properties)


# ---- I4 -------------------------------------------------------------------------------------------------


def test_every_real_error_answer_matches_the_error_envelope() -> None:
    client = _client()
    samples = [
        client.post(SEARCH, headers={}, json=search_body(_ticket())),  # 401
        client.post(SEARCH, headers=_headers(), json={"nonsense": 1}),  # 400
        client.post(
            SEARCH, headers=_headers(), json={**search_body(_ticket()), "user_id": "other"}
        ),  # 403
        client.post(
            FIGURES, headers=_headers(), json={**figures_body(_ticket()), "kb_names": ["kb-x"]}
        ),  # 403
    ]
    assert [r.status_code for r in samples][:2] == [401, 400]
    for response in samples:
        assert response.status_code >= 400
        assert errors(CONTRACTS / "dt.error.v1.json", "envelope", response.json()) == [], (
            response.text
        )


def test_error_envelope_rejects_extra_and_malformed_shapes() -> None:
    path = CONTRACTS / "dt.error.v1.json"
    assert errors(path, "envelope", {"error": {"code": "ok_code", "message": "m"}}) == []
    assert errors(path, "envelope", {"error": {"code": "Bad-Code", "message": "m"}})
    assert errors(path, "envelope", {"detail": "x"})


# ---- I1a / I1b real samples ---------------------------------------------------------------------------------


def test_course_block_samples_match_schema() -> None:
    path = CONTRACTS / "deeptutor.course.v1.json"
    bound = CourseWireBlock.bounded(
        {
            "status": "bound",
            "course_id": "c1",
            "canonical_name": "高等数学",
            "discipline": "math",
            "discipline_sub": "calculus",
            "aliases": ["高数"],
            "path_id": "p1",
            "path_status": "ready",
            "kind": "textbook",
            "books": ["book-a"],
            "binding_id": "b1",
            "binding_source": "auto",
            "confirmed": True,
        }
    )
    for block in (CourseWireBlock.none(), bound, CourseWireBlock.bounded("not a dict")):
        assert errors(path, "block", block) == [], block
        assert len(json.dumps(block, ensure_ascii=False).encode()) <= CourseWireBlock.MAX_BYTES
    assert errors(path, "block", {**bound, "schema": "deeptutor.course.v2"})
    assert errors(path, "block", {**bound, "status": "weird"})


def test_mastery_snapshot_samples_match_schema() -> None:
    """The producer's v3 view passes the published schema; wrong versions and states fail."""
    path = CONTRACTS / "deeptutor.mastery_snapshot.v3.json"
    builder = MasterySnapshotBuilder()
    progress = _progress()
    progress.mastery_levels["kp1"] = 0.5
    ready = builder.bounded(builder.from_progress(progress))
    unavailable = builder.unavailable("p")
    for sample in (ready, unavailable):
        assert errors(path, "snapshot", sample) == [], sample
    assert errors(path, "snapshot", {**ready, "schema": "deeptutor.mastery_snapshot.v2"})
    assert errors(path, "snapshot", {**ready, "status": "weird"})
    # The retired v2 outline list is refused by the closed v3 envelope.
    assert errors(path, "snapshot", {**ready, "knowledge_points": []})
    assert errors(path, "snapshot", {k: v for k, v in ready.items() if k != "current"})


# ---- provider-generated examples ---------------------------------------------------------------------------


def test_examples_are_current() -> None:
    built = build_examples()
    on_disk = example_files(CONTRACTS)
    assert set(on_disk) == set(built), "run scripts/export_contracts.py"
    for name, value in built.items():
        assert on_disk[name].read_text(encoding="utf-8") == render_example(value), name


@pytest.mark.parametrize(
    "path",
    example_files(CONTRACTS).values(),
    ids=lambda p: p.relative_to(CONTRACTS / "examples").as_posix(),
)
def test_every_example_is_valid_for_its_schema_role(path: Path) -> None:
    schema_name = path.parent.name
    role = path.name.split(".")[0]
    assert (
        errors(
            CONTRACTS / f"{schema_name}.json", role, json.loads(path.read_text(encoding="utf-8"))
        )
        == []
    )


def test_the_figures_response_example_carries_the_version_like_the_real_endpoint() -> None:
    """The example mirrors the real answer, which now states its contract version."""
    example = json.loads(
        (CONTRACTS / "examples/dt.retrieval_figures.v4/response.basic.json").read_text("utf-8")
    )
    assert example["schema_version"] == "dt.retrieval_figures.v4"
    assert example["figures"]


def test_source_and_figure_items_require_what_tm_reads() -> None:
    search = load_schema(CONTRACTS / "dt.retrieval_search.v5.json")
    assert {"chunk_id", "text", "source_identity", "material_role"} <= set(
        search["$defs"]["RetrievalSourceItem"]["required"]
    )
    path = CONTRACTS / "dt.retrieval_search.v5.json"
    base = {
        "schema_version": "dt.retrieval_search.v5",
        "outcome": "results",
        "reason_code": "retrieved",
        "notes": [],
        "sources": [
            {
                "chunk_id": "c",
                "text": "t",
                "score": 0.8,
                "source_identity": "public_reference",
                "material_role": "none",
            }
        ],
    }
    assert errors(path, "response", base) == []
    assert errors(path, "response", {**base, "sources": [{"chunk_id": "c"}]})
    assert (
        errors(
            path,
            "response",
            {
                **base,
                "sources": [
                    {
                        "chunk_id": "c",
                        "text": "t",
                        "score": 0.8,
                        "source_identity": "public_reference",
                        "material_role": "none",
                        "future_key": 1,
                    }
                ],
            },
        )
        == []
    )
    figures = CONTRACTS / "dt.retrieval_figures.v4.json"
    good = {
        "schema_version": "dt.retrieval_figures.v4",
        "status": "ok",
        "figures": [
            {
                "asset_id": "a",
                "library_ref": "kb-a",
                "image": None,
                "source_identity": "public_library",
                "material_role": "none",
            }
        ],
        "discipline": {"labels": [], "route": "other"},
        "viz_suggested": False,
        "unresolved_refs": [],
    }
    assert errors(figures, "response", good) == []
    assert errors(figures, "response", {k: v for k, v in good.items() if k != "schema_version"})
    assert errors(figures, "response", {**good, "figures": [{"image": None}]})
    without = {k: v for k, v in good["figures"][0].items() if k != "library_ref"}
    assert errors(figures, "response", {**good, "figures": [without]})
