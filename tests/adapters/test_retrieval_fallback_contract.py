"""Focused offline contracts for retrieval fallback routing."""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

import asyncio
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import re
import threading
from types import SimpleNamespace

import httpx
import pytest
import requests

from deeptutor.adapters.tm_service import retrieval_search_v5_runtime
from deeptutor.adapters.tm_service.retrieval_grant import (
    RetrievalGrantSigner,
    RetrievalGrantVerifier,
)
from deeptutor.adapters.tm_service.retrieval_purpose import KbPurposeResolver
from deeptutor.adapters.tm_service.retrieval_search_v5_contract import RetrievalSearchV5Request
from deeptutor.adapters.tm_service.retrieval_service import (
    LibrarySearchKbSearcher,
    RetrievalHttpError,
    TmRetrievalService,
)
from deeptutor.multi_user.models import KnowledgeResource
from deeptutor.services.rag.pipelines.library_search import web_fallback
from deeptutor.services.rag.pipelines.library_search.book_catalog import (
    TreeCatalogBuilder,
)
from deeptutor.services.rag.pipelines.library_search.config import LibrarySearchConfig
from deeptutor.services.rag.pipelines.library_search.judge import (
    JevJudge,
)
from deeptutor.services.rag.pipelines.library_search.web_fallback import (
    FallbackJevClient,
    FallbackWebSearch,
    web_chunk_id,
)
from deeptutor.services.search import quota
from deeptutor.services.search.providers import auto as chain_module
from tests._support.timing import HANG_GUARD_S
from tests.adapters.retrieval_fallback_support import (
    catalog_fixture as _catalog_fixture,
)
from tests.adapters.retrieval_fallback_support import (
    seed_library_text,
)
from tests.adapters.retrieval_fallback_support import (
    write_headings as _write_headings,
)
from tests.rag_fixtures import seed_ready_library_search_version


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
    from deeptutor.access.knowledge import current_kb_base_dir

    base = current_kb_base_dir()
    base.mkdir(parents=True, exist_ok=True)
    (base / "kb_config.json").write_text(json.dumps({"knowledge_bases": entries}), encoding="utf-8")
    for name in entries:
        seed_ready_library_search_version(base / name)


@pytest.fixture(autouse=True)
def _fresh_search_chain_state(monkeypatch: pytest.MonkeyPatch) -> None:
    previous = quota.PAUSES
    quota.PAUSES = quota.Pauses()
    fake_time = SimpleNamespace(monotonic=lambda: 1000.0)
    monkeypatch.setattr(web_fallback, "time", fake_time)
    monkeypatch.setattr(retrieval_search_v5_runtime, "time", fake_time)
    yield
    quota.PAUSES = previous


