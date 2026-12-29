# MIT-licensed project file (not derived from DeepTutor sources).
from __future__ import annotations

import asyncio
import json
from pathlib import Path
import shutil
import sqlite3
import threading
from types import SimpleNamespace

import pytest

from deeptutor.knowledge.document_registry import document_id_for_path
from deeptutor.services.parsing import cache
from deeptutor.services.parsing.engines.factory import get_parser
from deeptutor.services.rag.factory import (
    get_pipeline,
    list_pipelines,
    normalize_provider_name,
)
from deeptutor.services.rag.pipelines.library_search.fulltext_index.pipeline import (
    FulltextIndex,
    FulltextIndexCacheMiss,
    FulltextIndexNeedsMineruParse,
)
from deeptutor.services.rag.pipelines.library_search.fulltext_index.storage import (
    CHUNK_OVERLAP,
    CHUNK_SIZE,
    SCHEMA_VERSION,
    FtsStorageError,
    adjacent_chunks,
    chunk_page,
    search_database,
)
from deeptutor.services.rag.pipelines.library_search.fulltext_index.tokenizer import tokenize
from deeptutor.services.rag.service import RAGService
from tests._support.pdf_fixtures import PDFBuilder
from tests.services.rag._rag_index_support import parsing_pipeline, stored_rows

DIGEST_A = "a" * 64
DIGEST_B = "b" * 64


def _document(
    *,
    key: str,
    digest: str,
    page_index: int,
    page_label: str,
    text: str,
) -> SimpleNamespace:
    return SimpleNamespace(
        text=text,
        metadata={
            "file_name": Path(key).name,
            "document_key": key,
            "source_digest": digest,
            "source_schema_version": 1,
            "page_index": page_index,
            "page": page_index + 1,
            "page_label": page_label,
            "page_status": "searchable",
        },
    )


def _documents(path: Path, _kb_dir: Path) -> list[SimpleNamespace]:
    name = path.name
    if name == "complex.pdf":
        return [
            _document(
                key=name,
                digest=DIGEST_A,
                page_index=6,
                page_label="7",
                text="共形映射保持角度不变。conformal mapping preserves angles.",
            )
        ]
    if name == "linear.pdf":
        return [
            _document(
                key=name,
                digest=DIGEST_B,
                page_index=23,
                page_label="11",
                text="The eigenvalues are scalars associated with a linear operator.",
            )
        ]
    return [
        _document(
            key=name,
            digest=("c" if name == "alpha.pdf" else "d") * 64,
            page_index=0,
            page_label="1",
            text="alpha" if name == "alpha.pdf" else "gamma",
        )
    ]


def _build(tmp_path: Path) -> tuple[FulltextIndex, Path]:
    pipeline = FulltextIndex(str(tmp_path / "knowledge_bases"), document_loader=_documents)
    assert asyncio.run(
        pipeline.initialize("books", [str(tmp_path / "complex.pdf"), str(tmp_path / "linear.pdf")])
    )
    return pipeline, tmp_path / "knowledge_bases" / "books"


def _service_build(tmp_path: Path):
    base = tmp_path / "knowledge_bases"
    kb_dir = base / "books"
    raw = kb_dir / "raw"
    raw.mkdir(parents=True)
    for name in ("complex.pdf", "linear.pdf"):
        (raw / name).write_bytes(b"%PDF synthetic loader input")
    pipeline = parsing_pipeline(str(base), document_loader=_documents)
    assert asyncio.run(pipeline.initialize("books", [str(path) for path in sorted(raw.iterdir())]))
    return pipeline, kb_dir


def test_the_fulltext_index_is_not_an_engine_of_its_own(tmp_path: Path) -> None:
    assert "fulltext_index" not in {item["id"] for item in list_pipelines()}
    assert normalize_provider_name("fulltext_index") == "library_search"
    assert get_pipeline("fulltext_index", kb_base_dir=str(tmp_path)).__class__.__name__ == (
        "LibrarySearchPipeline"
    )


