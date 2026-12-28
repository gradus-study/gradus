"""Construction, validation and credential boundaries of the W0 language."""

import inspect
import json
from typing import get_args

from pydantic import ValidationError
import pytest

from deeptutor.services.search.web_service import (
    ARXIV_LIMITS,
    GITHUB_LIMITS,
    WEB_LIMITS,
    ZOTERO_LIMITS,
    ErrorCode,
    FetchQuery,
    FileRead,
    Hit,
    Limits,
    Page,
    PageImage,
    PageText,
    SearchQuery,
    SearchResponse,
    SourceInfo,
    SourceSpec,
    SourceStatus,
    WebServiceError,
)
from deeptutor.services.search.web_service_impl import WebServiceFacade


def test_search_defaults_and_full_query_round_trip():
    default = SearchQuery(query="learning")
    assert default.sources == ["web"]
    assert default.limit == 5
    assert default.since_year is None
    query = SearchQuery(
        query="learning", sources=["web", "arxiv"], limit=20, since_year=2020, sort="date"
    )
    assert SearchQuery.model_validate_json(query.model_dump_json()) == query
    assert SearchQuery(query="second").sources is not default.sources


@pytest.mark.parametrize(
    "changes",
    [
        {"query": ""},
        {"query": " \t"},
        {"sources": []},
        {"sources": [""]},
        {"limit": 0},
        {"limit": 21},
        {"limit": True},
        {"limit": "5"},
        {"since_year": 0},
        {"sort": "citations"},
    ],
)
def test_search_rejects_invalid_inputs(changes):
    with pytest.raises(ValidationError):
        SearchQuery.model_validate({"query": "test", **changes})


def test_search_preserves_success_when_another_source_fails():
    response = SearchResponse(
        results=[
            Hit(
                source_id="arxiv",
                url="https://arxiv.org/abs/2401.01234v2",
                title="Paper",
                snippet="Abstract",
                published="2024-01-02",
                authors=["Author"],
                ref="arxiv:2401.01234v2",
                content="Full abstract text",
                score=0.95,
                doi="10.1234/example",
                item_type="journalArticle",
                updated="2024-02-03",
                pdf_url="https://example.org/paper.pdf",
                alt_url="https://example.org/item",
            )
        ],
        per_source=[
            SourceStatus(source_id="arxiv", status="ok"),
            SourceStatus(source_id="zotero", status="error", error_code="invalid_credentials"),
        ],
    )
    assert SearchResponse.model_validate_json(response.model_dump_json()) == response
    assert len(response.results) == 1
    assert (
        SearchResponse(results=[], per_source=[SourceStatus(source_id="web", status="ok")]).results
        == []
    )
    assert (
        SearchResponse(
            results=[],
            per_source=[SourceStatus(source_id="web", status="error", error_code="timeout")],
        )
        .per_source[0]
        .error_code
        == "timeout"
    )


def test_search_response_requires_unique_coherent_source_statuses():
    hit = Hit(source_id="web", url="https://example.org", title="", snippet="")
    ok = SourceStatus(source_id="web", status="ok")
    error = SourceStatus(source_id="web", status="error", error_code="timeout")
    for results, statuses in [([hit], []), ([hit], [error]), ([], [ok, ok]), ([hit] * 21, [ok])]:
        with pytest.raises(ValidationError):
            SearchResponse(results=results, per_source=statuses)


def test_error_codes_are_exactly_the_published_closed_set():
    expected = {
        "unconfigured",
        "invalid_credentials",
        "not_found",
        "rate_limited",
        "timeout",
        "upstream_error",
        "bad_request",
        "disallowed_host",
        "too_large",
        "not_pdf",
        "unreadable",
    }
    assert set(get_args(ErrorCode)) == expected
    for code in expected:
        error = WebServiceError("web", code)
        assert error.source_status == SourceStatus(source_id="web", status="error", error_code=code)
    for code in ["invalid_api_key", "network_unavailable", "new_provider_error", ""]:
        with pytest.raises(ValidationError):
            SourceStatus(source_id="web", status="error", error_code=code)
        with pytest.raises(ValidationError):
            WebServiceError("web", code)


