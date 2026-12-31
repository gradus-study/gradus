"""fulltext_index recall unit tests: catalog_missing and
search-view titles at index time, BM25 equivalence paths, figure pages and windows.

Synthetic text only; no network, no keys.
"""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from deeptutor.knowledge.document_registry import document_id_for_path
from deeptutor.services.rag.pipelines.library_search.config import (
    DEGRADED_BEFORE_WEB_ENV,
    LEGACY_BM25_NEIGHBOURS_ENV,
    LibrarySearchConfig,
)
from deeptutor.services.rag.pipelines.library_search.fulltext_index import storage
from deeptutor.services.rag.pipelines.library_search.fulltext_index.pipeline import FulltextIndex
from deeptutor.services.rag.pipelines.library_search.intent import RetrievalIntent
from deeptutor.services.rag.pipelines.library_search.judge import JudgeResult
from deeptutor.services.rag.pipelines.library_search.pipeline import LibrarySearchPipeline
from deeptutor.services.rag.pipelines.library_search.position import PositionRef, parse_position
from tests.services.rag._rag_index_support import (
    FigureLibrary,
    parsing_pipeline,
    replace_figures,
    service_status,
    stored_rows,
)

DIGEST = "c" * 64


# ---------------------------------------------------------------- index time


def _page(key: str, page_index: int, text: str) -> SimpleNamespace:
    return SimpleNamespace(
        text=text,
        metadata={
            "file_name": Path(key).name,
            "document_key": key,
            "source_digest": DIGEST,
            "source_schema_version": 1,
            "page_index": page_index,
            "page": page_index + 1,
            "page_label": str(page_index + 1),
            "page_status": "searchable",
        },
    )


PAGES = ["甲乙 内容 一", "丙丁 内容 二", "戊己 内容 三", "庚辛 内容 四", "壬癸 内容 五"]


def _write_headings(cache_root: Path) -> None:
    target = cache_root / "tm_blocks" / DIGEST / "sig" / "mineru@2.json"
    target.parent.mkdir(parents=True)
    pages = [
        {
            "page_index": 0,
            "blocks": [{"kind": "heading", "text": "第一章 星辰", "heading_level": 1}],
        },
        {
            "page_index": 2,
            "blocks": [{"kind": "heading", "text": "第二章 海洋", "heading_level": 1}],
        },
        {
            "page_index": 4,
            "blocks": [{"kind": "heading", "text": "第三章 山岳", "heading_level": 1}],
        },
    ]
    target.write_text(
        json.dumps({"source": {"file_name": "book.pdf"}, "pages": pages}, ensure_ascii=False),
        encoding="utf-8",
    )


def _index(tmp_path: Path, cache_root: Path):
    base = tmp_path / "knowledge_bases"
    raw = base / "books" / "raw"
    raw.mkdir(parents=True)
    path = raw / "book.pdf"
    path.write_bytes(b"synthetic")

    def loader(_path: Path, _kb_dir: Path) -> list[SimpleNamespace]:
        return [_page("book.pdf", index, text) for index, text in enumerate(PAGES)]

    fts = parsing_pipeline(str(base), cache_root=cache_root, document_loader=loader)
    assert asyncio.run(fts.initialize("books", [str(path)]))
    return fts, base / "books"


def test_catalog_missing_recorded_and_no_title_without_parse_cache(
    tmp_path: Path, library_search
) -> None:
    pipeline, directory = _index(tmp_path, tmp_path / "empty_cache")
    assert service_status(directory)["fulltext_schema_version"] == 9
    rows = [{**row, "document_key": "book.pdf"} for row in stored_rows(directory)]
    _, missing = pipeline._fts._with_section_titles(rows)
    assert missing == ["book.pdf"]
    for title in ("星辰", "海洋"):
        assert asyncio.run(pipeline.search(title, "books"))["sources"] == []