def test_tokenizer_uses_chinese_bigrams_and_lowercase_words() -> None:
    assert tokenize("共形映射 EigenValues boxes classes quizzes churches dishes 42 α β ε かな") == [
        "共形",
        "形映",
        "映射",
        "eigenvalue",
        "box",
        "class",
        "quizz",
        "church",
        "dish",
        "42",
        "α",
        "β",
        "ε",
        "かな",
    ]
    assert tokenize("eigenvalue") == tokenize("eigenvalues")
    assert tokenize("glass") == ["glass"]
    assert tokenize("A矩阵B") == ["a", "矩阵", "b"]
    assert tokenize("eigenvalues αβ Ωmega") == ["eigenvalue", "αβ", "ωmega"]


def test_page_chunks_are_about_800_chars_with_100_char_overlap() -> None:
    chunks = chunk_page("x" * 1700)
    assert CHUNK_SIZE == 800
    assert CHUNK_OVERLAP == 100
    assert [len(chunk) for chunk in chunks] == [800, 800, 300]
    assert chunks[0][-100:] == chunks[1][:100]
    assert chunks[1][-100:] == chunks[2][:100]


def test_chinese_english_and_document_filter_keep_page_provenance(
    tmp_path: Path,
    library_search,
) -> None:
    pipeline, kb_dir = _service_build(tmp_path)
    complex_id = document_id_for_path(kb_dir / "metadata.json", "complex.pdf")

    chinese = asyncio.run(pipeline.search("共形映射", "books"))
    assert chinese["provider"] == "library_search"
    assert chinese["content"], chinese
    source = chinese["sources"][0]
    assert source["file_name"] == "complex.pdf"
    assert source["document_key"] == "complex.pdf"
    assert source["source_digest"] == DIGEST_A
    assert source["page_index"] == 6
    assert source["page"] == 7
    assert source["page_label"] == "7"
    assert source["section"] is None
    assert source["locator_kind"] == "page"
    assert "共形映射" in source["snippet"]

    english = asyncio.run(pipeline.search("eigenvalue", "books"))
    assert english["sources"][0]["file_name"] == "linear.pdf"
    plural = asyncio.run(pipeline.search("eigenvalues", "books"))
    assert plural["sources"][0]["file_name"] == "linear.pdf"

    filtered = asyncio.run(
        pipeline.search(
            "eigenvalue conformal",
            "books",
            document_keys=["linear.pdf"],
        )
    )
    assert filtered["sources"]
    assert {source["document_key"] for source in filtered["sources"]} == {"linear.pdf"}
    assert not asyncio.run(pipeline.search("eigenvalue", "books", document_keys=[]))["sources"]

    catalog = json.loads((kb_dir / "parse_artifacts" / "source_pages.json").read_text())
    complex_page = next(page for page in catalog["pages"] if page["document_key"] == complex_id)
    assert complex_page["page"] == 7
    assert complex_page["page_index"] == 6
    assert complex_page["page_label"] == "7"


def test_adjacent_chunks_anchor_by_chunk_id_not_duplicate_content(tmp_path: Path) -> None:
    base = tmp_path / "knowledge_bases"
    raw = base / "books" / "raw"
    raw.mkdir(parents=True)
    source = raw / "duplicate.md"
    source.write_text("source", encoding="utf-8")

    def loader(path: Path, _kb_dir: Path) -> list[SimpleNamespace]:
        return [
            _document(
                key=path.name,
                digest=DIGEST_A,
                page_index=0,
                page_label="1",
                text=text,
            )
            for text in ("anchor duplicate", "anchor duplicate", "target")
        ]

    pipeline = FulltextIndex(str(base), document_loader=loader)
    assert asyncio.run(pipeline.initialize("books", [str(source)]))
    db_path = base / "books" / "version-1" / "fulltext_index.sqlite3"
    anchors = search_database(db_path, "anchor", top_k=10)
    second_anchor = max(anchors, key=lambda row: row["chunk_id"])
    first_chunk_id = min(row["chunk_id"] for row in anchors)

    neighbors = adjacent_chunks(db_path, [second_anchor])

    assert [(row["side"], row["chunk_id"], row["content"]) for row in neighbors] == [
        ("prev", first_chunk_id, "anchor duplicate"),
        ("next", second_anchor["chunk_id"] + 1, "target"),
    ]
    assert all(isinstance(row["chunk_id"], int) for row in anchors)
    assert (
        adjacent_chunks(
            db_path,
            [{**second_anchor, "document_key": "other.md"}],
        )
        == []
    )


