"""Translations among incremental uploads: the original stays, its translation is excluded.

Offline only: synthetic PDFs made with the shared fixture builder, invented text. No LLM, no
network (socket guard), no book text, no .env, no settings.

Pinned public surface:
  deeptutor/services/ocr_incremental/translations.py
    LITERATURE_PURPOSE == "literature"; TRANSLATION_TAG == "译本";
    TRANSLATION_REASON, COMPARE_DUPLICATE_REASON (stock strings)
    Upload(file_id, kb_base, kb_id, raw_name, sha256, source_pdf, filenames, replaces)  (frozen dataclass)
    Decision(action, reason, tags, basis, original)  action in {"keep", "excluded"}; tags is a tuple;
      basis in {"", "kb", "batch"} (matched an existing KB document / a same-batch upload);
      original = raw name of the matched original, or None
    is_literature_kb(kb_base, kb_id) -> bool
    compare_named(filenames) -> bool
    existing_documents(kb_dir) -> list[dict]
    decide_batch(uploads) -> dict[file_id, Decision]
  deeptutor/services/ocr_incremental/runner.py
    EXCLUDED_PREFIX == "excluded: "
  deeptutor/services/ocr_incremental/queue.py
    STATES == ("queued", "ocr_running", "ingested", "failed_or_manual", "excluded")
"""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

import ast
import dataclasses
import hashlib
import importlib
import json
from pathlib import Path
import re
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
KB_PLAN = "scripts.migrate.kb_plan"
TRANS_REASON = "中英对照翻译版，保留英文原版"
COMPARE_REASON = "对照版重复，保留原版"
EXCLUDED_PREFIX = "excluded: "
DEFERRED_PREFIX = "deferred: "
# Long enough (more than 60 normalised characters) that the lead window is exactly this text.
LEAD = "SYNTH PAPER ALPHA GENERAL STUDY OF SYNTHETIC SIGNALS AND NOISE FIELDS IN MODEL SYSTEMS"
LEAD_KEY = re.sub(r"[\W_]+", "", LEAD).lower()[:60]
CJK_CHARS = "合成文字段落测试样本"
OTHER_LEAD = "SYNTH PAPER BETA ENTIRELY DIFFERENT TOPIC WITH OTHER WORDS AND MORE TEXT TO FILL THE LINE"


def _mod(name: str):
    try:
        return importlib.import_module(name)
    except ImportError as exc:
        pytest.fail(f"not implemented yet: {name} ({exc})")


def _attr(name: str):
    mod = _mod(f"{PKG}.translations")
    if not hasattr(mod, name):
        pytest.fail(f"not implemented yet: translations.{name}")
    return getattr(mod, name)


