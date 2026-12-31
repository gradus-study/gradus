"""The OCR batch queue: batching, recovery and states.

Offline only: synthetic PDFs (text ``SYNTH``) under pytest tmp_path, a simulated clock, a mock batch runner.
No network, no Modal, no LLM, no wall clock in the queue under test.
"""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

import hashlib
import importlib
import json
import logging
from pathlib import Path
import time

import pytest

PKG = "deeptutor.services.ocr_incremental"
STATES = ("queued", "ocr_running", "ingested", "failed_or_manual")
GOLDEN_V1_DIGEST = "76de65c6a23f1764d55c0429e86f7e901c145cab282f3285a9167833a9ddbed1"
GOLDEN_V2_DIGEST = "3da235b9aeb65033c2ee8c384904cad034da4e65859b0a1e78e3e841970a3a97"


def _mod(name: str):
    try:
        return importlib.import_module(name)
    except ImportError as exc:
        pytest.fail(f"not implemented yet: {name} ({exc})")


class FakeClock:
    """Any object with ``now() -> float`` is a valid queue clock."""

    def __init__(self, t: float = 0.0) -> None:
        self.t = float(t)

    def now(self) -> float:
        return self.t

    def set(self, t: float) -> None:
        self.t = float(t)


class SimulatedCrash(BaseException):
    """Not an Exception: the queue must let it propagate and leave the disk state as it was."""


class RecordingRunner:
    """Mock batch runner: ``run_batch(files) -> {file_id: None | error_str}``."""

    def __init__(self, outcome=None) -> None:
        self.outcome = outcome
        self.calls: list[list[tuple[str, str]]] = []
        self.queue = None
        self.states_seen: list[list[str]] = []

    def run_batch(self, files):
        self.calls.append([(f.file_id, f.sha256) for f in files])
        if self.queue is not None:
            self.states_seen.append([self.queue.status(f.file_id).state for f in files])
        if self.outcome is not None:
            return self.outcome(files)
        return {f.file_id: None for f in files}


def make_pdf(path: Path, pages: int = 1, tag: str = "A") -> Path:
    from tests._support.pdf_fixtures import PDFBuilder

    doc = PDFBuilder()
    for i in range(pages):
        doc.add_page().text((72, 770), f"SYNTH {tag} page {i}")
    doc.write(path)
    return path


def _queue(tmp_path: Path, clock: FakeClock, runner, sub: str = "state"):
    q_mod = _mod(f"{PKG}.queue")
    q = q_mod.IncrementalQueue(tmp_path / sub, clock=clock, runner=runner)
    runner.queue = q
    return q


def _disk_states(state_dir: Path) -> dict[str, str]:
    data = json.loads((state_dir / "queue.json").read_text(encoding="utf-8"))
    return {row["file_id"]: row["state"] for row in data["files"]}


def _v1_doc() -> dict:
    return {
        "schema": "ocr_pages",
        "version": 1,
        "engine": "ovisocr",
        "engine_version": "ovisocr3:ATH-MaaS/OvisOCR3@17f255e2c8ae6d18d5d5edb0a474bd4ed39aef90",
        "pages": [
            {
                "page_index": 0,
                "image_width": 1000,
                "image_height": 1400,
                "bbox_space": "norm1000",
                "elements": [
                    {"category": "doc_title", "content": "SYNTH title", "bbox": [10, 10, 900, 60]},
                    {"category": "text", "content": "SYNTH body", "bbox": [10, 80, 900, 200]},
                ],
            }
        ],
    }


# --- constants and batching -------------------------------------------------


def test_constants_and_states():
    q_mod = _mod(f"{PKG}.queue")
    assert q_mod.BATCH_WINDOW_S == 60.0
    # The four queue states first, in order, then "excluded".
    assert tuple(q_mod.STATES) == STATES + ("excluded",)


def test_three_uploads_within_one_minute_form_one_batch(tmp_path):
    clock = FakeClock(0)
    runner = RecordingRunner()
    q = _queue(tmp_path, clock, runner)
    a, b, c = (make_pdf(tmp_path / f"{n}.pdf", 2, n) for n in "abc")
    q.enqueue("kb1", a)
    clock.set(20)
    q.enqueue("kb1", b)
    clock.set(59)
    q.enqueue("kb1", c)
    clock.set(59.9)
    assert q.tick() == []
    assert runner.calls == []
    clock.set(60)
    assert len(q.tick()) == 1
    assert len(runner.calls) == 1 and len(runner.calls[0]) == 3