def test_real_fts_query_matches_han_bigram_in_mixed_phrase(tmp_path: Path, library_search) -> None:
    base = tmp_path / "knowledge_bases"
    raw = base / "books" / "raw"
    raw.mkdir(parents=True)
    source = raw / "matrix.md"
    source.write_text("source", encoding="utf-8")

    def loader(path: Path, kb_dir: Path) -> list[SimpleNamespace]:
        return [
            SimpleNamespace(
                text="设A为矩阵，讨论特征值。",
                metadata={
                    "file_name": path.name,
                    "document_key": path.relative_to(kb_dir / "raw").as_posix(),
                    "source_digest": DIGEST_A,
                    "section": "Matrix",
                    "locator_kind": "section",
                },
            )
        ]

    pipeline = parsing_pipeline(str(base), document_loader=loader)
    assert asyncio.run(pipeline.initialize("books", [str(source)]))
    result = asyncio.run(pipeline.search("矩阵", "books"))
    assert result["sources"]
    assert "设A为矩阵" in result["sources"][0]["snippet"]


def test_remove_document_requires_exact_relative_key_not_basename(
    tmp_path: Path, library_search
) -> None:
    base = tmp_path / "knowledge_bases"
    raw = base / "books" / "raw"
    first = raw / "a" / "book.md"
    second = raw / "b" / "book.md"
    first.parent.mkdir(parents=True)
    second.parent.mkdir(parents=True)
    first.write_text("first", encoding="utf-8")
    second.write_text("second", encoding="utf-8")

    def loader(path: Path, kb_dir: Path) -> list[SimpleNamespace]:
        key = path.relative_to(kb_dir / "raw").as_posix()
        return [
            SimpleNamespace(
                text=f"{key} shared searchable content",
                metadata={
                    "file_name": path.name,
                    "document_key": key,
                    "source_digest": DIGEST_A if key.startswith("a/") else DIGEST_B,
                    "source_schema_version": 1,
                    "page_index": 0,
                    "page": 1,
                    "page_label": "1",
                    "page_status": "searchable",
                },
            )
        ]

    pipeline = parsing_pipeline(str(base), document_loader=loader)
    assert asyncio.run(pipeline.initialize("books", [str(first), str(second)]))
    second_id = document_id_for_path(base / "books" / "metadata.json", "b/book.md")
    assert asyncio.run(pipeline.remove_document("books", "a/book.md"))

    result = asyncio.run(pipeline.search("shared", "books"))
    assert {source["document_key"] for source in result["sources"]} == {"b/book.md"}
    assert {row["document_key"] for row in stored_rows(base / "books")} == {second_id}
    catalog = json.loads((base / "books" / "parse_artifacts" / "source_pages.json").read_text())
    assert {page["document_key"] for page in catalog["pages"]} == {second_id}


def test_and_then_or_fallback_and_empty_results(tmp_path: Path, library_search) -> None:
    base = tmp_path / "knowledge_bases"
    pipeline = parsing_pipeline(str(base), document_loader=_documents)
    raw = base / "books" / "raw"
    raw.mkdir()
    for name in ("alpha.pdf", "gamma.pdf"):
        (raw / name).write_bytes(b"%PDF synthetic loader input")
    assert asyncio.run(
        pipeline.initialize("books", [str(raw / "alpha.pdf"), str(raw / "gamma.pdf")])
    )

    result = asyncio.run(pipeline.search("alpha gamma", "books", top_k=5))
    assert {source["document_key"] for source in result["sources"]} == {
        "alpha.pdf",
        "gamma.pdf",
    }
    for query in ("", "not-present-anywhere"):
        empty = asyncio.run(pipeline.search(query, "books"))
        assert empty["sources"] == []
        assert empty["content"] == ""
        assert empty["answer"] == ""


