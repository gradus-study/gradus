"""Focused offline contracts for retrieval fallback routing."""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

import asyncio
import json
from pathlib import Path
import sqlite3
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest

from deeptutor.adapters.tm_service import retrieval_service as retrieval_service_module
from deeptutor.adapters.tm_service.retrieval_grant import (
    RetrievalGrantSigner,
    RetrievalGrantVerifier,
)
from deeptutor.adapters.tm_service.retrieval_purpose import KbPurposeResolver
from deeptutor.adapters.tm_service.retrieval_search_v5_contract import RetrievalSearchV5Request
from deeptutor.adapters.tm_service.retrieval_service import (
    RetrievalHttpError,
    TmRetrievalService,
)
from deeptutor.core.errors import AccessError
from deeptutor.multi_user.models import KnowledgeResource
from deeptutor.services import search as search_module
from deeptutor.services.rag.pipelines.cheap_first import book_catalog as catalog_module
from deeptutor.services.rag.pipelines.cheap_first.book_catalog import (
    TreeCatalogBuilder,
    TreeDocument,
    TreeSection,
)
from deeptutor.services.rag.pipelines.cheap_first.config import CheapFirstConfig
from deeptutor.services.rag.pipelines.cheap_first.judge import (
    JevJudge,
    JudgeNotConfigured,
    JudgeResult,
)
from deeptutor.services.rag.pipelines.cheap_first.web_fallback import (
    FallbackJevClient,
    FallbackWebSearch,
    JudgeUnavailable,
    WebResult,
)


def _resource(root: Path, name: str) -> KnowledgeResource:
    return KnowledgeResource(
        id=f"admin:kb:{name}",
        name=name,
        base_dir=root,
        source="admin",
    )


def _write_config(
    root: Path,
    entries: dict[str, dict[str, object]],
) -> None:
    (root / "kb_config.json").write_text(
        json.dumps({"knowledge_bases": entries}, ensure_ascii=False),
        encoding="utf-8",
    )


