"""The per-page server-side gate before merge (synthetic data only).

A page that fails the per-page part of the gate is demoted to ``failed`` and goes to the next engine (MinerU,
then Paddle); pages that passed are kept; the book-level gate still runs in ``_store``.  No network: the Modal
engine runs a fake ``ocr_serving`` subprocess, the cloud engines are fakes.
"""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

import json

from deeptutor.services.ocr_incremental import engines as eng
from deeptutor.services.ocr_incremental import merge
from deeptutor.services.ocr_incremental import runner as runner_mod
from deeptutor.services.rag.tm_blocks.consistency import ConsistencyGate

from .test_incremental_runner import FAKE_MAIN, FakeEngine, make_pdf, modal, noop_steps, qfile, sha

EMPTY_MARK = '"content": "SYNTH"'
FAKE_MAIN_EMPTY = FAKE_MAIN.replace(
    EMPTY_MARK, '"content": ("   " if i == int(os.environ.get("FAKE_EMPTY_PAGE", "-1")) else "SYNTH")')


def _fake_serving(root):
    assert FAKE_MAIN.count(EMPTY_MARK) == 1
    pkg = root / "ocr_serving"
    pkg.mkdir(parents=True)
    (pkg / "__init__.py").write_text("")
    (pkg / "__main__.py").write_text(FAKE_MAIN_EMPTY)
    return root


class BadPages(FakeEngine):
    """A fake engine whose listed pages come back ``ok`` but with an element the gate rejects."""

    def __init__(self, name, *, bad, element):
        super().__init__(name)
        self.bad = set(bad)
        self.element = element

    def run(self, pdf_path, page_map, out_dir):
        result = super().run(pdf_path, page_map, out_dir)
        for book, outcome in result.pages.items():
            if book in self.bad:
                outcome.record["elements"] = [dict(self.element)]
        return result


def _stored(tmp_path, pdf):
    book = tmp_path / "work" / sha(pdf)[:16]
    doc = json.loads((book / "ocr_pages.json").read_text())
    meta = json.loads((book / "meta.json").read_text())
    return book, doc, meta


def test_modal_page_with_empty_content_goes_alone_to_mineru(tmp_path, monkeypatch):
    repo = _fake_serving(tmp_path / "repo")
    monkeypatch.setenv("FAKE_EMPTY_PAGE", "1")
    pdf = make_pdf(tmp_path / "a.pdf", 3)
    mineru, paddle = FakeEngine("mineru-vlm"), FakeEngine("paddleocr-vl-1.6")
    runner = runner_mod.IncrementalBatchRunner(
        [modal(repo), mineru, paddle, eng.ManualEngine()], kb_base=tmp_path / "kbs",
        work_root=tmp_path / "work", steps=noop_steps())
    assert runner.run_batch([qfile("f1", "kb1", pdf)]) == {"f1": None}  # no whole-source failure
    assert mineru.calls == [[1]] and paddle.calls == []
    book, doc, meta = _stored(tmp_path, pdf)
    assert [p["engine"] for p in doc["pages"]] == ["ovisocr3", "mineru-vlm", "ovisocr3"]
    assert doc["pages"][0]["elements"][0]["content"] == "SYNTH"  # pages that passed are kept as they were
    assert doc["pages"][1]["audit"]["repair_method"] == "rerun_fallback:mineru-vlm"
    assert meta["gap_pages"] == []
    assert any(a.startswith("page_gate: ovisocr3 page 1") and "empty_content" in a for a in meta["alerts"])
    assert ConsistencyGate(strict=True).check(doc, page_count=3, entry_dir=book).ok


def test_cloud_page_failing_the_gate_goes_on_to_paddle(tmp_path):
    pdf = make_pdf(tmp_path / "a.pdf", 3)
    mineru = BadPages("mineru-vlm", bad=[2], element={"category": "display_formula", "content": "$$ $$"})
    paddle = FakeEngine("paddleocr-vl-1.6")
    runner = runner_mod.IncrementalBatchRunner(
        [FakeEngine("ovisocr3", status="error"), mineru, paddle, eng.ManualEngine()],
        kb_base=tmp_path / "kbs", work_root=tmp_path / "work", steps=noop_steps())
    assert runner.run_batch([qfile("f1", "kb1", pdf)]) == {"f1": None}
    assert mineru.calls == [[0, 1, 2]] and paddle.calls == [[2]]
    _, doc, meta = _stored(tmp_path, pdf)
    assert [p["engine"] for p in doc["pages"]] == ["mineru-vlm", "mineru-vlm", "paddleocr-vl-1.6"]
    assert any("formula_empty" in a for a in meta["alerts"])


def test_page_failing_every_engine_becomes_a_gap_not_a_failed_source(tmp_path):
    pdf = make_pdf(tmp_path / "a.pdf", 2)
    bad = {"category": "no-such-category", "content": "x", "bbox": [0, 0, 1, 1]}
    runner = runner_mod.IncrementalBatchRunner(
        [BadPages("ovisocr3", bad=[0], element=bad), BadPages("mineru-vlm", bad=[0], element=bad),
         eng.ManualEngine()],
        kb_base=tmp_path / "kbs", work_root=tmp_path / "work", steps=noop_steps())
    assert runner.run_batch([qfile("f1", "kb1", pdf)]) == {"f1": None}
    _, doc, meta = _stored(tmp_path, pdf)
    assert [p["engine"] for p in doc["pages"]] == ["manual", "ovisocr3"]
    assert meta["gap_pages"] == [0]


def test_gate_pages_demotes_only_failing_pages_and_keeps_status():
    result = FakeEngine("ovisocr3").run(None, [0, 1, 2], None)
    result.pages[1].record["elements"] = [{"category": "text", "content": "", "bbox": [0, 0, 5, 5]}]
    gated, demoted = eng.gate_pages(result)
    assert sorted(demoted) == [1] and demoted[1][0].startswith("empty_content@1")
    assert gated.status == "ok" and gated.failed_pages == [1]
    assert gated.pages[1].status == "failed"
    assert gated.pages[0] is result.pages[0] and gated.pages[2] is result.pages[2]
    assert result.pages[1].status == "ok" and result.failed_pages == []  # the input is not modified
    assert not eng.is_complete_result(result, [0, 1, 2])
    clean = FakeEngine("ovisocr3").run(None, [0, 1], None)
    assert eng.gate_pages(clean) == (clean, {})
    assert eng.is_complete_result(clean, [0, 1])


def test_page_problems_matches_the_book_gate_per_page():
    record = {"page_index": 4, "source": "ocr", "engine": "ovisocr3", "vendor_raw": "raw/vendor/p0004.ovisocr3.json",
              "elements": [{"category": "text", "content": " ", "bbox": [0, 0, 5, 5]},
                           {"category": "text", "content": "ok", "block_label": "x"}]}
    codes = sorted(p.split("@")[0] for p in merge.page_problems(record))
    assert codes == ["empty_content", "vendor_leak"]
    manual = {"page_index": 0, "source": "ocr", "engine": "manual", "elements": []}
    assert merge.page_problems(manual) == []