def test_schema_uses_unicode61_not_trigram(tmp_path: Path) -> None:
    _pipeline, kb_dir = _build(tmp_path)
    db_path = kb_dir / "version-1" / "fulltext_index.sqlite3"
    with sqlite3.connect(db_path) as connection:
        schema = connection.execute(
            "SELECT sql FROM sqlite_master WHERE name = 'chunks_fts'"
        ).fetchone()[0]
        version = connection.execute("PRAGMA user_version").fetchone()[0]
        journal_mode = connection.execute("PRAGMA journal_mode").fetchone()[0]
        busy_timeout = connection.execute("PRAGMA busy_timeout").fetchone()[0]
    assert "tokenize='unicode61'" in schema
    assert "trigram" not in schema.lower()
    assert version == SCHEMA_VERSION == 9
    assert journal_mode.lower() == "wal"
    assert busy_timeout == 5000


def test_markdown_and_text_use_null_pages_and_section_locators(
    tmp_path: Path, library_search
) -> None:
    base_dir = tmp_path / "knowledge_bases"
    raw = base_dir / "notes" / "raw"
    raw.mkdir(parents=True)
    markdown = raw / "guide.md"
    markdown.write_text(
        "# Introduction\n\nAlpha documentation.\n\n## Detail\n\nGamma values and eigenvalues.\n",
        encoding="utf-8",
    )
    text = raw / "plain.txt"
    text.write_text("Standalone notes about β and かな.", encoding="utf-8")

    pipeline = parsing_pipeline(str(base_dir), kb_name="notes")
    assert asyncio.run(pipeline.initialize("notes", [str(markdown), str(text)]))

    detail = asyncio.run(pipeline.search("Gamma", "notes"))
    source = detail["sources"][0]
    assert source["file_name"] == "guide.md"
    assert source["page"] is None
    assert source["page_index"] is None
    assert source["section"] == "Detail"
    assert source["locator_kind"] == "section"

    for query in ("β", "かな"):
        result = asyncio.run(pipeline.search(query, "notes"))
        assert result["sources"][0]["document_key"] == "plain.txt"
        assert result["sources"][0]["locator_kind"] == "section"
        assert result["sources"][0]["page"] is None

    rows = [
        (row["page"], row["page_index"], row["section"], row["locator_kind"])
        for row in stored_rows(base_dir / "notes")
        if row["file_name"] == "guide.md"
    ]
    assert rows
    assert all(row[0] is None and row[1] is None and row[3] == "section" for row in rows)
    assert {row[2] for row in rows} == {"Introduction", "Detail"}
    catalog = json.loads((base_dir / "notes" / "parse_artifacts" / "source_pages.json").read_text())
    assert catalog["pages"] == []


def test_docx_uses_active_parser_and_heading_sections(tmp_path: Path, library_search) -> None:
    base_dir = tmp_path / "knowledge_bases"
    raw = base_dir / "office" / "raw"
    raw.mkdir(parents=True)
    docx = raw / "lesson.docx"
    docx.write_bytes(b"not a real docx; parser is injected")

    class ParseService:
        def __init__(self) -> None:
            self.calls: list[Path] = []

        def parse(self, path: Path) -> SimpleNamespace:
            self.calls.append(path)
            return SimpleNamespace(
                markdown="# Welcome\n\nEvidence text.\n\n## Exercises\n\nResidue theorem.",
                blocks=[],
            )

    parser = ParseService()
    pipeline = parsing_pipeline(str(base_dir), kb_name="office", parse_service=parser)
    assert asyncio.run(pipeline.initialize("office", [str(docx)]))
    result = asyncio.run(pipeline.search("residue", "office"))
    assert parser.calls == [docx]
    assert result["sources"][0]["page"] is None
    assert result["sources"][0]["section"] == "Exercises"


def test_fulltext_index_delete_removes_storage(
    tmp_path: Path,
    library_search,
) -> None:
    from tests.services.rag._rag_index_support import service_status

    pipeline, kb_dir = _service_build(tmp_path)
    assert asyncio.run(pipeline.search("linear", "books"))["provider"] == "library_search"
    status = service_status(kb_dir)
    assert status["fulltext_available"] is True
    assert status["fulltext_schema_version"] == SCHEMA_VERSION

    assert asyncio.run(pipeline.delete("books")) is True
    assert service_status(kb_dir)["document_count"] == 0
    assert not (kb_dir / "parse_artifacts" / "source_pages.json").exists()


