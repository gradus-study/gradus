"""Records written before the ``owui_refs`` -> ``upload_refs`` rename still read; every write uses the new key."""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

import json
from pathlib import Path

from deeptutor.services.ocr_incremental import dedupe, ingest
from deeptutor.services.ocr_incremental.queue import IncrementalQueue
from deeptutor.services.rag.book_meta_publish import match_documents

REF1 = {"kb": "kb1", "file_id": "x1", "filename": "a.pdf"}
REF2 = {"kb": "kb2", "file_id": "x2", "filename": "copy.pdf"}


class _Clock:
    def now(self) -> float:
        return 0.0


class _Runner:
    def run_batch(self, files):
        return {f.file_id: None for f in files}


def _pdf(path: Path) -> Path:
    path.write_bytes(b"%PDF-1.4\n%synthetic\n")
    return path


def test_queue_reads_rows_saved_with_the_legacy_key_and_rewrites_them_with_the_new_one(tmp_path):
    state = tmp_path / "state"
    queue = IncrementalQueue(state, clock=_Clock(), runner=_Runner())
    row = queue.enqueue("kb1", _pdf(tmp_path / "a.pdf"), upload_ref=REF1)
    path = state / "queue.json"
    data = json.loads(path.read_text())
    assert data["files"][0]["upload_refs"] == [REF1] and "owui_refs" not in data["files"][0]
    # age the file on disk: the old spelling
    data["files"][0]["owui_refs"] = data["files"][0].pop("upload_refs")
    path.write_text(json.dumps(data))

    reopened = IncrementalQueue(state, clock=_Clock(), runner=_Runner())
    assert reopened.status(row.file_id).upload_refs == [REF1]
    # a duplicate upload appends to the legacy list and saves under the new key only
    reopened.enqueue("kb1", tmp_path / "a.pdf", upload_ref=REF2)
    saved = json.loads(path.read_text())["files"][0]
    assert [r["file_id"] for r in saved["upload_refs"]] == ["x1", "x2"] and "owui_refs" not in saved


def test_write_doc_meta_merges_legacy_refs_and_writes_only_the_new_key(tmp_path):
    base = tmp_path / "kbs"
    raw = base / "kb1" / "raw"
    raw.mkdir(parents=True)
    (raw / "a.pdf").write_bytes(b"%PDF-1.4")
    (base / "kb1" / "doc_meta.json").write_text(json.dumps({"a.pdf": {"tags": ["t"], "owui_refs": [REF1]}}))
    job = ingest.IngestJob("kb1", base, "a.pdf", "1" * 64, raw / "a.pdf", tmp_path / "x.json", [], "", "upload", [REF2], owner="test-admin")
    ingest.write_doc_meta(job)
    entry = json.loads((base / "kb1" / "doc_meta.json").read_text())["a.pdf"]
    assert [r["file_id"] for r in entry["upload_refs"]] == ["x1", "x2"]
    assert "owui_refs" not in entry and entry["tags"] == ["t"]


def test_register_duplicate_on_a_legacy_document(tmp_path):
    docs = [{"raw_name": "a.pdf", "sha256": "s", "owui_refs": [REF1]}]
    assert dedupe.register_duplicate(docs, "s", REF2) is True
    assert dedupe.register_duplicate(docs, "s", REF2) is False  # same file_id: not added twice
    assert [r["file_id"] for r in docs[0]["upload_refs"]] == ["x1", "x2"] and "owui_refs" not in docs[0]


def test_book_meta_matching_by_file_id_works_on_both_spellings():
    merged = [{"kb": "kb1", "source_path": "p/x.pdf", "sha256": "s1"}]
    for key in ("owui_refs", "upload_refs"):
        plan = [{"kb": "kb1", "source_path": "p/x.pdf", "sha256": "s1", key: [{"file_id": "f1"}]}]
        meta = {"kb1": {"doc.pdf": {key: [{"file_id": "f1", "filename": "doc.pdf"}]}}}
        matches, unmatched = match_documents(merged, plan, meta)
        assert not unmatched and list(matches) == [("kb1", "doc.pdf")], key


def test_bib_pending_entry_with_the_legacy_key_rebuilds_its_job():
    from deeptutor.services.ocr_incremental import bib

    entry = {"raw_name": "a.pdf", "kb_base": "/w/kbs", "kb_id": "kb", "kb_key": "kb", "owui_refs": [REF1], "owner": "test-admin"}
    assert bib._job_from_entry(entry).upload_refs == [REF1]
    entry = {**entry, "upload_refs": [REF2]}  # both keys: merged
    assert [r["file_id"] for r in bib._job_from_entry(entry).upload_refs] == ["x2", "x1"]


def test_existing_documents_reads_filenames_from_legacy_doc_meta(tmp_path):
    import hashlib

    from deeptutor.services.ocr_incremental.translations import existing_documents

    kb = tmp_path / "kbs" / "kb1"
    (kb / "raw").mkdir(parents=True)
    pdf = _pdf(kb / "raw" / "a.pdf")
    sha = hashlib.sha256(pdf.read_bytes()).hexdigest()
    (kb / ".indexing-run.json").write_text(json.dumps({"documents": {"a.pdf": {"status": "completed", "source_hash": sha}}}))
    (kb / "metadata.json").write_text(json.dumps({"name": "kb1"}))
    (kb / "doc_meta.json").write_text(json.dumps({"a.pdf": {"tags": ["t"], "owui_refs": [REF1, REF2]}}))
    (doc,) = existing_documents(kb)
    assert doc["upload_refs"] == [{"filename": "a.pdf"}, {"filename": "copy.pdf"}] and "owui_refs" not in doc


def test_duplicate_refs_are_merged_into_a_legacy_doc_meta_entry(tmp_path):
    from types import SimpleNamespace

    from deeptutor.services.ocr_incremental.runner import IncrementalBatchRunner

    base = tmp_path / "kbs"
    kb = base / "kb1"
    kb.mkdir(parents=True)
    (kb / "doc_meta.json").write_text(json.dumps({"a.pdf": {"tags": ["t"], "owui_refs": [REF1]}}))
    IncrementalBatchRunner._merge_duplicate_refs(kb, base, "a.pdf", SimpleNamespace(upload_refs=[REF1, REF2]))
    entry = json.loads((kb / "doc_meta.json").read_text())["a.pdf"]
    assert entry["upload_refs"] == [REF1, REF2] and "owui_refs" not in entry and entry["tags"] == ["t"]


def test_a_v2_queue_file_is_refused_by_a_reader_that_only_knows_v1(tmp_path):
    state = tmp_path / "state"
    queue = IncrementalQueue(state, clock=_Clock(), runner=_Runner())
    queue.enqueue("kb1", _pdf(tmp_path / "a.pdf"), upload_ref=REF1)
    data = json.loads((state / "queue.json").read_text())
    assert data["version"] == 2
    data["version"] = 1  # a v1 file is still read
    (state / "queue.json").write_text(json.dumps(data))
    assert IncrementalQueue(state, clock=_Clock(), runner=_Runner()).list_files("kb1")[0].upload_refs == [REF1]
    data["version"] = 3
    (state / "queue.json").write_text(json.dumps(data))
    import pytest

    with pytest.raises(RuntimeError, match="unreadable"):
        IncrementalQueue(state, clock=_Clock(), runner=_Runner()).list_files()
