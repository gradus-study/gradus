"""Parse artefacts stay available when a new library has no index version directory."""

from __future__ import annotations

import asyncio
from concurrent.futures import ThreadPoolExecutor
import json
import multiprocessing
from pathlib import Path
import traceback
from types import SimpleNamespace

from deeptutor.knowledge.document_registry import (
    document_id_for_path,
    document_registry,
    move_library_document,
    register_library_document,
)
from deeptutor.knowledge.textless import textless_files
from deeptutor.services.rag.library_search_readers import read_documents
from deeptutor.services.rag.pipelines.library_search.book_catalog import TreeCatalogBuilder
from deeptutor.services.rag.pipelines.library_search.coverage import (
    LibrarySearchCoverageError,
)
from deeptutor.services.rag.pipelines.library_search.document_parsing import LibraryDocumentParser
from deeptutor.services.rag.pipelines.library_search.parse_signatures import (
    read_parse_signatures,
    write_parse_signatures,
)
import deeptutor.services.rag.pipelines.library_search.pipeline as library_search_pipeline
from deeptutor.services.rag.pipelines.library_search.pipeline import LibrarySearchPipeline
from deeptutor.services.rag.source_pages import (
    page_catalog,
    parse_artifacts_dir,
    parse_artifacts_lock,
)
from tests._support.library_seed import seed_library
from tests._support.pdf_fixtures import PDFBuilder
from tests._support.recognized_books import blank_pdf, recognize


def test_parse_signature_reader_rejects_non_mapping_documents_and_empty_write_is_noop(
    tmp_path: Path,
) -> None:
    artifacts = tmp_path / "parse_artifacts"
    artifacts.mkdir()
    signature_path = artifacts / "parse_signatures.json"
    signature_path.write_text(json.dumps({"version": 1, "documents": []}), encoding="utf-8")

    assert read_parse_signatures(artifacts) == {}

    signature_path.unlink()
    write_parse_signatures(artifacts, {})

    assert not signature_path.exists()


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
    pipeline = LibrarySearchPipeline(
        str(base),
        fts_pipeline=LibraryDocumentParser(str(base), cache_root=base.parent / "parse_cache"),
    )

    assert asyncio.run(pipeline.initialize("new-library", [str(source)]))
    document_id = document_id_for_path(metadata, "synthetic.pdf")
    assert not list(library_dir.glob("version-*"))

    artifacts = parse_artifacts_dir(library_dir)
    signatures = json.loads((artifacts / "parse_signatures.json").read_text(encoding="utf-8"))
    pages = json.loads((artifacts / "source_pages.json").read_text(encoding="utf-8"))
    assert document_id in signatures["documents"]
    assert {page["document_key"] for page in pages["pages"]} == {document_id}
    assert {page["page_label"] for page in page_catalog(artifacts)} == {"7", "8"}
    assert parsed.is_file()

    resource = SimpleNamespace(name="new-library", base_dir=base)
    catalog = TreeCatalogBuilder.build(resource)[0]
    assert [section.title for section in catalog[0].sections] == ["第一章 合成章节"]
    assert (
        TreeCatalogBuilder.document_page_count(
            resource,
            document_id,
            signatures["documents"][document_id]["source_digest"],
        )
        == 2
    )
    moved = raw / "renamed.pdf"
    move_library_document(metadata, document_id, "renamed.pdf")
    source.rename(moved)
    assert document_id_for_path(metadata, "renamed.pdf") == document_id
    moved_catalog = TreeCatalogBuilder.build(resource)[0]
    assert moved_catalog[0].document_key == document_id
    assert (
        TreeCatalogBuilder.document_page_count(
            resource,
            document_id,
            signatures["documents"][document_id]["source_digest"],
        )
        == 2
    )

    assert asyncio.run(pipeline.remove_document("new-library", "renamed.pdf"))
    signatures = json.loads((artifacts / "parse_signatures.json").read_text(encoding="utf-8"))
    pages = json.loads((artifacts / "source_pages.json").read_text(encoding="utf-8"))
    assert document_id not in signatures["documents"]
    assert not any(page["document_key"] == document_id for page in pages["pages"])


def test_concurrent_adds_keep_both_parse_artifact_documents(tmp_path: Path, library_search) -> None:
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

    def add(path: Path) -> None:
        pipeline = LibrarySearchPipeline(
            str(base),
            fts_pipeline=LibraryDocumentParser(str(base), cache_root=base.parent / "parse_cache"),
        )
        assert asyncio.run(pipeline.add_documents("concurrent-library", [str(path)]))

    with ThreadPoolExecutor(max_workers=2) as executor:
        list(executor.map(add, (first, second)))

    artifacts = parse_artifacts_dir(library_dir)
    signatures = json.loads((artifacts / "parse_signatures.json").read_text(encoding="utf-8"))
    pages = page_catalog(artifacts)
    ids = {document_id_for_path(metadata, name) for name in ("first.pdf", "second.pdf")}
    assert set(signatures["documents"]) == ids
    assert {page["document_key"] for page in pages} == ids