def test_catalog_titles_enter_search_view_only(tmp_path: Path, library_search) -> None:
    cache_root = tmp_path / "cache"
    _write_headings(cache_root)
    pipeline, directory = _index(tmp_path, cache_root)
    rows = stored_rows(directory)
    _, missing = pipeline._fts._with_section_titles(
        [{**row, "document_key": "book.pdf"} for row in rows]
    )
    assert missing == []
    titles = {0: "星辰", 1: "星辰", 2: "海洋", 3: "海洋", 4: "山岳"}
    for row in rows:
        page_index = row["page_index"]
        found = asyncio.run(pipeline.search(titles[page_index], "books"))["sources"]
        assert page_index in {source["page_index"] for source in found}
        assert titles[page_index] not in row["content"]
    found = asyncio.run(pipeline.search("海洋", "books"))["sources"]
    assert {row["page_index"] for row in found} == {2, 3}
    assert all("海洋" not in row["content"] for row in rows if row["page_index"] in {2, 3})


# ---------------------------------------------------------------- BM25


# ---------------------------------------------------------------- position parsing


def test_explicit_chapter_keeps_17e_result_over_added_form() -> None:
    assert parse_position("第三章 习题 2.3 第 5 题") == PositionRef(3, 5, None)
    assert parse_position("习题 2.3 第 5 题") == PositionRef(2, 5, None)


# ---------------------------------------------------------------- degraded threshold


def _source(jev: float | None, types: list[str]) -> dict[str, Any]:
    return {"jev_score": jev, "chunk_types": types}


def test_degraded_threshold_env_rejects_invalid_values() -> None:
    assert (
        LibrarySearchConfig.from_env({DEGRADED_BEFORE_WEB_ENV: "abc"}).degraded_before_web_threshold
        == 1.4
    )
    assert (
        LibrarySearchConfig.from_env({DEGRADED_BEFORE_WEB_ENV: "9"}).degraded_before_web_threshold
        == 1.4
    )
    assert (
        LibrarySearchConfig.from_env({DEGRADED_BEFORE_WEB_ENV: "1.8"}).degraded_before_web_threshold
        == 1.8
    )


# ---------------------------------------------------------------- window trimming


class _Judge:
    configured = True

    def __init__(self, score_of) -> None:
        self.score_of = score_of
        self.batches: list[list[str]] = []

    def is_configured(self) -> bool:
        return True

    async def score(self, query: str, candidates: list[str], **kwargs: Any) -> JudgeResult:
        del query, kwargs
        self.batches.append(list(candidates))
        scores = [self.score_of(text) for text in candidates]
        return JudgeResult(
            scores,
            requests_used=1,
            types=["定义"] * len(candidates),
            labels=[["定义"]] * len(candidates),
        )


class _Expander:
    async def expand(self, original: str, *, max_queries: int):
        from deeptutor.services.rag.pipelines.library_search.query_expander import ExpandedQueries

        del original, max_queries
        return ExpandedQueries(["锚点"], "llm")


def _section(key: str, section: str, text: str) -> SimpleNamespace:
    return SimpleNamespace(
        text=text,
        metadata={
            "file_name": key,
            "document_key": key,
            "source_digest": DIGEST,
            "source_schema_version": 1,
            "section": section,
        },
    )


def _pipeline(
    tmp_path: Path, judge: _Judge, docs: list[SimpleNamespace], **config: Any
) -> LibrarySearchPipeline:
    base = tmp_path / "knowledge_bases"
    raw = base / "books" / "raw"
    raw.mkdir(parents=True)
    (raw / "a.md").write_bytes(b"synthetic")
    import json

    from tests.services.rag._rag_index_support import path_label

    (base / "books" / "metadata.json").write_text(
        json.dumps({"library_search_label": path_label(base / "books")}), encoding="utf-8"
    )
    fts = FulltextIndex(str(base), document_loader=lambda _p, _k: list(docs))
    values: dict[str, Any] = {
        "jev_url": "http://127.0.0.1:1/decisions",
        "jev_api_key_env": "TEST_KEY",
        "max_queries": 2,
        "max_rounds": 1,
        "trace_enabled": True,
        "search_timeout_seconds": 30.0,
        "final_jev_floor": 0.0,  # the floor has its own tests
    }
    values.update(config)
    pipeline = LibrarySearchPipeline(
        str(base),
        config=LibrarySearchConfig(**values),
        expander=_Expander(),
        judge=judge,
        fts_pipeline=fts,
    )
    assert asyncio.run(pipeline.initialize("books", [str(raw / "a.md")]))
    return pipeline


