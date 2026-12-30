"""Incremental ingest against stock-built KBs.

Offline only: synthetic PDFs made with the shared fixture builder, invented text. No LLM, no
network (socket guard), no book text, no .env, no settings files.
Every engine is a fake; no Modal, MinerU or Paddle call is made (the ocr_serving stub is a
local Python module that exits with code 3).

Pinned public surface:
  deeptutor/services/ocr_incremental/kb_hashes.py
    kb_content_hashes(kb_dir) -> dict[str, str]          raw_rel -> sha256 (lowercase hex)
  deeptutor/services/ocr_incremental/translations.py
    existing_documents(kb_dir) reads kb_content_hashes
  deeptutor/services/ocr_incremental/steps.py
    KbOps.hashes() reads kb_content_hashes
  deeptutor/services/ocr_incremental/runner.py
    IncrementalBatchRunner(..., parse_cache_root=None, cache_signature=None)
    pass 0b: duplicate -> outcome None, pop_details()[file_id]["duplicate_of"] == raw_rel
    run_many(sources, out_dir, on_result=None): on_result(index, EngineResult) per completed sha
    cleanup_work(*, max_age_s=86400.0, complete_keep_s=7*86400.0, now=None)
    log lines start with "ocr_incremental: " (batch start, batch end, cost_refused, ...)
  deeptutor/services/ocr_incremental/adopt.py
    adopt_books(source_dir, *, work_root) -> list[str]   adopted sha256 values
  deeptutor/services/ocr_incremental/queue.py
    QueuedFile.duplicate_of: str | None;  STATES unchanged
  deeptutor/services/ocr_incremental/config.py
    IncrementalSettings.adopt_dirs: tuple[str, ...]  (settings key "adopt_dirs", default ())
  deeptutor/services/ocr_incremental/__init__.py
    the package logger "deeptutor.services.ocr_incremental" has effective level <= INFO
"""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

import dataclasses
import hashlib
import importlib
import inspect
import json
import logging
import os
from pathlib import Path
import shutil
import socket
import sys
import time
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[3]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

PKG = "deeptutor.services.ocr_incremental"
KBH = f"{PKG}.kb_hashes"
ADOPT = f"{PKG}.adopt"
CACHE = "deeptutor.services.parsing.cache"
TRANS_REASON = "中英对照翻译版，保留英文原版"
COMPARE_REASON = "对照版重复，保留原版"
EXCLUDED_PREFIX = "excluded: "
LOG_PREFIX = "ocr_incremental: "
PARSE_SIG = "b824bca31da7ef16"
DAY = 86400.0
# Long enough (more than 60 normalised characters) that the lead window is exactly this text.
LEAD = "SYNTH PAPER ALPHA GENERAL STUDY OF SYNTHETIC SIGNALS AND NOISE FIELDS IN MODEL SYSTEMS"
CJK_CHARS = "合成文字段落测试样本"


# ---------------------------------------------------------------- import helpers


def _mod(name: str):
    try:
        return importlib.import_module(name)
    except ImportError as exc:
        pytest.fail(f"not implemented yet: {name} ({exc})")


def _need(modname: str, attr: str):
    mod = _mod(modname)
    if not hasattr(mod, attr):
        pytest.fail(f"not implemented yet: {modname}.{attr}")
    return getattr(mod, attr)


def _eng():
    return _mod(f"{PKG}.engines")


def _ingest():
    return _mod(f"{PKG}.ingest")


def _runner_mod():
    return _mod(f"{PKG}.runner")


def _queue_mod():
    return _mod(f"{PKG}.queue")


def _batch_interrupted():
    return _need(f"{PKG}.queue", "BatchInterrupted")


# ---------------------------------------------------------------- synthetic data


