"""Parse artefacts stay available when a new library has no index version directory."""

from __future__ import annotations

import asyncio
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
from types import SimpleNamespace

from deeptutor.knowledge.document_registry import register_library_document
from deeptutor.services.rag.pipelines.library_search.book_catalog import TreeCatalogBuilder
from deeptutor.services.rag.pipelines.library_search.fulltext_index.pipeline import FulltextIndex
from deeptutor.services.rag.pipelines.library_search.pipeline import LibrarySearchPipeline
from deeptutor.services.rag.source_pages import page_catalog, parse_artifacts_dir
from tests._support.pdf_fixtures import PDFBuilder
from tests._support.recognized_books import blank_pdf, recognize


def test_new_library_parse_artifacts_feed_catalog_and_page_lookup_then_remove(
    tmp_path: Path, library_search
) -> None:
    base = tmp_path / "knowledge_bases"
    library_dir = base / "new-library"
    raw = library_dir / "raw"
    raw.mkdir(parents=True)
    metadata = library_dir / "metadata.json"
    label = library_search.fresh_label()
    metadata.write_text(json.dumps({"library_search_label": label}), encoding="utf-8")
    (base / "kb_config.json").write_text(
        json.dumps(
            {
                "knowledge_bases": {
                    "new-library": {
                        "path": "new-library",
                        "rag_provider": "library_search",
                        "parse_policy": "cache_only",
                    }
                }
            }
        ),
        encoding="utf-8",
    )
    source = raw / "synthetic.pdf"
    labelled_pdf = PDFBuilder()
    labelled_pdf.add_page(width=200, height=200)
    labelled_pdf.add_page(width=200, height=200)
    labelled_pdf.labels = [{"startpage": 0, "style": "D", "firstpagenum": 7}]
    labelled_pdf.metadata = {"title": "Synthetic book"}
    source.write_bytes(labelled_pdf.to_bytes())
    library = SimpleNamespace(name="new-library", base=base, raw=raw)
    parsed = recognize(
        library,
        "synthetic.pdf",
        [
            {
                "page_index": 0,
                "blocks": [
                    {"kind": "heading", "text": "第一章 合成章节"},
                    {"kind": "text", "text": "合成页面正文。"},
                ],
            },
            {"page_index": 1, "blocks": [{"kind": "text", "text": "第二页合成正文。"}]},
        ],
        pdf=source,
    )
    register_library_document(metadata, "synthetic.pdf")
    pipeline = LibrarySearchPipeline(
        str(base),
        fts_pipeline=FulltextIndex(str(base), cache_root=base.parent / "parse_cache"),
    )

    assert asyncio.run(pipeline.initialize("new-library", [str(source)]))
    assert not list(library_dir.glob("version-*"))

    artifacts = parse_artifacts_dir(library_dir)
    signatures = json.loads((artifacts / "parse_signatures.json").read_text(encoding="utf-8"))
    pages = json.loads((artifacts / "source_pages.json").read_text(encoding="utf-8"))
    assert "synthetic.pdf" in signatures["documents"]
    assert {page["page_label"] for page in page_catalog(artifacts)} == {"7", "8"}
    assert parsed.is_file()

    resource = SimpleNamespace(name="new-library", base_dir=base)
    catalog = TreeCatalogBuilder.build(resource)[0]
    assert [section.title for section in catalog[0].sections] == ["第一章 合成章节"]
    assert TreeCatalogBuilder.document_page_count(
        resource,
        "synthetic.pdf",
        signatures["documents"]["synthetic.pdf"]["source_digest"],
    ) == 2

    assert asyncio.run(pipeline.remove_document("new-library", "synthetic.pdf"))
    signatures = json.loads((artifacts / "parse_signatures.json").read_text(encoding="utf-8"))
    pages = json.loads((artifacts / "source_pages.json").read_text(encoding="utf-8"))
    assert "synthetic.pdf" not in signatures["documents"]
    assert not any(page["document_key"] == "synthetic.pdf" for page in pages["pages"])


def test_concurrent_adds_keep_both_parse_artifact_documents(
    tmp_path: Path, library_search
) -> None:
    base = tmp_path / "knowledge_bases"
    library_dir = base / "concurrent-library"
    raw = library_dir / "raw"
    raw.mkdir(parents=True)
    metadata = library_dir / "metadata.json"
    label = library_search.fresh_label()
    metadata.write_text(json.dumps({"library_search_label": label}), encoding="utf-8")
    (base / "kb_config.json").write_text(
        json.dumps(
            {
                "knowledge_bases": {
                    "concurrent-library": {
                        "path": "concurrent-library",
                        "rag_provider": "library_search",
                        "parse_policy": "cache_only",
                    }
                }
            }
        ),
        encoding="utf-8",
    )
    first = raw / "first.pdf"
    second = raw / "second.pdf"
    first.write_bytes(blank_pdf(1, title="First synthetic book"))
    second.write_bytes(blank_pdf(1, title="Second synthetic book"))
    library = SimpleNamespace(name="concurrent-library", base=base, raw=raw)
    recognize(
        library,
        "first.pdf",
        [{"page_index": 0, "blocks": [{"kind": "text", "text": "第一份合成正文。"}]}],
        pdf=first,
    )
    recognize(
        library,
        "second.pdf",
        [{"page_index": 0, "blocks": [{"kind": "text", "text": "第二份合成正文。"}]}],
        pdf=second,
    )
    register_library_document(metadata, "first.pdf")
    register_library_document(metadata, "second.pdf")

    def add(path: Path) -> None:
        pipeline = LibrarySearchPipeline(
            str(base),
            fts_pipeline=FulltextIndex(str(base), cache_root=base.parent / "parse_cache"),
        )
        assert asyncio.run(pipeline.add_documents("concurrent-library", [str(path)]))

    with ThreadPoolExecutor(max_workers=2) as executor:
        list(executor.map(add, (first, second)))

    artifacts = parse_artifacts_dir(library_dir)
    signatures = json.loads((artifacts / "parse_signatures.json").read_text(encoding="utf-8"))
    pages = page_catalog(artifacts)
    assert set(signatures["documents"]) == {"first.pdf", "second.pdf"}
    assert {page["document_key"] for page in pages} == {"first.pdf", "second.pdf"}
