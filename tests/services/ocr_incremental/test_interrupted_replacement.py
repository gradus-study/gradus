"""A replacement that is interrupted part way."""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

import json
import os
from pathlib import Path
import shutil

import pytest

from deeptutor.services.ocr_incremental import engines as eng
from deeptutor.services.ocr_incremental import ingest
from deeptutor.services.ocr_incremental import queue as queue_mod
from deeptutor.services.ocr_incremental import runner as runner_mod
from deeptutor.services.ocr_incremental.review import ReviewStore
from tests._support.clock import SimClock

from .test_incremental_runner import FakeEngine, make_pdf, noop_steps, qfile, sha
from .test_replacement_and_retries import FakeOps, job_for, kb, steps_with


def _gap_book(tmp_path, store):
    a = make_pdf(tmp_path / "a.pdf", 3)
    first = runner_mod.IncrementalBatchRunner(
        [FakeEngine("ovisocr3", failed=[1]), eng.ManualEngine()],
        kb_base=tmp_path / "kbs",
        work_root=tmp_path / "work",
        steps=noop_steps(),
        review=store,
    )
    assert first.run_batch([qfile("f1", "kb1", a)]) == {"f1": None}
    store.act("kb1", "f1", 1, "retry")
    return a, tmp_path / "work" / sha(a)[:16]


# 1 -- retry swap rollback and sweep ---------------------------------------------------------


def test_failed_second_replace_rolls_the_book_back(tmp_path, monkeypatch):
    store = ReviewStore(tmp_path / "review.json", clock=SimClock(0))
    a, book = _gap_book(tmp_path, store)
    before = (book / "ocr_pages.json").read_bytes()
    real = os.replace

    def flaky(src, dst, *args, **kwargs):
        if Path(dst) == book and ".retry-" in Path(src).name:  # the second replace of the swap
            raise OSError("disk full")
        return real(src, dst, *args, **kwargs)

    monkeypatch.setattr(os, "replace", flaky)
    runner = runner_mod.IncrementalBatchRunner(
        [FakeEngine("ovisocr3"), eng.ManualEngine()],
        kb_base=tmp_path / "kbs",
        work_root=tmp_path / "work",
        steps=noop_steps(),
        review=store,
    )
    assert runner.run_retries()["f1"]
    assert (book / "ocr_pages.json").read_bytes() == before
    assert not [p for p in (tmp_path / "work").iterdir() if p.name.startswith(f".{book.name}.")]


def test_sweep_restores_an_interrupted_swap_and_nothing_is_reocred(tmp_path):
    store = ReviewStore(tmp_path / "review.json", clock=SimClock(0))
    a, book = _gap_book(tmp_path, store)
    old = tmp_path / "work" / f".{book.name}.old-1234abcd"
    os.replace(book, old)  # crash between the two replaces
    stage = tmp_path / "work" / f".{book.name}.retry-5678abcd"
    stage.mkdir()
    ovis = FakeEngine("ovisocr3")
    runner = runner_mod.IncrementalBatchRunner(
        [ovis, eng.ManualEngine()],
        kb_base=tmp_path / "kbs",
        work_root=tmp_path / "work",
        steps=noop_steps(),
    )
    assert sorted(runner.sweep_swaps()) == [f"removed {stage.name}", f"restored {book.name}"]
    assert (book / "ocr_pages.json").is_file() and not old.exists() and not stage.exists()
    # without a sweep, the batch path restores it too before deciding to OCR
    os.replace(book, old)
    assert runner.run_batch([qfile("f2", "kb2", a)]) == {"f2": None}
    assert ovis.calls == [] and book.is_dir()


def test_sweep_removes_an_old_copy_next_to_a_live_book(tmp_path):
    store = ReviewStore(tmp_path / "review.json", clock=SimClock(0))
    _a, book = _gap_book(tmp_path, store)
    stale = tmp_path / "work" / f".{book.name}.old-1234abcd"
    shutil.copytree(book, stale)
    runner = runner_mod.IncrementalBatchRunner(
        [eng.ManualEngine()],
        kb_base=tmp_path / "kbs",
        work_root=tmp_path / "work",
        steps=noop_steps(),
    )
    assert runner.sweep_swaps() == [f"removed {stale.name}"] and book.is_dir()


# 2 -- KB deleted mid-ingest -------------------------------------------------------------------


def test_place_raw_file_never_recreates_a_deleted_kb(tmp_path):
    src = make_pdf(tmp_path / "s.pdf")
    dst = tmp_path / "kbs" / "kb1" / "raw" / "sub" / "a.pdf"
    (tmp_path / "kbs").mkdir()
    with pytest.raises(ingest.JobCancelled):
        ingest.place_raw_file(src, dst)
    assert not (tmp_path / "kbs" / "kb1").exists()
    (tmp_path / "kbs" / "kb1").mkdir()  # the KB exists: raw/ and sub/ are created
    assert ingest.place_raw_file(src, dst) == "hardlink"


def test_kb_deleted_during_ingest_is_cancelled_without_gaps(tmp_path):
    store = ReviewStore(tmp_path / "review.json", clock=SimClock(0))
    flag = {"deleted": False}

    def delete_kb(job):
        flag["deleted"] = True

    steps = ingest.StepSet(
        lambda j: None, lambda j: None, delete_kb, lambda j: None, lambda j: None
    )
    runner = runner_mod.IncrementalBatchRunner(
        [FakeEngine("ovisocr3", failed=[0]), eng.ManualEngine()],
        kb_base=tmp_path / "kbs",
        work_root=tmp_path / "work",
        steps=steps,
        review=store,
        cancelled=lambda fid: flag["deleted"],
    )
    out = runner.run_batch([qfile("f1", "kb1", make_pdf(tmp_path / "a.pdf", 2))])
    assert out == {"f1": runner_mod.CANCELLED}
    assert store.files("kb1") == []


