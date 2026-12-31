"""Implementation tests for stock KBs (pass 0b, per-sha publish, adoption, logging).

Offline: synthetic PDFs, the fake ``ocr_serving`` of ``test_incremental_runner``, fake engines.
"""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

import json
import logging
from pathlib import Path
from types import SimpleNamespace

import pytest

from deeptutor.services.ocr_incremental import adopt as adopt_mod
from deeptutor.services.ocr_incremental import config as config_mod
from deeptutor.services.ocr_incremental import engines as eng
from deeptutor.services.ocr_incremental import ingest, kb_hashes, service
from deeptutor.services.ocr_incremental import runner as runner_mod
from deeptutor.services.ocr_incremental import steps as steps_mod
from tests._support.document_metadata import write_document_metadata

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


def stock_kb(base: Path, kb_id: str, docs=()) -> Path:
    kb = base / kb_id
    (kb / "raw").mkdir(parents=True, exist_ok=True)
    runs = {}
    for name, src in docs:
        (kb / "raw" / name).write_bytes(Path(src).read_bytes())
        runs[name] = {"status": "completed", "source_hash": sha(Path(src))}
    (kb / ".indexing-run.json").write_text(json.dumps({"documents": runs}))
    (kb / "metadata.json").write_text(json.dumps({"name": kb_id}))
    write_document_metadata(kb, {n: {"tags": [], "upload_refs": []} for n, _ in docs})
    return kb


def parse_entry(
    root: Path, pdf: Path, *, page_count=None, source_sha=None, signature="sig1"
) -> Path:
    from deeptutor.services.parsing import cache

    entry = cache.signature_dir(root, sha(pdf)[:16], signature)
    entry.mkdir(parents=True)
    manifest = {"created_at": "x", "source_sha256": source_sha or sha(pdf)}
    if page_count is not None:
        manifest["page_count"] = page_count
    (entry / "manifest.json").write_text(json.dumps(manifest))
    (entry / "ocr_pages.json").write_text(json.dumps({"pages": []}))
    return entry


# ------------------------------------------------------------------ read-side sha


def test_placed_but_unindexed_raw_file_is_not_a_kb_document(tmp_path):
    a = make_pdf(tmp_path / "a.pdf", 1, "a")
    kb = stock_kb(tmp_path / "kbs", "kb1")
    (kb / "raw" / "a.pdf").write_bytes(a.read_bytes())
    (kb / steps_mod.PLACED_MARKER).write_text(json.dumps({"a.pdf": sha(a)}))
    assert kb_hashes.kb_content_hashes(kb) == {}
    assert kb_hashes.PLACED_MARKER == steps_mod.PLACED_MARKER


def test_kb_ops_hashes_keeps_records_the_read_side_leaves_out(tmp_path):
    a = make_pdf(tmp_path / "a.pdf", 1, "a")
    kb = stock_kb(tmp_path / "kbs", "kb1", [("a.pdf", a)])
    (kb / "metadata.json").write_text(
        json.dumps({"file_hashes": {".ocr-replace/x/a.pdf": "c" * 64, "gone.pdf": "d" * 64}})
    )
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
        upload_refs=[],
        owner="test-admin",
    )
    got = steps_mod.KbOps(job, "library_search").hashes()
    assert got == {".ocr-replace/x/a.pdf": "c" * 64, "gone.pdf": "d" * 64, "a.pdf": sha(a)}


# ------------------------------------------------------------------ pass 0b


def test_replacement_upload_of_known_content_takes_the_normal_path(tmp_path):
    a = make_pdf(tmp_path / "a.pdf", 1, "a")
    stock_kb(tmp_path / "kbs", "kb1", [("a.pdf", a)])
    added: list = []
    engine = FakeEngine("ovisocr3")
    runner = runner_mod.IncrementalBatchRunner(
        [engine, eng.ManualEngine()],
        kb_base=tmp_path / "kbs",
        work_root=tmp_path / "work",
        steps=noop_steps(added),
    )
    f = qfile("f1", "kb1", a, name="b.pdf", replaces="old", replaces_name="old.pdf")
    assert runner.run_batch([f]) == {"f1": None}
    assert len(added) == 1  # not short-circuited as a duplicate: the replacement must run
    assert "duplicate_of" not in runner.pop_details()["f1"]


def test_duplicate_without_refs_changes_no_file(tmp_path):
    a = make_pdf(tmp_path / "a.pdf", 1, "a")
    kb = stock_kb(tmp_path / "kbs", "kb1", [("a.pdf", a)])
    before = (kb / "doc_meta.json").read_bytes()
    runner = runner_mod.IncrementalBatchRunner(
        [FakeEngine("ovisocr3"), eng.ManualEngine()],
        kb_base=tmp_path / "kbs",
        work_root=tmp_path / "work",
        steps=noop_steps(),
    )
    assert runner.run_batch([qfile("f1", "kb1", a, name="dup.pdf")]) == {"f1": None}
    assert (kb / "doc_meta.json").read_bytes() == before
    assert runner.pop_details()["f1"]["duplicate_of"] == "a.pdf"


