"""fulltext_index recall unit tests: catalog_missing and
search-view titles at index time, BM25 equivalence paths, figure pages and windows.

Synthetic text only; no network, no keys.
"""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

import asyncio
import json
from pathlib import Path
import sqlite3
from types import SimpleNamespace
from typing import Any

import pytest

from deeptutor.services.rag.pipelines.library_search.config import (
    DEGRADED_BEFORE_WEB_ENV,
    LEGACY_BM25_NEIGHBOURS_ENV,
    LibrarySearchConfig,
)
from deeptutor.services.rag.pipelines.library_search.fulltext_index import storage
from deeptutor.services.rag.pipelines.library_search.fulltext_index.pipeline import FulltextIndex
from deeptutor.services.rag.pipelines.library_search.fulltext_index.tokenizer import (
    fts_expression,
    tokenize,
)
from deeptutor.services.rag.pipelines.library_search.intent import RetrievalIntent
from deeptutor.services.rag.pipelines.library_search.judge import JudgeResult
from deeptutor.services.rag.pipelines.library_search.pipeline import LibrarySearchPipeline
from deeptutor.services.rag.pipelines.library_search.position import PositionRef, parse_position
from deeptutor.services.rag.pipelines.library_search.window_rescore import (
    build_windows,
    select_seeds,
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


def _index(tmp_path: Path, cache_root: Path) -> Path:
    base = tmp_path / "knowledge_bases"
    raw = base / "books" / "raw"
    raw.mkdir(parents=True)
    path = raw / "book.pdf"
    path.write_bytes(b"synthetic")

    def loader(_path: Path, _kb_dir: Path) -> list[SimpleNamespace]:
        return [_page("book.pdf", index, text) for index, text in enumerate(PAGES)]

    fts = FulltextIndex(str(base), cache_root=cache_root, document_loader=loader)
    assert asyncio.run(fts.initialize("books", [str(path)]))
    return base / "books" / "version-1"


def test_catalog_missing_recorded_and_no_title_without_parse_cache(tmp_path: Path) -> None:
    storage_dir = _index(tmp_path, tmp_path / "empty_cache")
    meta = json.loads((storage_dir / "meta.json").read_text(encoding="utf-8"))
    assert meta["schema_version"] == 9
    assert meta["catalog_missing"] == ["book.pdf"]
    with sqlite3.connect(storage_dir / "fulltext_index.sqlite3") as connection:
        views = [row[0] for row in connection.execute("SELECT search_view FROM chunks")]
    assert not any("星辰" in view or "海洋" in view for view in views)


def test_catalog_titles_enter_search_view_only(tmp_path: Path) -> None:
    cache_root = tmp_path / "cache"
    _write_headings(cache_root)
    storage_dir = _index(tmp_path, cache_root)
    meta = json.loads((storage_dir / "meta.json").read_text(encoding="utf-8"))
    assert meta["catalog_missing"] == []
    with sqlite3.connect(storage_dir / "fulltext_index.sqlite3") as connection:
        rows = connection.execute(
            "SELECT page_index, content, search_view FROM chunks ORDER BY page_index"
        ).fetchall()
    titles = {0: "星辰", 1: "星辰", 2: "海洋", 3: "海洋", 4: "山岳"}
    for page_index, content, view in rows:
        assert titles[page_index] in view
        assert titles[page_index] not in content
    found = storage.search_database(storage_dir / "fulltext_index.sqlite3", "海洋", top_k=5)
    assert {row["page_index"] for row in found} == {2, 3}
    assert all("海洋" not in row["content"] for row in found)


# ---------------------------------------------------------------- BM25


def _bm25_db(tmp_path: Path, texts: dict[str, str]) -> Path:
    path = tmp_path / "bm25.sqlite3"
    connection = storage.create_database(path)
    try:
        for key, text in texts.items():
            storage.replace_document(
                connection,
                document_key=key,
                chunks=[
                    {
                        "document_key": key,
                        "source_digest": DIGEST,
                        "file_name": key,
                        "page_index": None,
                        "page": None,
                        "section": "s",
                        "locator_kind": "section",
                        "content": text,
                    }
                ],
            )
        connection.commit()
    finally:
        connection.close()
    return path


def _builtin(path: Path, query: str, top_k: int) -> list[tuple[int, float]]:
    tokens = tokenize(query)
    with sqlite3.connect(path) as connection:
        found: list[tuple[int, float]] = []
        for expression in (fts_expression(tokens), fts_expression(tokens, any_term=True)):
            excluded = {rowid for rowid, _ in found}
            for rowid, score in connection.execute(
                "SELECT rowid, bm25(chunks_fts) FROM chunks_fts WHERE chunks_fts MATCH ? ORDER BY 2",
                (expression,),
            ):
                if len(found) < top_k and rowid not in excluded:
                    found.append((int(rowid), round(-float(score), 6)))
            if len(found) >= top_k:
                break
    return found


TEXTS = {
    f"d{index}.md": text
    for index, text in enumerate(
        [
            "see 2.41 and x-2 then 41 apart",
            "item 2.41 alone",
            "2 41 split tokens",
            "unrelated words only here",
            "more 41 numbers 2.5 and 3.41",
            "filler filler words",
            "x-2 and 2.41 and 41.2",
        ]
    )
}


@pytest.mark.parametrize("query", ["2.41", "x-2 41", "2.41 numbers", "words 2"])
def test_multi_token_phrases_match_builtin_at_b_075(tmp_path: Path, query: str) -> None:
    path = _bm25_db(tmp_path, TEXTS)
    got = [
        (row["chunk_id"], row["score"])
        for row in storage.search_database(path, query, top_k=5, bm25_b=0.75)
    ]
    assert got == _builtin(path, query, 5)


def test_row_text_fallback_equals_vocab_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = _bm25_db(tmp_path, TEXTS)
    expected = storage.search_database(path, "2.41 numbers", top_k=5, bm25_b=0.3)
    monkeypatch.setattr(storage.Bm25Scorer, "_vocab_frequencies", lambda self: None)
    assert storage.search_database(path, "2.41 numbers", top_k=5, bm25_b=0.3) == expected
    assert [
        (row["chunk_id"], row["score"])
        for row in storage.search_database(path, "2.41", top_k=5, bm25_b=0.75)
    ] == _builtin(path, "2.41", 5)


def test_bm25_b_env_is_read_when_argument_is_none(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = _bm25_db(tmp_path, TEXTS)
    monkeypatch.setenv(storage.BM25_B_ENV, "0.75")
    assert [
        (row["chunk_id"], row["score"])
        for row in storage.search_database(path, "2.41 numbers", top_k=5)
    ] == _builtin(path, "2.41 numbers", 5)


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


def _seg(chunk: int, text: str, *, j: float | None = None) -> dict[str, Any]:
    return {
        "document_key": "a.md",
        "chunk_id": chunk,
        "locator_kind": "section",
        "page_index": None,
        "page": None,
        "section": None,
        "content": text,
        "jev_score": j,
    }


def test_trim_tie_drops_the_following_side() -> None:
    corpus = [_seg(1, "甲" * 1600), _seg(2, "乙" * 1000, j=1.5), _seg(3, "丙" * 1600)]
    windows = build_windows(select_seeds([corpus[1]], count=3), corpus, hit_offsets={2: 500})
    assert [row["chunk_id"] for row in windows[0]["members"]] == [1, 2]


def test_seed_longer_than_limit_is_kept_whole() -> None:
    corpus = [_seg(1, "甲" * 100), _seg(2, "乙" * 5000, j=1.5), _seg(3, "丙" * 100)]
    windows = build_windows(select_seeds([corpus[1]], count=3), corpus, char_limit=4000)
    members = windows[0]["members"]
    assert 2 in [row["chunk_id"] for row in members] and len(members) == 2
    assert "乙" * 5000 in windows[0]["text"]


def test_merged_window_uses_first_seed_hit_from_run_start() -> None:
    corpus = [
        _seg(1, "甲" * 1500),
        _seg(2, "乙" * 600, j=1.4),
        _seg(3, "丙" * 600, j=1.9),
        _seg(4, "丁" * 1500),
    ]
    seeds = select_seeds([corpus[1], corpus[2]], count=3)
    assert [seed["chunk_id"] for seed in seeds] == [3, 2]
    # first seed is chunk 3 (J 1.9); its hit near its end is far from the run start
    windows = build_windows(seeds, corpus, hit_offsets={3: 590})
    assert len(windows) == 1
    assert [row["chunk_id"] for row in windows[0]["members"]] == [2, 3, 4]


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


def _add_figure(db_path: Path, *, document_key: str, page_index: int, label: str) -> None:
    with sqlite3.connect(db_path) as connection:
        connection.execute(
            "INSERT INTO visual_blocks(asset_id, document_key, source_digest, parser_signature, "
            "file_name, block_id, block_order, kind, page_index, page, caption, page_context, "
            "bbox_json, figure_label_display, image_sha256, mime_type, size) "
            "VALUES (?, ?, ?, 't', ?, ?, 1, 'image', ?, ?, '', '', NULL, NULL, ?, 'image/png', 1)",
            (
                f"asset{page_index}",
                document_key,
                DIGEST,
                document_key,
                f"b{page_index}",
                page_index,
                page_index + 1,
                "f" * 64,
            ),
        )
        connection.execute(
            "INSERT INTO visual_labels(document_key, source_digest, asset_id, block_id, kind, "
            "label_key, label_display, occurrence) VALUES (?, ?, ?, ?, 'figure', ?, ?, 0)",
            (document_key, DIGEST, f"asset{page_index}", f"b{page_index}", label, f"图 {label}"),
        )


def test_pipeline_reserves_figure_page_and_traces_it(tmp_path: Path) -> None:
    base = tmp_path / "knowledge_bases"
    raw = base / "books" / "raw"
    raw.mkdir(parents=True)
    (raw / "book.pdf").write_bytes(b"synthetic")
    pages = [_page("book.pdf", index, text) for index, text in enumerate(PAGES)]
    fts = FulltextIndex(
        str(base), cache_root=tmp_path / "cache", document_loader=lambda _p, _k: pages
    )
    judge = _Judge(lambda text: 2.4 if "戊己" in text else 0.4)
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
        fts_pipeline=fts,
    )
    assert asyncio.run(pipeline.initialize("books", [str(raw / "book.pdf")]))
    _add_figure(
        base / "books" / "version-1" / "fulltext_index.sqlite3",
        document_key="book.pdf",
        page_index=2,
        label="2-1",
    )
    result = asyncio.run(pipeline.search("图 2-1 表示什么", "books"))
    trace = result["retrieval"]["trace"]
    assert trace["figure_locator"]["labels"] == ["2-1"]
    assert len(trace["figure_locator"]["chunk_ids"]) == 1
    assert trace["position"] is None
    assert result["sources"][0]["page_index"] == 2
    assert result["sources"][0]["score"] is None
    assert judge.batches == []


# ---------------------------------------------------------------- config ranges, citations, sections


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


def test_citation_plural_forms_and_opening_with_period() -> None:
    from deeptutor.services.rag.pipelines.library_search.citation import (
        citation_numbers,
        opens_with,
    )

    assert citation_numbers("see Corollaries 4.1 and 4.2, or Proposition 5.3.") == (
        ("corollary", "4.1"),
        ("corollary", "4.2"),
        ("proposition", "5.3"),
    )
    assert citation_numbers("由定理 2.3、2.4 与 (2.5) 式") == (
        ("theorem", "2.3"),
        ("theorem", "2.4"),
    )
    row = {"content": "## 3.2. Lemma Let x be", "section": None}
    assert opens_with(row, "lemma", "3.2")
    assert not opens_with(row, "theorem", "3.2"), "the kind must match"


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


# ---------------------------------------------------------------- overlap and trace visibility


def test_single_character_overlap_is_kept_two_or_more_removed() -> None:
    def joined(left: str, right: str) -> str:
        corpus = [_seg(1, left), _seg(2, right, j=1.5)]
        return build_windows(select_seeds([corpus[1]], count=3), corpus)[0]["text"].replace(
            "\n", ""
        )

    assert joined("前段文字$", "$种子文字") == "前段文字$$种子文字", (
        "a 1-character coincidence stays"
    )
    assert joined("前段文字甲乙", "甲乙种子文字") == "前段文字甲乙种子文字", (
        "2 characters are an overlap"
    )
    assert joined("前段文字abc", "abc种子文字") == "前段文字abc种子文字", (
        "3 characters are an overlap"
    )


def test_writer_projection_drops_trace_and_keeps_concept_coverage() -> None:
    from deeptutor.adapters.tm_service.contracts import RetrievalSourceItem
    from deeptutor.adapters.tm_service.retrieval_search_v5_runtime import classify_kb_search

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
