"""Implementation tests for the incremental OCR engine chain and runner (queue carry-overs L1-L3).

Offline: synthetic PDFs, a fake ``ocr_serving`` package written to tmp_path, fake engines.
"""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

import hashlib
import json
import logging
import os
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace

import pytest

from deeptutor.services.ocr_incremental import engines as eng
from deeptutor.services.ocr_incremental import ingest
from deeptutor.services.ocr_incremental import queue as queue_mod
from deeptutor.services.ocr_incremental import runner as runner_mod
from deeptutor.services.ocr_incremental.review import ReviewStore
from deeptutor.services.ocr_incremental.spend import SpendLedger
from deeptutor.services.rag.tm_blocks.consistency import ConsistencyGate
from tests._support.clock import SimClock
from tests._support.pdf_fixtures import PDFBuilder


def make_pdf(path: Path, pages: int = 1, tag: str = "A") -> Path:
    doc = PDFBuilder()
    for i in range(pages):
        doc.add_page().text((72, 770), f"SYNTH {tag} page {i}")
    doc.write(path)
    return path


def sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


class FakeEngine:
    def __init__(self, name, *, failed=(), status="ok"):
        self.name = name
        self.failed = set(failed)
        self.status = status
        self.calls: list[list[int]] = []

    def run(self, pdf_path, page_map, out_dir):
        self.calls.append(list(page_map))
        if self.status != "ok":
            return eng.EngineResult(
                self.name, self.status, {}, list(page_map), None, self.status, {}
            )
        pages, failed, archive = {}, [], {}
        for book in page_map:
            bad = book in self.failed
            rel = f"raw/vendor/p{book:04d}.{self.name}.json"
            payload = {"engine": self.name, "meta": {}, "response": {"page": book}}
            elements = (
                []
                if bad
                else [{"category": "text", "content": f"SYNTH {book}", "bbox": [0, 0, 500, 500]}]
            )
            record = {
                "page_index": book,
                "source": "ocr",
                "engine": self.name,
                "elements": elements,
                "vendor_raw": rel,
            }
            pages[book] = eng.PageOutcome(
                book, self.name, "failed" if bad else "ok", record, payload, {}, None
            )
            archive[rel] = payload
            if bad:
                failed.append(book)
        return eng.EngineResult(
            self.name, "partial" if failed else "ok", pages, failed, None, None, archive
        )


def noop_steps(record=None):
    def add(job):
        if record is not None:
            record.append(job)

    return ingest.StepSet(
        import_cache=lambda job: None,
        assemble=lambda job: None,
        add_documents=add,
        write_doc_meta=lambda job: None,
        write_manifest=lambda job: None,
    )


def qfile(file_id, kb, path, name=None, **extra):
    return SimpleNamespace(
        file_id=file_id,
        kb_name=kb,
        sha256=sha(path),
        name=name or path.name,
        staged_path=str(path),
        upload_refs=[],
        **extra,
    )


# A fake ocr_serving that appends every invocation's PDF list to a log and can refuse
# invocations with more than one PDF (to exercise the cost bisection).
FAKE_MAIN = r"""
import hashlib, json, os, signal, sys
from pathlib import Path
import pypdfium2

args = sys.argv[1:]
log = os.environ.get("FAKE_LOG")
pdfs = [a for a in args[1:] if a.endswith(".pdf")]
if log:
    with open(log, "a", encoding="utf-8") as fh:
        fh.write(json.dumps({"pdfs": len(pdfs), "keys": sorted(k for k in os.environ if k in ("MINERU_API_KEY", "PADDLE_OCR_TOKEN"))}) + "\n")
mode = os.environ.get("FAKE_MODE", "ok")
if mode == "sleep":
    signal.pause()
if mode == "refuse_many" and len(pdfs) > 1:
    sys.exit(3)
out = Path(args[args.index("--out") + 1])
run_id = hashlib.sha256("".join(pdfs).encode()).hexdigest()[:16]
run = out / run_id
for pdf in map(Path, pdfs):
    sha16 = hashlib.sha256(pdf.read_bytes()).hexdigest()[:16]
    n = len(pypdfium2.PdfDocument(str(pdf)))
    book = run / sha16
    (book / "raw" / "vendor").mkdir(parents=True, exist_ok=True)
    pages = []
    for i in range(n):
        vr = f"raw/vendor/p{i:04d}.ovisocr3.json"
        (book / vr).write_text(json.dumps({"engine": "ovisocr3", "meta": {}, "response": {"p": i}}))
        pages.append({"page_index": i, "source": "ocr", "engine": "ovisocr3",
                      "elements": [{"category": "text", "content": "SYNTH", "bbox": [0, 0, 500, 500]}], "vendor_raw": vr})
    (book / "ocr_pages.json").write_text(json.dumps({"schema": "ocr_pages", "version": 2, "engine": "ovisocr",
                                                     "engine_version": "ovisocr3:fake", "pages": pages}))
    (book / "status.json").write_text(json.dumps({"failed_page_indexes": []}))
(run / "summary.json").write_text(json.dumps({"run_id": run_id, "estimate_usd": 0.1, "actual_usd": 0.05}))
print(json.dumps({"run_id": run_id, "calls": 1, "gpu": "L40S"}))
"""