@pytest.mark.parametrize(
    "changes",
    [
        {"status": "error"},
        {"status": "ok", "error_code": "timeout"},
        {"status": "unknown"},
    ],
)
def test_status_and_error_code_must_agree(changes):
    with pytest.raises(ValidationError):
        SourceStatus(source_id="web", **changes)


def test_fetch_and_page_round_trip():
    query = FetchQuery(
        url="https://github.com/owner/repo",
        revision="main",
        files=["README.md", "src/main.py"],
        pages=list(range(1, 21)),
        figures=True,
    )
    assert query.max_chars == 50_000
    assert FetchQuery.model_validate_json(query.model_dump_json()) == query
    assert FetchQuery(url="https://example.org").figures is False
    page = Page(
        url="https://arxiv.org/pdf/2401.01234v2",
        title="Paper",
        text="Content",
        content_type="application/pdf",
        pages=[
            PageText(page=1, text="First page", truncated=False),
            PageText(page=2, text="Second page…", truncated=True),
        ],
        total_pages=12,
        partial=True,
        text_status="extracted",
        images=[
            PageImage(page=2, png=b"\x89PNG\r\n\x1a\n"),
            PageImage(page=5, png=b"\x89PNG\r\n\x1a\n"),
        ],
        source_id="arxiv",
        sha256="a" * 64,
    )
    assert Page.model_validate_json(page.model_dump_json()) == page
    assert [image.page for image in page.images] == [2, 5]

    github_page = Page(
        url="https://github.com/owner/repo",
        title="Repository",
        text="",
        content_type="application/vnd.github+json",
        source_id="github",
        commit="a" * 40,
        requested_ref="main",
        tree_truncated=True,
        files=[
            FileRead(
                path="README.md",
                status="read",
                truncated=False,
                sha256="b" * 64,
                url="https://github.com/owner/repo/blob/main/README.md",
                text="# Repo",
            ),
            FileRead(path="src/missing.py", status="unavailable"),
            FileRead(path="src/opaque.py", status="unverified"),
        ],
    )
    assert Page.model_validate_json(github_page.model_dump_json()) == github_page


@pytest.mark.parametrize(
    "changes",
    [
        {"url": None},
        {"url": ""},
        {"url": " "},
        {"ref": "arxiv:2401.01234v2"},
        {"max_chars": 0},
        {"revision": ""},
        {"files": [""]},
        {"files": ["file"] * 9},
        {"pages": [0]},
        {"pages": [-1]},
        {"pages": [True]},
        {"pages": ["1"]},
        {"pages": list(range(1, 22))},
        {"figures": "yes"},
    ],
)
def test_fetch_rejects_invalid_inputs(changes):
    with pytest.raises(ValidationError):
        FetchQuery.model_validate({"url": "https://example.org", **changes})


@pytest.mark.parametrize(
    "changes",
    [
        {"pages": [{"page": 0, "text": "", "truncated": False}]},
        {
            "pages": [
                {"page": index, "text": "", "truncated": False} for index in range(1, 22)
            ]
        },
        {"images": [{"page": index, "png": b"png"} for index in range(1, 4)]},
        {"images": [{"page": 0, "png": b"png"}]},
        {"text_status": "empty"},
        {"sha256": "not-a-digest"},
        {"commit": "not-a-commit"},
        {"files": [{"path": "file", "status": "failed"}]},
    ],
)
def test_page_rejects_invalid_outputs(changes):
    with pytest.raises(ValidationError):
        Page.model_validate(
            dict(
                url="https://example.org",
                title="",
                text="",
                content_type="text/plain",
                source_id="web",
                **changes,
            )
        )


def test_file_read_preserves_independent_partial_failures():
    page = Page(
        url="https://github.com/owner/repo",
        title="Repository",
        text="",
        content_type="application/vnd.github+json",
        source_id="github",
        files=[
            FileRead(path="README.md", status="read", text="# Repo", sha256="c" * 64),
            FileRead(path="private.py", status="unavailable"),
        ],
    )
    assert [file.status for file in page.files] == ["read", "unavailable"]
    assert page.truncated is False