def test_failed_parse_does_not_register_document_or_parse_artifacts(
    tmp_path: Path, library_search
) -> None:
    base = tmp_path / "knowledge_bases"
    library_dir = base / "failed-library"
    raw = library_dir / "raw"
    raw.mkdir(parents=True)
    metadata = library_dir / "metadata.json"
    metadata.write_text(
        json.dumps({"library_search_label": library_search.fresh_label()}),
        encoding="utf-8",
    )
    source = raw / "broken.docx"
    source.write_bytes(b"not a document")
    pipeline = LibrarySearchPipeline(str(base))

    import pytest

    from deeptutor.services.parsing.types import ParserError

    with pytest.raises(ParserError, match="valid Office file"):
        asyncio.run(pipeline.initialize("failed-library", [str(source)]))

    assert document_registry(metadata) == {}
    artifacts = parse_artifacts_dir(library_dir)
    assert not (artifacts / "parse_signatures.json").exists()
    assert not (artifacts / "source_pages.json").exists()


def test_removing_never_indexed_file_is_a_noop(tmp_path: Path, library_search) -> None:
    library_dir = tmp_path / "never-indexed"
    seed_library(
        library_dir,
        library_search.fresh_label(),
        {"indexed.md": "Synthetic indexed content."},
    )
    pipeline = LibrarySearchPipeline(str(tmp_path))
    before = read_documents(library_dir)

    assert asyncio.run(pipeline.remove_document("never-indexed", "missing.txt"))
    assert before
    assert read_documents(library_dir) == before


def test_removing_from_a_library_missing_at_the_service_keeps_local_cleanup(
    tmp_path: Path, library_search, monkeypatch
) -> None:
    library_dir = tmp_path / "missing-service-library"
    seed_library(
        library_dir,
        library_search.fresh_label(),
        {"indexed.md": "Synthetic indexed content."},
    )
    parse_dir = parse_artifacts_dir(library_dir)
    parse_dir.mkdir(parents=True, exist_ok=True)
    document_id = document_id_for_path(library_dir / "metadata.json", "indexed.md")
    write_parse_signatures(
        parse_dir,
        {document_id: {"source_digest": "synthetic"}},
        replaced=set(),
        merge=True,
    )

    from deeptutor.services.rag.library_search_client import LibrarySearchServiceError

    class MissingService:
        async def remove_document(self, _payload):
            raise LibrarySearchServiceError("synthetic missing library", code="library_not_found")

    monkeypatch.setattr(library_search_pipeline, "library_search_client", lambda: MissingService())
    pipeline = LibrarySearchPipeline(str(tmp_path))

    assert asyncio.run(pipeline.remove_document(library_dir.name, "indexed.md"))
    signatures = json.loads((parse_dir / "parse_signatures.json").read_text(encoding="utf-8"))
    assert signatures["documents"] == {}


def test_textless_records_keep_raw_relative_paths(tmp_path: Path, library_search) -> None:
    base = tmp_path / "knowledge_bases"
    library_dir = base / "textless-library"
    raw = library_dir / "raw"
    raw.mkdir(parents=True)
    metadata = library_dir / "metadata.json"
    metadata.write_text(
        json.dumps({"library_search_label": library_search.fresh_label()}),
        encoding="utf-8",
    )
    source = raw / "blank.txt"
    source.write_text("", encoding="utf-8")
    pipeline = LibrarySearchPipeline(str(base))

    assert not asyncio.run(pipeline.add_documents("textless-library", [str(source)]))
    assert textless_files(library_dir) == {"blank.txt"}


def _merge_parse_record(storage_dir: str, offset: int) -> None:
    try:
        for index in range(200):
            key = f"document-{offset + index}"
            with parse_artifacts_lock(Path(storage_dir)):
                write_parse_signatures(
                    Path(storage_dir),
                    {key: {"source_digest": f"{index:064x}", "engine": "synthetic"}},
                    replaced={key},
                    merge=True,
                )
    except Exception:
        traceback.print_exc()
        raise


def test_cross_process_parse_artifact_merges_keep_all_entries(tmp_path: Path) -> None:
    storage_dir = tmp_path / "parse_artifacts"
    context = multiprocessing.get_context("spawn")
    processes = [
        context.Process(target=_merge_parse_record, args=(str(storage_dir), offset))
        for offset in range(0, 800, 200)
    ]
    for process in processes:
        process.start()
    for process in processes:
        process.join()
        assert process.exitcode == 0
    payload = json.loads((storage_dir / "parse_signatures.json").read_text())
    assert len(payload["documents"]) == 800


def test_parse_artifacts_follow_document_id_after_registry_move(
    tmp_path: Path, library_search
) -> None:
    library_dir = tmp_path / "moved-library"
    raw = library_dir / "raw"
    raw.mkdir(parents=True)
    metadata = library_dir / "metadata.json"
    metadata.write_text(
        json.dumps({"library_search_label": library_search.fresh_label()}),
        encoding="utf-8",
    )
    source = raw / "before.txt"
    source.write_text("moved synthetic passage", encoding="utf-8")
    _label, document_id = register_library_document(metadata, "before.txt")
    artifacts = parse_artifacts_dir(library_dir)
    artifacts.mkdir()
    write_parse_signatures(
        artifacts,
        {document_id: {"source_digest": "a" * 64, "engine": "markdown"}},
    )
    move_library_document(metadata, document_id, "after.txt")
    source.rename(raw / "after.txt")
    assert document_id_for_path(metadata, "after.txt") == document_id
    assert document_id in json.loads((artifacts / "parse_signatures.json").read_text())["documents"]
    import pytest

    with pytest.raises(KeyError):
        document_id_for_path(metadata, "missing.txt")