class FakeOvisHttpTransport:
    """In-memory fake of ``OvisHttpTransport`` for offline runner tests."""

    def __init__(self, *, stop=None) -> None:
        self.stop = stop

    def run_job(
        self,
        pdfs,
        *,
        token,
        max_usd,
        max_usd_worst,
        max_pages_per_call,
        max_containers,
        timeout_s,
        wall_timeout_s=None,
    ):
        import io

        import pypdfium2

        from deeptutor.services.ocr_incremental.cloud_http import OvisJobResult

        log = os.environ.get("FAKE_LOG")
        if log:
            with open(log, "a", encoding="utf-8") as fh:
                fh.write(
                    json.dumps(
                        {
                            "pdfs": len(pdfs),
                            "timeout_s": timeout_s,
                            "keys": [
                                k for k in ("MINERU_API_KEY", "PADDLE_OCR_TOKEN") if k == token
                            ],
                        }
                    )
                    + "\n"
                )
        mode = os.environ.get("FAKE_MODE", "ok")
        if mode == "refuse_many" and len(pdfs) > 1:
            return OvisJobResult(
                status="cost_refused", job_id=None, error="cost_refused", can_bisect=True
            )
        if mode == "refuse_big":
            for _, data in pdfs:
                if len(pypdfium2.PdfDocument(io.BytesIO(data))) > 1:
                    return OvisJobResult(
                        status="cost_refused", job_id=None, error="cost_refused", can_bisect=True
                    )
        if mode == "sleep":
            for _ in range(2):
                if self.stop is not None and self.stop():
                    return OvisJobResult(
                        status="stopped", job_id="0123456789abcdef", error="stopped"
                    )
            return OvisJobResult(status="timeout", job_id=None, error="poll timeout")
        if mode == "fail_after":
            return OvisJobResult(
                status="error",
                job_id="abcdefabcdefabcd",
                estimate_usd=0.1,
                actual_usd=0.07,
                error="job failed",
            )
        empty_page = int(os.environ.get("FAKE_EMPTY_PAGE", "-1"))
        books = {}
        for sha_hex, data in pdfs:
            n = len(pypdfium2.PdfDocument(io.BytesIO(data)))
            pages = []
            vendor_raw = []
            for i in range(n):
                content = "   " if i == empty_page else "SYNTH"
                rel = f"raw/vendor/p{i:04d}.ovisocr3.json"
                pages.append(
                    {
                        "page_index": i,
                        "source": "ocr",
                        "engine": "ovisocr3",
                        "vendor_raw": rel,
                        "elements": [
                            {"category": "text", "bbox": [10, 10, 100, 100], "content": content}
                        ],
                    }
                )
                vendor_raw.append(
                    {"page_index": i, "relpath": rel, "payload": {"engine": "ovisocr3", "page": i}}
                )
            books[sha_hex] = {
                "sha256": sha_hex,
                "page_count": n,
                "ocr_pages": {
                    "schema": "ocr_pages",
                    "version": 2,
                    "engine": "ovisocr",
                    "engine_version": "synth-1",
                    "pages": pages,
                },
                "status": {"failed_page_indexes": []},
                "vendor_raw": vendor_raw,
            }
        return OvisJobResult(
            status="ok",
            job_id="0123456789abcdef",
            books=books,
            estimate_usd=0.01,
            actual_usd=0.01,
        )


def fake_serving(root: Path) -> Path:
    return root


def modal(repo: Path | None = None, *, ledger=None, stop=None, timeout_s=60, max_pages=60):
    cfg = eng.ModalConfig(
        max_usd=0.5,
        max_usd_worst=1.0,
        max_pages_per_call=max_pages,
        max_containers=2,
        timeout_s=timeout_s,
    )
    return eng.ModalOvisEngine(
        cfg, ledger=ledger, stop=stop, transport=FakeOvisHttpTransport(stop=stop)
    )