def test_parse_cache_signature_may_be_a_callable(tmp_path):
    from deeptutor.services.parsing import cache

    a = make_pdf(tmp_path / "a.pdf", 1, "a")
    entry = parse_entry(tmp_path / "pc", a)
    runner = runner_mod.IncrementalBatchRunner(
        [eng.ManualEngine()],
        kb_base=tmp_path / "kbs",
        work_root=tmp_path / "w",
        steps=noop_steps(),
        parse_cache_root=tmp_path / "pc",
        cache_signature=lambda: "sig1",
    )
    assert runner.parse_cache_entry(sha(a)) == entry
    assert runner.parse_cache_entry("0" * 64) is None


# ------------------------------------------------------------------ per-sha publish


def test_modal_run_many_reports_each_complete_source_before_the_next_invocation(
    tmp_path, monkeypatch
):
    repo = fake_serving(tmp_path / "repo")
    log = tmp_path / "calls.log"
    monkeypatch.setenv("FAKE_LOG", str(log))
    monkeypatch.setenv("FAKE_MODE", "refuse_many")
    a, b = make_pdf(tmp_path / "a.pdf", 2, "a"), make_pdf(tmp_path / "b.pdf", 2, "b")
    seen: list[tuple[int, int]] = []
    results = modal(repo).run_many(
        [(a, [0, 1]), (b, [0, 1])],
        tmp_path / "out",
        on_result=lambda i, r: seen.append((i, len(invocations(log)))),
    )
    assert [r.status for r in results] == ["ok", "ok"]
    assert seen == [
        (0, 2),
        (1, 3),
    ]  # source 0 right after its own invocation (refused one + its own)


class _NoCallbackMany(FakeEngine):
    """``run_many`` without ``on_result``; the stop flag goes up after the call."""

    def __init__(self):
        super().__init__("ovisocr3")
        self.stopped = False

    def run_many(self, sources, out_dir):
        out = [self.run(pdf, pages, out_dir) for pdf, pages in sources]
        self.stopped = True
        return out


def test_engine_without_on_result_still_publishes_before_the_stop(tmp_path):
    from deeptutor.services.ocr_incremental.queue import BatchInterrupted

    a, b = make_pdf(tmp_path / "a.pdf", 1, "a"), make_pdf(tmp_path / "b.pdf", 2, "b")
    first = _NoCallbackMany()
    runner = runner_mod.IncrementalBatchRunner(
        [first, eng.ManualEngine()],
        kb_base=tmp_path / "kbs",
        work_root=tmp_path / "work",
        steps=noop_steps(),
        stop=lambda: first.stopped,
    )
    with pytest.raises(BatchInterrupted):
        runner.run_batch([qfile("f1", "kb1", a), qfile("f2", "kb1", b)])
    assert runner.cached_document(sha(a)) is not None and runner.cached_document(sha(b)) is not None


# ------------------------------------------------------------------ adoption


def _book(root: Path, src_sha: str, part: int, pages: int, *, tag: str) -> Path:
    book = root / f"run{tag}" / f"{part:016x}"
    (book / "raw" / "vendor").mkdir(parents=True)
    records = []
    for i in range(pages):
        rel = f"raw/vendor/p{i:04d}.ovisocr3.json"
        (book / rel).write_text(
            json.dumps({"engine": "ovisocr3", "meta": {}, "response": {"p": f"{tag}{i}"}})
        )
        records.append(
            {
                "page_index": i,
                "source": "ocr",
                "engine": "ovisocr3",
                "elements": [{"category": "text", "content": "SYNTH", "bbox": [0, 0, 500, 500]}],
                "vendor_raw": rel,
            }
        )
    (book / "ocr_pages.json").write_text(
        json.dumps(
            {
                "schema": "ocr_pages",
                "version": 2,
                "engine": "ovisocr",
                "engine_version": "ovisocr3:fake",
                "pages": records,
            }
        )
    )
    (book / "status.json").write_text(
        json.dumps(
            {
                "name": f"{src_sha}.part{part:03d}.pdf",
                "pages": pages,
                "ok_pages": pages,
                "failed_pages": 0,
                "failed_page_indexes": [],
            }
        )
    )
    return book


def test_adopt_joins_parts_in_order_and_checks_the_expected_page_count(tmp_path):
    src = "a" * 64
    ext = tmp_path / "ext"
    _book(ext, src, 1, 1, tag="b")
    _book(ext, src, 0, 2, tag="a")
    work = tmp_path / "work"
    assert adopt_mod.adopt_books(ext, work_root=work, expected={src: 4}) == []
    assert adopt_mod.adopt_books(ext, work_root=work, expected={"b" * 64: 3}) == []
    assert adopt_mod.adopt_books(ext, work_root=work, expected={src: 3}) == [src]
    doc = json.loads((work / src[:16] / "ocr_pages.json").read_text())
    assert [p["page_index"] for p in doc["pages"]] == [0, 1, 2]
    payload = json.loads((work / src[:16] / "raw/vendor/p0002.ovisocr3.json").read_text())
    assert payload["response"] == {"p": "b0"}  # book page 2 is local page 0 of part 1
    meta = json.loads((work / src[:16] / "meta.json").read_text())
    assert meta["adopted"] is True and meta["page_count"] == 3 and meta["sha256"] == src