# ---------------------------------------------------------------- pipeline


def test_pipeline_reserves_figure_page_and_traces_it(tmp_path: Path, library_search) -> None:
    base = tmp_path / "knowledge_bases"
    raw = base / "books" / "raw"
    raw.mkdir(parents=True)
    (raw / "book.pdf").write_bytes(b"synthetic")
    pages = [_page("book.pdf", index, text) for index, text in enumerate(PAGES)]
    judge = _Judge(lambda text: 2.4 if "戊己" in text else 0.4)
    prepared = parsing_pipeline(
        str(base), cache_root=tmp_path / "cache", document_loader=lambda _p, _k: pages
    )
    pipeline = LibrarySearchPipeline(
        str(base),
        config=LibrarySearchConfig(
            jev_url="http://127.0.0.1:1/decisions",
            jev_api_key_env="TEST_KEY",
            max_rounds=1,
            trace_enabled=True,
            final_jev_floor=0.0,
        ),
        expander=_Expander(),
        judge=judge,
        fts_pipeline=prepared._fts,
    )
    assert asyncio.run(pipeline.initialize("books", [str(raw / "book.pdf")]))
    directory = base / "books"
    document_id = document_id_for_path(directory / "metadata.json", "book.pdf")
    figure_inputs = FigureLibrary(tmp_path / "figure-inputs", library_search.fresh_label(), {})
    figure_inputs.add_visual("asset2", document_id, 2, None, label="2-1", sha="f" * 64)
    figures = figure_inputs.figures[document_id]
    figures[0]["source_digest"] = DIGEST
    replace_figures(directory, document_id, figures)
    result = asyncio.run(pipeline.search("图 2-1 表示什么", "books"))
    trace = result["retrieval"]["trace"]
    assert trace["figure_locator"]["labels"] == ["2-1"]
    assert len(trace["figure_locator"]["chunk_ids"]) == 1
    assert trace["position"] is None
    assert result["sources"][0]["page_index"] == 2
    assert isinstance(result["sources"][0]["score"], (int, float))
    assert judge.batches == []


# ---------------------------------------------------------------- config ranges and sections


def test_config_ranges_raise_like_existing_fields() -> None:
    for field, value in (
        ("window_seed_count", 0),
        ("window_seed_min_j", 3.5),
        ("window_seed_min_j", -0.1),
        ("degraded_before_web_threshold", 3.1),
        ("window_char_limit", 0),
    ):
        with pytest.raises(ValueError):
            LibrarySearchConfig(**{field: value})
    assert LibrarySearchConfig(window_seed_count=1, window_char_limit=1).window_seed_count == 1
    assert (
        LibrarySearchConfig.from_env(
            {"DEEPTUTOR_LIBRARY_SEARCH_WINDOW_SEED_COUNT": "0"}
        ).window_seed_count
        == 3
    )


def test_markdown_chunk_keeps_its_own_section_when_sections_share_a_page() -> None:
    from deeptutor.services.rag.pipelines.library_search.fulltext_index.section_view import (
        SectionViewAnnotator,
    )

    def chunk(section: str, page: int | None, text: str) -> dict[str, Any]:
        return {
            "document_key": "m.md",
            "source_digest": DIGEST,
            "locator_kind": "section",
            "section": section,
            "page_index": page,
            "content": text,
            "search_view": text,
        }

    rows = [
        chunk("1.1 甲节", 3, "第一段"),
        chunk("1.2 乙节", 3, "第二段"),
        chunk("1.3 丙节", None, "无页"),
    ]
    views = [row["search_view"] for row in SectionViewAnnotator(None).annotate(rows)]
    assert views == ["第一段 1.1 甲节", "第二段 1.2 乙节", "无页"]