def invocations(log: Path) -> list[dict]:
    return [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []


# --- Gap documents pass the gate; one ocr_serving call per batch ---------


def test_gap_document_passes_consistency_gate_and_imports(tmp_path):
    from scripts import import_ocr_cache

    pdf = make_pdf(tmp_path / "a.pdf", 3)
    store = ReviewStore(tmp_path / "review.json", clock=SimClock(0))
    runner = runner_mod.IncrementalBatchRunner(
        [
            FakeEngine("ovisocr3", failed=[1]),
            FakeEngine("mineru-vlm", status="error"),
            eng.ManualEngine(),
        ],
        kb_base=tmp_path / "kbs",
        work_root=tmp_path / "work",
        steps=noop_steps(),
        review=store,
    )
    assert runner.run_batch([qfile("f1", "kb1", pdf)]) == {"f1": None}
    book = tmp_path / "work" / sha(pdf)[:16]
    doc = json.loads((book / "ocr_pages.json").read_text())
    assert doc["pages"][1]["engine"] == "manual" and doc["pages"][1]["elements"] == []
    assert ConsistencyGate(strict=True).check(doc, page_count=3, entry_dir=book).ok
    result = import_ocr_cache._import_one(
        pdf, book / "ocr_pages.json", tmp_path / "cache", engine="ovisocr", signature="sig4b"
    )
    assert result["status"] == "imported", result
    entry = Path(result["cache_dir"])
    stored = json.loads((entry / "ocr_pages.json").read_text())
    assert ConsistencyGate(strict=True).check(stored, page_count=3, entry_dir=entry).ok
    assert (entry / "raw/vendor/p0000.ovisocr3.json").is_file()
    assert runner.pop_details()["f1"] == {"has_gaps": True, "gap_pages": [1]}


def test_all_manual_document_passes_gate_and_imports(tmp_path):
    from scripts import import_ocr_cache

    pdf = make_pdf(tmp_path / "a.pdf", 2)
    runner = runner_mod.IncrementalBatchRunner(
        [FakeEngine("ovisocr3", status="error"), eng.ManualEngine()],
        kb_base=tmp_path / "kbs",
        work_root=tmp_path / "work",
        steps=noop_steps(),
    )
    assert runner.run_batch([qfile("f1", "kb1", pdf)]) == {"f1": None}
    book = tmp_path / "work" / sha(pdf)[:16]
    result = import_ocr_cache._import_one(
        pdf, book / "ocr_pages.json", tmp_path / "cache", engine="ovisocr", signature="sig4b"
    )
    assert result["status"] == "imported", result


def test_runner_merges_distinct_shas_into_one_ocr_serving_call(tmp_path, monkeypatch):
    repo = fake_serving(tmp_path / "repo")
    log = tmp_path / "calls.log"
    monkeypatch.setenv("FAKE_LOG", str(log))
    monkeypatch.setenv("MINERU_API_KEY", "not-a-real-key")
    a, b = make_pdf(tmp_path / "a.pdf", 2, "a"), make_pdf(tmp_path / "b.pdf", 3, "b")
    ledger = SpendLedger(tmp_path / "spend.json", clock=SimClock(0))
    added: list = []
    runner = runner_mod.IncrementalBatchRunner(
        [modal(repo, ledger=ledger), eng.ManualEngine()],
        kb_base=tmp_path / "kbs",
        work_root=tmp_path / "work",
        steps=noop_steps(added),
    )
    out = runner.run_batch([qfile("f1", "kb1", a), qfile("f2", "kb2", a), qfile("f3", "kb1", b)])
    assert out == {"f1": None, "f2": None, "f3": None}
    calls = invocations(log)
    assert [c["pdfs"] for c in calls] == [2]  # one invocation, both distinct PDFs
    assert calls[0]["keys"] == []  # cloud tokens are not passed to ocr_serving
    assert len(added) == 3
    assert [e["pages"] for e in ledger.entries()] == [5]
    # a later batch with the same content reuses the cache: no new invocation
    assert runner.run_batch([qfile("f4", "kb3", b)]) == {"f4": None}
    assert len(invocations(log)) == 1


def test_cost_refusal_is_bisected_into_smaller_invocations(tmp_path, monkeypatch):
    repo = fake_serving(tmp_path / "repo")
    log = tmp_path / "calls.log"
    monkeypatch.setenv("FAKE_LOG", str(log))
    monkeypatch.setenv("FAKE_MODE", "refuse_many")
    a, b = make_pdf(tmp_path / "a.pdf", 2, "a"), make_pdf(tmp_path / "b.pdf", 2, "b")
    results = modal(repo).run_many([(a, [0, 1]), (b, [0, 1])], tmp_path / "out")
    assert [r.status for r in results] == ["ok", "ok"]
    assert [c["pdfs"] for c in invocations(log)] == [2, 1, 1]


def test_modal_http_does_not_pass_cloud_keys(tmp_path, monkeypatch):
    monkeypatch.setenv("PADDLE_OCR_TOKEN", "not-a-real-token")
    monkeypatch.setenv("GRADUS_OCR_URL", "http://127.0.0.1:9")
    monkeypatch.setenv("GRADUS_OCR_TOKEN", "gradus-token")
    seen_tokens = []

    class SpyTransport(FakeOvisHttpTransport):
        def run_job(self, pdfs, *, token, **kwargs):
            seen_tokens.append(token)
            return super().run_job(pdfs, token=token, **kwargs)

    cfg = eng.ModalConfig(
        max_usd=0.5, max_usd_worst=1.0, max_pages_per_call=60, max_containers=2, timeout_s=60
    )
    engine = eng.ModalOvisEngine(cfg, transport=SpyTransport())
    pdf = make_pdf(tmp_path / "a.pdf", 1)
    assert engine.run(pdf, [0], tmp_path / "out").status == "ok"
    assert seen_tokens == ["gradus-token"]


def test_stop_flag_cancels_the_modal_http_job(tmp_path, monkeypatch):
    monkeypatch.setenv("FAKE_MODE", "sleep")
    pdf = make_pdf(tmp_path / "a.pdf", 1)
    polls = 0

    def stop_fn():
        nonlocal polls
        polls += 1
        return polls >= 2

    result = modal(stop=stop_fn).run(pdf, [0], tmp_path / "out")
    assert result.status == "stopped" and result.error == "stopped"


def test_shutdown_never_falls_back_to_a_cloud_engine(tmp_path):
    stopping = {"now": False}

    class StoppingOvis(FakeEngine):
        def run(self, pdf_path, page_map, out_dir):
            stopping["now"] = True  # the shutdown arrives while Ovis runs
            return eng.EngineResult(self.name, "error", {}, list(page_map), None, "stopped", {})

    mineru = FakeEngine("mineru-vlm")
    a = make_pdf(tmp_path / "a.pdf", 1, "a")
    b = make_pdf(tmp_path / "b.pdf", 1, "b")
    runner = runner_mod.IncrementalBatchRunner(
        [StoppingOvis("ovisocr3"), mineru, eng.ManualEngine()],
        kb_base=tmp_path / "kbs",
        work_root=tmp_path / "work",
        steps=noop_steps(),
        stop=lambda: stopping["now"],
    )
    with pytest.raises(queue_mod.BatchInterrupted) as info:
        runner.run_batch([qfile("f1", "kb1", a), qfile("f2", "kb1", b)])
    assert mineru.calls == [] and info.value.results == {}
    assert not (tmp_path / "work" / sha(a)[:16]).exists()


# --- chain details -----------------------------------------------------------------------


def test_substitute_engine_runs_only_after_its_trigger(tmp_path):
    pdf = make_pdf(tmp_path / "a.pdf", 2)
    paddle = FakeEngine("paddleocr-vl-1.6")
    sub = eng.SubstituteEngine(paddle, after="mineru-vlm", on=["auth_failed", "unavailable"])
    result = eng.run_chain(
        [
            FakeEngine("ovisocr3", failed=[1]),
            FakeEngine("mineru-vlm", status="error"),
            sub,
            eng.ManualEngine(),
        ],
        pdf,
        [0, 1],
        tmp_path / "w",
    )
    assert paddle.calls == [] and result.manual_pages == [1]
    result = eng.run_chain(
        [
            FakeEngine("ovisocr3", failed=[1]),
            FakeEngine("mineru-vlm", status="auth_failed"),
            sub,
            eng.ManualEngine(),
        ],
        pdf,
        [0, 1],
        tmp_path / "w2",
    )
    assert paddle.calls == [[1]] and result.pages[1].engine == "paddleocr-vl-1.6"
    assert result.pages[1].record["audit"]["repair_method"] == "rerun_fallback:paddleocr-vl-1.6"


def test_chain_without_manual_still_marks_gaps(tmp_path):
    pdf = make_pdf(tmp_path / "a.pdf", 2)
    result = eng.run_chain([FakeEngine("ovisocr3", failed=[0])], pdf, [0, 1], tmp_path / "w")
    assert result.manual_pages == [0] and result.pages[0].status == "needs_review"


def test_expiring_key_logs_a_warning_and_runs(tmp_path, monkeypatch, caplog):
    from datetime import date, datetime, timezone

    from deeptutor.services.ocr_incremental.credentials import CredentialRegistry

    class Clock:
        def now(self):
            return datetime(2026, 11, 12, 12, tzinfo=timezone.utc).timestamp()

    monkeypatch.setenv("MINERU_API_KEY", "not-a-real-key")
    reg = CredentialRegistry(tmp_path / "cred.json", clock=Clock())
    reg.set_expiry("MINERU_API_KEY", date(2026, 11, 14))

    class Transport:
        def __init__(self):
            self.calls = 0

        def convert(self, pdf_path, *, token, engine):
            self.calls += 1
            rec = {
                "page_index": 0,
                "source": "ocr",
                "engine": engine,
                "elements": [{"category": "text", "content": "SYNTH", "bbox": [0, 0, 1, 1]}],
            }
            return eng.CloudResult("ok", [(0, rec, {"engine": engine, "meta": {}})], None)

    transport = Transport()
    caplog.set_level(logging.WARNING)
    pdf = make_pdf(tmp_path / "a.pdf", 1)
    result = eng.mineru_engine(transport, credentials=reg).run(pdf, [0], tmp_path / "out")
    assert result.status == "ok" and transport.calls == 1
    assert any("expires" in r.getMessage() for r in caplog.records)
    assert "not-a-real-key" not in caplog.text


# --- queue carry-overs (L1-L3) -------------------------------------------------------------


class StopRunner:
    def __init__(self, finished=None):
        self.finished = finished or {}

    def run_batch(self, files):
        raise queue_mod.BatchInterrupted("stop", results=self.finished)


def test_interrupted_batch_requeues_without_spending_an_attempt(tmp_path):
    clock = SimClock(0)
    a, b = make_pdf(tmp_path / "a.pdf", 1, "a"), make_pdf(tmp_path / "b.pdf", 1, "b")
    q = queue_mod.IncrementalQueue(tmp_path / "state", clock=clock, runner=StopRunner())
    fa = q.enqueue("kb", a).file_id
    fb = q.enqueue("kb", b).file_id
    q._runner = StopRunner({fa: None})
    clock.set(60)
    q.tick()
    assert q.status(fa).state == "ingested"
    row = q.status(fb)
    assert row.state == "queued" and row.attempts == 0


def test_tick_honours_the_stop_flag(tmp_path):
    calls = []

    class Runner:
        def run_batch(self, files):
            calls.append(len(files))
            return {f.file_id: None for f in files}

    clock = SimClock(0)
    q = queue_mod.IncrementalQueue(tmp_path / "state", clock=clock, runner=Runner())
    q.enqueue("kb", make_pdf(tmp_path / "a.pdf"))
    clock.set(60)
    assert q.tick(stop=lambda: True) == []
    assert calls == []


def test_enqueue_many_is_all_or_nothing(tmp_path):
    q = queue_mod.IncrementalQueue(tmp_path / "state", clock=SimClock(0), runner=StopRunner())
    good = make_pdf(tmp_path / "a.pdf")
    with pytest.raises(OSError):
        q.enqueue_many("kb", [(good, "a.pdf", None), (tmp_path / "missing.pdf", "m.pdf", None)])
    assert q.list_files("kb") == []
    rows = q.enqueue_many(
        "kb", [(good, "a.pdf", None), (make_pdf(tmp_path / "b.pdf", tag="b"), "b.pdf", None)]
    )
    assert len(rows) == 2 and len(q.list_files("kb")) == 2


def test_staged_copy_is_dropped_after_ingest_and_gaps_recorded(tmp_path):
    class Runner:
        def run_batch(self, files):
            return {f.file_id: None for f in files}

        def pop_details(self):
            return {self.fid: {"has_gaps": True, "gap_pages": [2]}}

    now = 1_700_000_000.0
    clock = SimClock(now)
    runner = Runner()
    q = queue_mod.IncrementalQueue(tmp_path / "state", clock=clock, runner=runner)
    row = q.enqueue("kb", make_pdf(tmp_path / "a.pdf"))
    os.utime(row.staged_path, (now, now))
    runner.fid = row.file_id
    assert Path(row.staged_path).is_file()
    clock.set(now + 60)
    q.tick()
    done = q.status(row.file_id)
    assert done.state == "ingested" and done.has_gaps and done.gap_pages == [2]
    assert Path(row.staged_path).exists()  # Younger than 10 minutes, kept for now
    assert q.cleanup_strays(max_age_s=3600) == []
    clock.set(now + 3700)
    assert q.cleanup_strays(max_age_s=3600) == [Path(row.staged_path).name]


def test_ingest_drops_an_old_staged_copy_right_away(tmp_path):
    class Runner:
        def run_batch(self, files):
            return {f.file_id: None for f in files}

    now = 1_700_000_000.0
    clock = SimClock(now + 700)  # the staged copy is older than 10 minutes by the time it ingests
    q = queue_mod.IncrementalQueue(tmp_path / "state", clock=clock, runner=Runner())
    row = q.enqueue("kb", make_pdf(tmp_path / "a.pdf"))
    os.utime(row.staged_path, (now, now))
    clock.set(now + 760)
    q.tick()
    assert not Path(row.staged_path).exists()


def test_enqueue_restages_a_copy_removed_after_staging(tmp_path, monkeypatch):
    q = queue_mod.IncrementalQueue(tmp_path / "state", clock=SimClock(0), runner=StopRunner())
    pdf = make_pdf(tmp_path / "a.pdf")
    real = q._ensure_staged
    calls = {"n": 0}

    def racing(source, digest):
        path = real(source, digest)
        calls["n"] += 1
        if calls["n"] == 1:
            path.unlink()  # a cleanup removed it between staging and the transaction
        return path

    monkeypatch.setattr(q, "_ensure_staged", racing)
    row = q.enqueue("kb", pdf)
    assert Path(row.staged_path).is_file() and calls["n"] == 2


def test_cleanup_strays_removes_only_old_leftovers(tmp_path):
    state = tmp_path / "state"
    clock = SimClock(0)
    q = queue_mod.IncrementalQueue(state, clock=clock, runner=StopRunner())
    keep = q.enqueue("kb", make_pdf(tmp_path / "a.pdf"))
    (state / "queue.json.1.abc.tmp").write_text("x")
    (state / "staged" / "x.pdf.1.abc.part").write_text("x")
    (state / "staged" / ("f" * 64 + ".pdf")).write_text("x")
    (state / "incoming" / "up-old").mkdir(parents=True)
    now = 1_700_000_000.0
    for path in state.rglob("*"):
        os.utime(path, (now, now))
    clock.set(now + 10)
    assert q.cleanup_strays(max_age_s=3600) == []  # nothing old yet
    clock.set(now + 7200)
    removed = set(q.cleanup_strays(max_age_s=3600))
    assert removed == {"queue.json.1.abc.tmp", "x.pdf.1.abc.part", "f" * 64 + ".pdf", "up-old"}
    assert Path(keep.staged_path).is_file()  # still queued: needed


# --- raw placement, retries, replacement ---------------------------------------------------


def test_place_raw_file_never_follows_or_replaces(tmp_path):
    src = make_pdf(tmp_path / "s.pdf")
    dst = tmp_path / "raw" / "a.pdf"
    dst.parent.mkdir()
    os.symlink(tmp_path / "elsewhere.pdf", dst)  # dangling link: still an existing name
    with pytest.raises(FileExistsError):
        ingest.place_raw_file(src, dst)
    assert not (tmp_path / "elsewhere.pdf").exists()


def test_replacement_resolves_the_old_review_entry(tmp_path):
    a = make_pdf(tmp_path / "a.pdf", 2, "a")
    store = ReviewStore(tmp_path / "review.json", clock=SimClock(0))
    store.add_gaps("kb1", "old", "1" * 64, "a.pdf", str(a), [1])
    store.act("kb1", "old", 1, "replace")
    jobs: list = []
    runner = runner_mod.IncrementalBatchRunner(
        [FakeEngine("ovisocr3"), eng.ManualEngine()],
        kb_base=tmp_path / "kbs",
        work_root=tmp_path / "work",
        steps=noop_steps(jobs),
        review=store,
    )
    new = make_pdf(tmp_path / "a2.pdf", 2, "fixed")
    out = runner.run_batch(
        [qfile("new", "kb1", new, name="a.pdf", replaces="old", replaces_name="a.pdf")]
    )
    assert out == {"new": None}
    assert jobs[0].replaces == "a.pdf"
    assert store.files("kb1") == []


def test_retry_reindexes_only_that_document(tmp_path):
    a = make_pdf(tmp_path / "a.pdf", 3)
    store = ReviewStore(tmp_path / "review.json", clock=SimClock(0))
    jobs: list = []
    first = runner_mod.IncrementalBatchRunner(
        [FakeEngine("ovisocr3", failed=[2]), eng.ManualEngine()],
        kb_base=tmp_path / "kbs",
        work_root=tmp_path / "work",
        steps=noop_steps(jobs),
        review=store,
    )
    f = qfile("f1", "u/1/abcd/kb1", a, kb_ref="kb1", base_dir=str(tmp_path / "ws"))
    assert first.run_batch([f]) == {"f1": None}
    store.act("u/1/abcd/kb1", "f1", 2, "retry")
    second = runner_mod.IncrementalBatchRunner(
        [FakeEngine("ovisocr3"), eng.ManualEngine()],
        kb_base=tmp_path / "kbs",
        work_root=tmp_path / "work",
        steps=noop_steps(jobs),
        review=store,
    )
    assert second.run_retries() == {"f1": None}
    assert [j.reindex for j in jobs] == [False, True]
    # the record's own workspace decides the KB target, for ingest and re-index
    assert {(j.kb_id, str(j.kb_base)) for j in jobs} == {("kb1", str(tmp_path / "ws"))}
    assert jobs[1].gap_pages == ()


def test_server_side_gate_failure_rejects_the_document(tmp_path):
    # Element problems are now caught per page (see the page_gate tests below);
    # the book-level gate in _store still rejects the document, here for an archived vendor file whose
    # engine differs from the page's (only checkable against the stored files)
    class BadEngine(FakeEngine):
        def run(self, pdf_path, page_map, out_dir):
            result = super().run(pdf_path, page_map, out_dir)
            for payload in result.archive.values():
                payload["engine"] = "mineru-vlm"
            return result

    a = make_pdf(tmp_path / "a.pdf", 1)
    runner = runner_mod.IncrementalBatchRunner(
        [BadEngine("ovisocr3"), eng.ManualEngine()],
        kb_base=tmp_path / "kbs",
        work_root=tmp_path / "work",
        steps=noop_steps(),
    )
    out = runner.run_batch([qfile("f1", "kb1", a)])
    assert out["f1"] and out["f1"].startswith("server-side gate failed")
    assert "vendor_raw_engine" in out["f1"]
    assert not (tmp_path / "work" / sha(a)[:16]).exists()


# --- production steps guards ---------------------------------------------------------------


def test_production_add_documents_requires_cache_only_fulltext_index(tmp_path):
    from deeptutor.services.ocr_incremental.steps import ProductionSteps

    base = tmp_path / "kbs"
    (base / "kb1" / "raw").mkdir(parents=True)
    (base / "kb_config.json").write_text(
        json.dumps(
            {"knowledge_bases": {"kb1": {"rag_provider": "library_search", "parse_policy": "live"}}}
        )
    )
    job = ingest.IngestJob(
        "kb1",
        base,
        "a.pdf",
        "1" * 64,
        make_pdf(tmp_path / "a.pdf"),
        tmp_path / "x.json",
        [],
        "",
        "upload",
        [],
        owner="test-admin",
    )
    with pytest.raises(RuntimeError, match="cache_only"):
        ProductionSteps().add_documents(job)
    assert not (base / "kb1" / "raw" / "a.pdf").exists()


def test_production_add_documents_refuses_a_library_of_another_engine(tmp_path):
    from deeptutor.services.ocr_incremental.steps import ProductionSteps

    base = tmp_path / "kbs"
    (base / "kb1" / "raw").mkdir(parents=True)
    (base / "kb_config.json").write_text(
        json.dumps(
            {
                "knowledge_bases": {
                    "kb1": {"rag_provider": "unsupported_provider", "parse_policy": "cache_only"}
                }
            }
        )
    )
    job = ingest.IngestJob(
        "kb1",
        base,
        "a.pdf",
        "1" * 64,
        make_pdf(tmp_path / "a.pdf"),
        tmp_path / "x.json",
        [],
        "",
        "upload",
        [],
        owner="test-admin",
    )
    with pytest.raises(
        RuntimeError,
        match="uses unsupported_provider provider; incremental OCR needs library_search",
    ):
        ProductionSteps().add_documents(job)
    assert not (base / "kb1" / "raw" / "a.pdf").exists()


def test_production_add_documents_dedupes_by_sha(tmp_path):
    from deeptutor.services.ocr_incremental.steps import ProductionSteps

    base = tmp_path / "kbs"
    (base / "kb1" / "raw").mkdir(parents=True)
    (base / "kb_config.json").write_text(
        json.dumps(
            {
                "knowledge_bases": {
                    "kb1": {"rag_provider": "library_search", "parse_policy": "cache_only"}
                }
            }
        )
    )
    src = make_pdf(tmp_path / "a.pdf")
    (base / "kb1" / "metadata.json").write_text(
        json.dumps({"file_hashes": {"old/a.pdf": sha(src)}})
    )
    job = ingest.IngestJob(
        "kb1",
        base,
        "new.pdf",
        sha(src),
        src,
        tmp_path / "x.json",
        [],
        "",
        "upload",
        [{"file_id": "x"}],
        owner="test-admin",
    )
    ProductionSteps().add_documents(job)
    assert job.raw_name == "old/a.pdf" and "duplicate" in job.notes
    assert not (base / "kb1" / "raw" / "new.pdf").exists()


def test_write_doc_meta_merges_refs_and_drops_the_replaced_bib(tmp_path):
    from tests._support.document_metadata import write_document_metadata

    base = tmp_path / "kbs"
    raw = base / "kb1" / "raw"
    raw.mkdir(parents=True)
    (raw / "a.pdf").write_bytes(b"%PDF-1.4")
    ids = write_document_metadata(
        base / "kb1",
        {
            "a.pdf": {"bib": {"title": "T"}, "upload_refs": [{"file_id": "x"}]},
            "old.pdf": {"tags": []},
        },
    )
    job = ingest.IngestJob(
        "kb1",
        base,
        "a.pdf",
        "1" * 64,
        raw / "a.pdf",
        tmp_path / "x.json",
        [],
        "",
        "upload",
        [{"file_id": "x"}, {"file_id": "y"}],
        gap_pages=(3,),
        replaces="old.pdf",
        owner="test-admin",
    )
    ingest.write_doc_meta(job)
    meta = json.loads((base / "kb1" / "doc_meta.json").read_text())
    assert [r["file_id"] for r in meta[ids["a.pdf"]]["upload_refs"]] == ["x", "y"]
    # a.pdf now holds the replacement's content; its earlier bib is not that file's
    assert "bib" not in meta[ids["a.pdf"]] and meta[ids["a.pdf"]]["ocr_gap_pages"] == [3]
    assert ids["old.pdf"] not in meta


def test_production_settings_absent_keeps_the_placeholder(tmp_path, monkeypatch):
    from deeptutor.services.ocr_incremental import config

    monkeypatch.setenv(config.ENV_FILE, str(tmp_path / "missing.json"))
    runner, message = config.build_production_runner(
        tmp_path, review=None, ledger=None, credentials=None
    )
    assert runner is None and "not installed" in message


def test_production_settings_build_the_chain(tmp_path, monkeypatch):
    from deeptutor.services.ocr_incremental import config

    settings = tmp_path / "ocr_incremental.json"
    settings.write_text(
        json.dumps(
            {"version": 1, "modal": {"python": sys.executable, "ocr_serving_repo": str(tmp_path)}}
        )
    )
    monkeypatch.setenv(config.ENV_FILE, str(settings))
    monkeypatch.setenv("DEEPTUTOR_OCR_ENGINES_FILE", str(tmp_path / "no-engines.json"))
    runner, _message = config.build_production_runner(
        tmp_path, review=None, ledger=None, credentials=None
    )
    assert [e.name for e in runner.engines] == [
        "ovisocr3",
        "mineru-vlm",
        "paddleocr-vl-1.6",
        "manual",
    ]
    assert runner.engines[0].config.max_usd == 0.5 and runner.engines[0].config.max_usd_worst == 1.0
    chain_file = tmp_path / "engines.json"
    chain_file.write_text(json.dumps({"version": 1, "ocr_chain": ["mineru-vlm", "manual"]}))
    monkeypatch.setenv("DEEPTUTOR_OCR_ENGINES_FILE", str(chain_file))
    runner, _message = config.build_production_runner(
        tmp_path, review=None, ledger=None, credentials=None
    )
    names = [e.name for e in runner.engines]
    assert names == ["mineru-vlm", "paddleocr-vl-1.6", "manual"]
    assert isinstance(runner.engines[1], eng.SubstituteEngine)


def test_git_head_reads_refs_without_subprocess(tmp_path):
    from deeptutor.services.ocr_incremental.config import git_head

    git = tmp_path / ".git"
    (git / "refs" / "heads").mkdir(parents=True)
    (git / "HEAD").write_text("ref: refs/heads/main\n")
    (git / "refs" / "heads" / "main").write_text("abc123\n")
    assert git_head(tmp_path) == "abc123"
    (git / "refs" / "heads" / "main").unlink()
    (git / "packed-refs").write_text("# pack\nfff000 refs/heads/main\n")
    assert git_head(tmp_path) == "fff000"
