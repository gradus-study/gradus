"""OCR engine chain: replacement, retries and review actions."""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

import errno
import hashlib
import json
import logging
import os
from pathlib import Path
import sys
import threading
import time
from types import SimpleNamespace

import pytest

from deeptutor.services.ocr_incremental import engines as eng
from deeptutor.services.ocr_incremental import ingest
from deeptutor.services.ocr_incremental import queue as queue_mod
from deeptutor.services.ocr_incremental import runner as runner_mod
from deeptutor.services.ocr_incremental.review import ReviewStore
from deeptutor.services.ocr_incremental.spend import SpendLedger
from deeptutor.services.ocr_incremental.steps import ForeignCacheConflict, ProductionSteps
from tests._support.clock import SimClock

from .test_incremental_runner import (
    FakeEngine,
    fake_serving,
    invocations,
    make_pdf,
    modal,
    noop_steps,
    qfile,
    sha,
)

# --- fake KB operations ---------------------------------------------------------------------


class FakeOps:
    """Records index operations; ``fail`` names an operation (and key) that raises once."""

    def __init__(self, job, provider, log, *, hashes=None, fail=None):
        self.job, self.log, self.fail = job, log, fail
        self._hashes = hashes if hashes is not None else {}

    def _maybe_fail(self, op, key):
        if self.fail == (op, key):
            raise RuntimeError(f"{op} {key} failed")

    def hashes(self):
        return dict(self._hashes)

    def index(self, path, *, allow_duplicates):
        key = path.relative_to(self.job.kb_dir / "raw").as_posix()
        self.log.append(("index", key))
        self._maybe_fail("index", key)
        self._hashes[key] = hashlib.sha256(path.read_bytes()).hexdigest()

    def unindex(self, key):
        self.log.append(("unindex", key))
        self._maybe_fail("unindex", key)

    def remove_assets(self, key):
        self.log.append(("assets", key))

    def remove_raw(self, key):
        self.log.append(("remove_raw", key))
        (self.job.kb_dir / "raw" / key).unlink(missing_ok=True)
        self._hashes.pop(key, None)


def kb(tmp_path, name="kb1"):
    base = tmp_path / "kbs"
    (base / name / "raw").mkdir(parents=True)
    (base / name / "metadata.json").write_text(
        json.dumps({"library_search_label": f"synthetic-{name}"})
    )
    (base / "kb_config.json").write_text(
        json.dumps(
            {
                "knowledge_bases": {
                    name: {
                        "rag_provider": "library_search",
                        "parse_policy": "cache_only",
                        "created_at": "t1",
                    }
                }
            }
        )
    )
    return base


def job_for(base, src, raw_name, **extra):
    from deeptutor.access.account import get_current_user
    from deeptutor.knowledge.document_registry import register_library_document

    register_library_document(base / "kb1" / "metadata.json", raw_name)

    extra.setdefault("owner", get_current_user().id)
    return ingest.IngestJob(
        "kb1", base, raw_name, sha(src), src, base / "x.json", [], "", "upload", [], **extra
    )


def steps_with(log, shared_hashes, fail=None):
    def factory(job, provider):
        return FakeOps(job, provider, log, hashes=shared_hashes, fail=fail)

    return ProductionSteps(ops_factory=factory)


# --- Replacement ordering ---------------------------------------------------------------


def test_different_name_replacement_indexes_new_before_removing_old(tmp_path):
    base = kb(tmp_path)
    old = make_pdf(base / "kb1" / "raw" / "old.pdf", 1, "old")
    hashes = {"old.pdf": sha(old)}
    new = make_pdf(tmp_path / "new.pdf", 1, "new")
    log: list = []
    steps_with(log, hashes).add_documents(
        job_for(base, new, "new.pdf", replaces="old.pdf", replaces_sha256=sha(old))
    )
    assert log.index(("index", "new.pdf")) < log.index(("unindex", "old.pdf"))
    assert (
        not (base / "kb1" / "raw" / "old.pdf").exists()
        and (base / "kb1" / "raw" / "new.pdf").exists()
    )


def test_failed_new_index_leaves_the_old_document_intact(tmp_path):
    base = kb(tmp_path)
    old = make_pdf(base / "kb1" / "raw" / "old.pdf", 1, "old")
    before = old.read_bytes()
    new = make_pdf(tmp_path / "new.pdf", 1, "new")
    log: list = []
    with pytest.raises(RuntimeError):
        steps_with(log, {"old.pdf": sha(old)}, fail=("index", "new.pdf")).add_documents(
            job_for(base, new, "new.pdf", replaces="old.pdf")
        )
    assert old.read_bytes() == before
    assert not (base / "kb1" / "raw" / "new.pdf").exists()
    assert not any(op in ("unindex", "remove_raw") and key == "old.pdf" for op, key in log)