def test_upload_at_61_seconds_goes_to_next_batch(tmp_path):
    clock = FakeClock(0)
    runner = RecordingRunner()
    q = _queue(tmp_path, clock, runner)
    for n, t in (("a", 0), ("b", 20), ("c", 59)):
        clock.set(t)
        q.enqueue("kb1", make_pdf(tmp_path / f"{n}.pdf", 1, n))
    clock.set(60)
    q.tick()
    assert [len(c) for c in runner.calls] == [3]
    clock.set(61)
    d = q.enqueue("kb1", make_pdf(tmp_path / "d.pdf", 1, "d"))
    assert q.status(d.file_id).state == "queued"
    clock.set(120.9)
    assert q.tick() == []
    clock.set(121)
    assert len(q.tick()) == 1
    assert [len(c) for c in runner.calls] == [3, 1]
    assert runner.calls[1][0][0] == d.file_id


def test_batches_dispatch_in_open_order(tmp_path):
    clock = FakeClock(0)
    runner = RecordingRunner()
    q = _queue(tmp_path, clock, runner)
    a = q.enqueue("kb1", make_pdf(tmp_path / "a.pdf", 1, "a"))
    clock.set(61)
    b = q.enqueue("kb1", make_pdf(tmp_path / "b.pdf", 1, "b"))
    clock.set(200)
    assert len(q.tick()) == 2
    assert [call[0][0] for call in runner.calls] == [a.file_id, b.file_id]


# --- states, outcomes, retry -------------------------------------------------------


def test_files_are_ocr_running_during_the_call_and_ingested_after(tmp_path):
    clock = FakeClock(0)
    runner = RecordingRunner()
    q = _queue(tmp_path, clock, runner)
    f1 = q.enqueue("kb1", make_pdf(tmp_path / "a.pdf", 1, "a"))
    f2 = q.enqueue("kb1", make_pdf(tmp_path / "b.pdf", 1, "b"))
    clock.set(60)
    q.tick()
    assert runner.states_seen == [["ocr_running", "ocr_running"]]
    assert q.status(f1.file_id).state == "ingested"
    assert q.status(f2.file_id).state == "ingested"


def test_per_file_outcomes_are_recorded(tmp_path):
    clock = FakeClock(0)
    a = make_pdf(tmp_path / "a.pdf", 1, "a")
    b = make_pdf(tmp_path / "b.pdf", 1, "b")
    runner = RecordingRunner(
        outcome=lambda files: {
            f.file_id: (None if f.name == "a.pdf" else "ocr failed: page 3") for f in files
        }
    )
    q = _queue(tmp_path, clock, runner)
    fa = q.enqueue("kb1", a)
    fb = q.enqueue("kb1", b)
    clock.set(60)
    q.tick()
    assert q.status(fa.file_id).state == "ingested"
    fb_now = q.status(fb.file_id)
    assert fb_now.state == "failed_or_manual"
    assert "page 3" in (fb_now.error or "")


def test_batch_exception_marks_every_file_and_later_batches_still_run(tmp_path):
    clock = FakeClock(0)

    def explode(files):
        raise RuntimeError("boom")

    runner = RecordingRunner(outcome=explode)
    q = _queue(tmp_path, clock, runner)
    ids = [q.enqueue("kb1", make_pdf(tmp_path / f"{n}.pdf", 1, n)).file_id for n in "ab"]
    clock.set(60)
    q.tick()
    for fid in ids:
        row = q.status(fid)
        assert row.state == "failed_or_manual"
        assert (row.error or "").startswith("batch_failed: RuntimeError")
    runner.outcome = None
    clock.set(100)
    later = q.enqueue("kb1", make_pdf(tmp_path / "c.pdf", 1, "c"))
    clock.set(160)
    q.tick()
    assert q.status(later.file_id).state == "ingested"


def test_retry_requeues_failed_file_and_refuses_ingested(tmp_path):
    clock = FakeClock(0)
    runner = RecordingRunner(outcome=lambda files: {f.file_id: "ocr failed" for f in files})
    q = _queue(tmp_path, clock, runner)
    fid = q.enqueue("kb1", make_pdf(tmp_path / "a.pdf", 1, "a")).file_id
    clock.set(60)
    q.tick()
    assert q.status(fid).state == "failed_or_manual"
    runner.outcome = None
    retried = q.retry(fid)
    assert retried.state == "queued"
    clock.set(120)
    q.tick()
    assert q.status(fid).state == "ingested"
    with pytest.raises(ValueError):
        q.retry(fid)