def test_place_step_rechecks_cancellation(tmp_path):
    base = kb(tmp_path)
    job = job_for(base, make_pdf(tmp_path / "a.pdf"), "a.pdf")
    job.cancel_check = lambda: True
    with pytest.raises(ingest.JobCancelled):
        steps_with([], {}).add_documents(job)
    assert not (base / "kb1" / "raw" / "a.pdf").exists()


# 3 -- cleanup does not mask the original error ------------------------------------------------


def test_replacement_cleanup_failure_does_not_mask_the_index_error(tmp_path):
    base = kb(tmp_path)
    make_pdf(base / "kb1" / "raw" / "a.pdf", 1, "old")
    new = make_pdf(tmp_path / "a2.pdf", 1, "new")

    class DoubleFail(FakeOps):
        def index(self, path, *, allow_duplicates):
            raise RuntimeError("index failed")

        def unindex(self, key):
            raise ValueError("cleanup failed")

    steps = ingest_steps = None
    from deeptutor.services.ocr_incremental.steps import ProductionSteps

    steps = ProductionSteps(ops_factory=lambda job, provider: DoubleFail(job, provider, []))
    with pytest.raises(RuntimeError, match="index failed"):
        steps.add_documents(job_for(base, new, "a.pdf", replaces="a.pdf", file_id="F"))
    del ingest_steps


# 4 -- retry work dir removed on a stop -------------------------------------------------------


def test_retry_work_dir_is_removed_when_the_chain_stops(tmp_path):
    store = ReviewStore(tmp_path / "review.json", clock=SimClock(0))
    _gap_book(tmp_path, store)
    state = {"stop": False}

    class Stopping(FakeEngine):
        def run(self, *a, **k):
            state["stop"] = True
            return super().run(*a, **k)

    runner = runner_mod.IncrementalBatchRunner(
        [Stopping("ovisocr3"), eng.ManualEngine()],
        kb_base=tmp_path / "kbs",
        work_root=tmp_path / "work",
        steps=noop_steps(),
        review=store,
        stop=lambda: state["stop"],
    )
    assert runner.run_retries() == {}
    assert not [p for p in (tmp_path / "work" / ".work").iterdir() if p.name.startswith("retry-")]
    assert store.pending_retries()  # still retry_queued


# 5 -- exact temp pattern ----------------------------------------------------------------------


def test_temp_reclaim_does_not_touch_a_longer_names_temp(tmp_path, monkeypatch):
    import errno

    raw = tmp_path / "raw"
    raw.mkdir()
    mine = raw / ".a.pdf.12.deadbeef.ocr-tmp"
    other = raw / ".a.pdf.bak.12.deadbeef.ocr-tmp"
    mine.write_bytes(b"x")
    other.write_bytes(b"y")
    ingest.place_raw_file(make_pdf(tmp_path / "s.pdf"), raw / "a.pdf")
    assert not mine.exists() and other.exists()
    del errno, monkeypatch


# 6 -- marker pruned ---------------------------------------------------------------------------


def test_marker_entry_is_pruned_once_indexed(tmp_path):
    base = kb(tmp_path)
    steps_with([], {}).add_documents(job_for(base, make_pdf(tmp_path / "a.pdf"), "a.pdf"))
    assert not (base / "kb1" / ".ocr_incremental_placed.json").exists()


# 7 -- cancelled orphan dropped ----------------------------------------------------------------


def test_cancelled_orphan_is_dropped_at_recovery(tmp_path):
    class Crash(BaseException):
        pass

    class Crashing:
        def run_batch(self, files):
            q.drop_kb("kb")  # the KB is deleted, then the process dies mid-run
            raise Crash()

    clock = SimClock(0)
    q = queue_mod.IncrementalQueue(tmp_path / "state", clock=clock, runner=Crashing())
    row = q.enqueue("kb", make_pdf(tmp_path / "a.pdf"))
    clock.set(60)
    with pytest.raises(Crash):
        q.tick()
    q2 = queue_mod.IncrementalQueue(tmp_path / "state", clock=clock, runner=Crashing())
    assert q2.list_files() == []
    with pytest.raises(KeyError):
        q2.status(row.file_id)


# 8 -- doc_meta key normalised, replaced entry fills gaps -------------------------------------


def test_doc_meta_replacement_key_is_normalised_and_fills_missing_fields(tmp_path):
    base = kb(tmp_path)
    raw = base / "kb1" / "raw"
    (raw / "new.pdf").write_bytes(b"%PDF-1.4")
    from tests._support.document_metadata import write_document_metadata

    ids = write_document_metadata(
        base / "kb1",
        {
            "sub/old.pdf": {
                "tags": ["教材"],
                "discipline": "math",
                "bib": {"title": "T"},
                "upload_refs": [{"file_id": "o"}],
            },
            "new.pdf": {"tags": [], "upload_refs": [{"file_id": "n"}]},
        },
    )
    job = ingest.IngestJob(
        "kb1",
        base,
        "new.pdf",
        "1" * 64,
        raw / "new.pdf",
        tmp_path / "x",
        [],
        "",
        "upload",
        [],
        replaces="./sub//old.pdf",
        owner="test-admin",
    )
    ingest.write_doc_meta(job)
    meta = json.loads((base / "kb1" / "doc_meta.json").read_text())
    assert ids["sub/old.pdf"] not in meta
    entry = meta[ids["new.pdf"]]
    assert entry["tags"] == ["教材"] and entry["discipline"] == "math"
    assert "bib" not in entry  # the replaced file's generated bib is not carried
    assert [r["file_id"] for r in entry["upload_refs"]] == ["n", "o"]
