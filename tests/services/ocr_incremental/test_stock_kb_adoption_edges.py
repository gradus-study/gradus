"""Edge-case regression tests for stock KB adoption (journal, multi-part books, cache gate, admin script).

Offline: synthetic PDFs, fake engines and steps; nothing outside tmp_path is written.
"""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

import io
import json
import logging
from pathlib import Path
import sys
from types import SimpleNamespace

import pytest

from deeptutor.services.ocr_incremental import adopt as adopt_mod
from deeptutor.services.ocr_incremental import engines as eng
from deeptutor.services.ocr_incremental import ingest, kb_hashes
from deeptutor.services.ocr_incremental import runner as runner_mod
from deeptutor.services.ocr_incremental.steps import CacheEntryRejected

from .test_incremental_runner import FakeEngine, make_pdf, noop_steps, qfile, sha
from .test_stock_kb_adoption import _book, parse_entry, stock_kb


def runner_for(tmp_path, engine=None, steps=None, **kw):
    return runner_mod.IncrementalBatchRunner(
        [engine or FakeEngine("ovisocr3"), eng.ManualEngine()],
        kb_base=tmp_path / "kbs",
        work_root=tmp_path / "work",
        steps=steps or noop_steps(),
        **kw,
    )


# ------------------------------------------------------------------ HIGH 1


def test_journal_counts_only_completed_documents(tmp_path):
    a, b = make_pdf(tmp_path / "a.pdf", 1, "a"), make_pdf(tmp_path / "b.pdf", 1, "b")
    kb = stock_kb(tmp_path / "kbs", "kb1", [("a.pdf", a), ("b.pdf", b)])
    run = json.loads((kb / ".indexing-run.json").read_text())
    run["documents"]["b.pdf"]["status"] = "failed"
    (kb / ".indexing-run.json").write_text(json.dumps(run))
    assert kb_hashes.kb_content_hashes(kb) == {"a.pdf": sha(a)}  # b: not indexed, not streamed


def test_unrecorded_raw_file_in_an_indexed_kb_is_no_document_and_no_duplicate(tmp_path):
    a, extra = make_pdf(tmp_path / "a.pdf", 1, "a"), make_pdf(tmp_path / "x.pdf", 1, "x")
    kb = stock_kb(tmp_path / "kbs", "kb1", [("a.pdf", a)])
    (kb / "raw" / "x.pdf").write_bytes(extra.read_bytes())  # in raw/, never indexed
    assert kb_hashes.kb_content_hashes(kb) == {"a.pdf": sha(a)}
    engine = FakeEngine("ovisocr3")
    runner = runner_for(tmp_path, engine)
    assert runner.run_batch([qfile("f1", "kb1", extra, name="up.pdf")]) == {"f1": None}
    assert engine.calls == [[0]]  # OCR'd: not a duplicate of the unindexed raw file
    assert "duplicate_of" not in runner.pop_details()["f1"]


def test_kb_without_any_index_record_is_streamed(tmp_path):
    a = make_pdf(tmp_path / "a.pdf", 1, "a")
    kb = stock_kb(tmp_path / "kbs", "kb1")
    (kb / "raw" / "a.pdf").write_bytes(a.read_bytes())
    assert kb_hashes.kb_content_hashes(kb) == {"a.pdf": sha(a)}


def test_file_hashes_stays_authoritative(tmp_path):
    a = make_pdf(tmp_path / "a.pdf", 1, "a")
    kb = stock_kb(tmp_path / "kbs", "kb1", [("a.pdf", a)])
    run = json.loads((kb / ".indexing-run.json").read_text())
    run["documents"]["a.pdf"]["source_hash"] = "e" * 64
    (kb / ".indexing-run.json").write_text(json.dumps(run))
    (kb / "metadata.json").write_text(json.dumps({"file_hashes": {"a.pdf": "f" * 64}}))
    assert kb_hashes.kb_content_hashes(kb) == {"a.pdf": "f" * 64}


# ------------------------------------------------------------------ HIGH 2


