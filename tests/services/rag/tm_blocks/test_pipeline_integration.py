# MIT-licensed project file (not derived from DeepTutor sources).
from __future__ import annotations

import asyncio
import json
from pathlib import Path
import sqlite3

import pytest

from deeptutor.services.parsing import cache
from deeptutor.services.parsing.engines.factory import get_parser
from deeptutor.services.rag.pipelines.library_search.fulltext_index.pipeline import FulltextIndex
from deeptutor.services.rag.pipelines.library_search.fulltext_index.storage import (
    search_database,
)
from deeptutor.services.rag.tm_blocks import MinerUBlockAdapter
from tests._support.pdf_fixtures import PDFBuilder
from tests.services.rag._rag_index_support import parsing_pipeline, stored_rows


def test_chunks_and_search_results_expose_block_ids(tmp_path: Path, library_search) -> None:
    base = tmp_path / "knowledge_bases"
    raw = base / "books" / "raw"
    raw.mkdir(parents=True)
    source = raw / "blocks.md"
    source.write_text(
        "# Introduction\n\nfirst searchable block\n\n## Detail\n\nsecond searchable block",
        encoding="utf-8",
    )
    pipeline = parsing_pipeline(str(base))
    assert asyncio.run(pipeline.initialize("books", [str(source)]))

    stored = stored_rows(base / "books")
    rows = [(row["section"], row["block_ids"]) for row in stored]
    assert rows == [
        ("Introduction", ["p0-b0"]),
        ("Detail", ["p1-b0"]),
    ]

    result = asyncio.run(pipeline.search("second", "books"))
    assert result["sources"][0]["block_ids"] == ["p1-b0"]
    pipeline_result = asyncio.run(pipeline.search("second", "books"))
    assert pipeline_result["sources"][0]["block_ids"] == ["p1-b0"]


def test_mineru_page_load_reuses_tm_blocks_cache(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    kb_dir = tmp_path / "knowledge_bases" / "books"
    raw = kb_dir / "raw"
    raw.mkdir(parents=True)
    pdf_path = raw / "cached.pdf"
    with PDFBuilder() as pdf:
        page = pdf.add_page()
        page.text((72, 72), "cached page text")
        pdf.write(pdf_path)

    parser = get_parser("mineru")
    signature = parser.signature(parser.resolve_config()).hash()
    cache_root = tmp_path / "parse_cache"
    source_hash = cache.source_hash_from_path(pdf_path)
    workdir = cache.signature_dir(cache_root, source_hash, signature)
    workdir.mkdir(parents=True)
    (workdir / "doc.md").write_text("cached page text", encoding="utf-8")
    (workdir / "doc_content_list.json").write_text(
        json.dumps([{"page_idx": 0, "type": "text", "text": "cached page text"}]),
        encoding="utf-8",
    )
    cache.write_manifest(
        workdir,
        {
            "engine": "mineru",
            "signature": signature,
            "source_hash": source_hash,
        },
    )

    pipeline = FulltextIndex(
        str(tmp_path / "knowledge_bases"),
        cache_root=cache_root,
    )
    first = pipeline._load_mineru_pages(pdf_path, kb_dir)
    block_cache = cache_root / "tm_blocks"
    assert list(block_cache.rglob("mineru@2.json"))
    monkeypatch.setattr(
        MinerUBlockAdapter,
        "convert",
        lambda *_args, **_kwargs: pytest.fail("tm_blocks cache was not reused"),
    )
    second = pipeline._load_mineru_pages(pdf_path, kb_dir)
    assert [page.text for page in second] == [page.text for page in first]