def test_same_name_replacement_uses_a_temp_name_and_ends_clean(tmp_path):
    base = kb(tmp_path)
    old = make_pdf(base / "kb1" / "raw" / "a.pdf", 1, "old")
    new = make_pdf(tmp_path / "a2.pdf", 1, "new")
    log: list = []
    hashes = {"a.pdf": sha(old)}
    steps_with(log, hashes).add_documents(
        job_for(base, new, "a.pdf", replaces="a.pdf", file_id="F")
    )
    raw = base / "kb1" / "raw"
    assert (raw / "a.pdf").read_bytes() == new.read_bytes()
    assert log[0] == ("index", ".ocr-replace/F/a.pdf")
    assert log.index(("remove_raw", "a.pdf")) < log.index(("index", "a.pdf"))
    assert (
        "unindex",
        "a.pdf",
    ) not in log  # the old entries are replaced by the add, never removed first
    assert log[-1] == ("remove_raw", ".ocr-replace/F/a.pdf")
    assert not (raw / ".ocr-replace").exists()


def test_same_name_failure_before_the_swap_keeps_the_old_file(tmp_path):
    base = kb(tmp_path)
    old = make_pdf(base / "kb1" / "raw" / "a.pdf", 1, "old")
    before = old.read_bytes()
    new = make_pdf(tmp_path / "a2.pdf", 1, "new")
    with pytest.raises(RuntimeError):
        steps_with([], {"a.pdf": sha(old)}, fail=("index", ".ocr-replace/F/a.pdf")).add_documents(
            job_for(base, new, "a.pdf", replaces="a.pdf", file_id="F")
        )
    assert old.read_bytes() == before
    assert not (base / "kb1" / "raw" / ".ocr-replace" / "F" / "a.pdf").exists()


def test_same_name_rerun_after_the_swap_never_removes_the_new_file(tmp_path):
    base = kb(tmp_path)
    new = make_pdf(tmp_path / "a2.pdf", 1, "new")
    raw = base / "kb1" / "raw"
    (raw / "a.pdf").write_bytes(new.read_bytes())  # the first run got as far as the rename
    log: list = []
    steps_with(log, {}).add_documents(job_for(base, new, "a.pdf", replaces="a.pdf", file_id="F"))
    assert ("remove_raw", "a.pdf") not in log and (raw / "a.pdf").read_bytes() == new.read_bytes()


def test_failed_replacement_keeps_the_review_entry_pending(tmp_path):
    store = ReviewStore(tmp_path / "review.json", clock=SimClock(0))
    store.add_gaps("kb1", "old", "1" * 64, "a.pdf", "/x", [1])
    store.act("kb1", "old", 1, "replace")

    def failing(job):
        raise RuntimeError("index down")

    steps = ingest.StepSet(lambda j: None, lambda j: None, failing, lambda j: None, lambda j: None)
    runner = runner_mod.IncrementalBatchRunner(
        [FakeEngine("ovisocr3"), eng.ManualEngine()],
        kb_base=tmp_path / "kbs",
        work_root=tmp_path / "w",
        steps=steps,
        review=store,
    )
    new = make_pdf(tmp_path / "n.pdf", 1)
    out = runner.run_batch(
        [qfile("new", "kb1", new, name="a.pdf", replaces="old", replaces_name="a.pdf")]
    )
    assert out["new"]
    assert [p["state"] for p in store.files("kb1")[0]["pages"]] == ["awaiting_replacement"]


def test_replaces_name_is_validated(tmp_path):
    runner = runner_mod.IncrementalBatchRunner(
        [FakeEngine("ovisocr3"), eng.ManualEngine()],
        kb_base=tmp_path / "kbs",
        work_root=tmp_path / "w",
        steps=noop_steps(),
    )
    new = make_pdf(tmp_path / "n.pdf", 1)
    out = runner.run_batch(
        [qfile("new", "kb1", new, name="a.pdf", replaces="old", replaces_name="../../etc/x")]
    )
    assert "invalid raw name" in out["new"]


# --- kb_plan ------------------------------------------------------------------------------


def _plan(path, docs):
    path.write_text(
        json.dumps({"schema": "kb_plan", "version": 1, "kbs": {"kb1": {"documents": docs}}})
    )