def test_multi_part_book_is_refused_without_expected_pages(tmp_path, caplog):
    src = "a" * 64
    ext = tmp_path / "ext"
    _book(ext, src, 0, 2, tag="a")
    _book(ext, src, 1, 1, tag="b")
    caplog.set_level(logging.WARNING)
    assert adopt_mod.adopt_books(ext, work_root=tmp_path / "work") == []
    assert any("only single-part books" in r.getMessage() for r in caplog.records)
    assert adopt_mod.adopt_books(ext, work_root=tmp_path / "work", expected={src: 3}) == [
        src
    ]  # runner path


def test_admin_script_adopts_single_part_books_only(tmp_path, capsys):
    from scripts import ocr_incremental_adopt as script

    ext = tmp_path / "ext"
    _book(ext, "b" * 64, 0, 1, tag="a")
    _book(ext, "c" * 64, 0, 1, tag="c")
    _book(ext, "c" * 64, 1, 1, tag="d")
    assert script.main(["--dir", str(ext), "--work-root", str(tmp_path / "work")]) == 0
    out = capsys.readouterr().out
    assert f"adopted {'b' * 64}" in out and "c" * 64 not in out and "total adopted: 1" in out


# ------------------------------------------------------------------ MEDIUM 3


def test_stale_cache_dir_is_replaced_by_the_adopted_book(tmp_path):
    src = "d" * 64
    ext = tmp_path / "ext"
    _book(ext, src, 0, 1, tag="a")
    work = tmp_path / "work"
    stale = work / src[:16]
    stale.mkdir(parents=True)
    (stale / "leftover.json").write_text("{}")
    assert adopt_mod.adopt_books(ext, work_root=work) == [src]
    assert (stale / "ocr_pages.json").is_file() and not (stale / "leftover.json").exists()
    assert not [p for p in work.iterdir() if p.name.startswith(f".{src[:16]}.")]
    assert adopt_mod.adopt_books(ext, work_root=work) == []  # now cached: not overwritten


# ------------------------------------------------------------------ MEDIUM 4


def test_duplicate_of_a_document_replaced_in_the_same_batch_takes_the_normal_path(tmp_path):
    a, b = make_pdf(tmp_path / "a.pdf", 1, "a"), make_pdf(tmp_path / "b.pdf", 1, "b")
    kb = stock_kb(tmp_path / "kbs", "kb1", [("a.pdf", a)])
    meta_before = (kb / "doc_meta.json").read_bytes()
    added: list = []
    runner = runner_for(tmp_path, steps=noop_steps(added))
    dup = qfile("f1", "kb1", a, name="dup.pdf")
    dup.upload_refs = [{"file_id": "x", "filename": "dup.pdf"}]
    repl = qfile("g1", "kb1", b, name="new.pdf", replaces="old-id", replaces_name="a.pdf")
    out = runner.run_batch([dup, repl])
    assert out == {"f1": None, "g1": None}
    assert sorted(j.file_id for j in added) == ["f1", "g1"]  # f1 went through the steps
    assert "duplicate_of" not in runner.pop_details()["f1"]
    assert (kb / "doc_meta.json").read_bytes() == meta_before


# ------------------------------------------------------------------ MEDIUM 5


def test_parse_cache_entry_failing_the_gate_fails_the_row_without_ocr(tmp_path, caplog):
    pdf = make_pdf(tmp_path / "n.pdf", 1, "n")
    stock_kb(tmp_path / "kbs", "kb1")
    root = tmp_path / "pc"
    entry = parse_entry(root, pdf)
    jobs: list = []

    def assemble(job):
        if Path(job.ocr_pages_path).parent == entry:
            raise CacheEntryRejected("assemble: server-side gate failed: synthetic")

    steps = ingest.StepSet(
        import_cache=lambda j: None,
        assemble=assemble,
        add_documents=jobs.append,
        write_doc_meta=lambda j: None,
        write_manifest=lambda j: None,
    )
    engine = FakeEngine("ovisocr3")
    runner = runner_for(tmp_path, engine, steps, parse_cache_root=root, cache_signature="sig1")
    caplog.set_level(logging.WARNING)
    out = runner.run_batch([qfile("f1", "kb1", pdf)])
    assert out == {"f1": "parse cache entry rejected: assemble: server-side gate failed: synthetic"}
    assert engine.calls == [] and jobs == []  # no OCR (no payment), nothing indexed
    assert not (tmp_path / "work" / sha(pdf)[:16]).exists()
    assert any(
        r.levelno == logging.WARNING and "rejected" in r.getMessage() for r in caplog.records
    )