# ---------------------------------------------------------------- trace visibility


def test_writer_projection_drops_trace_and_keeps_concept_coverage() -> None:
    from deeptutor.adapters.tm_service.contracts import RetrievalSourceItem
    from deeptutor.adapters.tm_service.retrieval_search_v6_runtime import classify_kb_search

    response = {
        "sources": [
            {
                "chunk_id": "w",
                "text": "Synthetic material",
                "score": 0.8,
                "source_identity": "public_reference",
                "material_role": "none",
            }
        ],
        "retrieval": {"trace": {}, "concept_coverage": [], "qgate": {}},
    }
    projected = classify_kb_search(
        result=response,
        sources=[RetrievalSourceItem.model_validate(response["sources"][0])],
        threshold=0.5,
    ).model_dump(exclude_unset=True)
    assert "retrieval" not in projected
    assert projected["sources"] == response["sources"]
    assert "trace" in response["retrieval"], "the input is not modified"


class _TracePipeline:
    def __init__(self) -> None:
        self.kwargs: dict[str, Any] = {}

    async def search(self, **kwargs: Any) -> dict[str, Any]:
        self.kwargs = dict(kwargs)
        return {"sources": [], "retrieval": {"trace": {"round": 1}, "concept_coverage": []}}


def test_rag_service_drops_trace_unless_adapter_opts_in(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from deeptutor.services.rag.service import RAGService

    pipeline = _TracePipeline()
    service = RAGService(kb_base_dir=str(tmp_path))
    monkeypatch.setattr(service, "_resolve_provider", lambda _name: "library_search")
    monkeypatch.setattr(service, "_get_pipeline", lambda _provider: pipeline)
    ordinary = asyncio.run(service.search("q", "kb"))
    assert "trace" not in ordinary["retrieval"]
    assert ordinary["retrieval"]["concept_coverage"] == []
    kept = asyncio.run(service.search("q", "kb", keep_retrieval_trace=True))
    assert kept["retrieval"]["trace"] == {"round": 1}
    assert "keep_retrieval_trace" not in pipeline.kwargs


def test_rag_tool_drops_window_candidates(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    from deeptutor.services.rag import service as service_module
    from deeptutor.tools import rag_tool

    async def fake_search(self, **kwargs: Any) -> dict[str, Any]:
        del self, kwargs
        return {"sources": [], "retrieval": {"window_candidates": [{"chunk_id": "w"}]}}

    monkeypatch.setattr(service_module.RAGService, "search", fake_search)
    result = asyncio.run(rag_tool.rag_search(query="q", kb_name="kb", kb_base_dir=str(tmp_path)))
    assert "window_candidates" not in result["retrieval"]


def test_adapter_searcher_uses_only_the_trace_opt_in(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from deeptutor.adapters.tm_service import retrieval_service as adapter
    from deeptutor.multi_user.models import KnowledgeResource
    from deeptutor.services.rag import service as service_module

    resource = KnowledgeResource(id="admin:kb:kb-a", name="kb-a", base_dir=tmp_path, source="admin")
    monkeypatch.setattr(
        adapter, "resolve_for_rag", lambda name: resource if name == "kb-a" else None
    )
    seen: dict[str, Any] = {}

    async def fake_search(self: Any, query: str, kb_name: str, **kwargs: Any) -> dict[str, Any]:
        del self, query, kb_name
        seen.update(kwargs)
        return {"sources": [], "retrieval": {}}

    monkeypatch.setattr(service_module.RAGService, "search", fake_search)
    monkeypatch.setattr(
        service_module.RAGService, "_resolve_provider", lambda self, _name: "library_search"
    )
    asyncio.run(
        adapter.LibrarySearchKbSearcher().search(kb_name="kb-a", query="q", top_k=3, intent=None)
    )
    assert seen["keep_retrieval_trace"] is False
    assert "keep_window_candidates" not in seen