def _doc(name, digest):
    return {
        "raw_name": name,
        "sha256": digest,
        "kind": "pdf",
        "source_path": name,
        "tags": [],
        "discipline": "",
        "source_kind": "book",
        "upload_refs": [],
    }


def test_same_name_replacement_swaps_the_plan_entry_idempotently(tmp_path):
    base = kb(tmp_path)
    raw = base / "kb1" / "raw"
    new = make_pdf(raw / "a.pdf", 1, "new")
    plan = tmp_path / "plan.json"
    _plan(plan, [_doc("a.pdf", "1" * 64), _doc("b.pdf", "2" * 64)])
    steps = ProductionSteps(plan_path=plan)
    job = job_for(base, new, "a.pdf", replaces="a.pdf", replaces_sha256="1" * 64, kb_key="kb1")
    steps.write_doc_meta(job)
    docs = json.loads(plan.read_text())["kbs"]["kb1"]["documents"]
    assert [(d["raw_name"], d["sha256"]) for d in docs] == [
        ("a.pdf", sha(new)),
        ("b.pdf", "2" * 64),
    ]
    before = plan.read_bytes()
    steps.write_doc_meta(job)  # re-run: unchanged, the new entry is never removed
    assert plan.read_bytes() == before


def test_plan_is_only_updated_for_admin_account_kbs(tmp_path):
    base = kb(tmp_path)
    new = make_pdf(base / "kb1" / "raw" / "a.pdf", 1)
    plan = tmp_path / "plan.json"
    _plan(plan, [])
    before = plan.read_bytes()
    ProductionSteps(plan_path=plan).write_doc_meta(
        job_for(base, new, "a.pdf", kb_key="u/7/abcd1234/kb1")
    )
    assert plan.read_bytes() == before


# --- Retries ------------------------------------------------------------


def _gap_run(tmp_path, store, steps=None):
    a = make_pdf(tmp_path / "a.pdf", 3)
    first = runner_mod.IncrementalBatchRunner(
        [FakeEngine("ovisocr3", failed=[1]), eng.ManualEngine()],
        kb_base=tmp_path / "kbs",
        work_root=tmp_path / "work",
        steps=steps or noop_steps(),
        review=store,
    )
    assert first.run_batch([qfile("f1", "kb1", a)]) == {"f1": None}
    store.act("kb1", "f1", 1, "retry")
    return a


def test_failed_reindex_returns_pages_to_needs_review_with_the_error(tmp_path):
    store = ReviewStore(tmp_path / "review.json", clock=SimClock(0))
    _gap_run(tmp_path, store)

    def failing(job):
        if job.reindex:
            raise RuntimeError("index down")

    steps = ingest.StepSet(lambda j: None, lambda j: None, failing, lambda j: None, lambda j: None)
    second = runner_mod.IncrementalBatchRunner(
        [FakeEngine("ovisocr3"), eng.ManualEngine()],
        kb_base=tmp_path / "kbs",
        work_root=tmp_path / "work",
        steps=steps,
        review=store,
    )
    out = second.run_retries()
    assert "reindex failed" in out["f1"]
    page = store.files("kb1")[0]["pages"][0]
    assert page["state"] == "needs_review" and "index down" in page["error"]


def test_reindex_replaces_in_place_without_unindexing(tmp_path):
    base = kb(tmp_path)
    src = make_pdf(base / "kb1" / "raw" / "a.pdf", 1)
    log: list = []
    steps_with(log, {"a.pdf": sha(src)}).add_documents(job_for(base, src, "a.pdf", reindex=True))
    assert log == [("index", "a.pdf")]


def test_retry_after_a_crash_reuses_the_fixed_cache_without_paying_again(tmp_path):
    store = ReviewStore(tmp_path / "review.json", clock=SimClock(0))
    _gap_run(tmp_path, store)
    calls = {"n": 0}

    def flaky(job):
        if job.reindex:
            calls["n"] += 1
            if calls["n"] == 1:
                raise RuntimeError("crash after the cache swap")

    steps = ingest.StepSet(lambda j: None, lambda j: None, flaky, lambda j: None, lambda j: None)
    ovis = FakeEngine("ovisocr3")
    runner = runner_mod.IncrementalBatchRunner(
        [ovis, eng.ManualEngine()],
        kb_base=tmp_path / "kbs",
        work_root=tmp_path / "work",
        steps=steps,
        review=store,
    )
    assert runner.run_retries()["f1"]
    assert ovis.calls == [[1]]
    store.act("kb1", "f1", 1, "retry")
    assert runner.run_retries() == {"f1": None}
    assert ovis.calls == [[1]]  # the page was already in the shared cache: no engine call
    assert store.files("kb1") == []