def test_outdated_tokenizer_schema_requires_rebuild(tmp_path: Path) -> None:
    pipeline, kb_dir = _build(tmp_path)
    db_path = kb_dir / "version-1" / "fulltext_index.sqlite3"
    with sqlite3.connect(db_path) as connection:
        connection.execute("PRAGMA user_version=2")
        connection.commit()
    meta_path = kb_dir / "version-1" / "meta.json"
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    meta["schema_version"] = 2
    meta_path.write_text(json.dumps(meta), encoding="utf-8")

    result = asyncio.run(pipeline.search("eigenvalue", "books"))
    assert result["error_type"] == "needs_reindex"
    assert result["needs_reindex"] is True
    assert "outdated" in result["error"]
    assert "rebuild" in result["error"].lower()
    assert result["sources"] == []


def test_remove_document_old_schema_raises_structured_reindex_without_mutation(
    tmp_path: Path,
) -> None:
    from deeptutor.services.rag.pipelines.library_search.fulltext_index.storage import (
        NeedsReindexError,
    )

    _builder, kb_dir = _build(tmp_path)
    storage_dir = kb_dir / "version-1"
    db_path = storage_dir / "fulltext_index.sqlite3"
    with sqlite3.connect(db_path) as connection:
        connection.execute("PRAGMA user_version=3")
        connection.commit()
    protected = [
        db_path,
        storage_dir / "source_pages.json",
        storage_dir / "meta.json",
    ]
    before = {path: path.read_bytes() for path in protected}
    pipeline = get_pipeline("library_search", kb_base_dir=str(tmp_path / "knowledge_bases"))

    with pytest.raises(NeedsReindexError) as exc_info:
        asyncio.run(pipeline.remove_document("books", "complex.pdf"))

    error = exc_info.value
    assert error.error_type == "fts_schema_mismatch"
    assert error.needs_reindex is True
    assert error.to_detail() == {
        "error_type": "fts_schema_mismatch",
        "needs_reindex": True,
        "message": error.message,
    }
    for path, content in before.items():
        assert path.read_bytes() == content


def test_building_meta_without_sentinel_is_not_used_for_incremental_remove(
    tmp_path: Path,
) -> None:
    pipeline, kb_dir = _build(tmp_path)
    ready = kb_dir / "version-1"
    building = kb_dir / "version-2"
    shutil.copytree(ready, building)
    meta = json.loads((building / "meta.json").read_text(encoding="utf-8"))
    meta.update({"version": "version-2", "state": "building"})
    (building / "meta.json").write_text(json.dumps(meta), encoding="utf-8")
    assert not (building / ".building.json").exists()
    building_db = building / "fulltext_index.sqlite3"
    before = building_db.read_bytes()

    assert asyncio.run(pipeline.remove_document("books", "complex.pdf")) is True

    assert building_db.read_bytes() == before
    with sqlite3.connect(ready / "fulltext_index.sqlite3") as connection:
        keys = {row[0] for row in connection.execute("SELECT DISTINCT document_key FROM chunks")}
    assert keys == {"linear.pdf"}


