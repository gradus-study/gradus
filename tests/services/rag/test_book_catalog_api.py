"""The reader's read-only book catalog route.

The route serves the same tree catalog JEV searches by chapter, but without
the 80-section tree sample. All parse-cache fixtures are synthetic.
"""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

import asyncio
import json
from pathlib import Path
import threading
import time
from types import SimpleNamespace
from typing import Any

import pytest

pytest.importorskip("fastapi")
from fastapi import FastAPI
import httpx

from deeptutor.services.kb_visibility import KbRecordView
from deeptutor.services.rag import book_catalog_builds
from deeptutor.services.rag.pipelines.cheap_first.book_catalog import (
    TreeCatalogBuilder,
)
from deeptutor.services.rag.pipelines.tm_fts import storage
from tests._support.timing import HANG_GUARD_S, ManualClock, eventually

DIGEST = "b" * 64
KB = "books"
PDF_KEY = "synthetic.pdf"


@pytest.fixture(autouse=True)
def _keep_thread_results_observable(monkeypatch: pytest.MonkeyPatch):
    """Keep the test loop ticking while a catalog thread is awaited.

    ``BookCatalogBuilds._run_in_thread`` resolves its future with
    ``loop.call_soon_threadsafe``. On a normal loop that write wakes the
    selector; a sandbox that denies the loop's self-pipe write (EPERM) would
    only observe the completion at the next timer. The ticker is test-only
    scaffolding for such an environment and does not resolve anything itself.
    """
    from deeptutor.api.routers.knowledge import BookCatalogBuilds

    original = BookCatalogBuilds._run_in_thread.__func__

    @classmethod
    async def ticked(cls, call, *args):
        async def tick() -> None:
            while True:
                await asyncio.sleep(0.005)

        ticker = asyncio.ensure_future(tick())
        try:
            return await original(cls, call, *args)
        finally:
            ticker.cancel()

    monkeypatch.setattr(BookCatalogBuilds, "_run_in_thread", ticked)


def _block(kind: str, text: str, **extra: Any) -> dict[str, Any]:
    return {"kind": kind, "text": text, **extra}


def _page(index: int, blocks: list[dict[str, Any]]) -> dict[str, Any]:
    return {"page_index": index, "blocks": blocks}


def _seed_cache(
    cache_root: Path,
    pages: list[dict[str, Any]],
    *,
    digest: str = DIGEST,
    signature: str = "sig",
) -> None:
    target = cache_root / "tm_blocks" / digest / signature / "ovisocr@3.json"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(
        json.dumps({"source": {"file_name": PDF_KEY}, "pages": pages}, ensure_ascii=False),
        encoding="utf-8",
    )


def _raw_document(min_page: int = 0, max_page: int = 5) -> dict[str, Any]:
    """What ``_chunk_catalog`` really returns: no engine or parser signature.

    Those two fields live in ``parse_signatures.json`` and are attached by
    ``TreeCatalogBuilder``, so the fixture must not smuggle them in.
    """
    return {
        "document_key": PDF_KEY,
        "source_digest": DIGEST,
        "file_name": PDF_KEY,
        "min_page": min_page,
        "max_page": max_page,
    }


def _patch_catalog(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    *,
    raw: dict[str, Any],
    chunks: list[dict[str, Any]] | None = None,
    parser_signature: str = "sig",
    chunk_calls: list[int] | None = None,
) -> None:
    def paths(cls, _resource):
        return tmp_path, tmp_path, tmp_path

    def chunk_catalog(cls, _database):
        if chunk_calls is not None:
            chunk_calls.append(1)
        return [dict(raw)], list(chunks or [])

    monkeypatch.setattr(TreeCatalogBuilder, "_paths", classmethod(paths))
    monkeypatch.setattr(TreeCatalogBuilder, "_chunk_catalog", classmethod(chunk_catalog))
    # The index records which parse cache it used; ``build`` and
    # ``document_sections`` both attach it from this file.
    storage.write_parse_signatures(
        tmp_path,
        {
            str(raw["document_key"]): {
                "source_digest": str(raw["source_digest"]),
                "engine": "ovisocr",
                "parser_signature": parser_signature,
            }
        },
    )


def _seed_index_rows(tmp_path: Path, chunks: list[dict[str, Any]]) -> None:
    connection = storage.create_database(storage.database_path(tmp_path))
    try:
        by_key: dict[str, list[dict[str, Any]]] = {}
        for chunk in chunks:
            by_key.setdefault(str(chunk["document_key"]), []).append(chunk)
        for key, rows in by_key.items():
            storage.replace_document(connection, document_key=key, chunks=rows)
        connection.commit()
    finally:
        connection.close()