def test_rejected_entry_row_ends_failed_or_manual(tmp_path):
    from deeptutor.services.ocr_incremental.queue import IncrementalQueue
    from tests._support.clock import SimClock

    pdf = make_pdf(tmp_path / "n.pdf", 1, "n")
    stock_kb(tmp_path / "kbs", "kb1")
    root = tmp_path / "pc"
    parse_entry(root, pdf)

    def assemble(job):
        raise CacheEntryRejected("assemble: server-side gate failed: synthetic")

    steps = ingest.StepSet(
        import_cache=lambda j: None,
        assemble=assemble,
        add_documents=lambda j: None,
        write_doc_meta=lambda j: None,
        write_manifest=lambda j: None,
    )
    engine = FakeEngine("ovisocr3")
    runner = runner_for(tmp_path, engine, steps, parse_cache_root=root, cache_signature="sig1")
    clock = SimClock(0)
    queue = IncrementalQueue(tmp_path / "state", clock=clock, runner=runner)
    row = queue.enqueue("kb1", pdf, name="n.pdf")
    clock.advance(3600)
    queue.tick()
    got = queue.status(row.file_id)
    assert got.state == "failed_or_manual"
    assert got.error.startswith("parse cache entry rejected: ")
    assert engine.calls == []


def test_entry_of_other_content_or_page_count_is_a_miss(tmp_path):
    pdf = make_pdf(tmp_path / "n.pdf", 2, "n")
    runner = runner_for(tmp_path, parse_cache_root=tmp_path / "pc", cache_signature="sig1")
    parse_entry(tmp_path / "pc", pdf, source_sha="0" * 64)
    assert runner.parse_cache_entry(sha(pdf), pages=2) is None  # manifest names other content
    good = runner_for(tmp_path, parse_cache_root=tmp_path / "pc2", cache_signature="sig1")
    parse_entry(tmp_path / "pc2", pdf, page_count=3)
    assert good.parse_cache_entry(sha(pdf), pages=2) is None  # page count differs
    assert good.parse_cache_entry(sha(pdf), pages=3) is not None
    engine = FakeEngine("ovisocr3")
    stock_kb(tmp_path / "kbs", "kb1")
    ocr = runner_for(tmp_path, engine, parse_cache_root=tmp_path / "pc2", cache_signature="sig1")
    assert ocr.run_batch([qfile("f1", "kb1", pdf)]) == {"f1": None}
    assert engine.calls == [[0, 1]]  # the mismatching entry was not used


# ------------------------------------------------------------------ MEDIUM 6


def test_cleanup_keeps_a_dir_it_cannot_check(tmp_path, monkeypatch, caplog):
    import os
    import time

    runner = runner_for(tmp_path)
    old = tmp_path / "work" / ".work" / "batch-x"
    old.mkdir(parents=True)
    t = 1_700_000_000 - 30 * 86400
    os.utime(old, (t, t))

    def broken(*_a, **_k):
        raise OSError("synthetic read error")

    monkeypatch.setattr(adopt_mod, "valid_unadopted", broken)
    caplog.set_level(logging.WARNING)
    assert runner.cleanup_work() == []
    assert old.is_dir()
    assert any("keeping .work/batch-x" in r.getMessage() for r in caplog.records)