def test_unexpected_retry_error_does_not_loop(tmp_path):
    store = ReviewStore(tmp_path / "review.json", clock=SimClock(0))
    _gap_run(tmp_path, store)

    class Boom(FakeEngine):
        def run(self, *a, **k):
            raise KeyError("bug")

    runner = runner_mod.IncrementalBatchRunner(
        [Boom("ovisocr3")],
        kb_base=tmp_path / "kbs",
        work_root=tmp_path / "work",
        steps=noop_steps(),
        review=store,
    )
    runner.run_retries()  # the engine bug ends as an error result; no page is fixed
    assert store.pending_retries() == []
    assert store.files("kb1")[0]["pages"][0]["state"] == "needs_review"


def test_failing_retry_gate_leaves_the_published_cache_untouched(tmp_path):
    store = ReviewStore(tmp_path / "review.json", clock=SimClock(0))
    a = _gap_run(tmp_path, store)
    book = tmp_path / "work" / sha(a)[:16]
    before = (book / "ocr_pages.json").read_bytes()
    vendor_before = sorted(p.name for p in (book / "raw" / "vendor").iterdir())

    class Bad(FakeEngine):
        def run(self, pdf_path, page_map, out_dir):
            result = super().run(pdf_path, page_map, out_dir)
            # An element problem is now demoted per page before the retry is
            # published; a vendor file of another engine is caught only by the publish gate (stored files)
            for payload in result.archive.values():
                payload["engine"] = "mineru-vlm"
            return result

    runner = runner_mod.IncrementalBatchRunner(
        [Bad("ovisocr3"), eng.ManualEngine()],
        kb_base=tmp_path / "kbs",
        work_root=tmp_path / "work",
        steps=noop_steps(),
        review=store,
    )
    out = runner.run_retries()
    assert out["f1"].startswith("server-side gate failed")
    assert (book / "ocr_pages.json").read_bytes() == before
    assert sorted(p.name for p in (book / "raw" / "vendor").iterdir()) == vendor_before
    assert not [p for p in (tmp_path / "work").iterdir() if ".retry-" in p.name]
    assert store.files("kb1")[0]["pages"][0]["state"] == "needs_review"


# --- Replacement with existing content ---------------------------------------------------


def test_replacement_with_content_already_in_the_kb_is_refused(tmp_path):
    q = queue_mod.IncrementalQueue(
        tmp_path / "state", clock=SimClock(0), runner=SimpleNamespace(run_batch=dict)
    )
    pdf = make_pdf(tmp_path / "a.pdf")
    q.enqueue("kb", pdf)
    with pytest.raises(queue_mod.ReplacementConflict):
        q.enqueue("kb", pdf, replaces="old", replaces_name="a.pdf")
    assert all(r.replaces is None for r in q.list_files("kb"))


# --- Signals, ledger rows, stop checks ---------------------------------------------------


def test_every_invocation_is_recorded_including_errors(tmp_path, monkeypatch):
    monkeypatch.setenv("FAKE_MODE", "fail_after")
    ledger = SpendLedger(tmp_path / "spend.json", clock=SimClock(0))
    pdf = make_pdf(tmp_path / "a.pdf", 2)
    assert modal(ledger=ledger).run(pdf, [0, 1], tmp_path / "out").status == "error"
    monkeypatch.setenv("FAKE_MODE", "sleep")
    assert modal(ledger=ledger, timeout_s=1).run(pdf, [0, 1], tmp_path / "out2").status == "timeout"
    rows = ledger.entries()
    assert [(r["status"], r["run_id"], r["actual_usd"]) for r in rows] == [
        ("error", "abcdefabcdefabcd", 0.07),
        ("timeout", None, None),
    ]


def test_cloud_calls_are_recorded_and_stop_is_checked_per_part(tmp_path, monkeypatch):
    monkeypatch.setenv("PADDLE_OCR_TOKEN", "not-a-real-token")
    ledger = SpendLedger(tmp_path / "spend.json", clock=SimClock(0))
    state = {"stop": False}

    class Transport:
        def __init__(self):
            self.calls = 0

        def convert(self, pdf_path, *, token, engine):
            self.calls += 1
            state["stop"] = True  # shutdown after the first part
            import pypdfium2

            n = len(pypdfium2.PdfDocument(str(pdf_path)))
            return eng.CloudResult(
                "ok",
                [
                    (
                        k,
                        {"page_index": k, "source": "ocr", "engine": engine, "elements": []},
                        {"engine": engine},
                    )
                    for k in range(n)
                ],
                None,
            )

    transport = Transport()
    engine = eng.paddle_engine(transport, ledger=ledger, stop=lambda: state["stop"])
    pdf = make_pdf(tmp_path / "big.pdf", 250)
    result = engine.run(pdf, list(range(250)), tmp_path / "out")
    assert transport.calls == 1 and result.status == "partial" and len(result.failed_pages) == 50
    assert [(r["engine"], r["pages"], r["status"]) for r in ledger.entries()] == [
        ("paddleocr-vl-1.6", 200, "ok")
    ]