def sha_of(path: Path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def _cjk(n: int) -> str:
    return (CJK_CHARS * (n // len(CJK_CHARS) + 1))[:n]


def _rotated(line: str, line_no: int) -> str:
    shift = line_no % len(line)
    return line[shift:] + line[:shift]


def make_pdf(path: Path, *, pages: int = 3, lead: str = LEAD, cjk: int = 0, cjk_page: int = 0,
             tag: str = "") -> Path:
    """Synthetic PDF with a text layer. Page 1 starts with ``lead``; ``cjk`` invented CJK characters
    go on page index ``cjk_page``. ``tag`` changes the bytes without changing the lead."""
    from tests._support.pdf_fixtures import PDFBuilder
    doc = PDFBuilder()
    for index in range(pages):
        page = doc.add_page()
        if lead:
            page.text((72, 782), lead, fontsize=9)
        page.text((72, 762), f"SYNTH body page {index + 1} {tag}", fontsize=9)
        if index == cjk_page and cjk:
            body = _cjk(cjk)
            for line_no, start in enumerate(range(0, len(body), 30)):
                page.text((72, 742 - 12 * line_no), _rotated(body[start:start + 30], line_no),
                          fontname="STSong-Light", fontsize=9)
    doc.write(path)
    return path


def page_count(path: Path) -> int:
    from deeptutor.utils.pdf_backend import page_count

    return page_count(path)


#: which stock records a document has. "run": .indexing-run.json source_hash; "sig": the active
#: version's parse_signatures.json source_digest; "hash": metadata.json file_hashes (not stock).
DEFAULT_RECORDED = ("run", "sig")

def set_purpose(base: Path, kb_id: str, purpose: str | None) -> None:
    """Register ``kb_id`` in ``<base>/kb_config.json``; ``None`` leaves the field out."""
    path = Path(base) / "kb_config.json"
    config = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {"knowledge_bases": {}}
    config["knowledge_bases"][kb_id] = {} if purpose is None else {"purpose": purpose}
    path.write_text(json.dumps(config), encoding="utf-8")


def make_stock_kb(base: Path, kb_id: str, docs=()) -> Path:
    """A STOCK-SHAPED knowledge base: ``raw/``, ``.indexing-run.json`` (source_hash),
    ``version-1/parse_signatures.json`` (source_digest), ``doc_meta.json`` entries WITHOUT a sha,
    and ``metadata.json`` WITHOUT ``file_hashes`` (unless a document is recorded with "hash").

    ``docs`` items: (raw_name, source_pdf, upload_filenames[, recorded]) where ``recorded`` is a tuple
    drawn from ("run", "sig", "hash"); the default is ("run", "sig")."""
    kb = Path(base) / kb_id
    (kb / "raw").mkdir(parents=True, exist_ok=True)
    set_purpose(base, kb_id, "literature" if kb_id.startswith("kb_papers_") else "textbook")
    runs: dict = {}
    sigs: dict = {}
    hashes: dict = {}
    meta: dict = {}
    for item in docs:
        raw_name, src, filenames = item[0], item[1], item[2]
        recorded = tuple(item[3]) if len(item) > 3 else DEFAULT_RECORDED
        dst = kb / "raw" / raw_name
        shutil.copy2(src, dst)
        digest = sha_of(dst)
        if "run" in recorded:
            runs[raw_name] = {"status": "indexed", "reason": "", "source_hash": digest, "parse_reused": False}
        if "sig" in recorded:
            sigs[raw_name] = {"source_digest": digest, "engine": "ovisocr", "parser_signature": PARSE_SIG}
        if "hash" in recorded:
            hashes[raw_name] = digest
        meta[raw_name] = {
            "tags": [],
            "source_kind": "upload",
            "discipline": "",
            "upload_refs": [{"kb": "KB-000", "file_id": f"fid-{raw_name}", "filename": fn} for fn in filenames],
        }
    (kb / ".indexing-run.json").write_text(
        json.dumps({"schema": 1, "task_id": "fixture", "documents": runs}), encoding="utf-8")
    if sigs:
        (kb / "version-1").mkdir(exist_ok=True)
        (kb / "version-1" / "parse_signatures.json").write_text(
            json.dumps({"version": 1, "documents": sigs}), encoding="utf-8")
    payload: dict = {"kb_name": kb_id, "library_search_label": f"synthetic-{kb_id}"}
    if hashes:
        payload["file_hashes"] = hashes
    (kb / "metadata.json").write_text(json.dumps(payload), encoding="utf-8")
    from deeptutor.knowledge.document_registry import register_library_document

    ids = {name: register_library_document(kb / "metadata.json", name)[1] for name in meta}
    (kb / "doc_meta.json").write_text(
        json.dumps({ids[name]: entry for name, entry in meta.items()}, ensure_ascii=False),
        encoding="utf-8",
    )
    return kb


def up(base: Path, kb_id: str, name: str, src: Path, *, filenames=None):
    """An ``Upload`` for ``decide_batch`` (stock-KB tests)."""
    upload_cls = _need(f"{PKG}.translations", "Upload")
    return upload_cls(
        file_id=f"fid-{kb_id}-{name}",
        kb_base=Path(base),
        kb_id=kb_id,
        raw_name=name,
        sha256=sha_of(src),
        source_pdf=Path(src),
        filenames=tuple(filenames) if filenames is not None else (name,),
        replaces=None,
    )


def decide(uploads):
    return _need(f"{PKG}.translations", "decide_batch")(list(uploads))


def staged(file_id: str, kb: str, sha: str, name: str, path: Path, refs=()):
    """A queue-row stand-in for ``IncrementalBatchRunner.run_batch`` (the production row's fields)."""
    return SimpleNamespace(file_id=file_id, kb_name=kb, sha256=sha, name=name,
                           staged_path=str(path), upload_refs=list(refs))


class Calls:
    """A StepSet step that records the sha256 of every job it receives."""

    def __init__(self):
        self.jobs: list[str] = []

    def __call__(self, job):
        self.jobs.append(job.sha256)


STEP_NAMES = ("import_cache", "assemble", "add_documents", "write_doc_meta", "write_manifest")


def recording_steps(ingest):
    calls = {name: Calls() for name in STEP_NAMES}
    return ingest.StepSet(**calls), calls


def engine_result(name: str, page_map, status: str = "ok"):
    eng = _eng()
    if status == "stopped":
        return eng.EngineResult(engine=name, status="stopped", pages={}, failed_pages=list(page_map),
                                notice=None, error="stopped", archive={})
    pages, archive = {}, {}
    for book in page_map:
        rel = f"raw/vendor/p{book:04d}.{name}.json"
        payload = {"engine": name, "meta": {}, "response": {"page": book}}
        record = {"page_index": book, "source": "ocr", "engine": name,
                  "elements": [{"category": "text", "content": f"SYNTH {book}", "bbox": [0, 0, 500, 500]}],
                  "vendor_raw": rel}
        pages[book] = eng.PageOutcome(book_page=book, engine=name, status="ok", record=record,
                                      vendor_payload=payload, audit={}, notice=None)
        archive[rel] = payload
    return eng.EngineResult(engine=name, status=status, pages=pages, failed_pages=[], notice=None,
                            error=None, archive=archive)


class FakeEngine:
    """Chain engine (``run`` only): records every page map and every sha it was asked to OCR."""

    def __init__(self, name: str = "ovisocr3"):
        self.name = name
        self.calls: list[list[int]] = []
        self.shas: list[str] = []

    def run(self, pdf_path, page_map, out_dir):
        self.calls.append(list(page_map))
        self.shas.append(sha_of(pdf_path))
        return engine_result(self.name, page_map)


class FakeManyEngine(FakeEngine):
    """Shared first engine (``run_many``). With ``stop_after_first`` the first sha completes (it is
    handed to ``on_result`` when the callback is given), then the stop flag is raised and the other
    shas come back ``stopped``."""

    def __init__(self, name: str = "ovisocr3", *, stop_after_first: bool = False):
        super().__init__(name)
        self.stop_after_first = stop_after_first
        self.stopped = False
        self.many: list[int] = []

    def run_many(self, sources, out_dir, on_result=None):
        self.many.append(len(sources))
        out = []
        for index, (pdf, pages) in enumerate(sources):
            self.shas.append(sha_of(pdf))
            if self.stopped:
                out.append(engine_result(self.name, pages, status="stopped"))
                continue
            result = engine_result(self.name, pages)
            out.append(result)
            if on_result is not None:
                on_result(index, result)
            if self.stop_after_first:
                self.stopped = True
        return out


def make_runner(engines, base: Path, steps, *, work: Path, **kwargs):
    runner_mod = _runner_mod()
    return runner_mod.IncrementalBatchRunner(engines, kb_base=Path(base), work_root=Path(work),
                                             steps=steps, **kwargs)


def manual_engine():
    return _eng().ManualEngine()


def scratch_book(tmp_path: Path, pdf: Path) -> Path:
    """The book directory exactly as the runner stores it after a clean OCR (scratch work root)."""
    base = tmp_path / "scratch_ws"
    make_stock_kb(base, "kb_papers_a")
    steps, _calls = recording_steps(_ingest())
    work = tmp_path / f"scratch_work_{sha_of(pdf)[:8]}"
    runner = make_runner([FakeEngine(), manual_engine()], base, steps, work=work)
    outcome = runner.run_batch([staged("scratch", "kb_papers_a", sha_of(pdf), pdf.name, pdf)])
    assert outcome == {"scratch": None}, outcome
    return work / sha_of(pdf)[:16]


def make_orphan(tmp_path: Path, pdf: Path, work_root: Path, *, batch: str = "batch-old", mutate=None) -> Path:
    """A complete paid book left in ``.work/<batch>/00-ovisocr3/part0/<sha>/`` (the shared-invocation
    layout; ``status.json`` name ``<sha>.part000.pdf``)."""
    sha = sha_of(pdf)
    src = scratch_book(tmp_path, pdf)
    dest = Path(work_root) / ".work" / batch / "00-ovisocr3" / "part0" / sha
    shutil.copytree(src, dest)
    pages = page_count(pdf)
    status = {
        "name": f"{sha}.part000.pdf", "pages": pages, "ok_pages": pages, "repaired_pages": 0,
        "rerun_pages": 0, "failed_pages": 0, "manual_pages": 0, "retries_total": 0,
        "repaired_page_indexes": [], "rerun_page_indexes": [], "failed_page_indexes": [], "warnings": [],
    }
    if mutate is not None:
        mutate(status)
    (dest / "status.json").write_text(json.dumps(status), encoding="utf-8")
    return dest


def tree_bytes(root: Path) -> dict[str, str]:
    root = Path(root)
    return {p.relative_to(root).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in sorted(root.rglob("*")) if p.is_file()}


class _Clock:
    """Real time plus an offset the test advances."""

    def __init__(self):
        self.offset = 0.0

    def now(self) -> float:
        return 1_700_000_000 + self.offset


# ---------------------------------------------------------------- guards and pinned names


def test_stock_fixture_is_stock_shaped(tmp_path):
    src = make_pdf(tmp_path / "o.pdf", tag="O")
    kb = make_stock_kb(tmp_path / "ws", "kb_papers_a", [("orig.pdf", src, ["orig.pdf"])])
    assert "file_hashes" not in json.loads((kb / "metadata.json").read_text(encoding="utf-8"))
    runs = json.loads((kb / ".indexing-run.json").read_text(encoding="utf-8"))
    assert runs["documents"]["orig.pdf"]["source_hash"] == sha_of(src)
    sigs = json.loads((kb / "version-1" / "parse_signatures.json").read_text(encoding="utf-8"))
    assert sigs["documents"]["orig.pdf"]["source_digest"] == sha_of(src)
    doc_meta = json.loads((kb / "doc_meta.json").read_text(encoding="utf-8"))
    from deeptutor.knowledge.document_registry import document_id_for_path

    document_id = document_id_for_path(kb / "metadata.json", "orig.pdf")
    assert "source_hash" not in doc_meta[document_id] and "sha256" not in doc_meta[document_id]


def test_pinned_public_names_exist():
    kbh = _need(KBH, "kb_content_hashes")
    assert callable(kbh)
    adopt = _need(ADOPT, "adopt_books")
    params = inspect.signature(adopt).parameters
    assert "work_root" in params and params["work_root"].kind is inspect.Parameter.KEYWORD_ONLY
    queue = _queue_mod()
    assert "duplicate_of" in {f.name for f in dataclasses.fields(queue.QueuedFile)}
    assert queue.STATES == ("queued", "ocr_running", "ingested", "failed_or_manual", "excluded")
    runner_params = inspect.signature(_runner_mod().IncrementalBatchRunner.__init__).parameters
    assert "parse_cache_root" in runner_params and "cache_signature" in runner_params
    assert _runner_mod().EXCLUDED_PREFIX == EXCLUDED_PREFIX
    config = _mod(f"{PKG}.config")
    fields = {f.name for f in dataclasses.fields(config.IncrementalSettings)}
    assert "adopt_dirs" in fields


# ---------------------------------------------------------------- K: kb_content_hashes


def test_sources_on_a_stock_kb(tmp_path):
    fn = _need(KBH, "kb_content_hashes")
    a = make_pdf(tmp_path / "a.pdf", tag="A")
    b = make_pdf(tmp_path / "b.pdf", tag="B", pages=4)
    kb = make_stock_kb(tmp_path / "ws", "kb_papers_a", [
        ("a.pdf", a, ["a.pdf"]),
        ("b.pdf", b, ["b.pdf"], ("sig",)),
    ])
    assert fn(kb) == {"a.pdf": sha_of(a), "b.pdf": sha_of(b)}


def test_file_hashes_wins_over_the_other_sources(tmp_path):
    fn = _need(KBH, "kb_content_hashes")
    a = make_pdf(tmp_path / "a.pdf", tag="A")
    kb = make_stock_kb(tmp_path / "ws", "kb_papers_a", [("a.pdf", a, ["a.pdf"], ("hash", "sig", "run"))])
    runs_path = kb / ".indexing-run.json"
    sigs_path = kb / "version-1" / "parse_signatures.json"
    runs = json.loads(runs_path.read_text(encoding="utf-8"))
    runs["documents"]["a.pdf"]["source_hash"] = "e" * 64
    runs_path.write_text(json.dumps(runs), encoding="utf-8")
    sigs = json.loads(sigs_path.read_text(encoding="utf-8"))
    sigs["documents"]["a.pdf"]["source_digest"] = "f" * 64
    sigs_path.write_text(json.dumps(sigs), encoding="utf-8")
    assert fn(kb)["a.pdf"] == sha_of(a)


def test_parse_signature_wins_over_the_indexing_journal(tmp_path):
    fn = _need(KBH, "kb_content_hashes")
    a = make_pdf(tmp_path / "a.pdf", tag="A")
    kb = make_stock_kb(tmp_path / "ws", "kb_papers_a", [("a.pdf", a, ["a.pdf"])])
    runs_path = kb / ".indexing-run.json"
    runs = json.loads(runs_path.read_text(encoding="utf-8"))
    runs["documents"]["a.pdf"]["source_hash"] = "e" * 64
    runs_path.write_text(json.dumps(runs), encoding="utf-8")
    assert fn(kb)["a.pdf"] == sha_of(a)  # the signature (correct) beats the journal (wrong)


def test_streamed_sha_when_no_source_records_the_file(tmp_path):
    fn = _need(KBH, "kb_content_hashes")
    c = make_pdf(tmp_path / "c.pdf", tag="C")
    kb = make_stock_kb(tmp_path / "ws", "kb_papers_a", [("c.pdf", c, ["c.pdf"], ())])
    assert fn(kb) == {"c.pdf": sha_of(c)}
    assert fn(kb) == {"c.pdf": sha_of(c)}  # memoised: the same answer again
    other = make_pdf(tmp_path / "c2.pdf", tag="C2", pages=5)
    shutil.copy2(other, kb / "raw" / "c.pdf")  # new bytes, new size and mtime
    assert fn(kb) == {"c.pdf": sha_of(other)}


def test_invalid_records_fall_through(tmp_path):
    fn = _need(KBH, "kb_content_hashes")
    c = make_pdf(tmp_path / "c.pdf", tag="C")
    kb = make_stock_kb(tmp_path / "ws", "kb_papers_a", [("c.pdf", c, ["c.pdf"], ("hash", "sig", "run"))])
    sigs_path = kb / "version-1" / "parse_signatures.json"
    sigs = json.loads(sigs_path.read_text(encoding="utf-8"))
    sigs["documents"]["c.pdf"]["source_digest"] = "not-a-sha"
    sigs_path.write_text(json.dumps(sigs), encoding="utf-8")
    runs_path = kb / ".indexing-run.json"
    runs = json.loads(runs_path.read_text(encoding="utf-8"))
    runs["documents"]["c.pdf"]["source_hash"] = ""
    runs_path.write_text(json.dumps(runs), encoding="utf-8")
    meta_path = kb / "metadata.json"
    meta_path.write_text(json.dumps({"file_hashes": {"c.pdf": "A" * 63}}), encoding="utf-8")
    assert fn(kb) == {"c.pdf": sha_of(c)}


def test_read_only_and_no_directory_created(tmp_path):
    fn = _need(KBH, "kb_content_hashes")
    a = make_pdf(tmp_path / "a.pdf", tag="A")
    c = make_pdf(tmp_path / "c.pdf", tag="C")
    kb = make_stock_kb(tmp_path / "ws", "kb_papers_a", [("a.pdf", a, ["a.pdf"]), ("c.pdf", c, ["c.pdf"], ())])
    before = tree_bytes(kb)
    fn(kb)
    assert tree_bytes(kb) == before
    missing = tmp_path / "ws" / "tm_none"
    assert fn(missing) == {}
    assert not missing.exists()


def test_records_without_a_raw_file_are_omitted(tmp_path):
    fn = _need(KBH, "kb_content_hashes")
    a = make_pdf(tmp_path / "a.pdf", tag="A")
    kb = make_stock_kb(tmp_path / "ws", "kb_papers_a", [("a.pdf", a, ["a.pdf"])])
    (kb / "raw" / "a.pdf").unlink()
    assert fn(kb) == {}


def test_existing_documents_reads_the_stock_sources(tmp_path):
    tr = _mod(f"{PKG}.translations")
    a = make_pdf(tmp_path / "a.pdf", tag="A")
    kb = make_stock_kb(tmp_path / "ws", "kb_papers_a", [("a.pdf", a, ["a.pdf"])])
    docs = tr.existing_documents(kb)
    assert [(d["raw_name"], d["sha256"]) for d in docs] == [("a.pdf", sha_of(a))]


def test_kb_ops_hashes_reads_the_stock_sources(tmp_path):
    steps = _mod(f"{PKG}.steps")
    ingest = _ingest()
    a = make_pdf(tmp_path / "a.pdf", tag="A")
    base = tmp_path / "ws"
    make_stock_kb(base, "kb_papers_a", [("a.pdf", a, ["a.pdf"])])
    job = ingest.IngestJob(
        kb_id="kb_papers_a", kb_base=base, raw_name="dup.pdf", sha256=sha_of(a), source_pdf=a,
        ocr_pages_path=tmp_path / "ocr_pages.json", tags=[], discipline="", source_kind="upload",
        upload_refs=[],
    )
    assert steps.KbOps(job, "library_search").hashes().get("a.pdf") == sha_of(a)


# ---------------------------------------------------------------- comparison and translation on stock KBs


def test_compare_upload_against_a_stock_kb_is_excluded_on_kb_basis(tmp_path):
    base = tmp_path / "ws"
    orig = make_pdf(tmp_path / "o.pdf", tag="O")
    make_stock_kb(base, "kb_papers_a", [("orig.pdf", orig, ["orig.pdf"])])
    cmp_pdf = make_pdf(tmp_path / "c.pdf", tag="C")
    upload = up(base, "kb_papers_a", "sample.compare.pdf", cmp_pdf, filenames=["Sample 2026.compare.pdf"])
    got = decide([upload])[upload.file_id]
    assert (got.action, got.reason, got.basis, got.original) == ("excluded", COMPARE_REASON, "kb", "orig.pdf")


def test_compare_upload_with_partial_file_hashes_is_excluded_on_kb_basis(tmp_path):
    base = tmp_path / "ws"
    orig = make_pdf(tmp_path / "o.pdf", pages=4, tag="O")  # other page count: must not match
    orig2 = make_pdf(tmp_path / "o2.pdf", tag="O2")  # 3 pages: the match, recorded without a hash
    make_stock_kb(base, "kb_papers_a", [
        ("orig.pdf", orig, ["orig.pdf"], ("hash", "run", "sig")),
        ("orig2.pdf", orig2, ["orig2.pdf"], ("sig",)),
    ])
    cmp_pdf = make_pdf(tmp_path / "c.pdf", tag="C")
    upload = up(base, "kb_papers_a", "sample.compare.pdf", cmp_pdf, filenames=["Sample 2026.compare.pdf"])
    got = decide([upload])[upload.file_id]
    assert (got.action, got.reason, got.basis, got.original) == ("excluded", COMPARE_REASON, "kb", "orig2.pdf")


def test_runner_sends_a_stock_compare_to_no_engine(tmp_path):
    ingest = _ingest()
    base = tmp_path / "ws"
    orig = make_pdf(tmp_path / "o.pdf", tag="O")
    make_stock_kb(base, "kb_papers_a", [("orig.pdf", orig, ["orig.pdf"])])
    cmp_pdf = make_pdf(tmp_path / "c.pdf", tag="C")
    steps, calls = recording_steps(ingest)
    ovis = FakeEngine()
    runner = make_runner([ovis, manual_engine()], base, steps, work=tmp_path / "work")
    f = staged("c1", "kb_papers_a", sha_of(cmp_pdf), "sample.compare.pdf", cmp_pdf,
               refs=[{"filename": "Sample 2026.compare.pdf"}])
    assert runner.run_batch([f]) == {"c1": EXCLUDED_PREFIX + COMPARE_REASON}
    assert ovis.calls == [] and ovis.shas == []
    assert calls["add_documents"].jobs == [] and calls["import_cache"].jobs == []


# ---------------------------------------------------------------- D: duplicates before OCR


def test_kb_duplicate_in_a_stock_kb_costs_nothing_and_merges_refs(tmp_path):
    ingest = _ingest()
    base = tmp_path / "ws"
    orig = make_pdf(tmp_path / "o.pdf", tag="O")
    kb = make_stock_kb(base, "kb_papers_a", [("orig.pdf", orig, ["orig.pdf"])])
    raw_before = sorted(p.name for p in (kb / "raw").iterdir())
    dup = tmp_path / "dup.pdf"
    shutil.copy2(orig, dup)
    steps, calls = recording_steps(ingest)
    ovis = FakeEngine()
    runner = make_runner([ovis, manual_engine()], base, steps, work=tmp_path / "work")
    refs = [{"kb": "KB-101", "file_id": "fid-dup", "filename": "dup.pdf"}]
    outcome = runner.run_batch([staged("f1", "kb_papers_a", sha_of(dup), "dup.pdf", dup, refs=refs)])
    assert outcome == {"f1": None}
    assert ovis.calls == [] and ovis.shas == []
    assert calls["add_documents"].jobs == [] and calls["import_cache"].jobs == []
    assert sorted(p.name for p in (kb / "raw").iterdir()) == raw_before
    details = runner.pop_details()
    assert details["f1"]["duplicate_of"] == "orig.pdf"
    doc_meta = json.loads((kb / "doc_meta.json").read_text(encoding="utf-8"))
    from deeptutor.knowledge.document_registry import document_id_for_path

    document_id = document_id_for_path(kb / "metadata.json", "orig.pdf")
    filenames = [r.get("filename") for r in doc_meta[document_id]["upload_refs"]]
    assert filenames == ["orig.pdf", "dup.pdf"]


def test_duplicate_of_is_recorded_on_the_queue_row(tmp_path):
    ingest = _ingest()
    base = tmp_path / "ws"
    orig = make_pdf(tmp_path / "o.pdf", tag="O")
    make_stock_kb(base, "kb_papers_a", [("orig.pdf", orig, ["orig.pdf"])])
    dup = tmp_path / "dup.pdf"
    shutil.copy2(orig, dup)
    steps, calls = recording_steps(ingest)
    ovis = FakeEngine()
    runner = make_runner([ovis, manual_engine()], base, steps, work=tmp_path / "work")
    clock = _Clock()
    queue = _queue_mod().IncrementalQueue(tmp_path / "state", clock=clock, runner=runner)
    row = queue.enqueue("kb_papers_a", dup, name="dup.pdf")
    clock.offset += 3600
    queue.tick()
    got = queue.status(row.file_id)
    assert got.state == "ingested"
    assert got.duplicate_of == "orig.pdf"
    assert ovis.calls == []


def test_a_new_file_has_no_duplicate_of(tmp_path):
    ingest = _ingest()
    base = tmp_path / "ws"
    make_stock_kb(base, "kb_papers_a")
    new = make_pdf(tmp_path / "n.pdf", tag="N")
    steps, _calls = recording_steps(ingest)
    ovis = FakeEngine()
    runner = make_runner([ovis, manual_engine()], base, steps, work=tmp_path / "work")
    assert runner.run_batch([staged("f1", "kb_papers_a", sha_of(new), "n.pdf", new)]) == {"f1": None}
    assert ovis.shas == [sha_of(new)]
    assert "duplicate_of" not in runner.pop_details().get("f1", {})


# ---------------------------------------------------------------- P: parse-cache hit before OCR


def test_parse_cache_hit_ingests_without_an_engine_call(tmp_path):
    ingest = _ingest()
    cache = _mod(CACHE)
    base = tmp_path / "ws"
    make_stock_kb(base, "kb_papers_a")
    new = make_pdf(tmp_path / "n.pdf", tag="N")
    sha = sha_of(new)
    root = tmp_path / "parse_cache"
    entry = cache.signature_dir(root, sha, PARSE_SIG)
    entry.mkdir(parents=True)
    (entry / "manifest.json").write_text(json.dumps({
        "created_at": "2026-11-12T00:00:00Z", "import_kind": "synthetic-fixture",
        "source_sha256": sha, "signature": PARSE_SIG}), encoding="utf-8")
    (entry / "ocr_pages.json").write_text(json.dumps({
        "schema": "ocr_pages", "version": 1, "engine": "ovisocr", "engine_version": "t", "pages": []}),
        encoding="utf-8")
    steps, calls = recording_steps(ingest)
    ovis = FakeEngine()
    runner = make_runner([ovis, manual_engine()], base, steps, work=tmp_path / "work",
                         parse_cache_root=root, cache_signature=PARSE_SIG)
    assert runner.run_batch([staged("f1", "kb_papers_a", sha, "n.pdf", new)]) == {"f1": None}
    assert ovis.calls == [] and ovis.shas == []
    assert calls["import_cache"].jobs == [sha]
    assert calls["add_documents"].jobs == [sha]


# ---------------------------------------------------------------- M: mixed three-KB batch


def test_mixed_three_kb_batch_sends_only_the_new_pages_to_the_engine(tmp_path):
    ingest = _ingest()
    base = tmp_path / "ws"
    orig = make_pdf(tmp_path / "o.pdf", tag="O")  # 3 pages
    second_doc = make_pdf(tmp_path / "cd.pdf", tag="CD", pages=2)
    text_doc = make_pdf(tmp_path / "td.pdf", tag="TD", pages=2)
    make_stock_kb(base, "kb_papers_a", [("orig.pdf", orig, ["orig.pdf"])])
    second_kb = make_stock_kb(base, "kb_papers_b", [("second_doc.pdf", second_doc, ["second_doc.pdf"])])
    text_kb = make_stock_kb(base, "kb_textbooks", [("text_doc.pdf", text_doc, ["text_doc.pdf"])])
    new = make_pdf(tmp_path / "new.pdf", tag="NEW", pages=2)
    comp = make_pdf(tmp_path / "comp.pdf", tag="COMP")  # 3 pages, same lead as orig
    dup_second = tmp_path / "dup_second.pdf"
    shutil.copy2(second_doc, dup_second)
    dup_text = tmp_path / "dup_text.pdf"
    shutil.copy2(text_doc, dup_text)
    raw_second = sorted(p.name for p in (second_kb / "raw").iterdir())
    raw_text = sorted(p.name for p in (text_kb / "raw").iterdir())
    files = [
        staged("n", "kb_papers_a", sha_of(new), "new.pdf", new, refs=[{"filename": "new.pdf"}]),
        staged("c", "kb_papers_a", sha_of(comp), "sample.compare.pdf", comp,
               refs=[{"filename": "Sample 2026.compare.pdf"}]),
        staged("d1", "kb_papers_b", sha_of(dup_second), "dup_second.pdf", dup_second,
               refs=[{"filename": "dup_second.pdf"}]),
        staged("d2", "kb_textbooks", sha_of(dup_text), "dup_text.pdf", dup_text,
               refs=[{"filename": "dup_text.pdf"}]),
    ]
    steps, calls = recording_steps(ingest)
    ovis = FakeEngine()
    runner = make_runner([ovis, manual_engine()], base, steps, work=tmp_path / "work")
    outcome = runner.run_batch(files)
    assert outcome == {"n": None, "c": EXCLUDED_PREFIX + COMPARE_REASON, "d1": None, "d2": None}
    assert ovis.shas == [sha_of(new)]
    assert ovis.calls == [list(range(2))]
    assert calls["add_documents"].jobs == [sha_of(new)]
    assert sorted(p.name for p in (second_kb / "raw").iterdir()) == raw_second
    assert sorted(p.name for p in (text_kb / "raw").iterdir()) == raw_text


# ---------------------------------------------------------------- S: publish per sha, stop safely


def _batch_stopped():
    return _batch_interrupted()


def test_stop_after_one_sha_stores_it_and_the_next_run_skips_it(tmp_path):
    ingest = _ingest()
    base = tmp_path / "ws"
    make_stock_kb(base, "kb_papers_a")
    pdfs = [make_pdf(tmp_path / f"s{i}.pdf", tag=f"S{i}", pages=2 + i) for i in range(3)]
    work = tmp_path / "work"
    steps, _calls = recording_steps(ingest)
    eng = FakeManyEngine(stop_after_first=True)
    runner = make_runner([eng, manual_engine()], base, steps, work=work, stop=lambda: eng.stopped)
    files = [staged(f"f{i}", "kb_papers_a", sha_of(p), p.name, p) for i, p in enumerate(pdfs)]
    with pytest.raises(_batch_stopped()):
        runner.run_batch(files)
    first = sha_of(pdfs[0])
    assert runner.cached_document(first) is not None  # complete before the stop: published
    assert eng.many == [3]

    eng2 = FakeManyEngine()
    steps2, _calls2 = recording_steps(ingest)
    runner2 = make_runner([eng2, manual_engine()], base, steps2, work=work)
    assert runner2.run_batch(files) == {f"f{i}": None for i in range(3)}
    assert first not in eng2.shas
    assert sorted(eng2.shas) == sorted(sha_of(p) for p in pdfs[1:])


# ---------------------------------------------------------------- A: adoption of orphan books


def test_orphan_complete_book_is_adopted_without_reocr(tmp_path):
    ingest = _ingest()
    base = tmp_path / "ws"
    make_stock_kb(base, "kb_papers_a")
    pdf = make_pdf(tmp_path / "n.pdf", tag="N")
    sha = sha_of(pdf)
    work = tmp_path / "work"
    make_orphan(tmp_path, pdf, work)
    steps, calls = recording_steps(ingest)
    eng = FakeEngine()
    runner = make_runner([eng, manual_engine()], base, steps, work=work)
    assert runner.run_batch([staged("f1", "kb_papers_a", sha, "n.pdf", pdf)]) == {"f1": None}
    assert eng.calls == [] and eng.shas == []
    assert calls["add_documents"].jobs == [sha]


def test_an_orphan_that_fails_the_consistency_gate_is_not_adopted(tmp_path):
    ingest = _ingest()
    base = tmp_path / "ws"
    make_stock_kb(base, "kb_papers_a")
    pdf = make_pdf(tmp_path / "n.pdf", tag="N")
    sha = sha_of(pdf)
    work = tmp_path / "work"

    def wrong_count(status):
        status["pages"] = status["pages"] + 2  # the book does not hold the source's pages

    make_orphan(tmp_path, pdf, work, mutate=wrong_count)
    steps, _calls = recording_steps(ingest)
    eng = FakeEngine()
    runner = make_runner([eng, manual_engine()], base, steps, work=work)
    runner.run_batch([staged("f1", "kb_papers_a", sha, "n.pdf", pdf)])
    assert eng.shas == [sha]  # re-OCR: the bad book was not adopted


def test_adopt_books_from_an_external_directory_leaves_the_source_alone(tmp_path):
    adopt = _need(ADOPT, "adopt_books")
    pdf = make_pdf(tmp_path / "n.pdf", tag="N")
    sha = sha_of(pdf)
    external = tmp_path / "external"
    book = make_orphan(tmp_path, pdf, external, batch="paid_ocr_batch-x")
    snapshot = tree_bytes(external)
    work = tmp_path / "work"
    work.mkdir()
    assert adopt(external, work_root=work) == [sha]
    assert (work / sha[:16] / "ocr_pages.json").is_file()
    assert (work / sha[:16] / "meta.json").is_file()
    assert tree_bytes(external) == snapshot
    assert book.is_dir()


def test_adopt_books_skips_a_book_with_failed_pages(tmp_path):
    adopt = _need(ADOPT, "adopt_books")
    pdf = make_pdf(tmp_path / "n.pdf", tag="N")
    external = tmp_path / "external"

    def one_failed(status):
        status["failed_pages"] = 1
        status["failed_page_indexes"] = [0]

    make_orphan(tmp_path, pdf, external, mutate=one_failed)
    work = tmp_path / "work"
    work.mkdir()
    assert adopt(external, work_root=work) == []
    assert not (work / sha_of(pdf)[:16]).exists()


def test_settings_key_adopt_dirs(tmp_path):
    config = _mod(f"{PKG}.config")
    path = tmp_path / "ocr_incremental.json"
    path.write_text(json.dumps({"adopt_dirs": [str(tmp_path / "ext")]}), encoding="utf-8")
    settings = config.load_settings(path)
    assert settings is not None
    assert tuple(settings.adopt_dirs) == (str(tmp_path / "ext"),)
    path.write_text(json.dumps({}), encoding="utf-8")
    assert tuple(config.load_settings(path).adopt_dirs) == ()


# ---------------------------------------------------------------- C: cleanup retention


def test_cleanup_keeps_a_complete_unadopted_book_for_seven_days(tmp_path, caplog):
    base = tmp_path / "ws"
    make_stock_kb(base, "kb_papers_a")
    pdf = make_pdf(tmp_path / "n.pdf", tag="N")
    work = tmp_path / "work"
    make_orphan(tmp_path, pdf, work, batch="batch-old")
    bad = work / ".work" / "batch-bad"
    bad.mkdir(parents=True)
    (bad / "ocr_pages.json").write_text("{}", encoding="utf-8")  # incomplete: no status.json
    steps, _calls = recording_steps(_ingest())
    runner = make_runner([FakeEngine(), manual_engine()], base, steps, work=work)
    old = 1_700_000_000 - 2 * DAY
    os.utime(work / ".work" / "batch-old", (old, old))
    os.utime(bad, (old, old))
    removed = runner.cleanup_work(now=1_700_000_000)
    assert "batch-old" not in removed and (work / ".work" / "batch-old").is_dir()
    assert "batch-bad" in removed and not bad.exists()

    caplog.clear()
    later = 1_700_000_000 + 8 * DAY
    removed = runner.cleanup_work(now=later)
    assert "batch-old" in removed
    assert any(r.levelno >= logging.WARNING and LOG_PREFIX in r.getMessage() for r in caplog.records)


# ---------------------------------------------------------------- L: logging


def test_package_logger_emits_info_by_default():
    _mod(PKG)
    assert logging.getLogger(PKG).getEffectiveLevel() <= logging.INFO


def test_batch_start_and_end_lines(tmp_path, caplog):
    ingest = _ingest()
    base = tmp_path / "ws"
    make_stock_kb(base, "kb_papers_a")
    new = make_pdf(tmp_path / "n.pdf", tag="N")
    steps, _calls = recording_steps(ingest)
    runner = make_runner([FakeEngine(), manual_engine()], base, steps, work=tmp_path / "work")
    caplog.clear()  # no caplog.set_level here: the package default must already emit INFO
    runner.run_batch([staged("f1", "kb_papers_a", sha_of(new), "n.pdf", new)])
    messages = [r.getMessage() for r in caplog.records if r.name.startswith(PKG)]
    assert any(m.startswith(LOG_PREFIX + "batch start") for m in messages), messages
    assert any(m.startswith(LOG_PREFIX + "batch end") for m in messages), messages


def test_cost_refused_is_logged_at_the_invocation(tmp_path, caplog):
    """传输由 CLI 子进程改为 HTTP，本条验证的行为不变。

    The fake HTTP transport returns ``cost_refused`` (HTTP 422); the line is logged by the
    invocation itself, not by the runner's OCR step (``_ocr``).
    """
    from deeptutor.services.ocr_incremental.cloud_http import OvisJobResult

    class FakeOvisHttpTransport:
        def run_job(
            self,
            payloads,
            *,
            token,
            max_usd,
            max_usd_worst,
            max_pages_per_call,
            max_containers,
            timeout_s,
            wall_timeout_s=None,
        ):
            return OvisJobResult(
                status="cost_refused",
                job_id=None,
                estimate_usd=0.9,
                error="cost_refused",
                can_bisect=True,
            )

    eng = _eng()
    cfg = eng.ModalConfig(
        max_usd=0.15, max_usd_worst=1.0, max_pages_per_call=40, max_containers=1, timeout_s=60, poll_s=0.01
    )
    pdf = make_pdf(tmp_path / "s.pdf", pages=2, tag="S")
    out = tmp_path / "out"
    out.mkdir()
    caplog.clear()
    result = eng.ModalOvisEngine(cfg, transport=FakeOvisHttpTransport()).run(pdf, [0, 1], out)

    assert result.status == "cost_refused"
    messages = [r.getMessage() for r in caplog.records if r.name.startswith(PKG)]
    assert any(m.startswith(LOG_PREFIX + "cost_refused") for m in messages), messages
    assert any("422" in m and "pdfs=" in m for m in messages if m.startswith(LOG_PREFIX + "cost_refused")), messages


def test_leader_line(tmp_path, caplog, monkeypatch):
    service = _mod(f"{PKG}.service")
    state = tmp_path / "state"
    state.mkdir()
    caplog.clear()
    try:
        service.try_become_leader(state)
    except TypeError as exc:
        pytest.fail(f"not implemented yet: try_become_leader(state_dir) ({exc})")
    messages = [r.getMessage() for r in caplog.records if r.name.startswith(PKG)]
    assert any(m.startswith(LOG_PREFIX + "leader") for m in messages), messages


# ---------------------------------------------------------------- offline guard


@pytest.fixture(autouse=True)
def _no_network(monkeypatch):
    def refuse(*_args, **_kwargs):
        raise OSError("network is disabled in these tests")

    monkeypatch.setattr(socket.socket, "connect", refuse)
    monkeypatch.setattr(socket, "create_connection", refuse)
    yield