def test_adopt_needs_every_part(tmp_path):
    src = "c" * 64
    ext = tmp_path / "ext"
    _book(ext, src, 1, 1, tag="b")  # part 0 missing
    assert adopt_mod.adopt_books(ext, work_root=tmp_path / "work") == []
    assert adopt_mod.valid_unadopted(ext, work_root=tmp_path / "work") == []


def test_configured_adopt_dirs_run_at_start_up(tmp_path):
    src = "d" * 64
    ext = tmp_path / "ext"
    _book(ext, src, 0, 1, tag="a")
    runner = SimpleNamespace(
        adopt_dirs=(str(ext), str(tmp_path / "missing")), work_root=tmp_path / "work"
    )
    assert service.adopt_configured_dirs(runner) == [src]
    assert service.adopt_configured_dirs(SimpleNamespace(work_root=tmp_path / "work")) == []


def test_invalid_adopt_dirs_setting_is_refused(tmp_path):
    path = tmp_path / "ocr_incremental.json"
    path.write_text(json.dumps({"adopt_dirs": "not-a-list"}))
    with pytest.raises(ValueError):
        config_mod.load_settings(path)


# ------------------------------------------------------------------ dry-run script


def test_dryrun_script_reports_each_decision_read_only(tmp_path, on_disk_tmp, capsys):
    import hashlib

    from deeptutor.services.parsing import cache
    from scripts import ocr_incremental_dryrun as dryrun

    base = tmp_path / "kbs"
    known = make_pdf(tmp_path / "known.pdf", 1, "k")
    kb = stock_kb(base, "kb1", [("known.pdf", known)])
    dup = tmp_path / "up" / "dup.pdf"
    dup.parent.mkdir()
    dup.write_bytes(known.read_bytes())
    cached = make_pdf(tmp_path / "up" / "cached.pdf", 2, "c")
    parse_entry(tmp_path / "pc", cached, page_count=2)
    paid = make_pdf(tmp_path / "up" / "paid.pdf", 1, "p")
    _book(tmp_path / "adopt", sha(paid), 0, 1, tag="a")
    new = make_pdf(tmp_path / "up" / "new.pdf", 3, "n")

    def snapshot(root):
        return {
            p: hashlib.sha256(p.read_bytes()).hexdigest()
            for p in sorted(Path(root).rglob("*"))
            if p.is_file()
        }

    before = (snapshot(base), snapshot(tmp_path / "pc"), snapshot(tmp_path / "adopt"))
    args = [
        "--kb-base",
        str(base),
        "--parse-cache-root",
        str(tmp_path / "pc"),
        "--signature",
        "sig1",
        "--adopt-dir",
        str(tmp_path / "adopt"),
        "--tmp-dir",
        str(on_disk_tmp),
        "--json",
    ]
    for pdf in (dup, cached, paid, new):
        args += ["--upload", f"kb1={pdf}"]
    assert dryrun.main(args) == 0
    rows = [
        json.loads(line) for line in capsys.readouterr().out.splitlines() if line.startswith("{")
    ]
    assert [(r["pdf"], r["decision"]) for r in rows] == [
        ("dup.pdf", "duplicate_of"),
        ("cached.pdf", "parse-cache hit"),
        ("paid.pdf", "adoptable"),
        ("new.pdf", "needs OCR"),
    ]
    assert rows[0]["duplicate_of"] == "known.pdf" and rows[3]["pages"] == 3
    assert (snapshot(base), snapshot(tmp_path / "pc"), snapshot(tmp_path / "adopt")) == before
    assert not list(on_disk_tmp.glob("dryrun-gate-*"))
    assert kb.is_dir()
    assert dryrun.main([a for a in args if a != "--json"]) == 0
    text = capsys.readouterr().out
    assert "new.pdf: needs OCR" in text and "total: uploads=4 needs_ocr_pages=3" in text


# ------------------------------------------------------------------ logging


def test_fallback_handler_does_not_duplicate_a_shown_record():
    from deeptutor.services import ocr_incremental as pkg

    package = logging.getLogger(pkg.__name__)
    own = next(h for h in package.handlers if isinstance(h, pkg._FallbackHandler))
    child = logging.getLogger(f"{pkg.__name__}.runner")
    root = logging.getLogger()
    probe = logging.Handler(level=logging.WARNING)
    root.addHandler(probe)
    saved = [h for h in root.handlers if h is not probe]
    try:
        for h in saved:
            root.removeHandler(h)
        assert pkg._shown_elsewhere(child, logging.WARNING, own) is True
        assert pkg._shown_elsewhere(child, logging.INFO, own) is False  # only the fallback shows it
    finally:
        root.removeHandler(probe)
        for h in saved:
            root.addHandler(h)