def test_wall_timeout_scales_with_pages_and_timeout_flag_is_passed(tmp_path, monkeypatch):
    from .test_incremental_runner import FakeOvisHttpTransport

    log = tmp_path / "calls.log"
    monkeypatch.setenv("FAKE_LOG", str(log))
    cfg = eng.ModalConfig(
        max_usd=0.5,
        max_usd_worst=1.0,
        max_pages_per_call=60,
        max_containers=2,
        timeout_s=100,
        per_page_s=2.0,
        max_timeout_s=500,
        per_call_timeout_s=900,
    )
    assert cfg.wall_timeout_s(10) == 120 and cfg.wall_timeout_s(1000) == 500
    pdf = make_pdf(tmp_path / "a.pdf", 1)
    eng.ModalOvisEngine(cfg, transport=FakeOvisHttpTransport()).run(pdf, [0], tmp_path / "out")
    assert json.loads(log.read_text(encoding="utf-8").splitlines()[0])["timeout_s"] == 900


# --- Raw copy fallback and reclaim --------------------------------------------------------


def test_copy_fallback_goes_through_a_temp_and_leaves_none(tmp_path, monkeypatch):
    src = make_pdf(tmp_path / "s.pdf")
    dst = tmp_path / "raw" / "a.pdf"
    dst.parent.mkdir()
    (dst.parent / ".a.pdf.1.deadbeef.ocr-tmp").write_bytes(b"stale")  # a crashed earlier copy

    def exdev(*a, **k):
        raise OSError(errno.EXDEV, "cross-device")

    monkeypatch.setattr(os, "link", exdev)
    assert ingest.place_raw_file(src, dst) == "copy"
    assert dst.read_bytes() == src.read_bytes()
    assert [p.name for p in dst.parent.iterdir()] == ["a.pdf"]


def test_only_a_marker_tracked_unindexed_file_is_reclaimed(tmp_path):
    base = kb(tmp_path)
    raw = base / "kb1" / "raw"
    stale = raw / "a.pdf"
    stale.write_bytes(b"%PDF-1.4 earlier version")
    (base / "kb1" / ".ocr_incremental_placed.json").write_text(json.dumps({"a.pdf": sha(stale)}))
    new = make_pdf(tmp_path / "a.pdf")
    log: list = []
    steps_with(log, {}).add_documents(job_for(base, new, "a.pdf"))
    assert stale.read_bytes() == new.read_bytes()
    other = raw / "b.pdf"
    other.write_bytes(b"%PDF-1.4 the user's own file")
    with pytest.raises(FileExistsError):
        steps_with([], {}).add_documents(
            job_for(base, make_pdf(tmp_path / "b.pdf", tag="b"), "b.pdf")
        )
    assert other.read_bytes() == b"%PDF-1.4 the user's own file"


# --- Batch dirs, no second paid run ----------------------------------------------


def test_batch_work_dirs_are_removed_after_success_and_aged_out_after_failure(
    tmp_path, monkeypatch
):
    repo = fake_serving(tmp_path / "repo")
    a = make_pdf(tmp_path / "a.pdf", 1)
    runner = runner_mod.IncrementalBatchRunner(
        [modal(repo), eng.ManualEngine()],
        kb_base=tmp_path / "kbs",
        work_root=tmp_path / "work",
        steps=noop_steps(),
    )
    assert runner.run_batch([qfile("f1", "kb1", a)]) == {"f1": None}
    assert list((tmp_path / "work" / ".work").iterdir()) == []
    stale = tmp_path / "work" / ".work" / "batch-old"
    stale.mkdir()
    stale_time = 1_700_000_000 - 90000
    os.utime(stale, (stale_time, stale_time))
    assert runner.cleanup_work() == ["batch-old"]


