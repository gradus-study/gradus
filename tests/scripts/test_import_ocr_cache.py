# MIT-licensed project file (not derived from DeepTutor sources).
"""ocr_pages cache importer (synthetic data only)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from deeptutor.services.parsing import cache
from deeptutor.services.parsing.engines.factory import get_parser
from deeptutor.services.parsing.types import ParserError
from deeptutor.services.rag.pipelines.library_search.fulltext_index.pipeline import (
    FulltextIndex,
    FulltextIndexCacheMiss,
)
from scripts import import_ocr_cache as importer
from tests._support.pdf_fixtures import PDFBuilder


@pytest.fixture(autouse=True)
def isolated_home(tmp_path, monkeypatch):
    monkeypatch.setenv("DEEPTUTOR_HOME", str(tmp_path / "home"))


def _pdf(path: Path, pages: int = 2) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    doc = PDFBuilder()
    for _ in range(pages):
        doc.add_page(width=595, height=842)
    doc.write(path)
    return path


def _payload(engine="ovisocr", pages=None):
    pages = pages if pages is not None else [
        {
            "page_index": 0,
            "image_width": 1000,
            "image_height": 1000,
            "bbox_space": "norm1000",
            "elements": [{"category": "text", "content": "SYNTH A", "bbox": [1, 1, 500, 100]}],
        }
    ]
    return {"schema": "ocr_pages", "version": 1, "engine": engine, "engine_version": "t", "pages": pages}


def _write(path: Path, payload) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload), encoding="utf-8")
    return path


def _files(root: Path):
    return sorted(p for p in root.rglob("*") if p.is_file()) if root.exists() else []


def test_import_result_and_idempotent_second_run(tmp_path):
    pdf = _pdf(tmp_path / "a.pdf")
    src = _write(tmp_path / "o.json", _payload())
    root = tmp_path / "cache"
    first = importer.import_ocr_cache(pdf, src, root)
    assert first["status"] == "imported"
    assert len(first["source_sha256"]) == 64
    second = importer.import_ocr_cache(pdf, src, root)
    assert second["status"] == "already_exists"
    leftovers = [p.name for p in Path(first["cache_dir"]).parent.iterdir()]
    assert leftovers == [Path(first["cache_dir"]).name]


def test_force_replaces_and_leaves_no_debris(tmp_path):
    pdf = _pdf(tmp_path / "a.pdf")
    src = _write(tmp_path / "o.json", _payload())
    root = tmp_path / "cache"
    first = importer.import_ocr_cache(pdf, src, root)
    _write(src, _payload(pages=[{"page_index": 0, "elements": []}]))
    assert importer.import_ocr_cache(pdf, src, root)["status"] == "failed"
    forced = importer.import_ocr_cache(pdf, src, root, force=True)
    assert forced["status"] == "imported"
    target = Path(first["cache_dir"])
    assert json.loads((target / "ocr_pages.json").read_text())["pages"][0]["elements"] == []
    assert [p.name for p in target.parent.iterdir()] == [target.name]


def test_ocr_and_text_layer_counts_default_to_ocr(tmp_path):
    pdf = _pdf(tmp_path / "a.pdf", 3)
    pages = [
        {"page_index": 0, "elements": []},
        {"page_index": 1, "source": "text_layer", "elements": []},
        {"page_index": 2, "source": "ocr", "elements": []},
    ]
    result = importer.import_ocr_cache(pdf, _write(tmp_path / "o.json", _payload(pages=pages)), tmp_path / "c")
    manifest = json.loads((Path(result["cache_dir"]) / cache.MANIFEST_FILENAME).read_text())
    assert (manifest["ocr_page_count"], manifest["text_layer_page_count"]) == (2, 1)
    assert manifest["text_layer_policy"] == "formula_pages"
    plain = importer.import_ocr_cache(pdf, _write(tmp_path / "p.json", _payload(pages=pages[:1])), tmp_path / "c", force=True)
    assert json.loads((Path(plain["cache_dir"]) / cache.MANIFEST_FILENAME).read_text())["text_layer_policy"] == "none"


@pytest.mark.parametrize(
    "pages",
    [
        [{"page_index": 5, "elements": []}],
        [{"page_index": 0, "elements": []}, {"page_index": 0, "elements": []}],
        [{"page_index": -1, "elements": []}],
        [{"page_index": 0, "bbox_space": "weird", "elements": []}],
        [{"page_index": 0, "source": "scan", "elements": []}],
        [{"page_index": 0, "elements": [{"category": "text", "content": "x", "source": "x"}]}],
    ],
)
def test_invalid_pages_fail_without_writing(tmp_path, pages):
    pdf = _pdf(tmp_path / "a.pdf")
    src = _write(tmp_path / "o.json", _payload(pages=pages))
    result = importer.import_ocr_cache(pdf, src, tmp_path / "c")
    assert result["status"] == "failed"
    assert _files(tmp_path / "c") == []


def test_bad_schema_and_engine_mismatch_fail(tmp_path):
    pdf = _pdf(tmp_path / "a.pdf")
    bad = _payload()
    bad["version"] = 99
    assert importer.import_ocr_cache(pdf, _write(tmp_path / "b.json", bad), tmp_path / "c")["status"] == "failed"
    ok = _write(tmp_path / "o.json", _payload())
    mismatch = importer.import_ocr_cache(pdf, ok, tmp_path / "c", engine="paddlevl")
    assert mismatch["status"] == "failed" and mismatch["reason"] == "engine_mismatch"
    assert _files(tmp_path / "c") == []


def test_empty_engine_version_fails_unless_signature_given(tmp_path, monkeypatch):
    from deeptutor.services.parsing.engines import ocr_cache

    monkeypatch.setattr(
        ocr_cache.OvisOcrCacheParser,
        "resolve_config",
        lambda self: ocr_cache.OvisOcrConfig(model_id=""),
    )
    pdf = _pdf(tmp_path / "a.pdf")
    src = _write(tmp_path / "o.json", _payload())
    failed = importer.import_ocr_cache(pdf, src, tmp_path / "c")
    assert failed["status"] == "failed" and failed["reason"] == "empty_engine_version"
    assert _files(tmp_path / "c") == []
    forced = importer.import_ocr_cache(pdf, src, tmp_path / "c", signature="manual-sig")
    assert forced["status"] == "imported" and forced["signature"] == "manual-sig"
    assert importer.import_ocr_cache(pdf, src, tmp_path / "c", signature="../x")["status"] == "failed"


def test_batch_shapes_and_relative_paths(tmp_path):
    _pdf(tmp_path / "pdf" / "a.pdf")
    _pdf(tmp_path / "pdf" / "b.pdf", 3)
    _write(tmp_path / "pdf" / "a.json", _payload())
    _write(tmp_path / "pdf" / "b.json", _payload())
    named = _write(
        tmp_path / "pdf" / "m.json",
        {
            "cache_root": "cache",
            "A": {"source_pdf": "a.pdf", "ocr_pages": "a.json"},
            "B": {"source_pdf": "b.pdf", "ocr_pages": "b.json"},
        },
    )
    assert importer.main(["--manifest", str(named)]) == 0
    assert len(list((tmp_path / "pdf" / "cache").rglob("manifest.json"))) == 2
    as_list = _write(
        tmp_path / "pdf" / "l.json",
        [{"source_pdf": "a.pdf", "ocr_pages": "a.json", "cache_root": "cache"}],
    )
    assert importer.main(["--manifest", str(as_list)]) == 0  # already_exists is success
    assert importer.main(["--manifest", str(tmp_path / "missing.json")]) == 2
    broken = _write(tmp_path / "pdf" / "x.json", {"books": [{"source_pdf": "a.pdf"}]})
    assert importer.main(["--manifest", str(broken), "--cache-root", str(tmp_path / "c2")]) == 1


def test_pipeline_cache_miss_then_hit(tmp_path):
    kb = tmp_path / "kb"
    pdf = _pdf(kb / "raw" / "s.pdf")
    root = tmp_path / "cache"

    class Stub:
        def active_engine(self):
            return ""

    pipeline = FulltextIndex(str(kb), cache_root=root, parse_service=Stub())
    for engine in ("ovisocr", "paddlevl"):
        with pytest.raises(FulltextIndexCacheMiss, match="import_ocr_cache"):
            pipeline._load_mineru_pages(pdf, kb, engine)
    assert importer.import_ocr_cache(pdf, _write(tmp_path / "o.json", _payload()), root)["status"] == "imported"
    pages = pipeline._load_mineru_pages(pdf, kb, "ovisocr")
    assert any("SYNTH A" in page.text for page in pages)
    signature = get_parser("ovisocr").signature(get_parser("ovisocr").resolve_config()).hash()
    record = pipeline._parse_records["s.pdf"]
    assert record["engine"] == "ovisocr" and record["parser_signature"] == signature


def test_initialize_records_signature_sidecar_and_add_merges(tmp_path):
    import asyncio

    from deeptutor.services.rag.pipelines.library_search.fulltext_index import storage

    base = tmp_path / "knowledge_bases"
    kb = base / "books"
    first = _pdf(kb / "raw" / "a.pdf")
    second = _pdf(kb / "raw" / "b.pdf", 3)
    root = tmp_path / "cache"
    for pdf in (first, second):
        src = _write(tmp_path / f"{pdf.stem}.json", _payload())
        assert importer.import_ocr_cache(pdf, src, root)["status"] == "imported"

    class Stub:
        def active_engine(self):
            return ""

    pipeline = FulltextIndex(str(base), cache_root=root, parse_service=Stub())
    assert asyncio.run(pipeline.initialize("books", [str(first)]))
    storage_dir = kb / "version-1"
    records = storage.read_parse_signatures(storage_dir)
    signature = get_parser("ovisocr").signature(get_parser("ovisocr").resolve_config()).hash()
    assert set(records) == {"a.pdf"}
    assert records["a.pdf"]["parser_signature"] == signature
    assert records["a.pdf"]["engine"] == "ovisocr"
    assert asyncio.run(pipeline.add_documents("books", [str(second)]))
    assert set(storage.read_parse_signatures(storage_dir)) == {"a.pdf", "b.pdf"}


def test_imported_entry_survives_explicit_parse_service_call(tmp_path):
    from deeptutor.services.parsing.service import ParseService
    from deeptutor.services.parsing.types import ParserError

    pdf = _pdf(tmp_path / "a.pdf")
    root = tmp_path / "cache"
    result = importer.import_ocr_cache(pdf, _write(tmp_path / "o.json", _payload()), root)
    manifest = Path(result["cache_dir"]) / cache.MANIFEST_FILENAME
    assert manifest.is_file()
    with pytest.raises(ParserError, match="import_ocr_cache"):
        ParseService(cache_root=root).parse(pdf, engine="ovisocr")
    assert manifest.is_file()
    assert cache.is_ready(Path(result["cache_dir"]))


def _text_payload(text):
    return _payload(pages=[{"page_index": 0, "bbox_space": "norm1000", "elements": [
        {"category": "text", "content": text, "bbox": [1, 1, 500, 100]}]}])


def _setup_kb(tmp_path):
    kb = tmp_path / "kb"
    pdf = _pdf(kb / "raw" / "s.pdf")

    class Stub:
        def active_engine(self):
            return ""

    return kb, pdf, tmp_path / "cache", FulltextIndex(str(kb), cache_root=tmp_path / "cache", parse_service=Stub())


def test_force_reimport_without_visuals_reaches_the_index(tmp_path):
    kb, pdf, root, pipeline = _setup_kb(tmp_path)
    src = _write(tmp_path / "o.json", _text_payload("SYNTH OLD TEXT"))
    assert importer.import_ocr_cache(pdf, src, root)["status"] == "imported"
    assert any("SYNTH OLD TEXT" in p.text for p in pipeline._load_mineru_pages(pdf, kb, "ovisocr"))
    _write(src, _text_payload("SYNTH NEW TEXT"))
    result = importer.import_ocr_cache(pdf, src, root, force=True)
    assert result["tm_blocks_removed"] is True and "re-index" in result["message"]
    texts = " ".join(p.text for p in pipeline._load_mineru_pages(pdf, kb, "ovisocr"))
    assert "SYNTH NEW TEXT" in texts and "SYNTH OLD TEXT" not in texts


def test_stale_tm_blocks_stamp_forces_reconvert(tmp_path):
    from deeptutor.services.rag.tm_blocks.ocr_adapters import ocr_pages_digest

    kb, pdf, root, pipeline = _setup_kb(tmp_path)
    src = _write(tmp_path / "o.json", _text_payload("SYNTH OLD TEXT"))
    entry = Path(importer.import_ocr_cache(pdf, src, root)["cache_dir"])
    pipeline._load_mineru_pages(pdf, kb, "ovisocr")
    new = _text_payload("SYNTH NEW TEXT")
    (entry / "ocr_pages.json").write_text(json.dumps(new), encoding="utf-8")
    manifest = json.loads((entry / "manifest.json").read_text())
    manifest["ocr_pages_sha256"] = ocr_pages_digest(new)
    (entry / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    assert any("SYNTH NEW TEXT" in p.text for p in pipeline._load_mineru_pages(pdf, kb, "ovisocr"))
    # file and manifest disagree -> miss
    (entry / "ocr_pages.json").write_text(json.dumps(_text_payload("SYNTH X")), encoding="utf-8")
    with pytest.raises(FulltextIndexCacheMiss):
        pipeline._load_mineru_pages(pdf, kb, "ovisocr")


def test_broken_imported_entry_is_a_cache_miss_with_warning(tmp_path, caplog):
    from deeptutor.services.rag.tm_blocks.ocr_adapters import ocr_pages_digest

    kb, pdf, root, pipeline = _setup_kb(tmp_path)
    entry = Path(importer.import_ocr_cache(pdf, _write(tmp_path / "o.json", _text_payload("SYNTH")), root)["cache_dir"])
    broken = _payload(pages=[{"page_index": 99, "elements": []}])
    (entry / "ocr_pages.json").write_text(json.dumps(broken), encoding="utf-8")
    manifest = json.loads((entry / "manifest.json").read_text())
    manifest["ocr_pages_sha256"] = ocr_pages_digest(broken)
    (entry / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    with caplog.at_level("WARNING"):
        with pytest.raises(FulltextIndexCacheMiss, match="cannot be converted"):
            pipeline._load_mineru_pages(pdf, kb, "ovisocr")
    assert "cannot be converted" in caplog.text


def test_manifest_records_digest_and_payload_version_with_warning(tmp_path, caplog):
    pdf = _pdf(tmp_path / "a.pdf")
    with caplog.at_level("WARNING"):
        result = importer.import_ocr_cache(pdf, _write(tmp_path / "o.json", _payload()), tmp_path / "c")
    manifest = json.loads((Path(result["cache_dir"]) / "manifest.json").read_text())
    assert manifest["payload_engine_version"] == "t"
    assert len(manifest["ocr_pages_sha256"]) == 64
    assert result["warnings"] and "differs" in caplog.text


def test_no_pages_and_non_list_elements_rejected(tmp_path):
    pdf = _pdf(tmp_path / "a.pdf")
    for payload in (_payload(pages=[]), _payload(pages=[{"page_index": 0, "elements": "x"}]),
                    _payload(pages=[{"page_index": 0, "elements": ["x"]}])):
        result = importer.import_ocr_cache(pdf, _write(tmp_path / "o.json", payload), tmp_path / "c")
        assert result["status"] == "failed"
    assert _files(tmp_path / "c") == []


def test_idempotency_is_canonical_json(tmp_path):
    pdf = _pdf(tmp_path / "a.pdf")
    src = tmp_path / "o.json"
    payload = _payload()
    src.write_text(json.dumps(payload), encoding="utf-8")
    root = tmp_path / "c"
    assert importer.import_ocr_cache(pdf, src, root)["status"] == "imported"
    src.write_text(json.dumps(payload, indent=2, sort_keys=True), encoding="utf-8")
    assert importer.import_ocr_cache(pdf, src, root)["status"] == "already_exists"


def test_failed_documents_get_no_signature_record_and_remove_drops_it(tmp_path):
    import asyncio

    from deeptutor.services.rag.pipelines.library_search.fulltext_index import storage

    base = tmp_path / "knowledge_bases"
    kb = base / "books"
    good = _pdf(kb / "raw" / "a.pdf")
    root = tmp_path / "cache"
    assert importer.import_ocr_cache(good, _write(tmp_path / "a.json", _text_payload("SYNTH G")), root)["status"] == "imported"
    blank = kb / "raw" / "blank.pdf"
    # ReportLab's blank PDFs share bytes; use corrupt input with no reusable cache signature.
    blank.write_bytes(b"%PDF-1.7\ntruncated document\n")

    class Stub:
        def active_engine(self):
            return ""

        def parse(self, *a, **k):
            from deeptutor.services.parsing.types import ParserError
            raise ParserError("boom")

    pipeline = FulltextIndex(str(base), cache_root=root, parse_service=Stub())
    with pytest.raises(ParserError, match="boom"):
        asyncio.run(pipeline.initialize("books", [str(blank)]))
    assert asyncio.run(pipeline.initialize("books", [str(good)]))
    storage_dir = kb / "version-1"
    assert set(storage.read_parse_signatures(storage_dir)) == {"a.pdf"}
    assert asyncio.run(pipeline.remove_document("books", "a.pdf"))
    assert storage.read_parse_signatures(storage_dir) == {}


def test_tree_catalog_cache_identity_includes_parser_signature(tmp_path, monkeypatch):
    from deeptutor.services.rag.pipelines.library_search.book_catalog import TreeCatalogBuilder
    from deeptutor.services.rag.pipelines.library_search.fulltext_index import storage

    calls = []
    monkeypatch.setattr(TreeCatalogBuilder, "_paths", classmethod(lambda cls, r: (tmp_path, tmp_path, tmp_path)))
    monkeypatch.setattr(
        TreeCatalogBuilder, "_chunk_catalog",
        classmethod(lambda cls, db: ([{"document_key": "b", "source_digest": "dg", "file_name": "b.pdf",
                                       "min_page": 0, "max_page": 1}], [])),
    )

    def sections(cls, document, cache_root):
        calls.append(document.get("parser_signature"))
        return [{"title": "T", "start_page": 0, "end_page": 1, "locator_kind": "page"}]

    monkeypatch.setattr(TreeCatalogBuilder, "_pdf_sections", classmethod(sections))
    record = {"source_digest": "dg", "engine": "ovisocr", "parser_signature": "s1"}
    storage.write_parse_signatures(tmp_path, {"b": record})
    TreeCatalogBuilder.build(object())
    TreeCatalogBuilder.build(object())
    assert calls == ["s1"]
    storage.write_parse_signatures(tmp_path, {"b": {**record, "parser_signature": "s2"}})
    TreeCatalogBuilder.build(object())
    assert calls == ["s1", "s2"]


def test_batch_summary_totals(tmp_path):
    pdf = _pdf(tmp_path / "a.pdf")
    pages = tmp_path / "ocr.json"
    pages.write_text(json.dumps(_payload()), encoding="utf-8")
    entries = [
        {"name": "ok", "source_pdf": str(pdf), "ocr_pages": str(pages)},
        {"name": "bad", "source_pdf": str(tmp_path / "missing.pdf"), "ocr_pages": str(pages)},
    ]
    root = tmp_path / "cache"
    first = importer.run_batch(entries, cache_root=root)
    assert first["summary"]["books_ok"] == 1 and first["summary"]["failed"] == 1
    assert first["summary"]["already_exists"] == 0
    assert first["summary"]["tm_blocks_count"] == first["books"][0]["tm_blocks_count"] > 0
    second = importer.run_batch(entries[:1], cache_root=root)
    assert second["summary"]["already_exists"] == 1 and second["summary"]["books_ok"] == 1
    assert second["summary"]["tm_blocks_count"] == first["summary"]["tm_blocks_count"]


def test_process_batch_captures_cache_destination_before_dispatch(tmp_path, monkeypatch):
    import concurrent.futures
    from contextvars import Context

    from deeptutor.access.account import get_current_user_or_none

    root = tmp_path / "owner-cache"
    monkeypatch.setattr(
        importer, "get_path_service",
        lambda: type("Paths", (), {"get_parse_cache_root": lambda self: root})(),
    )

    def import_entry(task):
        assert get_current_user_or_none() is None
        assert task[1] == str(root)
        return {"status": "failed", "name": "synthetic"}

    class Pool:
        def __init__(self, **_kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            pass

        def submit(self, call, task):
            future = concurrent.futures.Future()
            future.set_result(Context().run(call, task))
            return future

    monkeypatch.setattr(concurrent.futures, "ProcessPoolExecutor", Pool)
    monkeypatch.setattr(importer, "_run_entry", import_entry)
    importer.run_batch([{"source_pdf": "a.pdf", "ocr_pages": "a.json"}] * 2, workers=2)
