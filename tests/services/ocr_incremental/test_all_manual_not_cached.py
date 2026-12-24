"""Tests that an all-manual fallback OCR result is never reused as a completed cache hit."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from types import SimpleNamespace

from deeptutor.services.ocr_incremental import adopt, ingest
from deeptutor.services.ocr_incremental import engines as eng
from deeptutor.services.ocr_incremental import runner as runner_mod
from deeptutor.services.ocr_incremental.steps import ProductionSteps
from tests._support.pdf_fixtures import PDFBuilder


def _make_pdf(path: Path, pages: int = 2, tag: str = "A") -> Path:
    doc = PDFBuilder()
    for i in range(pages):
        doc.add_page().text((72, 770), f"SYNTH {tag} page {i}")
    doc.write(path)
    return path


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


class _CountingEngine:
    def __init__(self, name: str = "ovisocr3", *, failed: tuple[int, ...] = (), status: str = "ok") -> None:
        self.name = name
        self.failed = set(failed)
        self.status = status
        self.calls: list[list[int]] = []

    def run(self, pdf_path: Path, page_map: list[int], out_dir: Path) -> eng.EngineResult:
        self.calls.append(list(page_map))
        if self.status != "ok":
            return eng.EngineResult(self.name, self.status, {}, list(page_map), None, self.status, {})
        pages, failed, archive = {}, [], {}
        for book in page_map:
            bad = book in self.failed
            rel = f"raw/vendor/p{book:04d}.{self.name}.json"
            payload = {"engine": self.name, "meta": {}, "response": {"page": book}}
            elements = [] if bad else [{"category": "text", "content": f"SYNTH {book}", "bbox": [0, 0, 500, 500]}]
            record = {"page_index": book, "source": "ocr", "engine": self.name, "elements": elements, "vendor_raw": rel}
            pages[book] = eng.PageOutcome(book, self.name, "failed" if bad else "ok", record, payload, {}, None)
            archive[rel] = payload
            if bad:
                failed.append(book)
        return eng.EngineResult(self.name, "partial" if failed else "ok", pages, failed, None, None, archive)


def _qfile(file_id: str, kb: str, path: Path) -> SimpleNamespace:
    return SimpleNamespace(
        file_id=file_id,
        kb_name=kb,
        sha256=_sha(path),
        name=path.name,
        staged_path=str(path),
        upload_refs=[],
        owner="test-admin",
    )


def _cache_steps(cache_root: Path, signature: str, jobs: list[ingest.IngestJob]) -> ingest.StepSet:
    prod = ProductionSteps(cache_root=cache_root, signature=signature)

    def add(job: ingest.IngestJob) -> None:
        jobs.append(job)

    return ingest.StepSet(
        import_cache=prod.import_cache,
        assemble=prod.assemble,
        add_documents=add,
        write_doc_meta=lambda job: None,
        write_manifest=prod.write_manifest,
    )


def test_is_all_fallback_predicate() -> None:
    assert eng.ChainResult.is_all_fallback(None) is False
    assert eng.ChainResult.is_all_fallback({}) is False
    assert eng.ChainResult.is_all_fallback({"page_count": 2, "gap_pages": [0, 1], "page_engines": ["manual"]}) is True
    assert eng.ChainResult.is_all_fallback({"page_count": 2, "gap_pages": [1], "page_engines": ["manual", "ovisocr3"]}) is False
    assert eng.ChainResult.is_all_fallback({"page_count": 2, "gap_pages": [1], "page_engines": ["manual"]}) is False
    assert eng.ChainResult.is_all_fallback({"page_count": 2, "gap_pages": [], "page_engines": ["ovisocr3"]}) is False
    assert eng.ChainResult.is_all_fallback(
        {"pages": [{"page_index": 0, "engine": "manual", "elements": []}]}
    ) is True
    assert eng.ChainResult.is_all_fallback(
        {
            "pages": [
                {"page_index": 0, "engine": "manual", "elements": []},
                {"page_index": 1, "engine": "ovisocr3", "elements": [{"category": "text"}]},
            ]
        }
    ) is False


def test_all_manual_reupload_reruns_ocr_and_replaces_parse_cache(tmp_path: Path) -> None:
    pdf = _make_pdf(tmp_path / "book.pdf", pages=2)
    digest = _sha(pdf)
    work_root = tmp_path / "work"
    cache_root = tmp_path / "parse_cache"
    sig = "sig498"
    jobs: list[ingest.IngestJob] = []

    engine = _CountingEngine("ovisocr3", status="error")
    runner = runner_mod.IncrementalBatchRunner(
        [engine, eng.ManualEngine()],
        kb_base=tmp_path / "kbs",
        work_root=work_root,
        steps=_cache_steps(cache_root, sig, jobs),
        parse_cache_root=cache_root,
        cache_signature=sig,
    )

    assert runner.run_batch([_qfile("f1", "kb1", pdf)]) == {"f1": None}
    assert engine.calls == [[0, 1]]
    assert runner.cached_document(digest) is None
    assert adopt.is_cached(work_root, digest) is False
    assert runner_mod.find_parse_cache_entry(cache_root, digest, sig, pages=2) is None

    # Provider recovers; re-uploading the same file must run OCR again and overwrite the cache.
    engine.status = "ok"
    assert runner.run_batch([_qfile("f2", "kb2", pdf)]) == {"f2": None}
    assert engine.calls == [[0, 1], [0, 1]]
    assert jobs[-1].foreign_cache is False
    assert runner.cached_document(digest) is not None
    assert adopt.is_cached(work_root, digest) is True
    entry = runner_mod.find_parse_cache_entry(cache_root, digest, sig, pages=2)
    assert entry is not None
    stored_doc = json.loads((entry / "ocr_pages.json").read_text(encoding="utf-8"))
    assert [p["engine"] for p in stored_doc["pages"]] == ["ovisocr3", "ovisocr3"]

    # Third upload with a real result in cache does not call the engine again.
    assert runner.run_batch([_qfile("f3", "kb3", pdf)]) == {"f3": None}
    assert engine.calls == [[0, 1], [0, 1]]


def test_partial_result_is_still_cached_and_reused(tmp_path: Path) -> None:
    pdf = _make_pdf(tmp_path / "partial.pdf", pages=2)
    digest = _sha(pdf)
    work_root = tmp_path / "work"
    cache_root = tmp_path / "parse_cache"
    sig = "sig498"
    jobs: list[ingest.IngestJob] = []

    engine = _CountingEngine("ovisocr3", failed=(1,), status="ok")
    runner = runner_mod.IncrementalBatchRunner(
        [engine, eng.ManualEngine()],
        kb_base=tmp_path / "kbs",
        work_root=work_root,
        steps=_cache_steps(cache_root, sig, jobs),
        parse_cache_root=cache_root,
        cache_signature=sig,
    )

    assert runner.run_batch([_qfile("f1", "kb1", pdf)]) == {"f1": None}
    assert engine.calls == [[0, 1]]
    assert runner.cached_document(digest) is not None
    assert adopt.is_cached(work_root, digest) is True
    assert runner_mod.find_parse_cache_entry(cache_root, digest, sig, pages=2) is not None

    # Re-uploading a partial result reuses the cached result with no new OCR call.
    assert runner.run_batch([_qfile("f2", "kb2", pdf)]) == {"f2": None}
    assert engine.calls == [[0, 1]]