def test_failure_after_the_shared_spawn_never_reruns_modal(tmp_path, monkeypatch):
    repo = fake_serving(tmp_path / "repo")
    log = tmp_path / "calls.log"
    monkeypatch.setenv("FAKE_LOG", str(log))
    engine = modal(repo)
    real = engine.run_many

    def crashing(sources, out_dir):
        real(sources, out_dir)
        raise RuntimeError("could not read the results")

    engine.run_many = crashing
    mineru = FakeEngine("mineru-vlm")
    a, b = make_pdf(tmp_path / "a.pdf", 1, "a"), make_pdf(tmp_path / "b.pdf", 1, "b")
    runner = runner_mod.IncrementalBatchRunner(
        [engine, mineru, eng.ManualEngine()],
        kb_base=tmp_path / "kbs",
        work_root=tmp_path / "work",
        steps=noop_steps(),
    )
    assert runner.run_batch([qfile("f1", "kb1", a), qfile("f2", "kb1", b)]) == {
        "f1": None,
        "f2": None,
    }
    assert len(invocations(log)) == 1  # one paid invocation, no per-document second run
    assert mineru.calls == [[0], [0]]  # the pages went down the chain instead


# --- Foreign parse-cache entry ----------------------------------------------------------


def _ours_book(tmp_path, pdf):
    runner = runner_mod.IncrementalBatchRunner(
        [FakeEngine("ovisocr3", failed=[0]), eng.ManualEngine()],
        kb_base=tmp_path / "kbs",
        work_root=tmp_path / "work",
        steps=noop_steps(),
    )
    assert runner.run_batch([qfile("f1", "kb1", pdf)]) == {"f1": None}
    return tmp_path / "work" / sha(pdf)[:16] / "ocr_pages.json"


def test_foreign_entry_is_kept_and_a_retry_refuses_to_overwrite_it(tmp_path):
    from scripts import import_ocr_cache

    pdf = make_pdf(tmp_path / "a.pdf", 2)
    doc_path = _ours_book(tmp_path, pdf)
    foreign = tmp_path / "foreign"
    (foreign / "raw" / "vendor").mkdir(parents=True)
    (foreign / "raw" / "vendor" / "p0000.ovisocr3.json").write_text(
        json.dumps({"engine": "ovisocr3"})
    )
    (foreign / "raw" / "vendor" / "p0001.ovisocr3.json").write_text(
        json.dumps({"engine": "ovisocr3"})
    )
    pages = [
        {
            "page_index": i,
            "source": "ocr",
            "engine": "ovisocr3",
            "vendor_raw": f"raw/vendor/p{i:04d}.ovisocr3.json",
            "elements": [{"category": "text", "content": "FOREIGN", "bbox": [0, 0, 9, 9]}],
        }
        for i in range(2)
    ]
    (foreign / "ocr_pages.json").write_text(
        json.dumps(
            {
                "schema": "ocr_pages",
                "version": 2,
                "engine": "ovisocr",
                "engine_version": "x",
                "pages": pages,
            }
        )
    )
    cache = tmp_path / "cache"
    assert (
        import_ocr_cache._import_one(
            pdf, foreign / "ocr_pages.json", cache, engine="ovisocr", signature="sigt"
        )["status"]
        == "imported"
    )
    steps = ProductionSteps(cache_root=cache, signature="sigt")
    job = ingest.IngestJob(
        "kb1",
        tmp_path / "kbs",
        "a.pdf",
        sha(pdf),
        pdf,
        doc_path,
        [],
        "",
        "upload",
        [],
        upstream={
            "dt_commit": "x",
            "ocr_serving_commit": "y",
            "model_revision": "z",
            "engines": {},
        },
        owner="test-admin",
    )
    steps.import_cache(job)
    assert job.foreign_cache and job.entry_dir is not None
    manifest_before = (job.entry_dir / "manifest.json").read_bytes()
    steps.write_manifest(job)
    assert (job.entry_dir / "manifest.json").read_bytes() == manifest_before
    retry = ingest.IngestJob(
        "kb1",
        tmp_path / "kbs",
        "a.pdf",
        sha(pdf),
        pdf,
        doc_path,
        [],
        "",
        "upload",
        [],
        reindex=True,
        owner="test-admin",
    )
    with pytest.raises(ForeignCacheConflict):
        steps.import_cache(retry)
    assert "FOREIGN" in (job.entry_dir / "ocr_pages.json").read_text()


def test_foreign_entry_registers_no_gaps(tmp_path):
    store = ReviewStore(tmp_path / "review.json", clock=SimClock(0))

    def foreign(job):
        job.foreign_cache = True

    steps = ingest.StepSet(foreign, lambda j: None, lambda j: None, lambda j: None, lambda j: None)
    runner = runner_mod.IncrementalBatchRunner(
        [FakeEngine("ovisocr3", failed=[0]), eng.ManualEngine()],
        kb_base=tmp_path / "kbs",
        work_root=tmp_path / "work",
        steps=steps,
        review=store,
    )
    assert runner.run_batch([qfile("f1", "kb1", make_pdf(tmp_path / "a.pdf", 2))]) == {"f1": None}
    assert store.files("kb1") == [] and runner.pop_details()["f1"]["has_gaps"] is False


