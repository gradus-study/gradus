"""Upload decision tests: decide before OCR, deferral, replacement tags and notes.

Offline: synthetic PDFs with invented text, mock engine, no network, no LLM.
"""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

import hashlib
import json
import logging
from pathlib import Path
import shutil
import time
from types import SimpleNamespace

import pytest

from deeptutor.knowledge.document_registry import document_id_for_path
from deeptutor.services.ocr_incremental import engines as eng
from deeptutor.services.ocr_incremental import ingest
from deeptutor.services.ocr_incremental import queue as queue_mod
from deeptutor.services.ocr_incremental import runner as runner_mod
from deeptutor.services.ocr_incremental.review import ReviewStore
from deeptutor.services.ocr_incremental.translations import (
    COMPARE_DUPLICATE_REASON,
    DEFERRED_PREFIX,
    EXCLUDED_PREFIX,
    TRANSLATION_REASON,
    Upload,
    decide_batch,
    existing_documents,
)
from tests._support.document_metadata import write_document_metadata

LEAD = "SYNTH PAPER ALPHA GENERAL STUDY OF SYNTHETIC SIGNALS AND NOISE FIELDS IN MODEL SYSTEMS"
OTHER_LEAD = (
    "SYNTH PAPER BETA ENTIRELY DIFFERENT TOPIC WITH OTHER WORDS AND MORE TEXT TO FILL THE LINE"
)
CJK = "合成文字段落测试样本"


def _rotated(line: str, line_no: int) -> str:
    """Rotate each synthetic CJK line so no two adjacent lines are identical.

    PDFium (pdf_backend) drops an identical text run drawn right next to another one, as it
    does for fake-bold overprints; real pages do not repeat a whole line 12 pt apart.
    The character count is unchanged.
    """
    shift = line_no % 10
    return line[shift:] + line[:shift]