def test_valid_unadopted_propagates_read_errors(tmp_path, monkeypatch):
    ext = tmp_path / "ext"
    _book(ext, "e" * 64, 0, 1, tag="a")

    def broken(*_a, **_k):
        raise OSError("disk")

    monkeypatch.setattr(adopt_mod, "_gate", broken)
    with pytest.raises(OSError):
        adopt_mod.valid_unadopted(ext, work_root=tmp_path / "work")


# ------------------------------------------------------------------ MEDIUM 7


def test_skeleton_doc_meta_entry_is_tolerated_by_its_consumers(tmp_path):
    from deeptutor.services.ocr_incremental.bib import derive_classification
    from deeptutor.services.ocr_incremental.translations import existing_documents
    from deeptutor.services.rag import book_meta_publish
    from deeptutor.services.rag.book_meta_index import BookMetaIndex
    from deeptutor.services.rag.doc_weights import doc_multipliers
    from deeptutor.services.rag.pipelines.library_search.discipline_filter import (
        load_discipline_index,
    )

    a = make_pdf(tmp_path / "a.pdf", 1, "a")
    kb = stock_kb(tmp_path / "kbs", "kb1", [("a.pdf", a)])
    (kb / "doc_meta.json").write_text("{}")  # no entry for the duplicate target
    ref = {"kb": "KB-1", "file_id": "fid-1", "filename": "dup.pdf"}
    f = qfile("f1", "kb1", a, name="dup.pdf")
    f.upload_refs = [ref]
    runner = runner_for(tmp_path)
    assert runner.run_batch([f]) == {"f1": None}
    meta = json.loads((kb / "doc_meta.json").read_text())
    from deeptutor.knowledge.document_registry import document_id_for_path

    document_id = document_id_for_path(kb / "metadata.json", "a.pdf")
    assert meta == {document_id: {"upload_refs": [ref]}}
    # consumers
    assert [d["raw_name"] for d in existing_documents(kb)] == ["a.pdf"]
    assert load_discipline_index(kb) == {}
    assert BookMetaIndex(tmp_path / "kbs")._bibs("kb1") == {}
    assert doc_multipliers(kb) == {}
    entry = meta[document_id]
    assert book_meta_publish._file_ids(entry) == {"fid-1"}
    assert book_meta_publish._filenames(entry) == {"dup.pdf"}
    job = ingest.IngestJob(
        kb_id="kb1",
        kb_base=tmp_path / "kbs",
        raw_name="a.pdf",
        sha256=sha(a),
        source_pdf=a,
        ocr_pages_path=tmp_path / "x.json",
        tags=[],
        discipline="",
        source_kind="upload",
        upload_refs=[{"kb": "KB-2", "file_id": "fid-2", "filename": "a.pdf"}],
        owner="test-admin",
    )
    derive_classification(job, None)
    ingest.write_doc_meta(job)
    merged = json.loads((kb / "doc_meta.json").read_text())[document_id]
    assert [r["file_id"] for r in merged["upload_refs"]] == ["fid-1", "fid-2"]
    assert "tags" in merged and "source_kind" in merged


# ------------------------------------------------------------------ LOW


def test_low_queue_api_record_carries_duplicate_of():
    from deeptutor.services.ocr_incremental.intake import record_to_json
    from deeptutor.services.ocr_incremental.queue import QueuedFile

    row = QueuedFile(
        file_id="f",
        kb_name="kb",
        sha256="a" * 64,
        name="x.pdf",
        state="ingested",
        batch_id=None,
        enqueued_at=0.0,
        updated_at=0.0,
        duplicate_of="orig.pdf",
    )
    assert record_to_json(row)["duplicate_of"] == "orig.pdf"