# --- Bisection budget per refused part, no batch cap -------------------------


def _refuse_big_serving(root: Path) -> Path:
    repo = fake_serving(root)
    main = repo / "ocr_serving" / "__main__.py"
    main.write_text(
        main.read_text().replace(
            'if mode == "refuse_many" and len(pdfs) > 1:',
            'if mode == "refuse_big" and any(len(pypdfium2.PdfDocument(p)) > 1 for p in pdfs):\n'
            '    sys.exit(3)\nif mode == "refuse_many" and len(pdfs) > 1:',
        )
    )
    return repo


def test_accepted_parts_all_run_on_modal_without_a_batch_cap(tmp_path, monkeypatch):
    repo = fake_serving(tmp_path / "repo")
    log = tmp_path / "calls.log"
    monkeypatch.setenv("FAKE_LOG", str(log))
    book = make_pdf(tmp_path / "book.pdf", 5)
    # 5 parts (page cap 1) all accepted at once: one invocation, every page on Modal
    result = modal(repo, max_pages=1).run(book, list(range(5)), tmp_path / "out")
    assert result.status == "ok" and sorted(result.pages) == list(range(5))
    assert [c["pdfs"] for c in invocations(log)] == [5]
    # the same 5 parts when ocr_serving only accepts one PDF per invocation: 5 paid invocations,
    # all of them run (no aggregate limit), and no page falls back to the cloud
    log.unlink()
    monkeypatch.setenv("FAKE_MODE", "refuse_many")
    mineru = FakeEngine("mineru-vlm")
    chain = eng.run_chain(
        [modal(repo, max_pages=1), mineru, eng.ManualEngine()], book, list(range(5)), tmp_path / "w"
    )
    ran = [c["pdfs"] for c in invocations(log) if c["pdfs"] == 1]
    assert len(ran) == 5 and mineru.calls == []
    assert {o.engine for o in chain.pages.values()} == {"ovisocr3"}


def test_a_refused_part_bisects_within_its_own_budget_while_others_run(tmp_path, monkeypatch):
    log = tmp_path / "calls.log"
    monkeypatch.setenv("FAKE_LOG", str(log))
    monkeypatch.setenv("FAKE_MODE", "refuse_big")  # any PDF with more than one page is refused
    big = make_pdf(tmp_path / "big.pdf", 8, "big")
    small = make_pdf(tmp_path / "small.pdf", 1, "small")
    big_result, small_result = modal().run_many(
        [(big, list(range(8))), (small, [0])], tmp_path / "out"
    )
    assert small_result.status == "ok"
    # the big part's page bisection ran two single-page sub-invocations (2 x max_usd_worst), then stopped
    assert sorted(b for b, o in big_result.pages.items() if o.status == "ok") == [0, 1]
    assert big_result.status == "partial" and big_result.failed_pages == [2, 3, 4, 5, 6, 7]
    chain_mineru = FakeEngine("mineru-vlm")
    chain = eng.run_chain(
        [modal(), chain_mineru, eng.ManualEngine()], big, list(range(8)), tmp_path / "w"
    )
    assert chain_mineru.calls == [
        [2, 3, 4, 5, 6, 7]
    ]  # the rest of that part goes down the cloud chain
    assert {chain.pages[p].engine for p in (0, 1)} == {"ovisocr3"}


# --- doc_meta merge ---------------------------------------------------------------------


def test_duplicate_and_reindex_paths_keep_existing_doc_meta(tmp_path):
    from tests._support.document_metadata import write_document_metadata

    base = kb(tmp_path)
    raw = base / "kb1" / "raw"
    (raw / "a.pdf").write_bytes(b"%PDF-1.4")
    ids = write_document_metadata(
        base / "kb1",
        {
            "a.pdf": {
                "tags": ["教材"],
                "discipline": "math",
                "source_kind": "book",
                "custom": 1,
                "upload_refs": [],
            }
        },
    )
    job = ingest.IngestJob(
        "kb1",
        base,
        "a.pdf",
        "1" * 64,
        raw / "a.pdf",
        tmp_path / "x",
        [],
        "",
        "upload",
        [{"file_id": "n"}],
        reindex=True,
        owner="test-admin",
    )
    ingest.write_doc_meta(job)
    entry = json.loads((base / "kb1" / "doc_meta.json").read_text())[ids["a.pdf"]]
    assert entry["tags"] == ["教材"] and entry["discipline"] == "math" and entry["custom"] == 1
    assert entry["source_kind"] == "book" and [r["file_id"] for r in entry["upload_refs"]] == ["n"]