# --- dedupe and KB scope -----------------------------------------------------------


def test_same_pdf_twice_in_one_kb_is_one_record_with_both_upload_refs(tmp_path):
    clock = FakeClock(0)
    runner = RecordingRunner()
    q = _queue(tmp_path, clock, runner)
    pdf = make_pdf(tmp_path / "a.pdf", 2, "a")
    ref1 = {"kb": "KB-101", "file_id": "x1", "filename": "a.pdf"}
    ref2 = {"kb": "KB-002", "file_id": "x2", "filename": "copy.pdf"}
    first = q.enqueue("kb1", pdf, upload_ref=ref1)
    second = q.enqueue("kb1", pdf, upload_ref=ref2)
    assert first.file_id == second.file_id
    assert len(q.list_files("kb1")) == 1
    refs = q.status(first.file_id).upload_refs
    assert {r["file_id"] for r in refs} == {"x1", "x2"}
    clock.set(60)
    q.tick()
    assert [len(c) for c in runner.calls] == [1]


def test_same_pdf_in_another_kb_is_a_separate_record(tmp_path):
    clock = FakeClock(0)
    runner = RecordingRunner()
    q = _queue(tmp_path, clock, runner)
    pdf = make_pdf(tmp_path / "a.pdf", 2, "a")
    f1 = q.enqueue("kb1", pdf)
    f2 = q.enqueue("kb2", pdf)
    assert f1.file_id != f2.file_id
    clock.set(60)
    q.tick()
    assert [len(c) for c in runner.calls] == [2]


# --- persistence and restart ------------------------------------------------------


def test_restart_keeps_queued_files_and_the_open_window(tmp_path):
    clock = FakeClock(0)
    runner = RecordingRunner()
    q = _queue(tmp_path, clock, runner)
    fid = q.enqueue("kb1", make_pdf(tmp_path / "a.pdf", 1, "a")).file_id
    q_mod = _mod(f"{PKG}.queue")
    clock.set(30)
    q2 = q_mod.IncrementalQueue(tmp_path / "state", clock=clock, runner=runner)
    assert q2.status(fid).state == "queued"
    clock.set(59.5)
    assert q2.tick() == []
    clock.set(60)
    assert len(q2.tick()) == 1
    assert runner.calls == [[(fid, q2.status(fid).sha256)]]


def test_crash_during_batch_recovers_without_loss(tmp_path):
    clock = FakeClock(0)

    def crash(files):
        raise SimulatedCrash()

    runner = RecordingRunner(outcome=crash)
    q = _queue(tmp_path, clock, runner)
    fid = q.enqueue("kb1", make_pdf(tmp_path / "a.pdf", 1, "a")).file_id
    clock.set(60)
    with pytest.raises(SimulatedCrash):
        q.tick()
    assert _disk_states(tmp_path / "state")[fid] == "ocr_running"
    q_mod = _mod(f"{PKG}.queue")
    ok_runner = RecordingRunner()
    q2 = q_mod.IncrementalQueue(tmp_path / "state", clock=clock, runner=ok_runner)
    ok_runner.queue = q2
    assert q2.status(fid).state == "queued"
    clock.set(200)
    q2.tick()
    assert q2.status(fid).state == "ingested"
    assert len(ok_runner.calls) == 1


def test_no_silent_loss_across_batches_and_failures(tmp_path):
    clock = FakeClock(0)

    def outcome(files):
        return {f.file_id: ("boom" if "bad" in f.name else None) for f in files}

    runner = RecordingRunner(outcome=outcome)
    q = _queue(tmp_path, clock, runner)
    ids = []
    for kb in ("kb1", "kb2", "kb3"):
        for i in range(4):
            name = f"bad{i}.pdf" if i % 2 == 0 else f"ok{i}.pdf"
            ids.append(q.enqueue(kb, make_pdf(tmp_path / f"{kb}_{name}", 1, f"{kb}{i}")).file_id)
    clock.set(60)
    q.tick()
    clock.set(61)
    for i in range(6):
        ids.append(q.enqueue("kb1", make_pdf(tmp_path / f"late{i}.pdf", 1, f"late{i}")).file_id)
    clock.set(121)
    q.tick()
    states = {row.file_id: row.state for row in q.list_files()}
    assert len(ids) == 18 and set(states) == set(ids)
    assert set(states.values()) <= {"ingested", "failed_or_manual"}
    assert sum(1 for s in states.values() if s == "failed_or_manual") == 6