@pytest.mark.parametrize(
    "model,values",
    [
        (SearchQuery, {"query": "learning"}),
        (FetchQuery, {"url": "https://example.org"}),
    ],
)
def test_public_request_schemas_exclude_and_reject_credentials(model, values):
    forbidden = {"credentials", "creds", "api_key", "user_id", "account_id", "token", "headers"}
    schema = model.model_json_schema()
    assert forbidden.isdisjoint(schema["properties"])
    assert schema["additionalProperties"] is False
    assert all(f'"{name}"' not in json.dumps(schema) for name in forbidden)
    for name in forbidden:
        with pytest.raises(ValidationError) as failure:
            model.model_validate({**values, name: "sentinel-secret"})
        assert "sentinel-secret" not in str(failure.value)


def test_public_operations_are_async_and_have_no_credential_parameters():
    for name, parameters in [
        ("search", ["self", "query"]),
        ("fetch", ["self", "query"]),
        ("list_sources", ["self"]),
    ]:
        operation = getattr(WebServiceFacade, name)
        assert inspect.iscoroutinefunction(operation)
        assert list(inspect.signature(operation).parameters) == parameters


def test_source_info_and_preserved_limits():
    info = SourceInfo(
        source_id="arxiv",
        kind="both",
        configured=True,
        needs_credentials=False,
        limits=ARXIV_LIMITS,
    )
    assert SourceInfo.model_validate_json(info.model_dump_json()) == info
    assert WEB_LIMITS.max_results == 10
    assert WEB_LIMITS.max_bytes == 4 * 1024 * 1024
    assert WEB_LIMITS.timeout_s == 15
    assert ARXIV_LIMITS.min_interval_s == 3
    assert ARXIV_LIMITS.max_results == 20
    assert ARXIV_LIMITS.max_bytes == 32 * 1024 * 1024
    assert ARXIV_LIMITS.timeout_s == GITHUB_LIMITS.timeout_s == 45
    assert ZOTERO_LIMITS.max_results == 25
    assert ZOTERO_LIMITS.timeout_s == 15
    assert GITHUB_LIMITS.max_bytes == 128 * 1024
    assert Limits().min_interval_s is None
    with pytest.raises(ValidationError):
        SourceInfo(
            source_id="web",
            kind="stream",
            configured=True,
            needs_credentials=False,
            limits=WEB_LIMITS,
        )


@pytest.mark.parametrize(
    "values",
    [{"min_interval_s": -1}, {"max_results": 0}, {"max_bytes": 0}, {"timeout_s": 0}],
)
def test_limits_reject_invalid_budgets(values):
    with pytest.raises(ValidationError):
        Limits(**values)


def test_source_registration_shape_and_operation_consistency():
    async def search(q, creds):
        return []

    spec = SourceSpec(
        id="zotero",
        kinds=frozenset({"search"}),
        configured=lambda: False,
        search=search,
        limits=ZOTERO_LIMITS,
        hosts=frozenset({"api.zotero.org"}),
    )
    assert spec.configured() is False
    assert spec.fetch is None
    with pytest.raises(ValueError):
        SourceSpec(id="web", kinds=frozenset({"fetch"}), configured=lambda: True, limits=WEB_LIMITS)


def test_page_carries_bibliographic_meta_and_file_error_codes():
    from deeptutor.services.search.web_service import FileRead, Hit, Page

    meta = Hit(source_id="arxiv", url="https://arxiv.org/abs/2401.01234v2", title="T", snippet="abstract",
               pdf_url="https://arxiv.org/pdf/2401.01234v2")
    page = Page(url="https://arxiv.org/abs/2401.01234v2", title="T", text="", content_type="application/pdf",
                source_id="arxiv", meta=meta,
                files=None)
    assert page.meta is not None and page.meta.pdf_url.endswith("v2")
    assert FileRead(path="a.py", status="unverified", error_code="rate_limited").error_code == "rate_limited"