def _cjk(n: int) -> str:
    return (CJK_CHARS * (n // len(CJK_CHARS) + 1))[:n]


def _rotated(line: str, line_no: int) -> str:
    """Rotate each synthetic CJK line so no two adjacent lines are identical.

    PDFium (pdf_backend) drops an identical text run drawn right next to another one, as it
    does for fake-bold overprints; real pages do not repeat a whole line 12 pt apart.
    The character count is unchanged.
    """
    shift = line_no % 10
    return line[shift:] + line[:shift]

def make_pdf(path: Path, *, pages: int = 3, lead: str = LEAD, cjk: int = 0, cjk_page: int = 0,
             tag: str = "", text_layer: bool = True) -> Path:
    """Synthetic PDF. Page 1 text starts with ``lead``; ``cjk`` invented CJK characters go on
    page index ``cjk_page`` in lines of 30. ``tag`` changes the bytes without changing the lead."""
    from tests._support.pdf_fixtures import PDFBuilder
    doc = PDFBuilder()
    for index in range(pages):
        page = doc.add_page()
        if text_layer:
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

def set_purpose(base: Path, kb_id: str, purpose: str | None) -> None:
    """Register ``kb_id`` in ``<base>/kb_config.json``; ``None`` leaves the field out."""
    path = Path(base) / "kb_config.json"
    config = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {"knowledge_bases": {}}
    config["knowledge_bases"][kb_id] = {} if purpose is None else {"purpose": purpose}
    path.write_text(json.dumps(config), encoding="utf-8")


def make_kb(base: Path, kb_id: str, docs=()) -> Path:
    """KB directory with ``raw/``, ``metadata.json`` (file_hashes) and ``doc_meta.json``.
    ``docs`` items: (raw_name, source_pdf, upload_filenames); empty filenames -> no upload_refs."""
    kb = Path(base) / kb_id
    (kb / "raw").mkdir(parents=True, exist_ok=True)
    set_purpose(base, kb_id, "literature" if kb_id.startswith("kb_papers_") else "textbook")
    hashes, meta = {}, {}
    for raw_name, src, filenames in docs:
        dst = kb / "raw" / raw_name
        shutil.copy2(src, dst)
        hashes[raw_name] = hashlib.sha256(dst.read_bytes()).hexdigest()
        meta[raw_name] = {
            "tags": [],
            "source_kind": "upload",
            "discipline": "",
            "upload_refs": [{"kb": "KB-000", "file_id": f"fid-{raw_name}", "filename": fn} for fn in filenames],
        }
    (kb / "metadata.json").write_text(json.dumps({"file_hashes": hashes}), encoding="utf-8")
    (kb / "doc_meta.json").write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")
    return kb


def up(base: Path, kb_id: str, name: str, src: Path, *, filenames=None, replaces=None, file_id=None):
    """An ``Upload`` for ``decide_batch``. Default filenames: the raw name itself."""
    upload_cls = _attr("Upload")
    return upload_cls(
        file_id=file_id or f"fid-{kb_id}-{name}",
        kb_base=Path(base),
        kb_id=kb_id,
        raw_name=name,
        sha256=hashlib.sha256(Path(src).read_bytes()).hexdigest(),
        source_pdf=Path(src),
        filenames=tuple(filenames) if filenames is not None else (name,),
        replaces=replaces,
    )


def _decide(uploads):
    return _attr("decide_batch")(list(uploads))


def _one(upload):
    return _decide([upload])[upload.file_id]


def _summ(decision):
    return (decision.action, decision.reason, tuple(decision.tags))


def _eng():
    return _mod(f"{PKG}.engines")


class FakeEngine:
    """Mock OCR engine with the ``run(pdf_path, page_map, out_dir) -> EngineResult`` contract.
    Copied from tests/acceptance/ocr_engine_chain/test_ocr_engine_chain.py (FakeEngine), success path only."""

    def __init__(self, name: str):
        self.name = name
        self.calls: list[list[int]] = []
        self.shas: list[str] = []  # sha256 of every PDF the engine was asked to OCR

    def run(self, pdf_path, page_map, out_dir):
        eng = _eng()
        self.calls.append(list(page_map))
        self.shas.append(hashlib.sha256(Path(pdf_path).read_bytes()).hexdigest())
        pages, archive = {}, {}
        for book in page_map:
            elements = [{"category": "text", "content": f"SYNTH {book}", "bbox": [0, 0, 500, 500]}]
            rel = f"raw/vendor/p{book:04d}.{self.name}.json"
            payload = {"engine": self.name, "meta": {}, "response": {"page": book}}
            record = {"page_index": book, "source": "ocr", "engine": self.name,
                      "elements": elements, "vendor_raw": rel}
            pages[book] = eng.PageOutcome(
                book_page=book, engine=self.name, status="ok", record=record,
                vendor_payload=payload, audit={}, notice=None,
            )
            archive[rel] = payload
        return eng.EngineResult(engine=self.name, status="ok", pages=pages, failed_pages=[],
                                notice=None, error=None, archive=archive)


def _file(file_id, kb, sha, name, path):
    return SimpleNamespace(file_id=file_id, kb_name=kb, sha256=sha, name=name,
                           staged_path=str(path), upload_refs=[])


class _Clock:
    """Real time plus an offset the test advances (queue staging uses file mtimes)."""

    def __init__(self):
        self.offset = 0.0

    def now(self) -> float:
        return 1_700_000_000 + self.offset


class _ExcludingRunner:
    def __init__(self):
        self.calls: list[list[str]] = []

    def run_batch(self, files):
        self.calls.append([f.file_id for f in files])
        return {f.file_id: EXCLUDED_PREFIX + TRANS_REASON for f in files}


# ---------------------------------------------------------------- fixtures and interface


def test_fixture_counts_match_the_stock_signature(tmp_path):
    kb_plan = _mod(KB_PLAN)
    assert kb_plan._pdf_signature(make_pdf(tmp_path / "o.pdf")) == (3, 0, LEAD_KEY)
    assert kb_plan._pdf_signature(make_pdf(tmp_path / "t.pdf", cjk=300, tag="T")) == (3, 300, LEAD_KEY)
    assert kb_plan._pdf_signature(make_pdf(tmp_path / "e.pdf", pages=1, cjk=200)) == (1, 200, LEAD_KEY)
    assert kb_plan._pdf_signature(make_pdf(tmp_path / "b.pdf", text_layer=False)) == (3, 0, "")


def test_pinned_names_constants_and_states():
    tr = _mod(f"{PKG}.translations")
    for name in ("Upload", "Decision", "decide_batch", "is_literature_kb", "compare_named",
                 "existing_documents", "LITERATURE_PURPOSE", "TRANSLATION_TAG",
                 "TRANSLATION_REASON", "COMPARE_DUPLICATE_REASON"):
        if not hasattr(tr, name):
            pytest.fail(f"not implemented yet: translations.{name}")
    assert tr.LITERATURE_PURPOSE == "literature"
    assert tr.TRANSLATION_TAG == "译本"
    assert tr.TRANSLATION_REASON == TRANS_REASON
    assert tr.COMPARE_DUPLICATE_REASON == COMPARE_REASON
    assert tuple(f.name for f in dataclasses.fields(tr.Upload)) == (
        "file_id", "kb_base", "kb_id", "raw_name", "sha256", "source_pdf", "filenames", "replaces")
    assert tuple(f.name for f in dataclasses.fields(tr.Decision)) == (
        "action", "reason", "tags", "basis", "original")
    runner = _mod(f"{PKG}.runner")
    if getattr(runner, "EXCLUDED_PREFIX", None) != EXCLUDED_PREFIX:
        pytest.fail("not implemented yet: runner.EXCLUDED_PREFIX == 'excluded: '")
    if getattr(runner, "DEFERRED_PREFIX", None) != DEFERRED_PREFIX:
        pytest.fail("not implemented yet: runner.DEFERRED_PREFIX == 'deferred: '")
    queue = _mod(f"{PKG}.queue")
    assert queue.STATES == ("queued", "ocr_running", "ingested", "failed_or_manual", "excluded")


def test_literature_is_the_librarys_own_purpose(tmp_path):
    is_literature = _attr("is_literature_kb")
    for kb_id, purpose in (("papers", "literature"), ("books", "textbook"), ("plain", None)):
        set_purpose(tmp_path, kb_id, purpose)
    assert is_literature(tmp_path, "papers") is True
    for kb_id in ("books", "plain", "no_such_kb", ""):
        assert is_literature(tmp_path, kb_id) is False, kb_id
    assert is_literature(tmp_path / "missing", "papers") is False
    (tmp_path / "kb_config.json").write_text("{broken", encoding="utf-8")
    assert is_literature(tmp_path, "papers") is False


@pytest.mark.parametrize(("purpose", "excluded"), [("literature", True), ("textbook", False), (None, False)])
def test_only_a_literature_library_drops_translations_and_copies(tmp_path, purpose, excluded):
    base = tmp_path / "ws"
    make_kb(base, "library", [("orig.pdf", make_pdf(tmp_path / "o.pdf"), ["orig.pdf"])])
    set_purpose(base, "library", purpose)
    trans = up(base, "library", "trans.pdf", make_pdf(tmp_path / "t.pdf", cjk=300, tag="T"))
    copy = up(base, "library", "orig.compare.pdf", make_pdf(tmp_path / "c.pdf", tag="C"))
    got = _decide([trans, copy])
    reasons = [TRANS_REASON, COMPARE_REASON] if excluded else [None, None]
    assert [got[u.file_id].reason for u in (trans, copy)] == reasons
    assert [got[u.file_id].action for u in (trans, copy)] == ["excluded" if excluded else "keep"] * 2


def test_compare_named_uses_the_filename_marker_only(tmp_path):
    compare_named = _attr("compare_named")
    assert compare_named(("Sample 2026.compare.pdf",)) is True
    assert compare_named(("Sample 2026.COMPARE.pdf",)) is True
    assert compare_named(("plain.pdf",)) is False
    assert compare_named(()) is False  # no filename at all is not compare-named
    assert compare_named(("a.pdf", "b.compare.pdf")) is False  # every name must be compare-named


def test_existing_documents_lists_kb_pdfs_and_is_read_only(tmp_path):
    base = tmp_path / "ws"
    orig = make_pdf(tmp_path / "o.pdf")
    kb = make_kb(base, "kb_papers_a", [("orig.pdf", orig, ["orig.pdf"]), ("noref.pdf", orig, [])])
    meta = json.loads((kb / "metadata.json").read_text(encoding="utf-8"))
    meta["file_hashes"]["gone.pdf"] = "0" * 64  # hash record without a raw file
    (kb / "raw" / "notes.md").write_text("SYNTH notes", encoding="utf-8")
    meta["file_hashes"]["notes.md"] = hashlib.sha256(b"SYNTH notes").hexdigest()
    (kb / "metadata.json").write_text(json.dumps(meta), encoding="utf-8")
    before = sorted(p.relative_to(kb).as_posix() for p in kb.rglob("*"))
    docs = _attr("existing_documents")(kb)
    assert sorted(p.relative_to(kb).as_posix() for p in kb.rglob("*")) == before
    assert sorted(d["raw_name"] for d in docs) == ["noref.pdf", "orig.pdf"]
    for doc in docs:
        assert doc["kind"] == "pdf"
        assert doc["upload_refs"] and all(ref.get("filename") for ref in doc["upload_refs"])
        assert Path(doc["source_path"]).is_absolute()
        assert doc["sha256"] == meta["file_hashes"][doc["raw_name"]]
    by_name = {d["raw_name"]: d for d in docs}
    assert by_name["noref.pdf"]["upload_refs"][0]["filename"] == "noref.pdf"


# ---------------------------------------------------------------- decision rules


def test_translation_with_an_original_is_excluded(tmp_path):
    base = tmp_path / "ws"
    make_kb(base, "kb_papers_a", [("orig.pdf", make_pdf(tmp_path / "o.pdf"), ["orig.pdf"])])
    trans = make_pdf(tmp_path / "t.pdf", cjk=300, tag="T")
    assert _summ(_one(up(base, "kb_papers_a", "trans.pdf", trans))) == ("excluded", TRANS_REASON, ())


def test_translation_without_original_is_kept_and_tagged(tmp_path):
    base = tmp_path / "ws"
    make_kb(base, "kb_papers_a")
    trans = make_pdf(tmp_path / "t.pdf", cjk=300, tag="T")
    assert _summ(_one(up(base, "kb_papers_a", "trans.pdf", trans))) == ("keep", None, ("译本",))


def test_compare_named_duplicate_is_excluded(tmp_path):
    base = tmp_path / "ws"
    make_kb(base, "kb_papers_a", [("orig.pdf", make_pdf(tmp_path / "o.pdf"), ["orig.pdf"])])
    cmp_pdf = make_pdf(tmp_path / "c.pdf", tag="C")
    got = _summ(_one(up(base, "kb_papers_a", "Sample 2026.compare.pdf", cmp_pdf)))
    assert got == ("excluded", COMPARE_REASON, ())


def test_compare_named_with_other_lead_or_pages_is_kept(tmp_path):
    base = tmp_path / "ws"
    make_kb(base, "kb_papers_a", [("orig.pdf", make_pdf(tmp_path / "o.pdf"), ["orig.pdf"])])
    other_pages = make_pdf(tmp_path / "c1.pdf", pages=4, tag="C1")
    other_lead = make_pdf(tmp_path / "c2.pdf", lead=OTHER_LEAD, tag="C2")
    assert _summ(_one(up(base, "kb_papers_a", "a.compare.pdf", other_pages))) == ("keep", None, ())
    assert _summ(_one(up(base, "kb_papers_a", "b.compare.pdf", other_lead))) == ("keep", None, ())


def test_legitimate_upload_without_refs_or_marker_is_never_dropped(tmp_path):
    """Trap: stock _compare_named() is True for a document with no refs (all([]))."""
    base = tmp_path / "ws"
    make_kb(base, "kb_papers_a", [("orig.pdf", make_pdf(tmp_path / "o.pdf"), ["orig.pdf"])])
    no_refs = up(base, "kb_papers_a", "Synthetic Alpha.pdf",
                 make_pdf(tmp_path / "n1.pdf", tag="N1"), filenames=[])
    with_name = up(base, "kb_papers_a", "Synthetic Alpha.pdf",
                   make_pdf(tmp_path / "n2.pdf", tag="N2"), filenames=["Synthetic Alpha.pdf"])
    assert _summ(_one(no_refs)) == ("keep", None, ())
    assert _summ(_one(with_name)) == ("keep", None, ())


def test_non_literature_kb_is_untouched_and_no_pdf_is_read(tmp_path, monkeypatch):
    kb_plan = _mod(KB_PLAN)
    base = tmp_path / "ws"
    make_kb(base, "kb_textbooks", [("orig.pdf", make_pdf(tmp_path / "o.pdf"), ["orig.pdf"])])
    real = kb_plan._pdf_signature
    reads = []
    monkeypatch.setattr(kb_plan, "_pdf_signature", lambda path: reads.append(path) or real(path))
    trans = make_pdf(tmp_path / "t.pdf", cjk=300, tag="T")
    assert _summ(_one(up(base, "kb_textbooks", "trans.pdf", trans))) == ("keep", None, ())
    assert reads == []


def test_workspaces_are_isolated(tmp_path):
    ws_a, ws_b = tmp_path / "wsA", tmp_path / "wsB"
    make_kb(ws_a, "kb_papers_a", [("orig.pdf", make_pdf(tmp_path / "o.pdf"), ["orig.pdf"])])
    make_kb(ws_b, "kb_papers_a")
    trans = make_pdf(tmp_path / "t.pdf", cjk=300, tag="T")
    assert _summ(_one(up(ws_b, "kb_papers_a", "trans.pdf", trans))) == ("keep", None, ("译本",))
    assert _summ(_one(up(ws_a, "kb_papers_a", "trans.pdf", trans))) == ("excluded", TRANS_REASON, ())


def test_unreadable_files_never_match_and_are_kept(tmp_path):
    base = tmp_path / "ws"
    junk = tmp_path / "junk.pdf"
    junk.write_bytes(b"not a pdf at all")
    make_kb(base, "kb_papers_a", [("junk_orig.pdf", junk, ["junk_orig.pdf"])])
    trans = make_pdf(tmp_path / "t.pdf", cjk=300, tag="T")
    assert _summ(_one(up(base, "kb_papers_a", "trans.pdf", trans))) == ("keep", None, ("译本",))
    broken = tmp_path / "broken.pdf"
    broken.write_bytes(b"also not a pdf")
    assert _summ(_one(up(base, "kb_papers_a", "broken.pdf", broken))) == ("keep", None, ())


def test_original_with_missing_raw_file_is_not_a_match(tmp_path):
    base = tmp_path / "ws"
    kb = make_kb(base, "kb_papers_a", [("orig.pdf", make_pdf(tmp_path / "o.pdf"), ["orig.pdf"])])
    (kb / "raw" / "orig.pdf").unlink()
    trans = make_pdf(tmp_path / "t.pdf", cjk=300, tag="T")
    assert _summ(_one(up(base, "kb_papers_a", "trans.pdf", trans))) == ("keep", None, ("译本",))


def test_same_content_as_a_kb_document_keeps_the_earlier_decision(tmp_path):
    base = tmp_path / "ws"
    trans = make_pdf(tmp_path / "t.pdf", cjk=300, tag="T")
    make_kb(base, "kb_papers_a", [("trans.pdf", trans, ["trans.pdf"])])
    again = up(base, "kb_papers_a", "trans_again.pdf", trans, filenames=["trans_again.pdf"])
    assert _summ(_one(again)) == ("keep", None, ())


def test_replaced_document_is_not_a_comparison_original(tmp_path):
    base = tmp_path / "ws"
    make_kb(base, "kb_papers_a", [("orig.pdf", make_pdf(tmp_path / "o.pdf"), ["orig.pdf"])])
    trans = make_pdf(tmp_path / "t.pdf", cjk=300, tag="T")
    got = _one(up(base, "kb_papers_a", "trans.pdf", trans, replaces="orig.pdf"))
    assert _summ(got) == ("keep", None, ("译本",))


def test_original_translation_and_compare_in_one_batch_are_order_independent(tmp_path):
    base = tmp_path / "ws"
    make_kb(base, "kb_papers_a")
    orig = up(base, "kb_papers_a", "orig.pdf", make_pdf(tmp_path / "o.pdf", tag="O"))
    trans = up(base, "kb_papers_a", "trans.pdf", make_pdf(tmp_path / "t.pdf", cjk=300, tag="T"))
    cmp_up = up(base, "kb_papers_a", "Sample 2026.compare.pdf", make_pdf(tmp_path / "c.pdf", tag="C"))
    expected = {
        orig.file_id: ("keep", None, ()),
        trans.file_id: ("excluded", TRANS_REASON, ()),
        cmp_up.file_id: ("excluded", COMPARE_REASON, ()),
    }
    for order in ([orig, trans, cmp_up], [trans, cmp_up, orig], [cmp_up, orig, trans]):
        got = {file_id: _summ(decision) for file_id, decision in _decide(order).items()}
        assert got == expected


def test_documents_without_text_never_match(tmp_path):
    base = tmp_path / "ws"
    make_kb(base, "kb_papers_a", [("blank.pdf", make_pdf(tmp_path / "bo.pdf", text_layer=False), ["blank.pdf"])])
    blank_cmp = make_pdf(tmp_path / "bc.pdf", text_layer=False, tag="BC")
    assert _summ(_one(up(base, "kb_papers_a", "Sample 2026.compare.pdf", blank_cmp))) == ("keep", None, ())


def test_decision_has_no_rename_and_the_upload_name_is_unchanged(tmp_path):
    base = tmp_path / "ws"
    make_kb(base, "kb_papers_a")
    upload = up(base, "kb_papers_a", "_.pdf", make_pdf(tmp_path / "m.pdf", tag="M"))
    decision = _one(upload)
    assert _summ(decision) == ("keep", None, ())
    assert upload.raw_name == "_.pdf"
    assert {f.name for f in dataclasses.fields(decision)} == {"action", "reason", "tags", "basis", "original"}


def test_stock_split_is_called_once_per_literature_kb(tmp_path, monkeypatch):
    kb_plan = _mod(KB_PLAN)
    base = tmp_path / "ws"
    for kb_id in ("kb_papers_a", "kb_papers_b", "kb_textbooks"):
        make_kb(base, kb_id)
    real = kb_plan._split_translations
    calls = []

    def spy(docs, source_root):
        calls.append(len(docs))
        return real(docs, source_root)

    monkeypatch.setattr(kb_plan, "_split_translations", spy)
    uploads = [
        up(base, "kb_papers_a", "a.pdf", make_pdf(tmp_path / "a.pdf", tag="A")),
        up(base, "kb_papers_a", "b.pdf", make_pdf(tmp_path / "b.pdf", tag="B")),
        up(base, "kb_papers_b", "c.pdf", make_pdf(tmp_path / "c.pdf", tag="C")),
        up(base, "kb_textbooks", "d.pdf", make_pdf(tmp_path / "d.pdf", tag="D")),
    ]
    out = _decide(uploads)
    assert set(out) == {u.file_id for u in uploads}
    assert len(calls) == 2


def test_excluded_against_an_existing_document_never_reaches_the_engine(tmp_path):
    """The translation decision comes before OCR; an excluded sha gets no engine call."""
    runner_mod = _mod(f"{PKG}.runner")
    ingest = _mod(f"{PKG}.ingest")
    base = tmp_path / "kbs"
    make_kb(base, "kb_papers_a", [("orig.pdf", make_pdf(tmp_path / "o.pdf", tag="O"), ["orig.pdf"])])
    trans = make_pdf(tmp_path / "t.pdf", cjk=300, tag="T")
    sha = hashlib.sha256(trans.read_bytes()).hexdigest()
    ovis = FakeEngine("ovisocr3")
    added = []
    steps = ingest.StepSet(
        import_cache=lambda job: None, assemble=lambda job: None,
        add_documents=lambda job: added.append(job.sha256),
        write_doc_meta=lambda job: None, write_manifest=lambda job: None,
    )
    runner = runner_mod.IncrementalBatchRunner(
        [ovis, _eng().ManualEngine()], kb_base=base, work_root=tmp_path / "work", steps=steps,
    )
    outcome = runner.run_batch([_file("f1", "kb_papers_a", sha, "trans.pdf", trans)])
    assert outcome == {"f1": EXCLUDED_PREFIX + TRANS_REASON}
    assert added == []
    assert ovis.calls == [] and ovis.shas == []  # zero engine calls for an excluded sha
    assert not runner.book_dir(sha).exists()  # no OCR cache for an excluded sha
    assert runner.cached_document(sha) is None
    assert not (base / "kb_papers_a" / "raw" / "trans.pdf").exists()


def test_queue_state_excluded_is_terminal_and_not_retryable(tmp_path):
    queue_mod = _mod(f"{PKG}.queue")
    clock = _Clock()
    runner = _ExcludingRunner()
    queue = queue_mod.IncrementalQueue(tmp_path / "state", clock=clock, runner=runner)
    trans = make_pdf(tmp_path / "t.pdf", cjk=300, tag="T")
    row = queue.enqueue("kb_papers_a", trans, name="trans.pdf")
    clock.offset += 3600
    queue.tick()
    got = queue.status(row.file_id)
    assert got.state == "excluded"
    assert got.error == TRANS_REASON
    with pytest.raises(ValueError):
        queue.retry(row.file_id)
    again = queue.enqueue("kb_papers_a", trans, name="trans.pdf")
    assert again.state == "excluded"
    clock.offset += 3600
    queue.tick()
    assert len(runner.calls) == 1  # never dispatched again
    assert queue.status(row.file_id).state == "excluded"


def test_no_network_and_no_llm_in_the_decision_path(tmp_path, monkeypatch):
    source = (ROOT / "deeptutor" / "services" / "ocr_incremental" / "translations.py").read_text(encoding="utf-8")
    modules = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            modules |= {alias.name for alias in node.names}
        elif isinstance(node, ast.ImportFrom) and node.module:
            modules.add(node.module)
    forbidden = ("httpx", "requests", "openai", "anthropic", "socket", "urllib", "aiohttp", "deeptutor.services.llm")
    assert not [m for m in modules if any(m == f or m.startswith(f + ".") for f in forbidden)]
    base = tmp_path / "ws"
    make_kb(base, "kb_papers_a", [("orig.pdf", make_pdf(tmp_path / "o.pdf"), ["orig.pdf"])])

    def no_socket(*args, **kwargs):
        raise AssertionError("socket used by the translation decision")

    monkeypatch.setattr(socket, "socket", no_socket)
    trans = make_pdf(tmp_path / "t.pdf", cjk=300, tag="T")
    assert _summ(_one(up(base, "kb_papers_a", "trans.pdf", trans))) == ("excluded", TRANS_REASON, ())


def test_missing_kb_directory_is_never_created(tmp_path):
    base = tmp_path / "ws"
    base.mkdir()
    assert _decide([]) == {}
    trans = make_pdf(tmp_path / "t.pdf", cjk=300, tag="T")
    set_purpose(base, "kb_papers_a", "literature")
    assert _summ(_one(up(base, "kb_papers_a", "trans.pdf", trans))) == ("keep", None, ("译本",))
    assert not (base / "kb_papers_a").exists()


def test_unrelated_upload_with_the_same_raw_name_does_not_hide_the_original(tmp_path):
    """Reviewer repro: KB has paper.pdf (original); the batch has an unrelated paper.pdf and trans.pdf.
    Raw-name collisions do not change the comparison set; trans must be excluded."""
    base = tmp_path / "ws"
    make_kb(base, "kb_papers_a", [("paper.pdf", make_pdf(tmp_path / "o.pdf", tag="O"), ["paper.pdf"])])
    unrelated = up(base, "kb_papers_a", "paper.pdf", make_pdf(tmp_path / "u.pdf", lead=OTHER_LEAD, pages=2, tag="U"))
    trans = up(base, "kb_papers_a", "trans.pdf", make_pdf(tmp_path / "t.pdf", cjk=300, tag="T"))
    out = _decide([unrelated, trans])
    assert _summ(out[trans.file_id]) == ("excluded", TRANS_REASON, ())
    assert out[trans.file_id].basis == "kb"
    assert out[trans.file_id].original == "paper.pdf"
    assert _summ(out[unrelated.file_id]) == ("keep", None, ())


def test_translation_with_an_original_in_the_same_batch_is_excluded_without_ocr(tmp_path):
    runner_mod = _mod(f"{PKG}.runner")
    ingest = _mod(f"{PKG}.ingest")
    base = tmp_path / "kbs"
    make_kb(base, "kb_papers_a")
    orig = make_pdf(tmp_path / "o.pdf", tag="O")
    trans = make_pdf(tmp_path / "t.pdf", cjk=300, tag="T")
    sha_o = hashlib.sha256(orig.read_bytes()).hexdigest()
    sha_t = hashlib.sha256(trans.read_bytes()).hexdigest()
    ovis = FakeEngine("ovisocr3")
    added = []
    steps = ingest.StepSet(
        import_cache=lambda job: None, assemble=lambda job: None,
        add_documents=lambda job: added.append(job.sha256),
        write_doc_meta=lambda job: None, write_manifest=lambda job: None,
    )
    runner = runner_mod.IncrementalBatchRunner(
        [ovis, _eng().ManualEngine()], kb_base=base, work_root=tmp_path / "work", steps=steps,
    )
    outcome = runner.run_batch([
        _file("fo", "kb_papers_a", sha_o, "orig.pdf", orig),
        _file("ft", "kb_papers_a", sha_t, "trans.pdf", trans),
    ])
    assert outcome == {"fo": None, "ft": EXCLUDED_PREFIX + TRANS_REASON}
    assert sha_t not in ovis.shas  # zero engine calls for the translation
    assert sha_o in ovis.shas
    assert added == [sha_o]


def test_translation_whose_original_failed_is_deferred_without_ocr(tmp_path, monkeypatch):
    runner_mod = _mod(f"{PKG}.runner")
    ingest = _mod(f"{PKG}.ingest")
    base = tmp_path / "kbs"
    make_kb(base, "kb_papers_a")
    orig = make_pdf(tmp_path / "o.pdf", tag="O")
    trans = make_pdf(tmp_path / "t.pdf", cjk=300, tag="T")
    sha_o = hashlib.sha256(orig.read_bytes()).hexdigest()
    sha_t = hashlib.sha256(trans.read_bytes()).hexdigest()
    real_ocr = runner_mod.IncrementalBatchRunner._ocr

    def failing_ocr(self, sha256, source, first=None):
        if sha256 == sha_o:
            return "ocr failed: SYNTH original"
        return real_ocr(self, sha256, source, first)

    monkeypatch.setattr(runner_mod.IncrementalBatchRunner, "_ocr", failing_ocr)
    ovis = FakeEngine("ovisocr3")
    added = []
    steps = ingest.StepSet(
        import_cache=lambda job: None, assemble=lambda job: None,
        add_documents=lambda job: added.append(job.sha256),
        write_doc_meta=lambda job: None, write_manifest=lambda job: None,
    )
    runner = runner_mod.IncrementalBatchRunner(
        [ovis, _eng().ManualEngine()], kb_base=base, work_root=tmp_path / "work", steps=steps,
    )
    outcome = runner.run_batch([
        _file("fo", "kb_papers_a", sha_o, "orig.pdf", orig),
        _file("ft", "kb_papers_a", sha_t, "trans.pdf", trans),
    ])
    assert outcome["fo"] == "ocr failed: SYNTH original"
    assert outcome["ft"] == DEFERRED_PREFIX + TRANS_REASON
    assert sha_t not in ovis.shas  # deferred: not OCR'd in this batch
    assert added == []
    assert not (base / "kb_papers_a" / "raw" / "trans.pdf").exists()


def test_deferred_upload_goes_back_to_queued_without_spending_an_attempt(tmp_path):
    queue_mod = _mod(f"{PKG}.queue")
    clock = _Clock()

    class DeferThenIngest:
        def __init__(self):
            self.calls: list[list[str]] = []

        def run_batch(self, files):
            self.calls.append([f.file_id for f in files])
            if len(self.calls) == 1:
                return {f.file_id: DEFERRED_PREFIX + TRANS_REASON for f in files}
            return {f.file_id: None for f in files}

    runner = DeferThenIngest()
    queue = queue_mod.IncrementalQueue(tmp_path / "state", clock=clock, runner=runner)
    trans = make_pdf(tmp_path / "t.pdf", cjk=300, tag="T")
    row = queue.enqueue("kb_papers_a", trans, name="trans.pdf")
    clock.offset += 3600
    queue.tick()
    got = queue.status(row.file_id)
    assert got.state == "queued"
    assert got.attempts == 0  # the deferral spent no attempt
    assert got.error is None
    clock.offset += 3600
    queue.tick()
    assert len(runner.calls) == 2  # the next batch decides again
    assert queue.status(row.file_id).state == "ingested"


def test_replacement_tags_follow_the_replacing_content(tmp_path):
    base = tmp_path / "ws"
    make_kb(base, "kb_papers_a", [("trans_old.pdf", make_pdf(tmp_path / "old.pdf", cjk=300, tag="OLD"),
                                  ["trans_old.pdf"])])
    new_trans = make_pdf(tmp_path / "nt.pdf", cjk=300, tag="NT")
    assert _summ(_one(up(base, "kb_papers_a", "new_trans.pdf", new_trans, replaces="trans_old.pdf"))) == (
        "keep", None, ("译本",))
    new_orig = make_pdf(tmp_path / "no.pdf", tag="NO")
    assert _summ(_one(up(base, "kb_papers_a", "new_orig.pdf", new_orig, replaces="trans_old.pdf"))) == (
        "keep", None, ())