def test_queue_file_is_versioned_json_and_leaves_no_tmp_files(tmp_path):
    clock = FakeClock(0)
    q = _queue(tmp_path, clock, RecordingRunner())
    ids = {
        q.enqueue("kb1", make_pdf(tmp_path / "a.pdf", 1, "a")).file_id,
        q.enqueue("kb2", make_pdf(tmp_path / "b.pdf", 1, "b")).file_id,
    }
    state = tmp_path / "state"
    data = json.loads((state / "queue.json").read_text(encoding="utf-8"))
    assert data["schema"] == "ocr_queue" and data["version"] == 2
    assert {row["file_id"] for row in data["files"]} == ids
    assert not list(state.rglob("*.tmp"))


def test_queue_never_reads_the_wall_clock(tmp_path, monkeypatch):
    pdf = make_pdf(tmp_path / "a.pdf", 1, "a")
    clock = FakeClock(0)
    runner = RecordingRunner()
    q = _queue(tmp_path, clock, runner)

    def boom():
        raise AssertionError("wall clock used by the queue")

    monkeypatch.setattr(time, "time", boom)
    fid = q.enqueue("kb1", pdf).file_id
    clock.set(60)
    q.tick()
    assert q.status(fid).state == "ingested"


# --- API and intake ----------------------------------------------------------------


def test_api_lists_and_reads_per_file_status_with_kb_scope(tmp_path, monkeypatch):
    router_mod = _mod("deeptutor.api.routers.ocr_queue")
    kb_router_mod = _mod("deeptutor.api.routers.knowledge")
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from deeptutor.knowledge.manager import KnowledgeBaseManager

    clock = FakeClock(0)
    q = _queue(tmp_path, clock, RecordingRunner())
    f1 = q.enqueue("kb1", make_pdf(tmp_path / "a.pdf", 1, "a")).file_id
    q.enqueue("kb1", make_pdf(tmp_path / "b.pdf", 1, "b"))
    f3 = q.enqueue("kb2", make_pdf(tmp_path / "c.pdf", 1, "c")).file_id
    # KB access fixture (same seam as tests/api/test_knowledge_upload_guards.py): kb1 is a
    # registered, accessible KB; kb2 has queue records but is not registered for this user.
    manager = KnowledgeBaseManager(base_dir=str(tmp_path / "kbs"))
    kb1_dir = manager.base_dir / "kb1"
    (kb1_dir / "raw").mkdir(parents=True, exist_ok=True)
    manager.config.setdefault("knowledge_bases", {})["kb1"] = {
        "path": "kb1",
        "rag_provider": "library_search",
        "status": "ready",
    }
    manager._save_config()
    (kb1_dir / "metadata.json").write_text(
        json.dumps({"rag_provider": "library_search", "needs_reindex": False}), encoding="utf-8"
    )
    monkeypatch.setattr(kb_router_mod, "get_kb_manager", lambda: manager)
    monkeypatch.setattr(router_mod, "get_incremental_queue", lambda: q)
    app = FastAPI()
    app.include_router(router_mod.router)
    client = TestClient(app)
    listed = client.get("/knowledge-bases/kb1/ocr-queue")
    assert listed.status_code == 200
    assert len(listed.json()["files"]) == 2
    one = client.get(f"/knowledge-bases/kb1/ocr-queue/{f1}")
    assert one.status_code == 200 and one.json()["state"] == "queued"
    assert client.get(f"/knowledge-bases/kb1/ocr-queue/{f3}").status_code == 404
    assert client.get("/knowledge-bases/kb1/ocr-queue/no-such-id").status_code == 404
    # Access check: the existing KB check (resolve_kb / _writable_kb) answers 404 for an unknown
    # or inaccessible KB, and the queue records of that KB must not appear in the response.
    for denied_path in ("/knowledge-bases/kb-missing/ocr-queue", "/knowledge-bases/kb2/ocr-queue"):
        denied = client.get(denied_path)
        assert denied.status_code == 404
        assert "files" not in denied.json()
        assert f1 not in denied.text and f3 not in denied.text
    assert client.get(f"/knowledge-bases/kb-missing/ocr-queue/{f1}").status_code == 404
    assert client.get(f"/knowledge-bases/kb2/ocr-queue/{f3}").status_code == 404