def test_jev_usage_is_summed_from_fake_responses(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("CONTRACT_USAGE_KEY", "synthetic-usage-key")
    requests = []

    def respond(request: httpx.Request) -> httpx.Response:
        requests.append(json.loads(request.content))
        answers = {}
        for key, question in requests[-1]["questions"].items():
            kind = question["type"]
            if kind == "score":
                answers[key] = {"score": 3.0}
            elif kind == "noul":
                answers[key] = {"noul": 1.0}
            else:
                criteria = list(question.get("criteria") or {})
                answers[key] = {"choice": criteria[0] if criteria else ""}
        return httpx.Response(
            200, json={"answers": answers, "usage": {"input_tokens": 7, "cost": 0.03}}
        )

    real_client = httpx.AsyncClient

    def client(*args, **kwargs):
        return real_client(*args, **kwargs, transport=httpx.MockTransport(respond))

    monkeypatch.setattr(httpx, "AsyncClient", client)
    config = CheapFirstConfig(
        jev_url="https://example.test/judge", jev_api_key_env="CONTRACT_USAGE_KEY"
    )
    scored = asyncio.run(JevJudge(config).score("derivative", ["candidate"], max_requests=1))
    fallback_judge = FallbackJevClient(config)
    for _ in range(2):
        asyncio.run(
            fallback_judge.judge_web(
                query="derivative",
                intent=None,
                items=[
                    {
                        "title": "result",
                        "url": "https://example.edu/a",
                        "summary": "summary",
                        "domain": "example.edu",
                    }
                ],
                timeout_seconds=5,
            )
        )

    assert (scored.input_tokens, scored.cost) == (7, 0.03)
    assert fallback_judge.input_tokens == 14
    assert fallback_judge.cost == pytest.approx(0.06)
    assert len(requests) == 3


def test_purpose_resolution_uses_textbook_and_reports_invalid_values(
    tmp_path: Path,
) -> None:
    first = _resource(tmp_path, "first")
    second = _resource(tmp_path, "second")
    _write_config(
        tmp_path,
        {
            "first": {"purpose": "textbook", "rag_provider": "cheap_first"},
            "second": {"purpose": "unknown-purpose"},
        },
    )

    result = KbPurposeResolver.resolve(
        ["first", "second"],
        resolver={"first": first, "second": second}.get,
    )

    assert result.kb_name == "first"
    assert result.reason == "textbook"
    assert "invalid_kb_purpose:second" in result.warnings
    assert "untagged_kb_ignored:second" in result.warnings


@pytest.mark.parametrize(
    "purpose",
    [
        "Textbook",
        "TEXTBOOK",
        "textbook ",
        " textbook",
        "\ttextbook\n",
        "text_book",
    ],
)
def test_purpose_values_require_exact_case_and_whitespace(
    tmp_path: Path,
    purpose: str,
) -> None:
    resource = _resource(tmp_path, "book")
    _write_config(tmp_path, {"book": {"purpose": purpose}})

    value, invalid = KbPurposeResolver.read(resource)
    resolution = KbPurposeResolver.resolve(
        ["book"],
        resolver=lambda name: resource if name == "book" else None,
    )

    assert value is None
    assert invalid is True
    assert resolution.kb_name is None
    assert "invalid_kb_purpose:book" in resolution.warnings
    assert "untagged_kb_ignored:book" in resolution.warnings


@pytest.mark.parametrize(
    "purpose",
    [
        "textbook",
        "manual",
        "exam_prep",
        "exercise_bank",
        "curriculum",
        "literature",
    ],
)
def test_all_exact_purpose_values_are_valid(
    tmp_path: Path,
    purpose: str,
) -> None:
    resource = _resource(tmp_path, "book")
    _write_config(tmp_path, {"book": {"purpose": purpose}})

    assert KbPurposeResolver.read(resource) == (purpose, False)


@pytest.mark.parametrize(
    "variable",
    [
        TmRetrievalService._DEADLINE_ENV,
        TmRetrievalService._WEB_DEADLINE_ENV,
    ],
)
def test_fallback_deadline_env_is_strict(
    monkeypatch: pytest.MonkeyPatch,
    variable: str,
) -> None:
    monkeypatch.setenv(variable, "not-a-number")
    with pytest.raises(ValueError, match=variable):
        TmRetrievalService._fallback_deadlines()


def test_chinese_chapter_and_section_headings_are_structural() -> None:
    cleaned = TreeCatalogBuilder._clean_headings(
        [
            {"page_index": 1, "title": "第一章绪论"},
            {"page_index": 2, "title": "第2节函数"},
            {"page_index": 3, "title": "普通正文标题"},
        ]
    )

    assert [item["structural"] for item in cleaned] == [True, True, False]


def test_heading_normalization_handles_fullwidth_and_symbol_noise() -> None:
    chapter = TreeCatalogBuilder._normalize_heading("Ｃｈａｐｔｅｒ １  绪论")
    cleaned = TreeCatalogBuilder._clean_headings(
        [
            {"page_index": 1, "title": chapter},
            {"page_index": 2, "title": "***"},
            {"page_index": 3, "title": "——"},
            {"page_index": 4, "title": "·"},
        ]
    )

    assert chapter == "Chapter 1 绪论"
    assert [item["title"] for item in cleaned] == ["Chapter 1 绪论"]
    assert cleaned[0]["structural"] is True


def test_pdf_sections_clamp_pages_and_merge_same_start_page(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    headings = [
        {"page_index": 1, "title": "第一章绪论", "heading_level": None},
        {"page_index": 4, "title": "第2节函数", "heading_level": None},
        {"page_index": 4, "title": "第2节重复", "heading_level": None},
        {"page_index": 8, "title": "第3节极限", "heading_level": None},
    ]
    monkeypatch.setattr(
        TreeCatalogBuilder,
        "_cached_headings",
        classmethod(lambda cls, *args: headings),
    )
    sections = TreeCatalogBuilder._pdf_sections(
        {
            "document_key": "book.pdf",
            "source_digest": "digest",
            "min_page": 2,
            "max_page": 10,
        },
        tmp_path,
    )

    assert [(item["title"], item["start_page"], item["end_page"]) for item in sections] == [
        ("第一章绪论", 2, 3),
        ("第2节函数", 4, 7),
        ("第3节极限", 8, 10),
    ]


def test_bad_catalog_cache_is_rebuilt(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    raw = {
        "document_key": "book",
        "source_digest": "digest",
        "file_name": "book.pdf",
        "min_page": 0,
        "max_page": 2,
    }
    monkeypatch.setattr(
        TreeCatalogBuilder,
        "_paths",
        classmethod(lambda cls, resource: (tmp_path, tmp_path, tmp_path)),
    )
    monkeypatch.setattr(
        TreeCatalogBuilder,
        "_chunk_catalog",
        classmethod(lambda cls, database: ([raw], [])),
    )
    monkeypatch.setattr(
        TreeCatalogBuilder,
        "_pdf_sections",
        classmethod(
            lambda cls, document, cache_root: [
                {
                    "title": "rebuilt",
                    "start_page": 0,
                    "end_page": 2,
                    "locator_kind": "page",
                }
            ]
        ),
    )
    (tmp_path / "p1b11d_tree_catalog.json").write_text(
        json.dumps(
            {
                "catalog_version": 2,
                "rule_version": 1,
                "documents": [
                    {
                        "document_key": "book",
                        "source_digest": "digest",
                        "file_name": "book.pdf",
                        "min_page": 0,
                        "max_page": "broken",
                        "sections": [],
                    }
                ],
            }
        ),
        encoding="utf-8",
    )

    documents, _storage_dir, _database = TreeCatalogBuilder.build(object())

    assert documents[0].sections[0].title == "rebuilt"


@pytest.mark.parametrize(
    "sections",
    [
        [],
        "broken",
        [
            {
                "title": "valid",
                "start_page": 0,
                "end_page": 2,
                "locator_kind": "page",
            },
            "broken",
        ],
    ],
)
def test_bad_catalog_sections_are_rebuilt(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    sections: object,
) -> None:
    raw = {
        "document_key": "book",
        "source_digest": "digest",
        "file_name": "book.pdf",
        "min_page": 0,
        "max_page": 2,
    }
    monkeypatch.setattr(
        TreeCatalogBuilder,
        "_paths",
        classmethod(lambda cls, resource: (tmp_path, tmp_path, tmp_path)),
    )
    monkeypatch.setattr(
        TreeCatalogBuilder,
        "_chunk_catalog",
        classmethod(lambda cls, database: ([raw], [])),
    )
    monkeypatch.setattr(
        TreeCatalogBuilder,
        "_pdf_sections",
        classmethod(
            lambda cls, document, cache_root: [
                {
                    "title": "rebuilt",
                    "start_page": 0,
                    "end_page": 2,
                    "locator_kind": "page",
                }
            ]
        ),
    )
    (tmp_path / "p1b11d_tree_catalog.json").write_text(
        json.dumps(
            {
                "catalog_version": 2,
                "rule_version": 1,
                "documents": [
                    {
                        "document_key": "book",
                        "source_digest": "digest",
                        "file_name": "book.pdf",
                        "min_page": 0,
                        "max_page": 2,
                        "sections": sections,
                    }
                ],
            }
        ),
        encoding="utf-8",
    )

    documents, _storage_dir, _database = TreeCatalogBuilder.build(object())

    assert documents[0].sections[0].title == "rebuilt"


def test_tree_catalog_paths_use_linked_kb_resolver(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    base = tmp_path / "knowledge_bases"
    external = tmp_path / "external"
    storage_dir = external / "version-1"
    calls: list[tuple[Path, str]] = []

    def resolve(base_dir, name):
        calls.append((Path(base_dir), name))
        return external

    monkeypatch.setattr(catalog_module, "resolve_kb_dir", resolve)
    monkeypatch.setattr(
        catalog_module,
        "latest_ready_provider_version",
        lambda kb_dir, provider: {"storage_path": str(storage_dir)},
    )
    resource = SimpleNamespace(base_dir=base, name="linked")

    _root, resolved_storage, _cache = TreeCatalogBuilder._paths(resource)

    assert calls == [(base, "linked")]
    assert resolved_storage == storage_dir


def test_web_malformed_url_is_skipped() -> None:
    rows = FallbackWebSearch._rows(
        {
            "search_results": [
                {"title": "bad", "url": "http://[broken", "snippet": "x"},
                {"title": "good", "url": "https://example.edu/a", "snippet": "y"},
            ]
        }
    )

    assert rows == [
        {
            "url": "https://example.edu/a",
            "title": "good",
            "summary": "y",
            "domain": "example.edu",
        }
    ]


def test_web_unknown_exception_is_contained(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    search = FallbackWebSearch(CheapFirstConfig())
    monkeypatch.setattr(
        FallbackWebSearch,
        "_search",
        AsyncMock(side_effect=RuntimeError("secret-detail")),
    )

    result = asyncio.run(
        search.search(
            query="q",
            alternate_query=None,
            intent=None,
            queries=[],
            deadline_at=time.monotonic() + 1,
        )
    )

    assert result.status == "error"
    assert result.reason == "web_search_failed"


def test_web_diagnostics_include_scores_queries_and_truncated_titles(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    config = CheapFirstConfig(
        jev_url="http://127.0.0.1:1/v1/judge",
        jev_api_key_env="CONTRACT_WEB_DIAGNOSTICS_KEY",
    )
    monkeypatch.setenv("CONTRACT_WEB_DIAGNOSTICS_KEY", "synthetic")
    monkeypatch.setattr(
        FallbackWebSearch,
        "_is_set_up",
        staticmethod(lambda: True),
    )
    long_title = "T" * 100
    summary_secret = "summary-must-not-appear"
    monkeypatch.setattr(
        search_module,
        "web_search",
        lambda query, **kwargs: {
            "search_results": [
                {
                    "title": long_title,
                    "url": "https://example.edu/a",
                    "snippet": summary_secret,
                }
            ]
        },
    )
    search = FallbackWebSearch(config)
    monkeypatch.setattr(
        search.judge,
        "judge_web",
        AsyncMock(return_value=([(0.4, 0.9)], 1)),
    )

    result = asyncio.run(
        search.search(
            query="diagnostic query",
            alternate_query=None,
            intent=None,
            queries=[],
            deadline_at=time.monotonic() + 5,
        )
    )

    assert result.status == "rejected"
    assert result.reason == "low_confidence"
    assert result.queries == ["diagnostic query"]
    assert result.candidates == [
        {
            "url": "https://example.edu/a",
            "host": "example.edu",
            "title": "T" * 80,
            "relevance": 0.4,
            "credibility": 0.9,
            "accepted": False,
        }
    ]
    assert summary_secret not in json.dumps(result.candidates)


def test_web_search_timeout_stops_without_second_call(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    config = CheapFirstConfig(
        jev_url="http://127.0.0.1:1/v1/judge",
        jev_api_key_env="CONTRACT_WEB_JEV_KEY",
    )
    monkeypatch.setenv("CONTRACT_WEB_JEV_KEY", "synthetic")
    monkeypatch.setattr(
        FallbackWebSearch,
        "_is_set_up",
        staticmethod(lambda: True),
    )
    calls: list[str] = []

    def slow_search(query, **kwargs):
        del kwargs
        calls.append(query)
        time.sleep(0.2)
        return {"search_results": []}

    monkeypatch.setattr(search_module, "web_search", slow_search)
    result = asyncio.run(
        FallbackWebSearch(config).search(
            query="first",
            alternate_query="second",
            intent=None,
            queries=[],
            deadline_at=time.monotonic() + 0.05,
        )
    )

    assert result.status == "error"
    assert result.reason == "deadline"
    assert result.search_calls == 1
    assert calls == ["first"]


def test_web_judge_timeout_uses_deadline(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    config = CheapFirstConfig(
        jev_url="http://127.0.0.1:1/v1/judge",
        jev_api_key_env="CONTRACT_WEB_JEV_KEY",
    )
    monkeypatch.setenv("CONTRACT_WEB_JEV_KEY", "synthetic")
    monkeypatch.setattr(
        FallbackWebSearch,
        "_is_set_up",
        staticmethod(lambda: True),
    )
    monkeypatch.setattr(
        search_module,
        "web_search",
        lambda query, **kwargs: {
            "search_results": [
                {
                    "title": query,
                    "url": "https://example.edu/a",
                    "snippet": "summary",
                }
            ]
        },
    )

    async def slow_judge(*args, **kwargs):
        del args, kwargs
        await asyncio.sleep(0.2)
        return [(1.0, 1.0)], 1

    search = FallbackWebSearch(config)
    monkeypatch.setattr(search.judge, "judge_web", slow_judge)
    result = asyncio.run(
        search.search(
            query="q",
            alternate_query=None,
            intent=None,
            queries=[],
            deadline_at=time.monotonic() + 0.05,
        )
    )

    assert result.status == "error"
    assert result.reason == "deadline"


class _StaticSearcher:
    def __init__(self, result: dict[str, object]) -> None:
        self.result = result
        self.calls: list[str] = []

    async def search(self, *, kb_name, query, top_k, intent):
        del query, top_k, intent
        self.calls.append(kb_name)
        return self.result


def _qgate_result(
    status: str,
    *,
    sources: int,
    error_type: str | None = None,
    needs_reindex: bool = False,
) -> dict[str, object]:
    rows = [
        {
            "chunk_id": f"c{index}",
            "score": 0.8 if status == "passed" else 0.2,
            "document_key": "book",
            "title": "book",
            "page_index": 1,
            "page": 2,
            "text": "evidence",
            "source_type": "textbook",
            "origin": "kb",
        }
        for index in range(sources)
    ]
    if error_type is not None:
        return {
            "error_type": error_type,
            "needs_reindex": needs_reindex,
            "sources": [],
            "retrieval": {},
        }
    return {
        "provider": "cheap_first",
        "sources": rows,
        "retrieval": {
            "qgate": {"status": status},
            "warnings": [],
            "judge_requests": 0,
        },
    }


def _service_and_request(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    searcher: _StaticSearcher,
    *,
    explicit_kb_names: list[str] | None = None,
    write_purpose: bool = True,
) -> tuple[TmRetrievalService, RetrievalSearchV5Request]:
    name = "book"
    if write_purpose:
        _write_config(tmp_path, {name: {"purpose": "textbook", "rag_provider": "cheap_first"}})
    else:
        _write_config(tmp_path, {name: {}})
    resource = _resource(tmp_path, name)
    monkeypatch.setattr(
        retrieval_service_module,
        "resolve_for_rag",
        lambda kb_ref: resource if kb_ref == name else None,
    )
    secret = "synthetic-contract-secret-0123456789"
    clock = time.time
    grant = RetrievalGrantSigner(secret, clock=clock).issue(
        "test-admin",
        "",
        [name],
        "turn-contract",
        300,
    )
    request = RetrievalSearchV5Request(
        schema_version="dt.retrieval_search.v5",
        material_kind="reference",
        grant=grant,
        user_id="test-admin",
        workspace="",
        turn_id="turn-contract",
        kb_names=list(explicit_kb_names or []),
        query="derivative",
        intent=None,
    )
    service = TmRetrievalService(
        RetrievalGrantVerifier(secret, clock=clock),
        searcher,
        clock=clock,
    )
    return service, request


def test_explicit_untagged_kb_is_ignored_and_uses_web(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    searcher = _StaticSearcher(_qgate_result("passed", sources=1))
    service, request = _service_and_request(
        monkeypatch,
        tmp_path,
        searcher,
        explicit_kb_names=["book"],
        write_purpose=False,
    )

    async def web_accepted(*args, **kwargs):
        del args, kwargs
        return WebResult(
            status="accepted",
            reason="qualified",
            sources=[
                {
                    "chunk_id": "web-1",
                    "title": "web",
                    "url": "https://example.edu/a",
                    "text": "web evidence",
                    "source_type": "web",
                    "origin": "web",
                    "relevance": 0.85,
                }
            ],
            search_calls=1,
        )

    monkeypatch.setattr(FallbackWebSearch, "search", web_accepted)
    result = asyncio.run(service.handle(request)).model_dump(mode="json", exclude_unset=True)

    assert searcher.calls == []
    assert result["outcome"] == "results"
    assert "Routing diagnostic: untagged_kb_ignored." in result["notes"]
    assert result["sources"][0]["source_identity"] == "web"


def test_grant_textbook_routes_when_request_mentions_only_untagged_kb(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    _write_config(
        tmp_path,
        {
            "route_textbook": {"purpose": "textbook", "rag_provider": "cheap_first"},
            "explicit_untagged": {},
        },
    )
    resources = {
        name: _resource(tmp_path, name) for name in ("route_textbook", "explicit_untagged")
    }
    monkeypatch.setattr(
        retrieval_service_module,
        "resolve_for_rag",
        resources.get,
    )
    searcher = _StaticSearcher(_qgate_result("passed", sources=1))
    secret = "synthetic-grant-routing-secret"
    clock = time.time
    grant = RetrievalGrantSigner(secret, clock=clock).issue(
        "test-admin",
        "",
        ["route_textbook", "explicit_untagged"],
        "turn-grant-routing",
        300,
    )
    service = TmRetrievalService(
        RetrievalGrantVerifier(secret, clock=clock),
        searcher,
        clock=clock,
    )
    request = RetrievalSearchV5Request(
        schema_version="dt.retrieval_search.v5",
        material_kind="reference",
        grant=grant,
        user_id="test-admin",
        workspace="",
        turn_id="turn-grant-routing",
        kb_names=["explicit_untagged"],
        query="derivative",
        intent=None,
    )

    result = asyncio.run(service.handle(request)).model_dump(mode="json", exclude_unset=True)

    assert {row["library_ref"] for row in result["sources"]} == {"route_textbook"}
    assert result["outcome"] == "results"
    assert searcher.calls == ["route_textbook"]
    assert "Routing diagnostic: untagged_kb_ignored." in result["notes"]


def test_inaccessible_explicit_kb_does_not_use_textbook_from_grant(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    _write_config(
        tmp_path,
        {
            "route_textbook": {"purpose": "textbook", "rag_provider": "cheap_first"},
            "inaccessible": {},
        },
    )
    textbook = _resource(tmp_path, "route_textbook")

    def resolve(name):
        if name == "route_textbook":
            return textbook
        if name == "inaccessible":
            raise AccessError(403, "denied")
        return None

    monkeypatch.setattr(
        retrieval_service_module,
        "resolve_for_rag",
        resolve,
    )
    searcher = _StaticSearcher(_qgate_result("passed", sources=1))
    secret = "synthetic-explicit-access-secret"
    clock = time.time
    grant = RetrievalGrantSigner(secret, clock=clock).issue(
        "test-admin",
        "",
        ["route_textbook", "inaccessible"],
        "turn-explicit-access",
        300,
    )
    service = TmRetrievalService(
        RetrievalGrantVerifier(secret, clock=clock),
        searcher,
        clock=clock,
    )
    request = RetrievalSearchV5Request(
        schema_version="dt.retrieval_search.v5",
        material_kind="reference",
        grant=grant,
        user_id="test-admin",
        workspace="",
        turn_id="turn-explicit-access",
        kb_names=["inaccessible"],
        query="derivative",
        intent=None,
    )
    web_calls: list[object] = []

    async def forbidden_web(*args, **kwargs):
        del args, kwargs
        web_calls.append(object())
        return WebResult(status="accepted", reason="qualified")

    monkeypatch.setattr(FallbackWebSearch, "search", forbidden_web)
    with pytest.raises(RetrievalHttpError) as caught:
        asyncio.run(service.handle(request))

    assert caught.value.status == 403
    assert caught.value.code == "kb_forbidden"
    assert searcher.calls == []
    assert web_calls == []


@pytest.mark.parametrize("purpose", ["Textbook", "textbook ", " textbook"])
def test_explicit_invalid_purpose_is_ignored_and_uses_web(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    purpose: str,
) -> None:
    searcher = _StaticSearcher(_qgate_result("passed", sources=1))
    service, request = _service_and_request(
        monkeypatch,
        tmp_path,
        searcher,
        explicit_kb_names=["book"],
        write_purpose=False,
    )
    _write_config(tmp_path, {"book": {"purpose": purpose}})

    async def web_accepted(*args, **kwargs):
        del args, kwargs
        return WebResult(
            status="accepted",
            reason="qualified",
            sources=[
                {
                    "chunk_id": "web-1",
                    "title": "web",
                    "url": "https://example.edu/a",
                    "text": "web evidence",
                    "source_type": "web",
                    "origin": "web",
                    "relevance": 0.85,
                }
            ],
            search_calls=1,
        )

    monkeypatch.setattr(FallbackWebSearch, "search", web_accepted)
    result = asyncio.run(service.handle(request)).model_dump(mode="json", exclude_unset=True)

    assert searcher.calls == []
    assert result["outcome"] == "results"
    assert "Routing diagnostic: invalid_kb_purpose." in result["notes"]
    assert "Routing diagnostic: untagged_kb_ignored." in result["notes"]


def test_explicit_textbook_kb_runs_normal_retrieval(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    searcher = _StaticSearcher(_qgate_result("passed", sources=1))
    service, request = _service_and_request(
        monkeypatch,
        tmp_path,
        searcher,
        explicit_kb_names=["book"],
    )

    async def forbidden(*args, **kwargs):
        del args, kwargs
        raise AssertionError("fallback must not run")

    monkeypatch.setattr(FallbackWebSearch, "search", forbidden)
    result = asyncio.run(service.handle(request)).model_dump(mode="json", exclude_unset=True)

    assert searcher.calls == ["book"]
    assert result["outcome"] == "results"
    assert result["sources"][0]["source_identity"] == "public_reference"


@pytest.mark.parametrize("failure", ["access_error", "none"])
def test_explicit_kb_access_loss_is_forbidden_before_web(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    failure: str,
) -> None:
    searcher = _StaticSearcher(_qgate_result("passed", sources=1))
    service, request = _service_and_request(
        monkeypatch,
        tmp_path,
        searcher,
        explicit_kb_names=["book"],
    )
    if failure == "access_error":

        def denied(kb_ref):
            del kb_ref
            raise AccessError(403, "denied")

        monkeypatch.setattr(
            retrieval_service_module,
            "resolve_for_rag",
            denied,
        )
    else:
        monkeypatch.setattr(
            retrieval_service_module,
            "resolve_for_rag",
            lambda kb_ref: None,
        )
    web_calls: list[object] = []

    async def forbidden_web(*args, **kwargs):
        del args, kwargs
        web_calls.append(object())
        return WebResult(status="accepted", reason="qualified")

    monkeypatch.setattr(FallbackWebSearch, "search", forbidden_web)
    with pytest.raises(RetrievalHttpError) as caught:
        asyncio.run(service.handle(request))

    assert caught.value.status == 403
    assert caught.value.code == "kb_forbidden"
    assert web_calls == []
    assert searcher.calls == []


def test_primary_search_respects_total_deadline(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    class SlowSearcher(_StaticSearcher):
        async def search(self, *, kb_name, query, top_k, intent):
            del kb_name, query, top_k, intent
            await asyncio.sleep(0.2)
            return self.result

    searcher = SlowSearcher(_qgate_result("passed", sources=1))
    service, request = _service_and_request(monkeypatch, tmp_path, searcher)
    monkeypatch.setenv(TmRetrievalService._DEADLINE_ENV, "0.05")
    web_calls: list[object] = []

    async def forbidden_web(*args, **kwargs):
        del args, kwargs
        web_calls.append(object())
        return WebResult(status="accepted", reason="qualified")

    monkeypatch.setattr(FallbackWebSearch, "search", forbidden_web)
    result = asyncio.run(service.handle(request)).model_dump(mode="json", exclude_unset=True)

    assert (result["outcome"], result["reason_code"]) == ("unavailable", "search_timeout")
    assert result["sources"] == []
    assert web_calls == []


def test_qgate_passed_makes_zero_web_calls(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    searcher = _StaticSearcher(_qgate_result("passed", sources=1))
    service, request = _service_and_request(monkeypatch, tmp_path, searcher)
    web_calls: list[object] = []

    async def forbidden_web(*args, **kwargs):
        del args, kwargs
        web_calls.append(object())
        return WebResult(status="accepted", reason="qualified")

    monkeypatch.setattr(FallbackWebSearch, "search", forbidden_web)

    result = asyncio.run(service.handle(request)).model_dump(mode="json", exclude_unset=True)

    assert result["outcome"] == "results"
    assert web_calls == []


def test_empty_sources_trigger_web(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    searcher = _StaticSearcher(_qgate_result("passed", sources=0))
    service, request = _service_and_request(monkeypatch, tmp_path, searcher)

    async def web_accepted(*args, **kwargs):
        return WebResult(
            status="accepted",
            reason="qualified",
            sources=[
                {
                    "chunk_id": "web-1",
                    "title": "result",
                    "text": "web evidence",
                    "url": "https://example.edu/a",
                    "source_type": "web",
                    "origin": "web",
                    "relevance": 0.85,
                }
            ],
        )

    monkeypatch.setattr(FallbackWebSearch, "search", web_accepted)
    result = asyncio.run(service.handle(request)).model_dump(mode="json", exclude_unset=True)

    assert result["outcome"] == "results"
    assert result["sources"][0]["source_identity"] == "web"


def test_qgate_unavailable_attempts_web_and_retains_candidates(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    searcher = _StaticSearcher(_qgate_result("unavailable", sources=1))
    service, request = _service_and_request(monkeypatch, tmp_path, searcher)

    calls = []

    async def rejected(*args, **kwargs):
        del args, kwargs
        calls.append(1)
        return WebResult(status="rejected", reason="no_results")

    monkeypatch.setattr(FallbackWebSearch, "search", rejected)
    result = asyncio.run(service.handle(request)).model_dump(mode="json", exclude_unset=True)

    assert calls == [1]
    assert result["reason_code"] == "match_unmeasured"


def test_needs_reindex_never_calls_web(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    searcher = _StaticSearcher(
        _qgate_result(
            "unavailable",
            sources=0,
            error_type="fts_schema_mismatch",
            needs_reindex=True,
        )
    )
    service, request = _service_and_request(monkeypatch, tmp_path, searcher)

    async def web_accepted(*args, **kwargs):
        pytest.fail("unavailable must not call web")
        del args, kwargs
        return WebResult(
            status="accepted",
            reason="qualified",
            sources=[
                {
                    "chunk_id": "web-1",
                    "title": "web",
                    "url": "https://example.edu/a",
                    "text": "web",
                    "source_type": "web",
                    "origin": "web",
                    "relevance": 0.85,
                }
            ],
            search_calls=1,
        )

    monkeypatch.setattr(FallbackWebSearch, "search", web_accepted)
    result = asyncio.run(service.handle(request)).model_dump(mode="json", exclude_unset=True)

    assert (result["outcome"], result["reason_code"]) == ("unavailable", "index_unavailable")


def test_failed_qgate_goes_to_web_and_web_failure_degrades_to_kb(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    searcher = _StaticSearcher(_qgate_result("failed", sources=1))
    service, request = _service_and_request(monkeypatch, tmp_path, searcher)
    calls: list[str] = []

    async def web_failed(*args, **kwargs):
        del args, kwargs
        calls.append("web")
        return WebResult(status="error", reason="web_search_failed", search_calls=1)

    monkeypatch.setattr(FallbackWebSearch, "search", web_failed)
    result = asyncio.run(service.handle(request)).model_dump(mode="json", exclude_unset=True)

    assert calls == ["web"]
    # The completed KB decision and candidates survive a failed supplement.
    assert result["outcome"] == "weak"
    assert result["reason_code"] == "low_match"
    assert result["sources"]
    assert any("web_search_failed" in note for note in result["notes"])


class _WebRetryHarness:
    """Stub web_search and JEV for the second-query behaviour."""

    def __init__(
        self,
        monkeypatch: pytest.MonkeyPatch,
        responses: list[dict[str, object]],
        *,
        good_urls: set[str],
    ) -> None:
        config = CheapFirstConfig(
            jev_url="http://127.0.0.1:1/v1/judge",
            jev_api_key_env="CONTRACT_WEB_RETRY_KEY",
        )
        monkeypatch.setenv("CONTRACT_WEB_RETRY_KEY", "synthetic")
        monkeypatch.setattr(
            FallbackWebSearch,
            "_is_set_up",
            staticmethod(lambda: True),
        )
        self.queries: list[str] = []
        self.judged_urls: list[str] = []
        pending = list(responses)

        def fake_search(query, **kwargs):
            del kwargs
            self.queries.append(query)
            return pending.pop(0) if pending else {"search_results": []}

        async def fake_judge(*, query, intent, items, timeout_seconds):
            del query, intent, timeout_seconds
            self.judged_urls.extend(item["url"] for item in items)
            return [(0.9, 0.9) if item["url"] in good_urls else (0.1, 0.1) for item in items], 1

        monkeypatch.setattr(search_module, "web_search", fake_search)
        self.search = FallbackWebSearch(config)
        monkeypatch.setattr(self.search.judge, "judge_web", fake_judge)

    @staticmethod
    def row(url: str) -> dict[str, str]:
        return {"title": f"t {url}", "url": url, "snippet": "s"}

    def run(
        self,
        *,
        remaining: float = 10.0,
        variants: list[str] | None = None,
        alternate: str | None = None,
        held: tuple[str, ...] = (),
    ):
        return asyncio.run(
            self.search.search(
                query="please tell me about the thing",
                alternate_query=alternate,
                intent=None,
                queries=variants
                if variants is not None
                else ["please tell me about the thing", "thing"],
                deadline_at=time.monotonic() + remaining,
                exclude_chunk_ids=held,
            )
        )


def test_a_held_web_page_is_dropped_before_it_is_judged(monkeypatch: pytest.MonkeyPatch) -> None:
    """A page keeps its id across searches, whatever its rank and snippet."""
    row = _WebRetryHarness.row
    good = {f"https://good.example/{name}" for name in "abc"}

    def pages(*names: str, **changes: str):
        return {
            "search_results": [
                {**row(f"https://good.example/{n}"), "snippet": n} | changes for n in names
            ]
        }

    first = _WebRetryHarness(monkeypatch, [pages("a", "b")], good_urls=good).run()
    held = tuple(source["chunk_id"] for source in first.sources)
    assert len(set(held)) == 2 and first.held == 0

    mirror = {**row("https://mirror.example/x"), "snippet": " A "}
    changed = {**row("https://good.example/b/#part"), "snippet": "another snippet"}
    again = _WebRetryHarness(
        monkeypatch,
        [{"search_results": [mirror, changed, *pages("a", "c")["search_results"]]}],
        good_urls=good,
    )
    result = again.run(held=held)
    assert [source["url"] for source in result.sources] == ["https://good.example/c"]
    assert again.judged_urls == ["https://good.example/c"]
    assert result.held == 3

    spent = _WebRetryHarness(monkeypatch, [pages("a", "b"), pages("b")], good_urls=good)
    result = spent.run(held=held)
    assert (result.status, result.reason, result.held) == ("rejected", "no_results", 2)
    assert spent.judged_urls == [] and len(spent.queries) == 2


@pytest.mark.parametrize(
    "first,second,same",
    [
        ("http://a.example/x", "https://a.example/x/", True),
        ("https://a.example/x", "https://a.example/x#part", True),
        ("http://a.example:80/x", "https://A.example:443/x", True),
        ("https://a.example/x?id=1", "https://a.example/x?id=2", False),
        ("https://a.example/X", "https://a.example/x", False),
        ("http://a.example:8080/x", "http://a.example:9090/x", False),
        ("https://a.example/#/lesson/1", "https://a.example/#/lesson/2", False),
        ("https://a.example/#!lesson1", "https://a.example/#!lesson2", False),
    ],
)
def test_one_web_page_is_judged_once(monkeypatch, first: str, second: str, same: bool) -> None:
    """The same page under two spellings, in one search and in the next one."""

    def page(url: str, snippet: str):
        return {**_WebRetryHarness.row(url), "snippet": snippet}

    both = [page(first, "one"), page(second, "two")]
    harness = _WebRetryHarness(monkeypatch, [{"search_results": both}], good_urls={first, second})
    found = harness.run()
    assert harness.judged_urls == ([first] if same else [first, second])
    held = tuple(row["chunk_id"] for row in found.sources if row["url"] == first)
    later = _WebRetryHarness(monkeypatch, [{"search_results": both[1:]}], good_urls={second})
    assert later.run(held=held).held == int(same)


def test_pages_without_a_summary_are_not_compared_by_title(monkeypatch) -> None:
    def page(url: str):
        return {"title": "PDF", "url": url, "snippet": ""}

    urls = ["https://a.example/1", "https://b.example/2"]
    first = _WebRetryHarness(
        monkeypatch, [{"search_results": [page(urls[0])]}], good_urls=set(urls)
    ).run()
    held = (first.sources[0]["chunk_id"],)
    again = _WebRetryHarness(
        monkeypatch, [{"search_results": [page(url) for url in urls]}], good_urls=set(urls)
    ).run(held=held)
    assert [row["url"] for row in again.sources] == urls[1:]
    assert again.held == 1


def test_web_second_query_recovers_from_junk_first_results(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    harness = _WebRetryHarness(
        monkeypatch,
        [
            {"search_results": [_WebRetryHarness.row("https://junk.example/a")]},
            {"search_results": [_WebRetryHarness.row("https://good.example/b")]},
        ],
        good_urls={"https://good.example/b"},
    )
    result = harness.run()

    assert result.status == "accepted"
    assert result.search_calls == 2
    assert harness.queries == ["please tell me about the thing", "thing"]
    assert [row["url"] for row in result.sources] == ["https://good.example/b"]


def test_web_second_query_both_junk_is_rejected_after_two_calls(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    harness = _WebRetryHarness(
        monkeypatch,
        [
            {"search_results": [_WebRetryHarness.row("https://junk.example/a")]},
            {"search_results": [_WebRetryHarness.row("https://junk.example/b")]},
        ],
        good_urls=set(),
    )
    result = harness.run()

    assert (result.status, result.reason) == ("rejected", "low_confidence")
    assert result.search_calls == 2


def test_web_accepted_first_query_makes_one_call(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    harness = _WebRetryHarness(
        monkeypatch,
        [{"search_results": [_WebRetryHarness.row("https://good.example/a")]}],
        good_urls={"https://good.example/a"},
    )
    result = harness.run()

    assert result.status == "accepted"
    assert result.search_calls == 1
    assert len(harness.queries) == 1


def test_web_second_query_skipped_when_deadline_nearly_exhausted(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    harness = _WebRetryHarness(
        monkeypatch,
        [{"search_results": [_WebRetryHarness.row("https://junk.example/a")]}],
        good_urls=set(),
    )
    result = harness.run(remaining=FallbackWebSearch.RETRY_MIN_REMAINING_SECONDS / 2)

    assert result.status == "rejected"
    assert result.search_calls == 1


def test_web_second_query_dedupes_and_judges_each_url_once(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    harness = _WebRetryHarness(
        monkeypatch,
        [
            {"search_results": [_WebRetryHarness.row("https://junk.example/a")]},
            {
                "search_results": [
                    _WebRetryHarness.row("https://junk.example/a"),
                    _WebRetryHarness.row("https://good.example/b"),
                ]
            },
        ],
        good_urls={"https://good.example/b"},
    )
    result = harness.run()

    assert result.status == "accepted"
    assert harness.judged_urls == ["https://junk.example/a", "https://good.example/b"]
    assert [row["url"] for row in result.candidates] == harness.judged_urls


def test_web_without_another_query_is_searched_once(monkeypatch: pytest.MonkeyPatch) -> None:
    quiet = _WebRetryHarness(monkeypatch, [{"search_results": []}], good_urls=set())
    result = quiet.run(variants=[])
    assert (result.status, result.reason, result.search_calls) == ("rejected", "no_results", 1)


def test_evidence_uses_the_default_chain_and_keeps_time_for_the_judge(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    harness = _WebRetryHarness(monkeypatch, [], good_urls={"https://good.example/a"})
    seen: dict[str, object] = {}
    excerpt = {**_WebRetryHarness.row("https://good.example/a"), "content": "Page passage"}

    def fake_search(query, **kwargs):
        seen.update(kwargs)
        return {"search_results": [excerpt, _WebRetryHarness.row("https://junk.example/b")]}

    monkeypatch.setattr(search_module, "web_search", fake_search)
    result = harness.run(remaining=10.0)

    assert (seen["provider"], seen["allow_fallback"]) == ("auto", False)
    assert 6.0 < seen["time_limit"] <= 7.0
    [source] = result.sources
    assert source["text"] == "Page passage"


def test_a_chain_without_an_answer_is_a_failure_not_an_empty_web(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    harness = _WebRetryHarness(monkeypatch, [], good_urls=set())

    def refused(query, **kwargs):
        raise RuntimeError("web search failed: exa: paused; tavily: monthly quota used")

    monkeypatch.setattr(search_module, "web_search", refused)
    result = harness.run()
    assert (result.status, result.reason) == ("error", "web_search_failed")


def test_web_retry_is_not_starved_by_a_full_first_round(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    junk = [_WebRetryHarness.row(f"https://junk.example/{n}") for n in range(10)]
    harness = _WebRetryHarness(
        monkeypatch,
        [
            {"search_results": junk},
            {"search_results": [_WebRetryHarness.row("https://good.example/b")]},
        ],
        good_urls={"https://good.example/b"},
    )
    result = harness.run()

    assert result.status == "accepted"
    assert result.search_calls == 2
    assert [row["url"] for row in result.sources] == ["https://good.example/b"]


def test_web_full_first_round_skips_cross_language_alternate(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    full = [_WebRetryHarness.row(f"https://good.example/{n}") for n in range(10)]
    harness = _WebRetryHarness(
        monkeypatch,
        [{"search_results": full}],
        good_urls={row["url"] for row in full},
    )
    result = harness.run(alternate="alt")

    assert result.status == "accepted"
    assert result.search_calls == 1
    assert harness.queries == ["please tell me about the thing"]


def test_web_failed_retry_keeps_first_round_verdict(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    harness = _WebRetryHarness(
        monkeypatch,
        [{"search_results": [_WebRetryHarness.row("https://junk.example/a")]}],
        good_urls=set(),
    )
    calls = {"n": 0}

    def flaky(query, **kwargs):
        del kwargs
        calls["n"] += 1
        if calls["n"] == 1:
            return {"search_results": [_WebRetryHarness.row("https://junk.example/a")]}
        raise RuntimeError("boom")

    monkeypatch.setattr(search_module, "web_search", flaky)
    result = harness.run()
    assert (result.status, result.reason, result.search_calls) == (
        "rejected",
        "low_confidence",
        2,
    )

    judge_calls = {"n": 0}

    async def judge(*, query, intent, items, timeout_seconds):
        del query, intent, timeout_seconds
        judge_calls["n"] += 1
        if judge_calls["n"] == 2:
            raise JudgeUnavailable("down", requests_used=1)
        return [(0.1, 0.1) for _ in items], 1

    seq = iter(
        [
            {"search_results": [_WebRetryHarness.row("https://junk.example/a")]},
            {"search_results": [_WebRetryHarness.row("https://junk.example/b")]},
        ]
    )
    monkeypatch.setattr(search_module, "web_search", lambda query, **kw: next(seq))
    monkeypatch.setattr(harness.search.judge, "judge_web", judge)
    result = harness.run()
    assert (result.status, result.reason) == ("rejected", "low_confidence")
    assert result.jev_requests == 2
    assert [row["url"] for row in result.candidates] == ["https://junk.example/a"]


def test_web_retry_judge_timeout_counts_both_requests(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(FallbackWebSearch, "RETRY_MIN_REMAINING_SECONDS", 0.05)
    harness = _WebRetryHarness(
        monkeypatch,
        [
            {"search_results": [_WebRetryHarness.row("https://junk.example/a")]},
            {"search_results": [_WebRetryHarness.row("https://junk.example/b")]},
        ],
        good_urls=set(),
    )
    calls = {"n": 0}

    async def judge(*, query, intent, items, timeout_seconds):
        del query, intent, timeout_seconds
        calls["n"] += 1
        harness.search.judge.requests_issued = 1
        if calls["n"] == 2:
            await asyncio.sleep(5)
        return [(0.1, 0.1) for _ in items], 1

    monkeypatch.setattr(harness.search.judge, "judge_web", judge)
    result = harness.run(remaining=0.4)

    assert result.status == "rejected"
    assert result.jev_requests == 2
