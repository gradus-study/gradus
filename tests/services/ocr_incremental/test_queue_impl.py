"""Implementation-side tests for the incremental OCR queue."""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

import json
import logging
from pathlib import Path

import pytest

from deeptutor.services.ocr_incremental.queue import IncrementalQueue
from tests._support.clock import SimClock


class _Runner:
    def run_batch(self, files):
        return {f.file_id: None for f in files}


def _pdf(path, tag):
    path.write_bytes(b"%PDF-1.4 SYNTH " + tag.encode())
    return path


def test_corrupt_queue_file_is_an_error_not_a_silent_reset(tmp_path):
    (tmp_path / "state").mkdir()
    (tmp_path / "state" / "queue.json").write_text("{not json", encoding="utf-8")
    with pytest.raises(RuntimeError):
        IncrementalQueue(tmp_path / "state", clock=SimClock(), runner=_Runner())


def test_next_due_at_tracks_the_open_window(tmp_path):
    clock = SimClock(10)
    q = IncrementalQueue(tmp_path / "state", clock=clock, runner=_Runner())
    assert q.next_due_at() is None
    q.enqueue("kb", _pdf(tmp_path / "a.pdf", "a"))
    assert q.next_due_at() == 70.0
    clock.set(70)
    q.tick()
    assert q.next_due_at() is None


def test_fulltext_index_reader_rejects_non_int_versions(tmp_path):
    from deeptutor.services.rag.pipelines.library_search import document_parsing as tm

    class Stub:
        logger = logging.getLogger("t")

    for version in (True, 1.0, "2"):
        entry = tmp_path / f"e{version!r}"
        entry.mkdir()
        doc = {"schema": "ocr_pages", "version": version, "engine": "ovisocr", "pages": []}
        (entry / "ocr_pages.json").write_text(json.dumps(doc), encoding="utf-8")
        with pytest.raises(tm.ParseCacheMiss):
            tm.LibraryDocumentParser._read_ocr_pages(
                Stub(), entry, None, "ovisocr", tmp_path / "x.pdf"
            )


class _FailingRunner:
    def run_batch(self, files):
        return {f.file_id: "engine failed" for f in files}


def test_discard_keeps_a_staged_copy_another_kb_still_needs(tmp_path):
    """The staged PDF is content-addressed and shared across KBs.

    Deleting one KB's failed row forces the usual age guard aside, but the
    copy must stay while the same sha is still queued/failed in another KB.
    """
    clock = SimClock(0)
    q = IncrementalQueue(tmp_path / "state", clock=clock, runner=_FailingRunner())
    source = _pdf(tmp_path / "same.pdf", "same")
    first = q.enqueue("kb-a", source)
    second = q.enqueue("kb-b", source)
    assert first.sha256 == second.sha256
    staged = Path(first.staged_path)

    clock.set(61)
    q.tick()
    assert q.status(first.file_id).state == "failed_or_manual"
    assert q.status(second.file_id).state == "failed_or_manual"

    q.discard(first.file_id)
    assert staged.is_file(), "the other KB's row still needs this staged copy"
    assert q.status(second.file_id).state == "failed_or_manual"

    q.discard(second.file_id)
    assert not staged.exists(), "no row needs the copy any more"