def test_intake_rejects_non_pdf_before_enqueuing_anything(tmp_path):
    intake = _mod(f"{PKG}.intake")
    clock = FakeClock(0)
    q = _queue(tmp_path, clock, RecordingRunner())
    pdf = make_pdf(tmp_path / "a.pdf", 1, "a")
    txt = tmp_path / "n.txt"
    txt.write_text("SYNTH", encoding="utf-8")
    with pytest.raises(ValueError):
        intake.accept_pdf_uploads(q, "kb1", [(pdf, "a.pdf", None), (txt, "n.txt", None)])
    assert q.list_files("kb1") == []
    accepted = intake.accept_pdf_uploads(
        q, "kb1", [(pdf, "a.pdf", {"kb": "KB-101", "file_id": "f1", "filename": "a.pdf"})]
    )
    assert len(accepted) == 1 and accepted[0].kb_name == "kb1" and accepted[0].state == "queued"


# --- regression guards on the existing fulltext_index v1 path (expected PASS at HEAD) -------


class _Stub:
    logger = logging.getLogger("mig13b4a.gate")


def test_queue_v1_entry_is_read_unchanged_and_digest_is_pinned(tmp_path):
    from deeptutor.services.rag.pipelines.library_search import document_parsing as tm
    from deeptutor.services.rag.tm_blocks.ocr_adapters import ocr_pages_digest

    entry = tmp_path / "entry"
    entry.mkdir()
    raw = json.dumps(_v1_doc(), ensure_ascii=False, indent=1).encode("utf-8")
    (entry / "ocr_pages.json").write_bytes(raw)
    before = hashlib.sha256(raw).hexdigest()
    got = tm.LibraryDocumentParser._read_ocr_pages(
        _Stub(), entry, None, "ovisocr", tmp_path / "SYNTH.pdf"
    )
    assert got == _v1_doc()
    assert ocr_pages_digest(got) == GOLDEN_V1_DIGEST
    assert hashlib.sha256((entry / "ocr_pages.json").read_bytes()).hexdigest() == before


def test_queue_v2_entry_is_accepted_by_the_fulltext_index_reader(tmp_path):
    from deeptutor.services.rag.pipelines.library_search import document_parsing as tm

    doc = _v1_doc()
    doc["version"] = 2
    for page in doc["pages"]:
        page.pop("bbox_space", None)
        page.pop("image_width", None)
        page.pop("image_height", None)
        page["elements"] = [dict(el, bbox=list(el["bbox"])) for el in page["elements"]]
    entry = tmp_path / "entry"
    entry.mkdir()
    (entry / "ocr_pages.json").write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")
    got = tm.LibraryDocumentParser._read_ocr_pages(
        _Stub(), entry, None, "ovisocr", tmp_path / "SYNTH.pdf"
    )
    assert got["version"] == 2


def test_unknown_versions_are_still_refused_by_the_fulltext_index_reader(tmp_path):
    from deeptutor.services.rag.pipelines.library_search import document_parsing as tm

    doc = _v1_doc()
    doc["version"] = 3
    entry = tmp_path / "entry"
    entry.mkdir()
    (entry / "ocr_pages.json").write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")
    with pytest.raises(tm.ParseCacheMiss):
        tm.LibraryDocumentParser._read_ocr_pages(
            _Stub(), entry, None, "ovisocr", tmp_path / "SYNTH.pdf"
        )


def test_cache_key_formula_is_unchanged(tmp_path):
    from deeptutor.services.rag.tm_blocks.cache import TmBlocksCache

    path = TmBlocksCache(tmp_path / "root").path("a" * 64, "b" * 16, "ovisocr", "4")
    assert path == tmp_path / "root" / "tm_blocks" / ("a" * 64) / ("b" * 16) / "ovisocr@4.json"


def test_digest_of_a_v2_document_is_pinned(tmp_path):
    from deeptutor.services.rag.tm_blocks.ocr_adapters import ocr_pages_digest

    doc = _v1_doc()
    doc["version"] = 2
    assert ocr_pages_digest(doc) == GOLDEN_V2_DIGEST