class _AsyncioWithSelectedImmediateWaitFor:
    """Run selected async deadlines at once while retaining the real asyncio API."""

    def __init__(self, immediate_calls: set[int], started: threading.Event | None = None) -> None:
        self._immediate_calls = immediate_calls
        self._calls = 0
        self._started = started

    def __getattr__(self, name: str):
        return getattr(asyncio, name)

    async def wait_for(self, awaitable, timeout):
        self._calls += 1
        if self._calls not in self._immediate_calls:
            return await asyncio.wait_for(awaitable, timeout)
        task = asyncio.ensure_future(awaitable)
        if self._started is not None:
            assert await asyncio.to_thread(self._started.wait, HANG_GUARD_S)
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        raise TimeoutError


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
    config = LibrarySearchConfig(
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
            "first": {"purpose": "textbook", "rag_provider": "library_search"},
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


def test_pdf_sections_clamp_pages_and_merge_same_start_page(tmp_path: Path) -> None:
    headings = [(1, "第一章绪论"), (4, "第2节函数"), (4, "第2节重复"), (8, "第3节极限")]
    _write_headings(tmp_path, headings)
    sections = TreeCatalogBuilder._pdf_sections(
        {"document_key": "book.pdf", "source_digest": "digest", "min_page": 2, "max_page": 10},
        tmp_path,
    )
    assert [(item["title"], item["start_page"], item["end_page"]) for item in sections] == [
        ("第一章绪论", 2, 3),
        ("第2节函数", 4, 7),
        ("第3节极限", 8, 10),
    ]


def test_bad_catalog_cache_is_rebuilt(tmp_path: Path) -> None:
    resource, cache, payload = _catalog_fixture(tmp_path)
    payload["documents"][0]["max_page"] = "broken"
    cache.write_text(json.dumps(payload), encoding="utf-8")
    documents, storage_dir, database = TreeCatalogBuilder.build(resource)
    assert documents[0].sections[0].title == "1.1 Rebuilt from synthetic text"
    assert (storage_dir, database) == (cache.parent, cache.parent / "fulltext_index.sqlite3")


@pytest.mark.parametrize(
    "sections",
    [
        [],
        "broken",
        [{"title": "valid", "start_page": 0, "end_page": 2, "locator_kind": "page"}, "broken"],
    ],
)
def test_bad_catalog_sections_are_rebuilt(tmp_path: Path, sections: object) -> None:
    resource, cache, payload = _catalog_fixture(tmp_path)
    payload["documents"][0]["sections"] = sections
    cache.write_text(json.dumps(payload), encoding="utf-8")
    documents, _storage_dir, _database = TreeCatalogBuilder.build(resource)
    assert documents[0].sections[0].title == "1.1 Rebuilt from synthetic text"


def test_tree_catalog_paths_use_linked_kb_resolver(tmp_path: Path) -> None:
    base = tmp_path / "knowledge_bases"
    base.mkdir()
    external = tmp_path / "external"
    storage_dir = seed_ready_library_search_version(external)
    _write_config(base, {"linked": {"external_path": str(external), "type": "linked"}})
    resource = _resource(base, "linked")
    root, resolved_storage, cache = TreeCatalogBuilder._paths(resource)
    assert root == base
    assert resolved_storage == storage_dir
    assert cache == tmp_path / "parse_cache"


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


@pytest.mark.parametrize("remaining", [-0.001, 0.0, 1.0])
def test_web_deadline_boundary(monkeypatch: pytest.MonkeyPatch, remaining: float) -> None:
    harness = _WebRetryHarness(monkeypatch, [], good_urls=set())
    monkeypatch.setattr(
        "deeptutor.services.search.web_search", lambda *_args, **_kwargs: {"search_results": []}
    )
    result = harness.run(remaining=remaining, variants=[])
    if remaining <= 0:
        assert (result.status, result.reason, result.search_calls) == ("error", "deadline", 0)
        assert harness.queries == []
    else:
        assert (result.status, result.reason, result.search_calls) == ("rejected", "no_results", 1)


def test_web_unknown_exception_is_contained(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    harness = _WebRetryHarness(
        monkeypatch,
        [],
        good_urls=set(),
        search_error_after=1,
    )

    result = asyncio.run(
        harness.search.search(
            query="q",
            alternate_query=None,
            intent=None,
            queries=[],
            deadline_at=web_fallback.time.monotonic() + 1,
        )
    )

    assert result.status == "error"
    assert result.reason == "web_search_failed"


def test_web_diagnostics_include_scores_queries_and_truncated_titles(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    long_title = "T" * 100
    summary_secret = "summary-must-not-appear"
    harness = _WebRetryHarness(
        monkeypatch,
        [
            {
                "search_results": [
                    {
                        "title": long_title,
                        "url": "https://example.edu/a",
                        "snippet": summary_secret,
                    }
                ]
            }
        ],
        good_urls=set(),
        fixed_scores=(0.4, 0.9),
    )

    result = asyncio.run(
        harness.search.search(
            query="diagnostic query",
            alternate_query=None,
            intent=None,
            queries=[],
            deadline_at=web_fallback.time.monotonic() + 5,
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


def test_web_search_provider_timeout_stops_without_second_call(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    harness = _WebRetryHarness(monkeypatch, [], good_urls=set(), search_timeout=True)
    monkeypatch.delenv("TAVILY_API_KEY")
    result = asyncio.run(
        harness.search.search(
            query="first",
            alternate_query="second",
            intent=None,
            queries=[],
            deadline_at=web_fallback.time.monotonic() + 2,
        )
    )

    assert result.status == "error"
    assert result.reason == "web_search_failed"
    assert result.search_calls == 1
    assert harness.queries == ["first"]


def test_web_search_that_cannot_start_in_time_stops_without_second_call(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    harness = _WebRetryHarness(monkeypatch, [], good_urls=set())
    monkeypatch.setattr(
        web_fallback,
        "asyncio",
        _AsyncioWithSelectedImmediateWaitFor({1}),
    )
    released = threading.Event()

    async def search_while_every_thread_is_busy():
        loop = asyncio.get_running_loop()
        loop.set_default_executor(ThreadPoolExecutor(1))
        # Bounded so that a product without a deadline fails instead of hanging.
        busy = loop.run_in_executor(None, released.wait, 10)
        try:
            return await harness.search.search(
                query="first",
                alternate_query="second",
                intent=None,
                queries=[],
                deadline_at=web_fallback.time.monotonic() + 0.5,
            )
        finally:
            released.set()
            await busy

    result = asyncio.run(search_while_every_thread_is_busy())

    assert (result.status, result.reason) == ("error", "deadline")
    assert result.search_calls == 1
    assert "second" not in harness.queries


def test_web_judge_timeout_uses_deadline(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    harness = _WebRetryHarness(
        monkeypatch,
        [{"search_results": [_WebRetryHarness.row("https://example.edu/a")]}],
        good_urls={"https://example.edu/a"},
        judge_hangs=True,
    )
    monkeypatch.delenv("TAVILY_API_KEY")
    monkeypatch.setattr(
        web_fallback,
        "asyncio",
        _AsyncioWithSelectedImmediateWaitFor({2}, harness.judge_blocked),
    )
    result = asyncio.run(
        harness.search.search(
            query="q",
            alternate_query=None,
            intent=None,
            queries=[],
            deadline_at=web_fallback.time.monotonic() + 10,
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
        "provider": "library_search",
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
        _write_config(tmp_path, {name: {"purpose": "textbook", "rag_provider": "library_search"}})
    else:
        _write_config(tmp_path, {name: {}})
    secret = "synthetic-contract-secret-0123456789"

    def clock():
        return 2_000_000_000.0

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

    _WebRetryHarness(
        monkeypatch,
        [{"search_results": [_WebRetryHarness.row("https://example.edu/a")]}],
        good_urls={"https://example.edu/a"},
    )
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
            "route_textbook": {"purpose": "textbook", "rag_provider": "library_search"},
            "explicit_untagged": {},
        },
    )
    searcher = _StaticSearcher(_qgate_result("passed", sources=1))
    secret = "synthetic-grant-routing-secret"

    def clock():
        return 2_000_000_000.0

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
            "route_textbook": {"purpose": "textbook", "rag_provider": "library_search"},
            "inaccessible": {},
        },
    )
    _write_config(tmp_path, {"route_textbook": {"purpose": "textbook"}})
    searcher = _StaticSearcher(_qgate_result("passed", sources=1))
    secret = "synthetic-explicit-access-secret"

    def clock():
        return 2_000_000_000.0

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
    web = _WebRetryHarness(monkeypatch, [], good_urls=set())
    with pytest.raises(RetrievalHttpError) as caught:
        asyncio.run(service.handle(request))

    assert caught.value.status == 403
    assert caught.value.code == "kb_forbidden"
    assert searcher.calls == []
    assert web.queries == []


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

    _WebRetryHarness(
        monkeypatch,
        [{"search_results": [_WebRetryHarness.row("https://example.edu/a")]}],
        good_urls={"https://example.edu/a"},
    )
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

    _WebRetryHarness(monkeypatch, [], good_urls=set())
    result = asyncio.run(service.handle(request)).model_dump(mode="json", exclude_unset=True)

    assert searcher.calls == ["book"]
    assert result["outcome"] == "results"
    assert result["sources"][0]["source_identity"] == "public_reference"


@pytest.mark.parametrize("failure", ["access_error", "none"])
def test_explicit_kb_access_loss_is_forbidden_before_web(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    failure: str,
    make_user,
) -> None:
    from deeptutor.access.account import account_context

    searcher = _StaticSearcher(_qgate_result("passed", sources=1))
    service, request = _service_and_request(
        monkeypatch,
        tmp_path,
        searcher,
        explicit_kb_names=["book"],
    )
    _write_config(tmp_path, {} if failure == "none" else {"book": {"purpose": "textbook"}})
    if failure == "access_error":
        reader = make_user("reader")
        request.user_id = reader.id
        request.kb_names = ["admin:kb:book"]

        def clock():
            return 2_000_000_000.0

        request.grant = RetrievalGrantSigner(
            "synthetic-contract-secret-0123456789", clock=clock
        ).issue(reader.id, "", ["admin:kb:book"], request.turn_id, 300)
    web = _WebRetryHarness(monkeypatch, [], good_urls=set())
    with account_context(request.user_id), pytest.raises(RetrievalHttpError) as caught:
        asyncio.run(service.handle(request))

    assert caught.value.status == 403
    assert caught.value.code == "kb_forbidden"
    assert web.queries == []
    assert searcher.calls == []


def test_primary_search_respects_total_deadline(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    class SlowSearcher(_StaticSearcher):
        async def search(self, *, kb_name, query, top_k, intent):
            del kb_name, query, top_k, intent
            await asyncio.Future()
            return self.result

    searcher = SlowSearcher(_qgate_result("passed", sources=1))
    service, request = _service_and_request(monkeypatch, tmp_path, searcher)
    monkeypatch.setattr(
        retrieval_search_v5_runtime, "asyncio", _AsyncioWithSelectedImmediateWaitFor({2})
    )
    web = _WebRetryHarness(monkeypatch, [], good_urls=set())
    result = asyncio.run(service.handle(request)).model_dump(mode="json", exclude_unset=True)

    assert (result["outcome"], result["reason_code"]) == ("unavailable", "search_timeout")
    assert result["sources"] == []
    assert web.queries == []


def test_qgate_passed_makes_zero_web_calls(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    searcher = _StaticSearcher(_qgate_result("passed", sources=1))
    service, request = _service_and_request(monkeypatch, tmp_path, searcher)
    web = _WebRetryHarness(monkeypatch, [], good_urls=set())

    result = asyncio.run(service.handle(request)).model_dump(mode="json", exclude_unset=True)

    assert result["outcome"] == "results"
    assert web.queries == []


def test_empty_sources_trigger_web(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    searcher = _StaticSearcher(_qgate_result("passed", sources=0))
    service, request = _service_and_request(monkeypatch, tmp_path, searcher)

    _WebRetryHarness(
        monkeypatch,
        [{"search_results": [_WebRetryHarness.row("https://example.edu/a")]}],
        good_urls={"https://example.edu/a"},
    )
    result = asyncio.run(service.handle(request)).model_dump(mode="json", exclude_unset=True)

    assert result["outcome"] == "results"
    assert result["sources"][0]["source_identity"] == "web"


def test_qgate_unavailable_attempts_web_and_retains_candidates(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    searcher = _StaticSearcher(_qgate_result("unavailable", sources=1))
    service, request = _service_and_request(monkeypatch, tmp_path, searcher)

    web = _WebRetryHarness(monkeypatch, [{"search_results": []}], good_urls=set())
    result = asyncio.run(service.handle(request)).model_dump(mode="json", exclude_unset=True)

    assert web.queries == ["derivative"]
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

    _WebRetryHarness(monkeypatch, [], good_urls=set())
    result = asyncio.run(service.handle(request)).model_dump(mode="json", exclude_unset=True)

    assert (result["outcome"], result["reason_code"]) == ("unavailable", "index_unavailable")


def test_failed_qgate_goes_to_web_and_web_failure_degrades_to_kb(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    searcher = _StaticSearcher(_qgate_result("failed", sources=1))
    service, request = _service_and_request(monkeypatch, tmp_path, searcher)
    web = _WebRetryHarness(monkeypatch, [], good_urls=set(), search_error_after=1)
    result = asyncio.run(service.handle(request)).model_dump(mode="json", exclude_unset=True)

    assert web.queries == ["derivative", "derivative"]
    # The completed KB decision and candidates survive a failed supplement.
    assert result["outcome"] == "weak"
    assert result["reason_code"] == "low_match"
    assert result["sources"]
    assert any("web_search_failed" in note for note in result["notes"])


class _WebRetryHarness:
    """Drive the real web fallback through its two HTTP boundaries."""

    def __init__(
        self,
        monkeypatch: pytest.MonkeyPatch,
        responses: list[dict[str, object]],
        *,
        good_urls: set[str],
        jev_status: int = 200,
        judge_hangs: bool = False,
        search_error_after: int | None = None,
        jev_error_after: int | None = None,
        judge_hangs_after: int | None = None,
        search_timeout: bool = False,
        fixed_scores: tuple[float, float] | None = None,
        kb_score: float | None = None,
    ) -> None:
        config = LibrarySearchConfig(
            jev_url="http://127.0.0.1:1/v1/judge",
            jev_api_key_env="CONTRACT_WEB_RETRY_KEY",
        )
        monkeypatch.setenv("CONTRACT_WEB_RETRY_KEY", "synthetic")
        monkeypatch.setenv("EXA_API_KEY", "synthetic-search-key")
        monkeypatch.setenv("TAVILY_API_KEY", "synthetic-search-key")
        monkeypatch.setenv("DEEPTUTOR_JEV_URL", config.jev_url)
        monkeypatch.setenv("DEEPTUTOR_JEV_API_KEY_ENV", "CONTRACT_WEB_RETRY_KEY")
        self.queries: list[str] = []
        self.judged_urls: list[str] = []
        self.search_timeouts: list[float] = []
        self.search_urls: list[str] = []
        self.tavily_raw_content_flags: list[bool] = []
        self.kb_states: list[str] = []
        self.judge_blocked = threading.Event()
        pending = list(responses)

        def fake_search(query, **kwargs):
            del kwargs
            self.queries.append(query)
            if search_timeout:
                raise requests.Timeout("synthetic provider timeout")
            if search_error_after is not None and len(self.queries) >= search_error_after:
                raise requests.ConnectionError("synthetic provider failure")
            return pending.pop(0) if pending else {"search_results": []}

        def search_response(request: requests.PreparedRequest) -> requests.Response:
            payload = json.loads(request.body or "{}")
            self.search_urls.append(request.url)
            if "tavily" in request.url:
                self.tavily_raw_content_flags.append(payload["include_raw_content"])
            response = fake_search(payload["query"])
            rows = [
                {
                    "title": row.get("title", ""),
                    "url": row.get("url", ""),
                    "highlights": [row.get("content") or row.get("snippet") or ""],
                }
                for row in response.get("search_results", [])
            ]
            if "tavily" in request.url:
                payload = {
                    "results": [
                        {
                            "title": row["title"],
                            "url": row["url"],
                            "content": row["highlights"][0],
                        }
                        for row in rows
                    ]
                }
            else:
                payload = {"results": rows}
            result = requests.Response()
            result.status_code = 200
            result.url = request.url
            result._content = json.dumps(payload).encode()
            return result

        def post(url, **kwargs):
            self.search_timeouts.append(float(kwargs["timeout"]))
            request = requests.Request(
                "POST",
                url,
                json=kwargs.get("json"),
                headers=kwargs.get("headers"),
            ).prepare()
            return search_response(request)

        monkeypatch.setattr(requests, "post", post)

        async def judge_response(request: httpx.Request) -> httpx.Response:
            body = json.loads(request.content)
            if request.url.path.endswith("/embeddings"):
                return httpx.Response(
                    200,
                    json={
                        "data": [
                            {"index": index, "embedding": [1.0] + [0.0] * 1023}
                            for index, _ in enumerate(body["input"])
                        ]
                    },
                )
            if request.url.path.endswith("/rerank"):
                self.kb_states.extend(body["documents"])
                return httpx.Response(
                    200,
                    json={
                        "results": [
                            {"index": index, "relevance_score": kb_score}
                            for index, _ in enumerate(body["documents"])
                        ]
                    },
                )
            if judge_hangs and (
                judge_hangs_after is None or len(self.judged_urls) >= judge_hangs_after
            ):
                self.judge_blocked.set()
                await asyncio.Future()
            if jev_error_after is not None and len(self.judged_urls) >= jev_error_after:
                return httpx.Response(500, request=request)
            if jev_status != 200:
                return httpx.Response(jev_status, request=request)
            state = body["state"]
            questions = body["questions"]
            if kb_score is not None and not any(key.startswith("web") for key in questions):
                self.kb_states.append(state)
                return httpx.Response(
                    200,
                    request=request,
                    json={
                        "answers": {
                            key: {"score": kb_score}
                            if question["type"] == "score"
                            else {"noul": 0.9}
                            for key, question in questions.items()
                        },
                        "usage": {"input_tokens": 1, "cost": 0.01},
                    },
                )
            urls = re.findall(r"t (https?://\S+) \|", state)
            urls.extend([""] * (len(questions) // 2 - len(urls)))
            self.judged_urls.extend(urls)
            answers = {}
            for index, url in enumerate(urls, 1):
                relevance, credibility = fixed_scores or (
                    (0.9, 0.9) if url in good_urls else (0.1, 0.1)
                )
                answers[f"web{index}_relevance"] = {"noul": relevance}
                answers[f"web{index}_credibility"] = {"noul": credibility}
            return httpx.Response(
                200,
                request=request,
                json={"answers": answers, "usage": {"input_tokens": 1, "cost": 0.01}},
            )

        real_client = httpx.AsyncClient

        def client(*args, **kwargs):
            if kwargs.get("transport") is None:
                kwargs["transport"] = httpx.MockTransport(judge_response)
            return real_client(*args, **kwargs)

        monkeypatch.setattr(httpx, "AsyncClient", client)
        self.search = FallbackWebSearch(config)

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
                deadline_at=web_fallback.time.monotonic() + remaining,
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
    unsupported = ":8080" in first
    assert harness.judged_urls == ([] if unsupported else [first] if same else [first, second])
    assert (web_chunk_id(first, "") == web_chunk_id(second, "")) is same
    held = tuple(row["chunk_id"] for row in found.sources if row["url"] == first)
    later = _WebRetryHarness(monkeypatch, [{"search_results": both[1:]}], good_urls={second})
    assert later.run(held=held).held == int(same)
    if unsupported:
        assert found.sources == [] and later.judged_urls == []


def test_pages_without_a_summary_are_not_compared_by_title(monkeypatch) -> None:
    def page(url: str):
        return {"title": "PDF", "url": url, "snippet": ""}

    urls = ["https://a.example/1", "https://b.example/2"]
    first = _WebRetryHarness(
        monkeypatch,
        [{"search_results": [page(urls[0])]}],
        good_urls=set(urls),
        fixed_scores=(0.9, 0.9),
    ).run()
    held = (first.sources[0]["chunk_id"],)
    again = _WebRetryHarness(
        monkeypatch,
        [{"search_results": [page(url) for url in urls]}],
        good_urls=set(urls),
        fixed_scores=(0.9, 0.9),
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
    result = harness.run(remaining=1.5)

    assert result.status == "rejected"
    assert result.search_calls == 1
    assert harness.queries == ["please tell me about the thing"]
    assert harness.judged_urls == ["https://junk.example/a"]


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
    monkeypatch.setattr(chain_module, "STEP_SECONDS", {"exa": 20.0, "tavily": 20.0})
    excerpt = {**_WebRetryHarness.row("https://good.example/a"), "content": "Page passage"}
    harness = _WebRetryHarness(
        monkeypatch,
        [{"search_results": [excerpt, _WebRetryHarness.row("https://junk.example/b")]}],
        good_urls={"https://good.example/a"},
    )
    result = harness.run(remaining=10.0)

    assert harness.queries == ["please tell me about the thing"]
    assert 6.0 < harness.search_timeouts[0] <= 7.0
    [source] = result.sources
    assert source["text"] == "Page passage"


def test_a_chain_without_an_answer_is_a_failure_not_an_empty_web(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    harness = _WebRetryHarness(monkeypatch, [], good_urls=set(), search_error_after=1)
    result = harness.run()
    assert (result.status, result.reason) == ("error", "web_search_failed")


def test_default_chain_failure_does_not_use_configured_other_provider(
    monkeypatch: pytest.MonkeyPatch, casdoor_models
) -> None:
    brave = {
        "id": "brave-profile",
        "name": "Brave",
        "provider": "brave",
        "api_key": "synthetic-brave-key",
        "base_url": "",
        "proxy": "",
        "models": [],
    }
    casdoor_models(
        {"services": {"search": {"active_profile_id": "brave-profile", "profiles": [brave]}}}
    )
    harness = _WebRetryHarness(monkeypatch, [], good_urls=set(), search_error_after=1)
    other: list[str] = []

    def get(url, **_kwargs):
        other.append(url)
        raise requests.ConnectionError("not served here")

    monkeypatch.setattr(requests, "get", get)

    result = harness.run()

    assert (result.status, result.reason) == ("error", "web_search_failed")
    assert harness.search_urls == [
        "https://api.exa.ai/search",
        "https://api.tavily.com/search",
    ]
    assert other == []
    assert harness.tavily_raw_content_flags == [False]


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


@pytest.mark.parametrize("failure", ["search", "judge"])
def test_web_failed_retry_keeps_first_round_verdict(
    monkeypatch: pytest.MonkeyPatch,
    failure: str,
) -> None:
    harness = _WebRetryHarness(
        monkeypatch,
        [
            {"search_results": [_WebRetryHarness.row("https://junk.example/a")]},
            {"search_results": [_WebRetryHarness.row("https://junk.example/b")]},
        ],
        good_urls=set(),
        search_error_after=2 if failure == "search" else None,
        jev_error_after=1 if failure == "judge" else None,
    )
    result = harness.run()
    assert (result.status, result.reason, result.search_calls) == (
        "rejected",
        "low_confidence",
        2,
    )
    assert harness.queries == (
        ["please tell me about the thing", "thing", "thing"]
        if failure == "search"
        else ["please tell me about the thing", "thing"]
    )
    assert result.jev_requests == (1 if failure == "search" else 2)
    assert [row["url"] for row in result.candidates] == ["https://junk.example/a"]


def test_web_judge_failure_does_not_release_unmeasured_sources(monkeypatch) -> None:
    harness = _WebRetryHarness(
        monkeypatch,
        [{"search_results": [_WebRetryHarness.row("https://good.example/a")]}],
        good_urls={"https://good.example/a"},
        jev_status=500,
    )
    result = harness.run()
    assert (result.status, result.reason) == ("error", "judge_unavailable")
    assert result.sources == []
    assert result.search_calls == 1


@pytest.mark.parametrize(
    "scores,accepted",
    [
        ((0.4, 0.9), False),
        ((0.5, 0.9), True),
        ((0.6, 0.9), True),
        ((0.9, 0.4), False),
        ((0.9, 0.5), True),
        ((0.9, 0.6), True),
    ],
)
def test_web_requires_both_relevance_and_credibility(monkeypatch, scores, accepted) -> None:
    harness = _WebRetryHarness(
        monkeypatch,
        [{"search_results": [_WebRetryHarness.row("https://example.edu/a")]}],
        good_urls=set(),
        fixed_scores=scores,
    )
    result = harness.run(variants=[])
    assert (result.status, result.reason) == (
        ("accepted", "qualified") if accepted else ("rejected", "low_confidence")
    )
    assert bool(result.sources) is accepted
    assert result.candidates[0]["relevance"] == scores[0]
    assert result.candidates[0]["credibility"] == scores[1]


def test_web_retry_judge_timeout_counts_both_requests(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    harness = _WebRetryHarness(
        monkeypatch,
        [
            {"search_results": [_WebRetryHarness.row("https://junk.example/a")]},
            {"search_results": [_WebRetryHarness.row("https://junk.example/b")]},
        ],
        good_urls=set(),
        judge_hangs=True,
        judge_hangs_after=1,
    )
    monkeypatch.setattr(
        web_fallback, "asyncio", _AsyncioWithSelectedImmediateWaitFor({4}, harness.judge_blocked)
    )
    result = harness.run()

    assert result.status == "rejected"
    assert result.jev_requests == 2


@pytest.mark.parametrize(
    "score,web_failure,outcome,identity",
    [
        (0.8, False, "results", "public_reference"),
        (0.2, False, "results", "web"),
        (0.2, True, "weak", "public_reference"),
    ],
)
def test_real_textbook_search_and_web_supplement(
    monkeypatch, tmp_path, score, web_failure, outcome, identity
) -> None:
    from deeptutor.access.knowledge import current_kb_base_dir

    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    monkeypatch.setenv("DEEPTUTOR_LIBRARY_SEARCH_QUERY_PROVIDER", "deepseek")
    monkeypatch.setenv("DEEPTUTOR_LIBRARY_SEARCH_FIGURE_RETRIEVAL", "0")
    monkeypatch.setenv("DEEPTUTOR_LIBRARY_SEARCH_DISCIPLINE_FILTER", "off")
    monkeypatch.setenv("DEEPTUTOR_KB_EMBED_URL", "https://synthetic.example/embeddings")
    monkeypatch.setenv("DEEPTUTOR_KB_RERANK_URL", "https://synthetic.example/rerank")
    monkeypatch.setenv("DEEPTUTOR_KB_API_KEY_ENV", "CONTRACT_WEB_RETRY_KEY")
    service, request = _service_and_request(monkeypatch, tmp_path, LibrarySearchKbSearcher())
    web = _WebRetryHarness(
        monkeypatch,
        [{"search_results": [_WebRetryHarness.row("https://example.edu/a")]}],
        good_urls={"https://example.edu/a"},
        kb_score=score,
        search_error_after=1 if web_failure else None,
    )
    text = seed_library_text(current_kb_base_dir(), "book")
    result = asyncio.run(service.handle(request)).model_dump(mode="json", exclude_unset=True)
    assert result["outcome"] == outcome, result
    assert result["sources"][0]["source_identity"] == identity
    assert any("Synthetic cobalt example" in state for state in web.kb_states)
    assert bool(web.queries) is (score < 0.5)
    if identity == "public_reference":
        assert text in result["sources"][0]["text"]
    else:
        assert result["sources"][0]["url"] == "https://example.edu/a"