def test_sqlite_read_failure_is_reported_not_treated_as_empty(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pipeline, _kb_dir = _build(tmp_path)

    def fail(*_args, **_kwargs):
        raise FtsStorageError("disk I/O error")

    monkeypatch.setattr(
        "deeptutor.services.rag.pipelines.library_search.fulltext_index.pipeline.storage.search_database",
        fail,
    )
    result = asyncio.run(pipeline.search("eigenvalue", "books"))
    assert result["sources"] == []
    assert result["error_type"] == "fts_query_failed"
    assert "disk I/O error" in result["error"]


def test_single_document_removal_prunes_chunks_fts_and_catalog(
    tmp_path: Path, library_search
) -> None:
    pipeline, kb_dir = _service_build(tmp_path)
    complex_id = document_id_for_path(kb_dir / "metadata.json", "complex.pdf")
    linear_id = document_id_for_path(kb_dir / "metadata.json", "linear.pdf")
    assert asyncio.run(pipeline.search("conformal", "books"))["sources"]
    assert asyncio.run(pipeline.remove_document("books", "complex.pdf")) is True
    assert not asyncio.run(pipeline.search("共形映射", "books"))["sources"]
    assert not asyncio.run(pipeline.search("conformal", "books"))["sources"]

    rows = stored_rows(kb_dir)
    assert sum(row["document_key"] == complex_id for row in rows) == 0
    assert sum(row["document_key"] == linear_id for row in rows) == 1
    catalog = json.loads((kb_dir / "parse_artifacts" / "source_pages.json").read_text())
    assert {page["document_key"] for page in catalog["pages"]} == {linear_id}


def test_add_documents_updates_index_and_catalog(tmp_path: Path, library_search) -> None:
    pipeline, kb_dir = _service_build(tmp_path)
    source = kb_dir / "raw" / "alpha.pdf"
    source.write_bytes(b"%PDF synthetic loader input")
    assert asyncio.run(pipeline.add_documents("books", [str(source)]))
    result = asyncio.run(pipeline.search("alpha", "books"))
    assert result["sources"][0]["document_key"] == "alpha.pdf", result
    catalog = json.loads((kb_dir / "parse_artifacts" / "source_pages.json").read_text())
    assert {page["document_key"] for page in catalog["pages"]} == {
        document_id_for_path(kb_dir / "metadata.json", name)
        for name in ("complex.pdf", "linear.pdf", "alpha.pdf")
    }


def test_same_kb_writes_are_serialized_in_process(tmp_path: Path) -> None:
    pipeline, _kb_dir = _build(tmp_path)
    original_load = pipeline._load_chunks
    active = 0
    max_active = 0
    counter = threading.Lock()

    def observed_load(file_paths, kb_dir):
        nonlocal active, max_active
        with counter:
            active += 1
            max_active = max(max_active, active)
        try:
            load_started.set()
            load_release.wait(timeout=2)
            return original_load(file_paths, kb_dir)
        finally:
            with counter:
                active -= 1

    pipeline._load_chunks = observed_load
    barrier = threading.Barrier(3)
    load_started = threading.Event()
    load_release = threading.Event()
    errors: list[BaseException] = []

    def add(name: str) -> None:
        barrier.wait()
        try:
            pipeline._add_sync("books", [str(tmp_path / name)])
        except BaseException as exc:  # pragma: no cover - failure is asserted below.
            errors.append(exc)

    threads = [
        threading.Thread(target=add, args=("alpha.pdf",)),
        threading.Thread(target=add, args=("gamma.pdf",)),
    ]
    for thread in threads:
        thread.start()
    barrier.wait()
    assert load_started.wait(timeout=2)
    load_release.set()
    for thread in threads:
        thread.join()

    assert errors == []
    assert max_active == 1


def test_mineru_cache_hit_is_loaded_without_reparsing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    kb_dir = tmp_path / "knowledge_bases" / "books"
    raw = kb_dir / "raw"
    raw.mkdir(parents=True)
    pdf_path = raw / "lesson.pdf"
    with PDFBuilder() as pdf:
        page = pdf.add_page()
        page.text((72, 72), "cached page evidence")
        page.rotation = 0
        pdf.write(pdf_path)

    parser = get_parser("mineru")
    # Existing imports predate the cache-only engine's stable signature.
    signature = "legacy-mineru-signature"
    assert signature != parser.signature(parser.resolve_config()).hash()
    cache_root = tmp_path / "parse_cache"
    source_hash = cache.source_hash_from_path(pdf_path)
    workdir = cache.signature_dir(cache_root, source_hash, signature)
    workdir.mkdir(parents=True)
    (workdir / "doc.md").write_text("cached page evidence", encoding="utf-8")
    (workdir / "doc_content_list.json").write_text(
        json.dumps([{"page_idx": 0, "type": "text", "text": "cached page evidence"}]),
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
    monkeypatch.setattr(
        parser,
        "parse",
        lambda *_args, **_kwargs: pytest.fail("cache hit reparsed the PDF"),
    )

    pipeline = FulltextIndex(str(tmp_path / "knowledge_bases"), cache_root=cache_root)
    documents = pipeline._load_mineru_pages(pdf_path, kb_dir)
    assert len(documents) == 1
    assert "cached page evidence" in documents[0].text
    assert documents[0].metadata["page"] == 1


def test_pdf_cache_miss_uses_active_parser_and_physical_pages(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    library_search,
) -> None:
    base_dir = tmp_path / "knowledge_bases"
    raw = base_dir / "books" / "raw"
    raw.mkdir(parents=True)
    pdf_path = raw / "fallback.pdf"
    with PDFBuilder() as pdf:
        first = pdf.add_page()
        first.text((72, 72), "physical first page")
        pdf.add_page()
        pdf.write(pdf_path)

    class ParseService:
        def __init__(self) -> None:
            self.calls: list[Path] = []

        def parse(self, path: Path) -> SimpleNamespace:
            self.calls.append(path)
            return SimpleNamespace(
                markdown="physical first page",
                blocks=[{"page_idx": 0, "type": "text", "text": "physical first page"}],
                asset_dir=None,
                engine="text_only",
                parser_signature="active-signature",
            )

    parser = ParseService()
    pipeline = parsing_pipeline(str(base_dir), parse_service=parser, cache_root=tmp_path / "cache")
    assert asyncio.run(pipeline.initialize("books", [str(pdf_path)]))
    result = asyncio.run(pipeline.search("physical", "books"))
    source = result["sources"][0]
    assert parser.calls == [pdf_path]
    assert source["page"] == 1
    assert source["page_index"] == 0
    assert source["locator_kind"] == "page"

    catalog = json.loads(
        (base_dir / "books" / "parse_artifacts" / "source_pages.json").read_text(encoding="utf-8")
    )
    assert [page["page"] for page in catalog["pages"]] == [1, 2]
    assert [(row["page"],) for row in stored_rows(base_dir / "books")] == [(1,)]


def test_pdf_without_searchable_text_needs_mineru(tmp_path: Path, library_search) -> None:
    def scanned(path: Path, _kb_dir: Path) -> list[SimpleNamespace]:
        document = _document(
            key=path.name,
            digest=DIGEST_A,
            page_index=0,
            page_label="1",
            text="[Unsearchable PDF page 1]",
        )
        document.metadata["page_status"] = "needs_ocr"
        return [document]

    base = tmp_path / "knowledge_bases"
    pipeline = parsing_pipeline(str(base), document_loader=scanned)
    source = base / "books" / "raw" / "scan.pdf"
    source.parent.mkdir()
    source.write_bytes(b"%PDF synthetic scanned source")
    with pytest.raises(FulltextIndexNeedsMineruParse, match="MinerU"):
        asyncio.run(pipeline.add_documents("books", [str(source)]))
    assert asyncio.run(pipeline.initialize("books", [str(source)]))
    assert asyncio.run(pipeline.search("Unsearchable", "books"))["sources"] == []


def test_service_builds_fulltext_index_without_embedding_configuration(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    library_search,
) -> None:
    base_dir = tmp_path / "knowledge_bases"
    config = {
        "knowledge_bases": {
            "books": {
                "path": "books",
                "rag_provider": "library_search",
                "status": "initializing",
            }
        }
    }
    base_dir.mkdir()
    (base_dir / "kb_config.json").write_text(json.dumps(config), encoding="utf-8")
    source = base_dir / "books" / "raw" / "complex.pdf"
    source.parent.mkdir(parents=True)
    source.write_bytes(b"%PDF-1.7\nfake source; loader is injected")

    service = RAGService(str(base_dir), provider="library_search")
    pipeline = parsing_pipeline(str(base_dir), document_loader=_documents)
    service._get_pipeline = lambda _provider: pipeline

    assert asyncio.run(service.initialize("books", [str(source)])) is True
    rewrite_flags: list[bool | None] = []

    async def no_rewrite(query, *, rewrite=None, **_kwargs):
        rewrite_flags.append(rewrite)
        return query, None

    monkeypatch.setattr("deeptutor.services.rag.query_rewrite.maybe_rewrite", no_rewrite)
    result = asyncio.run(service.search("共形映射", "books", rewrite=True))
    assert result["provider"] == "library_search"
    assert result["sources"][0]["page"] == 7
    assert rewrite_flags == [False]


def test_knowledge_router_calls_fulltext_index_remove_document(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from deeptutor.api.routers import knowledge as knowledge_router
    from deeptutor.services.rag import factory as rag_factory

    kb_base = tmp_path / "knowledge_bases"
    kb_dir = kb_base / "books"
    raw = kb_dir / "raw"
    raw.mkdir(parents=True)
    target = raw / "notes.txt"
    target.write_text("remove me", encoding="utf-8")

    class Manager:
        base_dir = kb_base

        @staticmethod
        def get_knowledge_base_path(_name: str) -> Path:
            return kb_dir

    removed: list[tuple[str, str]] = []

    class Pipeline:
        async def remove_document(self, kb_name: str, document_key: str) -> bool:
            removed.append((kb_name, document_key))
            return True

    monkeypatch.setattr(
        knowledge_router,
        "_writable_kb_and_owner",
        lambda _name: (Manager(), "books", None, None),
    )
    monkeypatch.setattr(
        knowledge_router,
        "_load_kb_entry_or_404",
        lambda _manager, _name: {"rag_provider": "library_search"},
    )
    monkeypatch.setattr(knowledge_router, "_assert_kb_writable_or_409", lambda *_args: None)
    monkeypatch.setattr(
        knowledge_router, "_validate_registered_provider", lambda _name: "library_search"
    )
    monkeypatch.setattr(
        knowledge_router,
        "remove_raw_document",
        lambda *_args: SimpleNamespace(
            rel_path="notes.txt",
            was_indexed=True,
        ),
    )
    monkeypatch.setattr(rag_factory, "get_pipeline", lambda *_args, **_kwargs: Pipeline())

    response = asyncio.run(knowledge_router.delete_kb_file("books", "notes.txt"))
    assert response["status"] == "ok"
    assert removed == [("books", "notes.txt")]


@pytest.mark.parametrize("provider", ["library_search"])
def test_knowledge_router_passes_nested_relative_key_to_fts_remove_document(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, provider: str
) -> None:
    from deeptutor.api.routers import knowledge as knowledge_router
    from deeptutor.services.rag import factory as rag_factory

    kb_base = tmp_path / "knowledge_bases"
    kb_dir = kb_base / "books"
    raw = kb_dir / "raw"
    raw.mkdir(parents=True)
    target = raw / "nested" / "notes.txt"
    target.parent.mkdir()
    target.write_text("remove me", encoding="utf-8")

    class Manager:
        base_dir = kb_base

        @staticmethod
        def get_knowledge_base_path(_name: str) -> Path:
            return kb_dir

    removed: list[tuple[str, str]] = []

    class Pipeline:
        async def remove_document(self, kb_name: str, document_key: str) -> bool:
            removed.append((kb_name, document_key))
            return True

    monkeypatch.setattr(
        knowledge_router,
        "_writable_kb_and_owner",
        lambda _name: (Manager(), "books", None, None),
    )
    monkeypatch.setattr(
        knowledge_router,
        "_load_kb_entry_or_404",
        lambda _manager, _name: {"rag_provider": provider},
    )
    monkeypatch.setattr(knowledge_router, "_assert_kb_writable_or_409", lambda *_args: None)
    monkeypatch.setattr(
        knowledge_router,
        "_validate_registered_provider",
        lambda _name: provider,
    )
    monkeypatch.setattr(
        knowledge_router,
        "remove_raw_document",
        lambda *_args: SimpleNamespace(
            rel_path="nested/notes.txt",
            was_indexed=True,
        ),
    )
    monkeypatch.setattr(rag_factory, "get_pipeline", lambda *_args, **_kwargs: Pipeline())

    response = asyncio.run(knowledge_router.delete_kb_file("books", "nested/notes.txt"))
    assert response["status"] == "ok"
    assert removed == [("books", "nested/notes.txt")]