def test_low_dryrun_refuses_tmp_and_reads_the_queue(tmp_path, on_disk_tmp, capsys):
    from scripts import ocr_incremental_dryrun as dryrun

    base = tmp_path / "kbs"
    a, b = make_pdf(tmp_path / "a.pdf", 1, "a"), make_pdf(tmp_path / "b.pdf", 2, "b")
    stock_kb(base, "kb1", [("a.pdf", a)])
    with pytest.raises(SystemExit):
        dryrun.main(["--tmp-dir", "/tmp/x-dryrun", "--kb-base", str(base), "--upload", f"kb1={a}"])
    work = tmp_path / "work"
    (work / sha(b)[:16]).mkdir(parents=True)  # stale: no ocr_pages.json
    queue = tmp_path / "queue.json"
    rows = [
        {
            "file_id": "f1",
            "kb_name": "kb1",
            "sha256": sha(a),
            "name": "dup.pdf",
            "state": "queued",
            "staged_path": str(a),
            "upload_refs": [{"filename": "dup.pdf"}],
        },
        {
            "file_id": "f2",
            "kb_name": "kb1",
            "sha256": sha(b),
            "name": "b.pdf",
            "state": "queued",
            "staged_path": str(b),
            "upload_refs": [],
        },
        {
            "file_id": "f3",
            "kb_name": "kb1",
            "sha256": "0" * 64,
            "name": "gone.pdf",
            "state": "queued",
            "staged_path": str(tmp_path / "missing.pdf"),
            "upload_refs": [],
        },
        {
            "file_id": "f4",
            "kb_name": "kb1",
            "sha256": sha(a),
            "name": "done.pdf",
            "state": "ingested",
            "staged_path": str(a),
            "upload_refs": [],
        },
    ]
    queue.write_text(json.dumps({"schema": "ocr_queue", "version": 1, "files": rows}))
    args = [
        "--tmp-dir",
        str(on_disk_tmp),
        "--kb-base",
        str(base),
        "--work-root",
        str(work),
        "--staged-from-queue",
        str(queue),
        "--json",
    ]
    assert dryrun.main(args) == 0
    got = [
        json.loads(line) for line in capsys.readouterr().out.splitlines() if line.startswith("{")
    ]
    assert [(r["pdf"], r["decision"]) for r in got] == [
        ("dup.pdf", "duplicate_of"),
        ("b.pdf", "needs OCR"),
        ("gone.pdf", "staged PDF is missing"),
    ]
    assert got[1]["work_cache_stale_dir"] is True and got[2]["staged_exists"] is False
    # a replacement row of the duplicate's target: the duplicate path is skipped, as in the runner
    rows.append(
        {
            "file_id": "g1",
            "kb_name": "kb1",
            "sha256": sha(b),
            "name": "new.pdf",
            "state": "queued",
            "staged_path": str(b),
            "upload_refs": [],
            "replaces": "old-id",
            "replaces_name": "a.pdf",
        }
    )
    queue.write_text(json.dumps({"schema": "ocr_queue", "version": 1, "files": rows}))
    assert dryrun.main(args) == 0
    got = [
        json.loads(line) for line in capsys.readouterr().out.splitlines() if line.startswith("{")
    ]
    assert (
        got[0]["decision"] != "duplicate_of"
        and got[0]["duplicate_skipped_for_replacement"] == "a.pdf"
    )


def test_low_fallback_handler_binds_stderr_at_emit(monkeypatch):
    from deeptutor.services import ocr_incremental as pkg

    handler = pkg._FallbackHandler()
    buffer = io.StringIO()
    monkeypatch.setattr(sys, "stderr", buffer)
    lonely = logging.getLogger("stock_kb_adoption.lonely.test")
    lonely.propagate = False
    record = lonely.makeRecord(
        lonely.name, logging.INFO, __file__, 1, "ocr_incremental: probe", (), None
    )
    handler.emit(record)
    assert "ocr_incremental: probe" in buffer.getvalue()


def test_low_single_part_adoption_from_configured_dirs_still_works(tmp_path):
    from deeptutor.services.ocr_incremental import service

    ext = tmp_path / "ext"
    _book(ext, "f" * 64, 0, 1, tag="a")
    runner = SimpleNamespace(adopt_dirs=(str(ext),), work_root=tmp_path / "work")
    assert service.adopt_configured_dirs(runner) == ["f" * 64]