def make_pdf(path: Path, *, lead: str = LEAD, cjk: int = 0, tag: str = "") -> Path:
    from tests._support.pdf_fixtures import PDFBuilder

    doc = PDFBuilder()
    for index in range(3):
        page = doc.add_page()
        page.text((72, 782), lead, fontsize=9)
        page.text((72, 762), f"SYNTH body page {index + 1} {tag}", fontsize=9)
        if index == 0 and cjk:
            body = (CJK * (cjk // len(CJK) + 1))[:cjk]
            for line_no, start in enumerate(range(0, len(body), 30)):
                page.text(
                    (72, 742 - 12 * line_no),
                    _rotated(body[start : start + 30], line_no),
                    fontname="STSong-Light",
                    fontsize=9,
                )
    doc.write(path)
    return path


def sha_of(path: Path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def set_purpose(base: Path, kb_id: str, purpose: str | None) -> None:
    """Register ``kb_id`` in ``<base>/kb_config.json``; ``None`` leaves the field out."""
    path = Path(base) / "kb_config.json"
    config = (
        json.loads(path.read_text(encoding="utf-8")) if path.exists() else {"knowledge_bases": {}}
    )
    config["knowledge_bases"][kb_id] = {} if purpose is None else {"purpose": purpose}
    path.write_text(json.dumps(config), encoding="utf-8")


def make_kb(base: Path, kb_id: str, docs=()) -> Path:
    kb = Path(base) / kb_id
    (kb / "raw").mkdir(parents=True, exist_ok=True)
    set_purpose(base, kb_id, "literature" if kb_id.startswith("kb_papers_") else "textbook")
    hashes, meta = {}, {}
    for raw_name, src, tags in docs:
        dst = kb / "raw" / raw_name
        shutil.copy2(src, dst)
        hashes[raw_name] = sha_of(dst)
        meta[raw_name] = {
            "tags": list(tags),
            "source_kind": "upload",
            "discipline": "",
            "upload_refs": [{"kb": "KB-000", "file_id": f"fid-{raw_name}", "filename": raw_name}],
        }
    (kb / "metadata.json").write_text(
        json.dumps({"file_hashes": hashes, "library_search_label": f"synthetic-{kb_id}"}),
        encoding="utf-8",
    )
    write_document_metadata(kb, meta)
    return kb


def test_unregistered_documents_do_not_use_path_keyed_metadata(tmp_path: Path) -> None:
    source = make_pdf(tmp_path / "source.pdf")
    kb = make_kb(tmp_path / "kbs", "kb_papers_demo", [("source.pdf", source, [])])
    metadata_path = kb / "metadata.json"
    metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
    metadata.pop("library_search_documents")
    metadata_path.write_text(json.dumps(metadata), encoding="utf-8")
    (kb / "doc_meta.json").write_text(
        json.dumps({"source.pdf": {"tags": ["译本"]}}), encoding="utf-8"
    )

    assert existing_documents(kb) == []


class FakeEngine:
    def __init__(self, name: str = "ovisocr3"):
        self.name = name
        self.calls: list[Path] = []

    def run(self, pdf_path, page_map, out_dir):
        self.calls.append(Path(pdf_path))
        pages, archive = {}, {}
        for book in page_map:
            rel = f"raw/vendor/p{book:04d}.{self.name}.json"
            payload = {"engine": self.name, "meta": {}, "response": {"page": book}}
            record = {
                "page_index": book,
                "source": "ocr",
                "engine": self.name,
                "vendor_raw": rel,
                "elements": [
                    {"category": "text", "content": f"SYNTH {book}", "bbox": [0, 0, 500, 500]}
                ],
            }
            pages[book] = eng.PageOutcome(
                book_page=book,
                engine=self.name,
                status="ok",
                record=record,
                vendor_payload=payload,
                audit={},
                notice=None,
            )
            archive[rel] = payload
        return eng.EngineResult(
            engine=self.name,
            status="ok",
            pages=pages,
            failed_pages=[],
            notice=None,
            error=None,
            archive=archive,
        )


def file_(file_id, kb, path, name, **extra):
    return SimpleNamespace(
        file_id=file_id,
        kb_name=kb,
        sha256=sha_of(path),
        name=name,
        staged_path=str(path),
        upload_refs=[],
        **extra,
    )


def make_runner(tmp_path, base, *, added=None, fail_names=(), review=None):
    added = added if added is not None else []
    jobs = []

    def add_documents(job):
        if job.raw_name in fail_names:
            raise RuntimeError("synthetic ingest failure")
        added.append(job.raw_name)

    steps = ingest.StepSet(
        import_cache=lambda job: None,
        assemble=lambda job: None,
        add_documents=add_documents,
        write_doc_meta=lambda job: jobs.append(job),
        write_manifest=lambda job: None,
    )
    engine = FakeEngine()
    runner = runner_mod.IncrementalBatchRunner(
        [engine, eng.ManualEngine()],
        kb_base=base,
        work_root=tmp_path / "work",
        steps=steps,
        review=review,
    )
    return runner, engine, added, jobs


def test_happy_path_ingests_kept_files_and_logs_no_error(tmp_path, caplog):
    base = tmp_path / "kbs"
    make_kb(base, "kb_papers_a", [("orig.pdf", make_pdf(tmp_path / "o.pdf", tag="O"), [])])
    fresh = make_pdf(tmp_path / "n.pdf", lead=OTHER_LEAD, tag="N")
    runner, engine, added, jobs = make_runner(tmp_path, base)
    with caplog.at_level(logging.WARNING):
        out = runner.run_batch([file_("f1", "kb_papers_a", fresh, "new.pdf")])
    assert out == {"f1": None}
    assert added == ["new.pdf"] and len(engine.calls) == 1
    assert [r for r in caplog.records if r.levelno >= logging.WARNING] == []
    assert jobs[0].tags == []


def test_excluded_against_a_kb_document_never_reaches_an_engine(tmp_path):
    base = tmp_path / "kbs"
    make_kb(base, "kb_papers_a", [("orig.pdf", make_pdf(tmp_path / "o.pdf", tag="O"), [])])
    trans = make_pdf(tmp_path / "t.pdf", cjk=300, tag="T")
    runner, engine, added, _jobs = make_runner(tmp_path, base)
    out = runner.run_batch([file_("f1", "kb_papers_a", trans, "trans.pdf")])
    assert out == {"f1": EXCLUDED_PREFIX + TRANSLATION_REASON}
    assert engine.calls == [] and added == []
    assert runner.cached_document(sha_of(trans)) is None  # decided before OCR: nothing cached
    assert not (base / "kb_papers_a" / "raw" / "trans.pdf").exists()


def test_same_raw_name_collision_does_not_remove_the_original(tmp_path):
    """The KB has original paper.pdf; the batch has an unrelated paper.pdf and trans.pdf."""
    base = tmp_path / "kbs"
    make_kb(base, "kb_papers_a", [("paper.pdf", make_pdf(tmp_path / "o.pdf", tag="O"), [])])
    other = make_pdf(tmp_path / "x.pdf", lead=OTHER_LEAD, tag="X")
    trans = make_pdf(tmp_path / "t.pdf", cjk=300, tag="T")
    uploads = [
        Upload("fx", base, "kb_papers_a", "paper.pdf", sha_of(other), other, ("paper.pdf",), None),
        Upload("ft", base, "kb_papers_a", "trans.pdf", sha_of(trans), trans, ("trans.pdf",), None),
    ]
    got = decide_batch(uploads)
    assert got["ft"].action == "excluded" and got["ft"].reason == TRANSLATION_REASON
    assert got["fx"].action == "keep"


def test_deferred_translation_is_excluded_once_the_original_is_ingested(tmp_path):
    base = tmp_path / "kbs"
    make_kb(base, "kb_papers_a")
    orig = make_pdf(tmp_path / "o.pdf", tag="O")
    trans = make_pdf(tmp_path / "t.pdf", cjk=300, tag="T")
    cmp_pdf = make_pdf(tmp_path / "c.pdf", tag="C")
    runner, engine, added, _jobs = make_runner(tmp_path, base)
    out = runner.run_batch(
        [
            file_("fo", "kb_papers_a", orig, "orig.pdf"),
            file_("ft", "kb_papers_a", trans, "trans.pdf"),
            file_("fc", "kb_papers_a", cmp_pdf, "orig_z.compare.pdf"),
        ]
    )
    # "orig_z.compare.pdf" sorts after "orig.pdf", so the plain original is the translation's original
    assert out == {
        "fo": None,
        "ft": EXCLUDED_PREFIX + TRANSLATION_REASON,
        "fc": EXCLUDED_PREFIX + COMPARE_DUPLICATE_REASON,
    }
    assert added == ["orig.pdf"]
    assert [p.name for p in engine.calls] == [engine.calls[0].name] and len(
        engine.calls
    ) == 1  # only the original


def test_deferred_translation_is_requeued_when_the_original_fails(tmp_path):
    base = tmp_path / "kbs"
    make_kb(base, "kb_papers_a")
    orig = make_pdf(tmp_path / "o.pdf", tag="O")
    trans = make_pdf(tmp_path / "t.pdf", cjk=300, tag="T")
    runner, _engine, added, _jobs = make_runner(tmp_path, base, fail_names=("orig.pdf",))
    out = runner.run_batch(
        [
            file_("fo", "kb_papers_a", orig, "orig.pdf"),
            file_("ft", "kb_papers_a", trans, "trans.pdf"),
        ]
    )
    assert out["fo"].startswith("ingest failed")
    assert out["ft"].startswith(DEFERRED_PREFIX)
    assert added == []


class _Clock:
    def __init__(self):
        self.offset = 0.0

    def now(self) -> float:
        return 1_700_000_000 + self.offset


class _DeferringRunner:
    def __init__(self):
        self.calls = 0

    def run_batch(self, files):
        self.calls += 1
        return {f.file_id: DEFERRED_PREFIX + "original not ingested" for f in files}


def test_queue_requeues_a_deferred_upload_without_spending_an_attempt(tmp_path):
    clock = _Clock()
    runner = _DeferringRunner()
    queue = queue_mod.IncrementalQueue(tmp_path / "state", clock=clock, runner=runner)
    trans = make_pdf(tmp_path / "t.pdf", cjk=300, tag="T")
    row = queue.enqueue("kb_papers_a", trans, name="trans.pdf")
    clock.offset += 3600
    queue.tick()
    got = queue.status(row.file_id)
    assert got.state == "queued" and got.attempts == 0 and got.error is None
    clock.offset += 3600
    queue.tick()
    assert runner.calls == 2


def _meta_job(kb_base: Path, tmp_path: Path, *, tag: bool | None):
    return ingest.IngestJob(
        kb_id="kb_papers_a",
        kb_base=kb_base,
        raw_name="new.pdf",
        sha256="a" * 64,
        source_pdf=tmp_path / "unused.pdf",
        ocr_pages_path=tmp_path / "unused.json",
        tags=[],
        discipline="",
        source_kind="upload",
        upload_refs=[],
        replaces="old.pdf",
        translation_tag=tag,
        owner="test-admin",
    )


@pytest.mark.parametrize(
    ("old_tags", "decided", "expected"),
    [
        (["译本", "kept"], False, ["kept"]),
        (["kept"], True, ["kept", "译本"]),
        (["kept"], None, ["kept"]),
    ],
)
def test_replacement_tags_follow_the_upload_decision(tmp_path, old_tags, decided, expected):
    base = tmp_path / "kbs"
    pdf = make_pdf(tmp_path / "p.pdf")
    kb = make_kb(base, "kb_papers_a", [("old.pdf", pdf, old_tags)])
    shutil.copy2(pdf, kb / "raw" / "new.pdf")
    from deeptutor.knowledge.document_registry import register_library_document

    register_library_document(kb / "metadata.json", "new.pdf")
    ingest.write_doc_meta(_meta_job(base, tmp_path, tag=decided))
    meta = json.loads((kb / "doc_meta.json").read_text(encoding="utf-8"))
    new_id = document_id_for_path(kb / "metadata.json", "new.pdf")
    old_id = document_id_for_path(kb / "metadata.json", "old.pdf")
    assert meta[new_id]["tags"] == expected and old_id not in meta


@pytest.mark.parametrize(
    ("purpose", "decided"), [("literature", False), ("textbook", None), (None, None)]
)
def test_only_a_literature_library_decides_the_translation_tag(tmp_path, purpose, decided):
    base = tmp_path / "kbs"
    make_kb(base, "library")
    set_purpose(base, "library", purpose)
    runner, _engine, _added, jobs = make_runner(tmp_path, base)
    assert runner.run_batch([file_("f1", "library", make_pdf(tmp_path / "n.pdf"), "new.pdf")]) == {
        "f1": None
    }
    assert jobs[0].translation_tag is decided


def test_excluded_replacement_leaves_the_old_document_and_a_review_note(tmp_path):
    base = tmp_path / "kbs"
    clock = _Clock()
    review = ReviewStore(tmp_path / "review.json", clock=clock)
    make_kb(
        base,
        "kb_papers_a",
        [
            ("orig.pdf", make_pdf(tmp_path / "o.pdf", tag="O"), []),
            ("gappy.pdf", make_pdf(tmp_path / "g.pdf", lead=OTHER_LEAD, tag="G"), []),
        ],
    )
    review.add_gaps("kb_papers_a", "old-id", "b" * 64, "gappy.pdf", str(tmp_path / "g.pdf"), [1])
    review.act("kb_papers_a", "old-id", 1, "replace")
    trans = make_pdf(tmp_path / "t.pdf", cjk=300, tag="T")
    runner, engine, added, _jobs = make_runner(tmp_path, base, review=review)
    out = runner.run_batch(
        [
            file_(
                "new-id",
                "kb_papers_a",
                trans,
                "trans.pdf",
                replaces="old-id",
                replaces_name="gappy.pdf",
            ),
        ]
    )
    assert out == {"new-id": EXCLUDED_PREFIX + TRANSLATION_REASON}
    assert engine.calls == [] and added == []
    entry = review.entry("kb_papers_a", "old-id")
    assert entry["replacement_error"] == TRANSLATION_REASON
    assert entry["pages"]["1"]["state"] == "awaiting_replacement"


def test_existing_documents_ignores_an_invalid_recorded_sha(tmp_path):
    # kb_content_hashes: an invalid record falls through to the next source (here
    # the streamed sha of the raw file); the bad value itself is never used.
    import hashlib

    base = tmp_path / "kbs"
    kb = make_kb(
        base,
        "kb_papers_a",
        [
            ("a.pdf", make_pdf(tmp_path / "a.pdf"), []),
            ("b.pdf", make_pdf(tmp_path / "b.pdf", tag="B"), []),
        ],
    )
    meta = json.loads((kb / "metadata.json").read_text(encoding="utf-8"))
    meta["file_hashes"]["b.pdf"] = "not-a-sha"
    (kb / "metadata.json").write_text(json.dumps(meta), encoding="utf-8")
    docs = {d["raw_name"]: d["sha256"] for d in existing_documents(kb)}
    assert docs["b.pdf"] == hashlib.sha256((kb / "raw" / "b.pdf").read_bytes()).hexdigest()
    assert sorted(docs) == ["a.pdf", "b.pdf"]