def _app(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> FastAPI:
    from deeptutor.api.routers import knowledge

    raw_dir = tmp_path / "knowledge_bases" / KB / "raw"
    raw_dir.mkdir(parents=True)
    monkeypatch.setattr(knowledge, "_resolve_kb_raw_dir", lambda _name: raw_dir)
    # Multi-user resolution is exercised by the acceptance suite; here the
    # resource only has to name the library the build reads.
    monkeypatch.setattr(
        knowledge,
        "resolve_kb",
        lambda _name: SimpleNamespace(name=KB, base_dir=raw_dir.parent.parent),
    )
    app = FastAPI()
    app.include_router(knowledge.router, prefix="/api")
    return app


def _get(app: FastAPI, path: str, **params: str) -> httpx.Response:
    async def run() -> httpx.Response:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            return await client.get(path, params=params)

    return asyncio.run(run())


def _toc_book_pages() -> list[dict[str, Any]]:
    """A TOC page, then two body chapters with one section each."""
    return [
        _page(
            0,
            [
                _block("heading", "目录"),
                _block("text", "第一章 总则 ..... 3"),
                _block("text", "第二章 过程 ..... 5"),
            ],
        ),
        _page(1, [_block("text", "第一节 开端 ..... 3")]),
        _page(
            2,
            [
                _block("furniture", "第一章"),
                _block("furniture", "合成主题"),
                _block("heading", "第一节 | 合成小节"),
            ],
        ),
        _page(3, [_block("text", "合成正文一。")]),
        _page(
            4,
            [
                _block("furniture", "第二章"),
                _block("furniture", "另一主题"),
                _block("heading", "第一节 | 另一小节"),
            ],
        ),
        _page(5, [_block("text", "合成正文二。")]),
    ]


def test_pdf_book_returns_chapters_and_sections_one_based_and_from_the_built_tree(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _patch_catalog(monkeypatch, tmp_path, raw=_raw_document())
    _seed_cache(tmp_path, _toc_book_pages())
    app = _app(tmp_path, monkeypatch)

    response = _get(app, f"/api/knowledge-bases/{KB}/book-catalog", document_key=PDF_KEY)

    assert response.status_code == 200, response.text
    assert response.headers["cache-control"] == "private, no-store"
    assert response.headers["x-content-type-options"] == "nosniff"
    body = response.json()
    assert body["kb_name"] == KB
    assert body["document_key"] == PDF_KEY
    assert body["page_count"] == 6
    assert body["source"] == "tree_catalog"
    assert body["truncated"] is False
    assert [section["level"] for section in body["sections"]] == [1, 2, 1, 2]
    for section in body["sections"]:
        assert section["start_page"] <= section["end_page"]

    # TreeSection pages are 0-based page indexes; the route exposes 1-based
    # pages, so the first chapter opening on index 2 is page 3.
    chapters = [section for section in body["sections"] if section["level"] == 1]
    assert [(item["title"], item["start_page"], item["end_page"]) for item in chapters] == [
        ("第一章 合成主题", 3, 4),
        ("第二章 另一主题", 5, 6),
    ]
    assert body["sections"][1]["title"] == "第一节 | 合成小节"
    assert body["sections"][1]["start_page"] == 3

    # The response is the tree ``build`` produced (only shifted to 1-based),
    # so JEV's chapter search and the reader's TOC cannot diverge.
    documents, _storage, _database = TreeCatalogBuilder.build(object())
    assert [
        (section.level, section.start_page, section.end_page) for section in documents[0].sections
    ] == [
        (item["level"], item["start_page"] - 1, item["end_page"] - 1) for item in body["sections"]
    ]


def test_pdf_outline_wins_and_is_reported_as_the_catalog_source(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A synthetic embedded outline replaces inference and names its source."""
    from tests._support.pdf_fixtures import PDFBuilder

    _patch_catalog(monkeypatch, tmp_path, raw=_raw_document())
    _seed_cache(tmp_path, _toc_book_pages())
    app = _app(tmp_path, monkeypatch)
    raw_dir = tmp_path / "knowledge_bases" / KB / "raw"
    pdf = PDFBuilder()
    for _ in range(6):
        pdf.add_page()
    pdf.outline = [
        [1, "Synthetic Chapter One", 1],
        [2, "Synthetic Section One", 2],
        [1, "Synthetic Chapter Two", 4],
        [2, "Synthetic Section Two", 5],
    ]
    pdf.write(str(raw_dir / PDF_KEY))

    response = _get(app, f"/api/knowledge-bases/{KB}/book-catalog", document_key=PDF_KEY)
    cached = _get(app, f"/api/knowledge-bases/{KB}/book-catalog", document_key=PDF_KEY)

    assert response.status_code == 200, response.text
    assert cached.status_code == 200, cached.text
    body = response.json()
    assert cached.json() == body
    assert body["source"] == "pdf_outline"
    assert [
        (item["level"], item["title"], item["start_page"], item["end_page"])
        for item in body["sections"]
    ] == [
        (1, "Synthetic Chapter One", 1, 3),
        (2, "Synthetic Section One", 2, 3),
        (1, "Synthetic Chapter Two", 4, 6),
        (2, "Synthetic Section Two", 5, 6),
    ]


def test_whole_book_fallback_is_reported_as_no_catalog(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _patch_catalog(monkeypatch, tmp_path, raw=_raw_document(max_page=2))
    app = _app(tmp_path, monkeypatch)

    response = _get(app, f"/api/knowledge-bases/{KB}/book-catalog", document_key=PDF_KEY)

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["sections"] == []
    assert body["source"] == "none"
    assert body["truncated"] is False
    # No ``source_pages.json``: the last searchable page plus one is all the
    # index can prove.
    assert body["page_count"] == 3


def test_an_untrustworthy_catalog_is_reported_as_no_catalog(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Five chapters on five consecutive pages of a long book are running
    headers, so the builder clears the catalog; the route must then answer
    with its normal empty shape, not an error or a partial list."""
    _patch_catalog(monkeypatch, tmp_path, raw=_raw_document(max_page=79))
    pages = [
        _page(
            index,
            [
                _block("furniture", f"Chapter {index + 1}"),
                _block("heading", f"Synthetic Topic {index + 1}"),
                _block("text", "Synthetic prose that belongs to the chapter opening."),
            ],
        )
        for index in range(5)
    ]
    _seed_cache(tmp_path, pages)
    app = _app(tmp_path, monkeypatch)

    response = _get(app, f"/api/knowledge-bases/{KB}/book-catalog", document_key=PDF_KEY)

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["source"] == "none"
    assert body["sections"] == []
    assert body["truncated"] is False
    # No ``source_pages.json``: the last indexed page plus one.
    assert body["page_count"] == 80


def test_a_real_single_section_book_is_not_the_whole_book_fallback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pages = [_page(0, [_block("heading", "唯一章节")])]
    pages.extend(_page(index, [_block("text", f"正文 {index}")]) for index in range(1, 6))
    _patch_catalog(monkeypatch, tmp_path, raw=_raw_document())
    _seed_cache(tmp_path, pages)
    app = _app(tmp_path, monkeypatch)

    response = _get(app, f"/api/knowledge-bases/{KB}/book-catalog", document_key=PDF_KEY)

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["source"] == "tree_catalog"
    assert body["sections"] == [{"title": "唯一章节", "level": 2, "start_page": 1, "end_page": 6}]


def test_a_single_section_titled_like_the_file_but_partial_is_real(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A file-named heading that starts mid-document is not the engine fallback."""
    pages = [
        _page(0, [_block("text", "封面")]),
        _page(1, [_block("text", "前言")]),
        _page(2, [_block("heading", PDF_KEY)]),
        _page(3, [_block("text", "正文")]),
        _page(4, [_block("text", "正文")]),
        _page(5, [_block("text", "正文")]),
    ]
    _patch_catalog(monkeypatch, tmp_path, raw=_raw_document())
    _seed_cache(tmp_path, pages)
    app = _app(tmp_path, monkeypatch)

    response = _get(app, f"/api/knowledge-bases/{KB}/book-catalog", document_key=PDF_KEY)

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["source"] == "tree_catalog"
    assert body["sections"] == [{"title": PDF_KEY, "level": 2, "start_page": 3, "end_page": 6}]


def test_eighty_one_headings_are_returned_in_full_over_the_eighty_section_catalog_cap(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pages = [_page(index, [_block("heading", f"主题 {index}")]) for index in range(81)]
    _patch_catalog(monkeypatch, tmp_path, raw=_raw_document(max_page=80))
    _seed_cache(tmp_path, pages)
    app = _app(tmp_path, monkeypatch)

    cached, _storage, _database = TreeCatalogBuilder.build(object())
    assert len(cached[0].sections) == 80

    response = _get(app, f"/api/knowledge-bases/{KB}/book-catalog", document_key=PDF_KEY)

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["source"] == "tree_catalog"
    assert body["truncated"] is False
    assert len(body["sections"]) == 81
    assert body["sections"][-1]["title"] == "主题 80"


def test_more_than_eighty_sections_are_not_truncated(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pages = [_page(index, [_block("heading", f"主题 {index}")]) for index in range(100)]
    _patch_catalog(monkeypatch, tmp_path, raw=_raw_document(max_page=99))
    _seed_cache(tmp_path, pages)
    app = _app(tmp_path, monkeypatch)

    cached, _storage, _database = TreeCatalogBuilder.build(object())
    # 100 headings, no chapter nodes: the sampler keeps exactly the cap.
    assert len(cached[0].sections) == 80

    response = _get(app, f"/api/knowledge-bases/{KB}/book-catalog", document_key=PDF_KEY)

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["source"] == "tree_catalog"
    assert body["truncated"] is False
    assert len(body["sections"]) == 100
    assert body["sections"][0] == {
        "title": "主题 0",
        "level": 2,
        "start_page": 1,
        "end_page": 1,
    }
    assert body["sections"][-1]["title"] == "主题 99"
    assert body["sections"][-1]["end_page"] == 100


def test_chapter_nodes_beyond_the_cap_are_returned_in_full(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """30 chapters and 60 sections: the sampled catalog keeps 80, the route all 90."""
    pages: list[dict[str, Any]] = []
    for index in range(30):
        base = index * 3
        pages.append(
            _page(
                base,
                [
                    _block("furniture", f"第{index + 1}章"),
                    _block("furniture", f"主题{index}"),
                ],
            )
        )
        pages.append(_page(base + 1, [_block("heading", f"第1节 | 小节{index}A")]))
        pages.append(_page(base + 2, [_block("heading", f"第2节 | 小节{index}B")]))
    _patch_catalog(monkeypatch, tmp_path, raw=_raw_document(max_page=89))
    _seed_cache(tmp_path, pages)
    app = _app(tmp_path, monkeypatch)

    cached, _storage, _database = TreeCatalogBuilder.build(object())
    assert len(cached[0].sections) == 80

    response = _get(app, f"/api/knowledge-bases/{KB}/book-catalog", document_key=PDF_KEY)

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["truncated"] is False
    assert len(body["sections"]) == 90
    assert sum(1 for item in body["sections"] if item["level"] == 1) == 30


def test_the_hard_section_bound_truncates_and_flags_the_response(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pages = [_page(index, [_block("heading", f"主题 {index}")]) for index in range(2005)]
    _patch_catalog(monkeypatch, tmp_path, raw=_raw_document(max_page=2004))
    _seed_cache(tmp_path, pages)
    app = _app(tmp_path, monkeypatch)

    response = _get(app, f"/api/knowledge-bases/{KB}/book-catalog", document_key=PDF_KEY)

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["truncated"] is True
    assert len(body["sections"]) == 2000
    assert body["sections"][-1]["title"] == "主题 1999"


def test_falling_back_to_the_sampled_catalog_is_flagged_truncated(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pages = [_page(index, [_block("heading", f"主题 {index}")]) for index in range(100)]
    _patch_catalog(monkeypatch, tmp_path, raw=_raw_document(max_page=99))
    _seed_cache(tmp_path, pages)

    def no_page_map(cls, _document, _chunks, _cache_root=None):
        return []

    monkeypatch.setattr(TreeCatalogBuilder, "page_map_sections", classmethod(no_page_map))
    app = _app(tmp_path, monkeypatch)

    response = _get(app, f"/api/knowledge-bases/{KB}/book-catalog", document_key=PDF_KEY)

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["source"] == "tree_catalog"
    assert body["truncated"] is True
    assert len(body["sections"]) == 80


def test_sampled_fallback_catalog_still_passes_through_the_quality_gate(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The 80-entry sample is judged by the catalog gate before it is served."""
    pages = [
        _page(index, [_block("text", "Synthetic front-matter prose.")])
        for index in range(5)
    ]
    pages += [
        _page(
            index,
            [
                _block("heading", f"Chapter {index - 4} Synthetic Topic {index - 4}"),
                _block("text", "Synthetic prose that belongs to the chapter opening."),
            ],
        )
        for index in range(5, 85)
    ]
    _patch_catalog(monkeypatch, tmp_path, raw=_raw_document(max_page=89))
    _seed_cache(tmp_path, pages)

    def no_page_map(cls, _document, _chunks, _cache_root=None):
        return []

    monkeypatch.setattr(TreeCatalogBuilder, "page_map_sections", classmethod(no_page_map))
    app = _app(tmp_path, monkeypatch)

    response = _get(app, f"/api/knowledge-bases/{KB}/book-catalog", document_key=PDF_KEY)

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["source"] == "none"
    assert body["sections"] == []
    assert body["truncated"] is False


def test_page_count_comes_from_the_source_page_catalog(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Trailing pages with no searchable chunk still count."""
    pages = [_page(index, [_block("heading", f"章节 {index}")]) for index in range(3)]
    _patch_catalog(monkeypatch, tmp_path, raw=_raw_document(max_page=2))
    _seed_cache(tmp_path, pages)
    (tmp_path / "source_pages.json").write_text(
        json.dumps(
            {
                "schema_version": 1,
                "pages": [
                    {
                        "document_key": PDF_KEY,
                        "source_digest": DIGEST,
                        "page_index": index,
                        "page_count": 6,
                    }
                    for index in range(6)
                ],
            }
        ),
        encoding="utf-8",
    )
    app = _app(tmp_path, monkeypatch)

    response = _get(app, f"/api/knowledge-bases/{KB}/book-catalog", document_key=PDF_KEY)

    assert response.status_code == 200, response.text
    assert response.json()["page_count"] == 6


def test_the_parse_signature_selects_the_cache_the_index_was_built_from(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Two caches for one digest: the signed one wins over the sorted first."""
    _patch_catalog(
        monkeypatch,
        tmp_path,
        raw=_raw_document(max_page=1),
        parser_signature="zz-sig",
    )
    _seed_cache(
        tmp_path,
        [
            _page(0, [_block("heading", "旧缓存章节")]),
            _page(1, [_block("text", "旧正文")]),
        ],
        signature="aa-old",
    )
    _seed_cache(
        tmp_path,
        [
            _page(0, [_block("heading", "索引章节")]),
            _page(1, [_block("text", "新正文")]),
        ],
        signature="zz-sig",
    )
    app = _app(tmp_path, monkeypatch)

    response = _get(app, f"/api/knowledge-bases/{KB}/book-catalog", document_key=PDF_KEY)

    assert response.status_code == 200, response.text
    assert [item["title"] for item in response.json()["sections"]] == ["索引章节"]
    documents, _storage, _database = TreeCatalogBuilder.build(object())
    assert [section.title for section in documents[0].sections] == ["索引章节"]


def test_unknown_document_key_is_a_generic_404_without_a_second_chunk_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    chunk_calls: list[int] = []
    _patch_catalog(
        monkeypatch,
        tmp_path,
        raw=_raw_document(),
        chunk_calls=chunk_calls,
    )
    _seed_cache(tmp_path, _toc_book_pages())
    app = _app(tmp_path, monkeypatch)

    response = _get(
        app,
        f"/api/knowledge-bases/{KB}/book-catalog",
        document_key="../../secret.pdf",
    )

    assert response.status_code == 404
    assert response.json() == {"detail": "Document not found"}
    # Only ``build`` read the chunks; the missing key stopped there.
    assert len(chunk_calls) == 1


def test_a_knowledge_base_without_an_index_is_the_generic_422(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An unindexed KB has no catalog to answer with; that is a build failure."""

    def missing(cls, _resource):
        raise FileNotFoundError("no published tm_fts version")

    monkeypatch.setattr(TreeCatalogBuilder, "_paths", classmethod(missing))
    app = _app(tmp_path, monkeypatch)

    response = _get(app, f"/api/knowledge-bases/{KB}/book-catalog", document_key=PDF_KEY)

    assert response.status_code == 422
    assert response.json()["detail"] == KbRecordView.GENERIC_CATALOG_ERROR
    # Only a timeout is worth asking again; a broken build is permanent.
    assert "retry-after" not in response.headers
    assert "tm_fts" not in response.text


def test_a_slow_catalog_build_is_a_retryable_503(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[int] = []

    def slow(cls, _resource, _document_key):
        calls.append(1)
        time.sleep(0.1)
        return None

    monkeypatch.setattr(TreeCatalogBuilder, "document_sections", classmethod(slow))
    monkeypatch.setattr(TreeCatalogBuilder, "BUILD_TIMEOUT_SECONDS", 0.01)
    app = _app(tmp_path, monkeypatch)

    async def get_and_settle() -> httpx.Response:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            response = await client.get(
                f"/api/knowledge-bases/{KB}/book-catalog",
                params={"document_key": PDF_KEY},
            )
            # The timed-out build was shielded and is still running; let it
            # finish inside this loop so its registry entry is dropped.
            await asyncio.sleep(0.2)
            return response

    response = asyncio.run(get_and_settle())

    assert response.status_code == 503
    assert response.headers["retry-after"] == "10"
    assert response.json()["detail"] == KbRecordView.GENERIC_CATALOG_ERROR
    assert len(calls) == 1


def test_the_503_contract_declares_the_detail_body(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The OpenAPI contract must describe the JSON the route really returns."""
    app = _app(tmp_path, monkeypatch)

    operation = app.openapi()["paths"]["/api/knowledge-bases/{kb_name}/book-catalog"]["get"]
    schema = operation["responses"]["503"]["content"]["application/json"]["schema"]

    assert schema == {
        "properties": {"detail": {"type": "string"}},
        "required": ["detail"],
        "type": "object",
    }


def test_concurrent_requests_share_one_catalog_build(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _patch_catalog(monkeypatch, tmp_path, raw=_raw_document())
    _seed_cache(tmp_path, _toc_book_pages())
    calls: list[int] = []
    real = TreeCatalogBuilder.document_sections

    def slow(cls, resource, document_key):
        calls.append(1)
        # Long enough that the second request arrives mid-build.
        time.sleep(0.2)
        return real(resource, document_key)

    monkeypatch.setattr(TreeCatalogBuilder, "document_sections", classmethod(slow))
    app = _app(tmp_path, monkeypatch)

    async def get_twice() -> list[httpx.Response]:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            return await asyncio.gather(
                client.get(
                    f"/api/knowledge-bases/{KB}/book-catalog",
                    params={"document_key": PDF_KEY},
                ),
                client.get(
                    f"/api/knowledge-bases/{KB}/book-catalog",
                    params={"document_key": PDF_KEY},
                ),
            )

    responses = asyncio.run(get_twice())

    assert [response.status_code for response in responses] == [200, 200]
    assert len(calls) == 1


def test_two_documents_of_one_library_build_only_their_own_catalog(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Opening one book must not build the complete catalog of every book."""
    calls: list[str] = []

    def slow(cls, _resource, document_key):
        calls.append(document_key)
        time.sleep(0.2)
        # A section-located document keeps the route off the page-count path.
        return SimpleNamespace(
            document=SimpleNamespace(
                parse_state=None,
                max_page=0,
                source_digest=DIGEST,
            ),
            sections=(),
            truncated=False,
        )

    monkeypatch.setattr(TreeCatalogBuilder, "document_sections", classmethod(slow))
    app = _app(tmp_path, monkeypatch)

    async def get_both() -> list[httpx.Response]:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            return await asyncio.gather(
                client.get(
                    f"/api/knowledge-bases/{KB}/book-catalog",
                    params={"document_key": "first.pdf"},
                ),
                client.get(
                    f"/api/knowledge-bases/{KB}/book-catalog",
                    params={"document_key": "second.pdf"},
                ),
            )

    responses = asyncio.run(get_both())

    assert [response.status_code for response in responses] == [200, 200]
    assert [response.json()["document_key"] for response in responses] == [
        "first.pdf",
        "second.pdf",
    ]
    # Each document was read on its own; neither request scanned the library.
    assert sorted(calls) == ["first.pdf", "second.pdf"]


def test_a_timed_out_build_keeps_its_slot_and_a_retry_joins_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The thread keeps its slot after the waiter gives up; retries join it."""
    from deeptutor.api.routers.knowledge import BookCatalogBuilds

    calls: list[str] = []
    started = threading.Event()
    release = threading.Event()

    def slow(cls, resource, _document_key):
        calls.append(resource.name)
        started.set()
        release.wait(HANG_GUARD_S)
        return resource.name

    monkeypatch.setattr(TreeCatalogBuilder, "document_sections", classmethod(slow))
    monkeypatch.setattr(BookCatalogBuilds, "MAX_CONCURRENT_BUILDS", 1)
    first = SimpleNamespace(name="first-library", base_dir=tmp_path / "first")
    second = SimpleNamespace(name="second-library", base_dir=tmp_path / "second")

    async def run() -> None:
        builds = BookCatalogBuilds()
        with pytest.raises(TimeoutError):
            await builds.build(first, PDF_KEY, timeout=0.05)
        await eventually(started.is_set)
        assert started.is_set()
        # The waiter timed out, but the worker still owns the only slot.
        assert builds._running != {}

        # A retry for the same book joins that worker instead of adding one.
        with pytest.raises(TimeoutError):
            await builds.build(first, PDF_KEY, timeout=0.05)
        assert calls == ["first-library"]

        # Another library cannot start while the slow worker holds the slot.
        with pytest.raises(TimeoutError):
            await builds.build(second, PDF_KEY, timeout=HANG_GUARD_S)
        assert calls == ["first-library"]

        # The same-key retry joins the shared worker; its delayed freshness
        # read must finish before the worker is released.
        joined = asyncio.ensure_future(builds.build(first, PDF_KEY, timeout=HANG_GUARD_S))
        await asyncio.sleep(0.05)
        release.set()
        assert await joined == "first-library"
        assert calls == ["first-library"]
        # Once the thread returned, its slot is free for another library.
        assert await builds.build(second, PDF_KEY, timeout=HANG_GUARD_S) == "second-library"
        assert calls == ["first-library", "second-library"]

    try:
        asyncio.run(run())
    finally:
        release.set()


def test_a_raising_shared_build_is_evicted_and_not_reused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from deeptutor.api.routers.knowledge import BookCatalogBuilds

    calls: list[int] = []

    def explode(cls, _resource, _document_key):
        calls.append(1)
        raise OSError("lost the catalog database")

    monkeypatch.setattr(TreeCatalogBuilder, "document_sections", classmethod(explode))
    resource = SimpleNamespace(name=KB, base_dir=tmp_path / "library")

    async def run() -> None:
        builds = BookCatalogBuilds()
        with pytest.raises(OSError):
            await builds.build(resource, PDF_KEY, timeout=HANG_GUARD_S)
        assert builds._running == {}

        # The failed answer is not cached as a shared result.
        with pytest.raises(OSError):
            await builds.build(resource, PDF_KEY, timeout=HANG_GUARD_S)
        assert len(calls) == 2

    asyncio.run(run())


def test_concurrent_builds_are_capped(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from deeptutor.api.routers.knowledge import BookCatalogBuilds

    calls: list[str] = []
    started = threading.Event()
    release = threading.Event()

    def slow(cls, resource, _document_key):
        calls.append(resource.name)
        started.set()
        release.wait(HANG_GUARD_S)
        return resource.name

    monkeypatch.setattr(TreeCatalogBuilder, "document_sections", classmethod(slow))
    monkeypatch.setattr(BookCatalogBuilds, "MAX_CONCURRENT_BUILDS", 1)
    first = SimpleNamespace(name="first-library", base_dir=tmp_path / "first")
    second = SimpleNamespace(name="second-library", base_dir=tmp_path / "second")

    async def run() -> None:
        builds = BookCatalogBuilds()
        running = asyncio.ensure_future(builds.build(first, PDF_KEY, timeout=HANG_GUARD_S))
        await eventually(started.is_set)
        assert started.is_set()

        # A third library cannot start another worker while the cap is full.
        with pytest.raises(TimeoutError):
            await builds.build(second, PDF_KEY, timeout=HANG_GUARD_S)
        assert calls == ["first-library"]

        release.set()
        assert await running == "first-library"
        assert await builds.build(second, PDF_KEY, timeout=HANG_GUARD_S) == "second-library"

    try:
        asyncio.run(run())
    finally:
        release.set()


def test_a_retry_after_a_timeout_joins_the_running_build(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _patch_catalog(monkeypatch, tmp_path, raw=_raw_document())
    _seed_cache(tmp_path, _toc_book_pages())
    calls: list[int] = []
    real = TreeCatalogBuilder.document_sections

    def slow(cls, resource, document_key):
        calls.append(1)
        time.sleep(0.3)
        return real(resource, document_key)

    monkeypatch.setattr(TreeCatalogBuilder, "document_sections", classmethod(slow))
    monkeypatch.setattr(TreeCatalogBuilder, "BUILD_TIMEOUT_SECONDS", 0.05)
    app = _app(tmp_path, monkeypatch)

    async def get_timeout_then_retry() -> tuple[httpx.Response, httpx.Response]:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            first = await client.get(
                f"/api/knowledge-bases/{KB}/book-catalog",
                params={"document_key": PDF_KEY},
            )
            # The first request gave up, but its build did not stop; the retry
            # waits on that same build instead of starting another.
            monkeypatch.setattr(TreeCatalogBuilder, "BUILD_TIMEOUT_SECONDS", 10.0)
            second = await client.get(
                f"/api/knowledge-bases/{KB}/book-catalog",
                params={"document_key": PDF_KEY},
            )
            return first, second

    first, second = asyncio.run(get_timeout_then_retry())

    assert first.status_code == 503
    assert first.headers["retry-after"] == "10"
    assert second.status_code == 200, second.text
    assert second.json()["source"] == "tree_catalog"
    assert len(calls) == 1


def test_a_same_named_library_in_another_root_does_not_share_a_build(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """KB names repeat per user, so the library root has to key the build."""
    from deeptutor.api.routers.knowledge import BookCatalogBuilds

    calls: list[str] = []

    def slow(cls, resource, _document_key):
        calls.append(str(resource.base_dir))
        time.sleep(0.2)
        return str(resource.base_dir)

    monkeypatch.setattr(TreeCatalogBuilder, "document_sections", classmethod(slow))
    mine = SimpleNamespace(name=KB, base_dir=tmp_path / "user-a")
    theirs = SimpleNamespace(name=KB, base_dir=tmp_path / "user-b")

    async def build_both() -> list[str]:
        builds = BookCatalogBuilds()
        return list(
            await asyncio.gather(
                builds.build(mine, PDF_KEY, timeout=HANG_GUARD_S),
                builds.build(theirs, PDF_KEY, timeout=HANG_GUARD_S),
            )
        )

    catalogs = asyncio.run(build_both())

    # Each account parsed its own book instead of joining the other's build.
    assert catalogs == [str(mine.base_dir), str(theirs.base_dir)]
    assert sorted(calls) == [str(mine.base_dir), str(theirs.base_dir)]


def test_one_resource_still_shares_its_own_build(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from deeptutor.api.routers.knowledge import BookCatalogBuilds

    calls: list[int] = []

    def slow(cls, _resource, _document_key):
        calls.append(1)
        time.sleep(0.2)
        return "catalog"

    monkeypatch.setattr(TreeCatalogBuilder, "document_sections", classmethod(slow))
    resource = SimpleNamespace(name=KB, base_dir=tmp_path / "user-a")

    async def build_twice() -> list[str]:
        builds = BookCatalogBuilds()
        return list(
            await asyncio.gather(
                builds.build(resource, PDF_KEY, timeout=HANG_GUARD_S),
                builds.build(resource, PDF_KEY, timeout=HANG_GUARD_S),
            )
        )

    assert asyncio.run(build_twice()) == ["catalog", "catalog"]
    assert len(calls) == 1


def test_a_finished_build_is_forgotten_so_the_next_request_builds_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[int] = []
    _patch_catalog(monkeypatch, tmp_path, raw=_raw_document())
    _seed_cache(tmp_path, _toc_book_pages())
    real = TreeCatalogBuilder.document_sections

    def counting(cls, resource, document_key):
        calls.append(1)
        return real(resource, document_key)

    monkeypatch.setattr(TreeCatalogBuilder, "document_sections", classmethod(counting))
    app = _app(tmp_path, monkeypatch)

    async def get_twice() -> tuple[httpx.Response, httpx.Response]:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            first = await client.get(
                f"/api/knowledge-bases/{KB}/book-catalog",
                params={"document_key": PDF_KEY},
            )
            # The finished entry must not cache its result.
            assert app.state.book_catalog_builds._running == {}
            second = await client.get(
                f"/api/knowledge-bases/{KB}/book-catalog",
                params={"document_key": PDF_KEY},
            )
            return first, second

    first, second = asyncio.run(get_twice())

    assert [first.status_code, second.status_code] == [200, 200]
    assert len(calls) == 2


def test_a_persisted_catalog_is_served_without_a_worker(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The second reader answers from the per-document file, not a build."""
    chunks = [
        {
            "document_key": PDF_KEY,
            "source_digest": DIGEST,
            "file_name": PDF_KEY,
            "page_index": 0,
            "locator_kind": "section",
            "section": "安装",
            "content": "合成正文一。",
        },
        {
            "document_key": PDF_KEY,
            "source_digest": DIGEST,
            "file_name": PDF_KEY,
            "page_index": 0,
            "locator_kind": "section",
            "section": "配置",
            "content": "合成正文二。",
        },
    ]
    _patch_catalog(
        monkeypatch,
        tmp_path,
        raw=_raw_document(max_page=0),
        chunks=chunks,
    )
    _seed_index_rows(tmp_path, chunks)
    app = _app(tmp_path, monkeypatch)

    first = _get(app, f"/api/knowledge-bases/{KB}/book-catalog", document_key=PDF_KEY)
    assert first.status_code == 200, first.text
    assert [item["title"] for item in first.json()["sections"]] == ["安装", "配置"]
    assert len(list(tmp_path.glob("p1b11d_document_catalog_*.json"))) == 1

    def explode(cls, *_args):
        raise AssertionError("a cached reader catalog must not start a worker")

    monkeypatch.setattr(TreeCatalogBuilder, "document_sections", classmethod(explode))
    second = _get(app, f"/api/knowledge-bases/{KB}/book-catalog", document_key=PDF_KEY)

    assert second.status_code == 200, second.text
    assert second.json()["sections"] == first.json()["sections"]
    assert app.state.book_catalog_builds._running == {}


def test_a_rule_version_bump_makes_the_persisted_catalog_a_miss(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A rules change must not keep serving the old persisted chapter list."""
    from deeptutor.services.rag.pipelines.cheap_first import book_catalog

    chunks = [
        {
            "document_key": PDF_KEY,
            "source_digest": DIGEST,
            "file_name": PDF_KEY,
            "page_index": 0,
            "locator_kind": "section",
            "section": "安装",
            "content": "合成正文。",
        }
    ]
    chunk_calls: list[int] = []
    _patch_catalog(
        monkeypatch,
        tmp_path,
        raw=_raw_document(max_page=0),
        chunks=chunks,
        chunk_calls=chunk_calls,
    )
    _seed_index_rows(tmp_path, chunks)
    app = _app(tmp_path, monkeypatch)

    first = _get(app, f"/api/knowledge-bases/{KB}/book-catalog", document_key=PDF_KEY)
    assert first.status_code == 200, first.text
    builds_after_first = len(chunk_calls)
    path = next(tmp_path.glob("p1b11d_document_catalog_*.json"))
    assert json.loads(path.read_text(encoding="utf-8"))["rule_version"] == (
        book_catalog._CATALOG_RULE_VERSION
    )

    bumped = book_catalog._CATALOG_RULE_VERSION + 1
    monkeypatch.setattr(book_catalog, "_CATALOG_RULE_VERSION", bumped)

    second = _get(app, f"/api/knowledge-bases/{KB}/book-catalog", document_key=PDF_KEY)

    assert second.status_code == 200, second.text
    # The stale file was a miss, so the route had to rebuild and overwrite it.
    assert len(chunk_calls) > builds_after_first
    assert json.loads(path.read_text(encoding="utf-8"))["rule_version"] == bumped


def test_markdown_sections_have_no_pages_and_no_chapter_nodes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    chunks = [
        {
            "document_key": "guide.md",
            "source_digest": DIGEST,
            "locator_kind": "section",
            "section": "安装",
            "page_index": None,
            "content": "合成正文一。",
        },
        {
            "document_key": "guide.md",
            "source_digest": DIGEST,
            "locator_kind": "section",
            "section": "配置",
            "page_index": None,
            "content": "合成正文二。",
        },
    ]
    raw = {
        "document_key": "guide.md",
        "source_digest": DIGEST,
        "file_name": "guide.md",
        "min_page": 0,
        "max_page": 0,
    }
    _patch_catalog(monkeypatch, tmp_path, raw=raw, chunks=chunks)
    app = _app(tmp_path, monkeypatch)

    response = _get(app, f"/api/knowledge-bases/{KB}/book-catalog", document_key="guide.md")

    assert response.status_code == 200, response.text
    body = response.json()
    # A section locator has no physical page, so pages stay null rather than
    # inventing the synthetic section index build() would use.
    assert body["page_count"] is None
    assert body["source"] == "tree_catalog"
    assert body["truncated"] is False
    assert body["sections"] == [
        {"title": "安装", "level": 2, "start_page": None, "end_page": None},
        {"title": "配置", "level": 2, "start_page": None, "end_page": None},
    ]


def test_a_legacy_markdown_index_without_a_locator_kind_does_not_crash(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Chunks written before ``locator_kind`` existed must not fail the route."""
    chunks = [
        {
            "document_key": "guide.md",
            "source_digest": DIGEST,
            "locator_kind": None,
            "section": "安装",
            "page_index": None,
            "content": "合成正文。",
        }
    ]
    raw = {
        "document_key": "guide.md",
        "source_digest": DIGEST,
        "file_name": "guide.md",
        "min_page": 0,
        "max_page": 0,
    }
    _patch_catalog(monkeypatch, tmp_path, raw=raw, chunks=chunks)
    app = _app(tmp_path, monkeypatch)

    response = _get(app, f"/api/knowledge-bases/{KB}/book-catalog", document_key="guide.md")

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["source"] == "none"
    assert body["sections"] == []


def test_a_wedged_build_is_abandoned_and_its_slot_is_reclaimed(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A build past the hard deadline must not hold the only slot forever."""
    from deeptutor.api.routers.knowledge import BookCatalogBuilds

    started = threading.Event()
    release = threading.Event()

    def blocking(cls, resource, _document_key):
        if resource.name == "stuck-library":
            started.set()
            release.wait(HANG_GUARD_S)
            return "late"
        return "fresh"

    monkeypatch.setattr(TreeCatalogBuilder, "document_sections", classmethod(blocking))
    monkeypatch.setattr(BookCatalogBuilds, "MAX_CONCURRENT_BUILDS", 1)
    clock = ManualClock()
    clock.install(monkeypatch, book_catalog_builds)
    stuck = SimpleNamespace(name="stuck-library", base_dir=tmp_path / "stuck")
    fresh = SimpleNamespace(name="fresh-library", base_dir=tmp_path / "fresh")

    async def run() -> None:
        builds = BookCatalogBuilds()
        with caplog.at_level("WARNING"):
            with pytest.raises(TimeoutError):
                await builds.build(stuck, PDF_KEY, timeout=0.01)
            await eventually(started.is_set)
            assert started.is_set()
            clock.advance(builds.BUILD_HARD_DEADLINE_SECONDS)
            # The stuck build is older than the hard deadline: its slot is
            # free again even though its thread has not returned.
            builds._expire_stale()
            builds._expire_stale()
            assert await builds.build(fresh, PDF_KEY, timeout=HANG_GUARD_S) == "fresh"
            await asyncio.sleep(0)
            assert builds._running == {}
            assert builds._active == 0

    try:
        asyncio.run(run())
    finally:
        release.set()

    abandoned = [record for record in caplog.records if "Abandoning" in record.message]
    assert len(abandoned) == 1
    assert "stuck-library" in abandoned[0].message
    assert PDF_KEY in abandoned[0].message


def test_a_late_result_from_an_abandoned_build_does_not_corrupt_the_registry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from deeptutor.api.routers.knowledge import BookCatalogBuilds

    first_started = threading.Event()
    first_release = threading.Event()
    second_started = threading.Event()
    second_release = threading.Event()
    calls = {"count": 0}

    def blocking(cls, _resource, _document_key):
        calls["count"] += 1
        if calls["count"] == 1:
            first_started.set()
            first_release.wait(HANG_GUARD_S)
            return "late"
        second_started.set()
        second_release.wait(HANG_GUARD_S)
        return "replacement"

    monkeypatch.setattr(TreeCatalogBuilder, "document_sections", classmethod(blocking))
    monkeypatch.setattr(BookCatalogBuilds, "MAX_CONCURRENT_BUILDS", 1)
    clock = ManualClock()
    clock.install(monkeypatch, book_catalog_builds)
    resource = SimpleNamespace(name=KB, base_dir=tmp_path / "library")

    async def run() -> None:
        builds = BookCatalogBuilds()
        with pytest.raises(TimeoutError):
            await builds.build(resource, PDF_KEY, timeout=0.01)
        await eventually(first_started.is_set)
        assert first_started.is_set()
        clock.advance(builds.BUILD_HARD_DEADLINE_SECONDS)

        builds._expire_stale()
        assert builds._active == 0
        replacement = asyncio.ensure_future(builds.build(resource, PDF_KEY, timeout=HANG_GUARD_S))
        await eventually(second_started.is_set)
        assert second_started.is_set()
        assert builds._active == 1

        # The abandoned thread returns late; its completion must not free the
        # replacement's slot or drop its registry entry.
        first_release.set()
        await asyncio.sleep(0.1)
        assert builds._active == 1
        assert list(builds._running) == [(str(resource.base_dir), KB, PDF_KEY)]

        second_release.set()
        assert await replacement == "replacement"
        await asyncio.sleep(0)
        assert builds._running == {}
        assert builds._active == 0

    try:
        asyncio.run(run())
    finally:
        first_release.set()
        second_release.set()


def test_page_count_reads_share_a_small_bound(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A page-count burst must not spawn one thread per request."""
    from deeptutor.api.routers.knowledge import BookCatalogBuilds

    started = threading.Event()
    release = threading.Event()
    calls: list[str] = []

    def blocking(cls, _resource, document_key, _source_digest):
        calls.append(document_key)
        started.set()
        release.wait(HANG_GUARD_S)
        return 12

    monkeypatch.setattr(TreeCatalogBuilder, "document_page_count", classmethod(blocking))
    monkeypatch.setattr(BookCatalogBuilds, "MAX_CONCURRENT_PAGE_COUNTS", 2)
    resource = SimpleNamespace(name=KB, base_dir=tmp_path / "library")

    async def run() -> None:
        builds = BookCatalogBuilds()
        with pytest.raises(TimeoutError):
            await builds.page_count(resource, "first.pdf", DIGEST, timeout=0.01)
        await eventually(started.is_set)
        assert started.is_set()
        with pytest.raises(TimeoutError):
            await builds.page_count(resource, "second.pdf", DIGEST, timeout=0.01)
        # Both slots are held by threads that have not returned; a third
        # request is refused without starting another thread.
        with pytest.raises(TimeoutError):
            await builds.page_count(resource, "third.pdf", DIGEST, timeout=0.01)
        assert sorted(calls) == ["first.pdf", "second.pdf"]
        assert builds._page_counts == 2

        # The slot is held by the real thread, not by the waiter's timeout:
        # it returns only after both workers finish.
        release.set()
        await eventually(lambda: builds._page_counts == 0)
        assert builds._page_counts == 0

    try:
        asyncio.run(run())
    finally:
        release.set()


def test_a_wedged_page_count_is_abandoned_and_its_slot_is_reclaimed(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A page-count read past the hard deadline must not hold its slot forever."""
    from deeptutor.api.routers.knowledge import BookCatalogBuilds

    started = threading.Event()
    release = threading.Event()

    def blocking(cls, _resource, document_key, _source_digest):
        if document_key == "stuck.pdf":
            started.set()
            release.wait(HANG_GUARD_S)
            return 12
        return 34

    monkeypatch.setattr(TreeCatalogBuilder, "document_page_count", classmethod(blocking))
    monkeypatch.setattr(BookCatalogBuilds, "MAX_CONCURRENT_PAGE_COUNTS", 1)
    clock = ManualClock()
    clock.install(monkeypatch, book_catalog_builds)
    resource = SimpleNamespace(name=KB, base_dir=tmp_path / "library")

    async def run() -> None:
        builds = BookCatalogBuilds()
        with caplog.at_level("WARNING"):
            with pytest.raises(TimeoutError):
                await builds.page_count(resource, "stuck.pdf", DIGEST, timeout=0.01)
            await eventually(started.is_set)
            assert started.is_set()
            # The waiter returned at its own timeout, but the thread may still
            # be merely slow, so its slot is held.
            assert builds._page_counts == 1
            clock.advance(builds.PAGE_COUNT_HARD_DEADLINE_SECONDS)
            # Past the hard deadline the slot is reclaimed even though the
            # thread has not returned.
            builds._expire_stale()
            builds._expire_stale()
            assert builds._page_counts == 0
            assert builds._page_count_runs == {}
            # The reclaimed slot is usable by the next reader immediately.
            assert await builds.page_count(resource, "fresh.pdf", DIGEST, timeout=HANG_GUARD_S) == 34

    try:
        asyncio.run(run())
    finally:
        release.set()

    abandoned = [record for record in caplog.records if "Abandoning" in record.message]
    assert len(abandoned) == 1
    assert "page count" in abandoned[0].message
    assert "stuck.pdf" in abandoned[0].message


def test_a_late_page_count_result_is_discarded(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An abandoned read's late result must not touch the replacement slot."""
    from deeptutor.api.routers.knowledge import BookCatalogBuilds

    first_started = threading.Event()
    first_release = threading.Event()
    second_started = threading.Event()
    second_release = threading.Event()

    def blocking(cls, _resource, document_key, _source_digest):
        if document_key == "first.pdf":
            first_started.set()
            first_release.wait(HANG_GUARD_S)
            return 12
        second_started.set()
        second_release.wait(HANG_GUARD_S)
        return 34

    monkeypatch.setattr(TreeCatalogBuilder, "document_page_count", classmethod(blocking))
    monkeypatch.setattr(BookCatalogBuilds, "MAX_CONCURRENT_PAGE_COUNTS", 1)
    clock = ManualClock()
    clock.install(monkeypatch, book_catalog_builds)
    resource = SimpleNamespace(name=KB, base_dir=tmp_path / "library")

    async def run() -> None:
        builds = BookCatalogBuilds()
        with pytest.raises(TimeoutError):
            await builds.page_count(resource, "first.pdf", DIGEST, timeout=0.01)
        await eventually(first_started.is_set)
        assert first_started.is_set()
        clock.advance(builds.PAGE_COUNT_HARD_DEADLINE_SECONDS)

        wedged = next(iter(builds._page_count_runs.values()))
        builds._expire_stale()
        await eventually(lambda: wedged.task.cancelled())
        assert wedged.abandoned is True
        # The abandoned coroutine is cancelled, so the thread's late delivery
        # reaches a done future and is dropped.
        assert wedged.task.cancelled() is True
        assert builds._page_counts == 0

        replacement = asyncio.ensure_future(
            builds.page_count(resource, "second.pdf", DIGEST, timeout=HANG_GUARD_S)
        )
        await eventually(second_started.is_set)
        assert second_started.is_set()
        assert builds._page_counts == 1

        # The abandoned thread returns late; its completion must not free the
        # replacement's slot or drop its registry entry.
        first_release.set()
        await asyncio.sleep(0.1)
        assert builds._page_counts == 1
        assert len(builds._page_count_runs) == 1

        second_release.set()
        assert await replacement == 34
        await asyncio.sleep(0)
        assert builds._page_counts == 0
        assert builds._page_count_runs == {}

    try:
        asyncio.run(run())
    finally:
        first_release.set()
        second_release.set()


def test_the_route_answers_503_with_retry_after_when_slots_are_full(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from deeptutor.api.routers.knowledge import BookCatalogBuilds

    started = threading.Event()
    release = threading.Event()

    def blocking(cls, _resource, _document_key):
        started.set()
        release.wait(HANG_GUARD_S)
        return None

    monkeypatch.setattr(TreeCatalogBuilder, "document_sections", classmethod(blocking))
    monkeypatch.setattr(BookCatalogBuilds, "MAX_CONCURRENT_BUILDS", 1)
    app = _app(tmp_path, monkeypatch)

    async def run() -> None:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            first = asyncio.ensure_future(
                client.get(
                    f"/api/knowledge-bases/{KB}/book-catalog",
                    params={"document_key": "first.pdf"},
                )
            )
            await eventually(started.is_set)
            assert started.is_set()
            second = await client.get(
                f"/api/knowledge-bases/{KB}/book-catalog",
                params={"document_key": "second.pdf"},
            )
            assert second.status_code == 503
            assert second.headers["retry-after"] == "10"
            assert second.json()["detail"] == KbRecordView.GENERIC_CATALOG_ERROR
            release.set()
            # The first build returns ``None``, which the route reports as a
            # missing document; the point here is that its slot was released.
            done = await first
            assert done.status_code == 404

    try:
        asyncio.run(run())
    finally:
        release.set()


def test_run_in_thread_resolves_and_propagates_without_polling() -> None:
    from deeptutor.api.routers.knowledge import BookCatalogBuilds

    async def run() -> None:
        assert await BookCatalogBuilds._run_in_thread(lambda: {"value": 7}) == {"value": 7}

        def explode() -> None:
            raise OSError("worker failed")

        with pytest.raises(OSError, match="worker failed"):
            await BookCatalogBuilds._run_in_thread(explode)

    asyncio.run(run())


def test_run_in_thread_drops_a_worker_that_finishes_after_cancellation() -> None:
    from deeptutor.api.routers.knowledge import BookCatalogBuilds

    release = threading.Event()

    def slow() -> str:
        release.wait(HANG_GUARD_S)
        return "late"

    async def run() -> None:
        task = asyncio.ensure_future(BookCatalogBuilds._run_in_thread(slow))
        await asyncio.sleep(0.02)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        # The worker finishes with no waiter; dropping the result must not
        # raise on the loop thread.
        release.set()
        await asyncio.sleep(0.1)

    try:
        asyncio.run(run())
    finally:
        release.set()