# --- LOW ---------------------------------------------------------------------------------------


def test_auth_requests_refuse_redirects():
    from deeptutor.services.ocr_incremental import cloud_http

    handler = cloud_http._NoRedirect()
    assert handler.redirect_request(None, None, 302, "Found", {}, "https://elsewhere/") is None
    assert any(isinstance(h, cloud_http._NoRedirect) for h in cloud_http._OPENER.handlers)


def test_result_zip_bounds(tmp_path, monkeypatch):
    import io
    import zipfile

    from deeptutor.services.ocr_incremental import cloud_http

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as archive:
        for i in range(5):
            archive.writestr(f"f{i}.json", "{}")
    monkeypatch.setattr(cloud_http, "MAX_ZIP_MEMBERS", 3)
    with pytest.raises(RuntimeError, match="too many"):
        cloud_http._safe_extract(buf.getvalue(), tmp_path)

    class Resp:
        def read(self, n):
            return b"x" * n

    with pytest.raises(RuntimeError, match="too large"):
        cloud_http._read_capped(Resp(), 10)


def test_scrub_removes_tokens():
    assert "abcdef" not in eng.scrub("Authorization: Bearer abcdef1234")
    assert "sk-0123456789abcdef" not in eng.scrub("bad key sk-0123456789abcdef")


def test_daily_check_skips_ok_and_logs_needs_replacement_without_expiry(tmp_path, caplog):
    from datetime import date, datetime, timezone

    from deeptutor.services.ocr_incremental.credentials import CredentialRegistry

    class Clock:
        def now(self):
            return datetime(2026, 11, 12, 12, tzinfo=timezone.utc).timestamp()

    reg = CredentialRegistry(tmp_path / "c.json", clock=Clock())
    reg.set_expiry("MINERU_API_KEY", date(2027, 1, 1))  # ok: no warning
    reg.record_auth_failure("PADDLE_OCR_TOKEN")  # needs_replacement, no expiry: warned
    caplog.set_level(logging.WARNING)
    messages = reg.daily_check()
    assert len(messages) == 1 and "PADDLE_OCR_TOKEN" in messages[0]


def test_ensure_ticker_refuses_while_stopped_work_is_in_flight(reset_ocr_service):
    import asyncio
    import concurrent.futures

    from deeptutor.services.ocr_incremental import service

    async def scenario():
        future = asyncio.get_running_loop().create_future()
        service._stop.set()
        service._inflight = future
        try:
            service.ensure_ticker()
            return service._stop.is_set(), service._ticker
        finally:
            future.cancel()

    try:
        stopped, ticker = asyncio.run(scenario())
    finally:
        reset_ocr_service()
    assert stopped is True and ticker is None
    del concurrent


def test_retries_run_while_batches_are_due(tmp_path, monkeypatch, reset_ocr_service):
    import asyncio

    from deeptutor.services.ocr_incremental import service

    calls: list = []

    class BusyQueue:
        state_dir = tmp_path

        def cleanup_strays(self):
            return []

        def recover(self):
            return False

        def next_due_at(self):
            return 0.0  # a batch is always due

        def tick(self, *, stop=None):
            return []

    done = threading.Event()

    def record_retry():
        calls.append(1)
        done.set()

    monkeypatch.setattr(service, "_run_retries", record_retry)

    async def drive():
        task = asyncio.get_running_loop().create_task(service._tick_loop(BusyQueue()))
        await asyncio.to_thread(done.wait, 2)
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass

    try:
        asyncio.run(drive())
    finally:
        reset_ocr_service()
    assert calls, "retries must not be starved by due batches"
    assert service.RETRIES_EVERY_S == 60.0


def test_review_identity_and_kb_delete(tmp_path):
    store = ReviewStore(tmp_path / "review.json", clock=SimClock(0))
    store.add_gaps("kb1", "f1", "1" * 64, "a.pdf", "/x", [0], meta={"kb_identity": "t1"})
    assert store.files("kb1", identity="t1") and store.files("kb1", identity="t2") == []
    with pytest.raises(KeyError):
        store.act("kb1", "f1", 0, "retry", identity="t2")
    assert store.drop_kb("kb1") == 1 and store.files("kb1") == []
