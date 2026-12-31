"""Replacement temp paths never reach doc_meta, and PDF facts stay outside the lock."""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

from contextlib import contextmanager
import json
from pathlib import Path

from deeptutor.knowledge.document_registry import document_id_for_path, register_library_document
from deeptutor.services.ocr_incremental import ingest
from deeptutor.services.ocr_incremental import steps as steps_module
from deeptutor.services.rag.doc_meta_page_count import DocMetaPageCount

from .test_incremental_runner import make_pdf, sha
from .test_replacement_and_retries import job_for, kb


def _doc_meta(kb_base: Path, kb_id: str = "kb1") -> dict:
    return json.loads((kb_base / kb_id / "doc_meta.json").read_text(encoding="utf-8"))


def test_own_replacement_does_not_copy_the_replaced_bib(tmp_path) -> None:
    """A new entry already recording this file's digest must not inherit the old bib."""
    base = kb(tmp_path)
    src = base / "kb1" / "raw" / "B.docx"
    src.write_bytes(b"synthetic B bytes")
    digest = sha(src)
    _, old_id = register_library_document(base / "kb1" / "metadata.json", "A.docx")
    _, new_id = register_library_document(base / "kb1" / "metadata.json", "B.docx")
    (base / "kb1" / "doc_meta.json").write_text(
        json.dumps(
            {
                old_id: {
                    "bib": {
                        "status": "final",
                        "title": "Synthetic Old Title",
                        "page_count": 7,
                    }
                },
                new_id: {"sha256": digest},
            }
        ),
        encoding="utf-8",
    )

    ingest.write_doc_meta(job_for(base, src, "B.docx", replaces="A.docx"))

    entry = _doc_meta(base)[new_id]
    assert entry["sha256"] == digest
    for key in ("title", "status", "page_count"):
        assert key not in entry.get("bib", {})


@contextmanager
def _tracked_sequence(monkeypatch, events: list[str]):
    """Record ``facts``/``lock:enter``/``lock:exit`` in call order."""
    import deeptutor.services.rag.book_meta_publish as publish

    real_lock = publish.doc_meta_lock
    real_facts = DocMetaPageCount.pdf_facts.__func__

    @contextmanager
    def tracking_lock(root):
        events.append("lock:enter")
        try:
            with real_lock(root):
                yield
        finally:
            events.append("lock:exit")

    def tracking_facts(cls, path):
        events.append("facts")
        return real_facts(cls, path)

    monkeypatch.setattr(publish, "doc_meta_lock", tracking_lock)
    monkeypatch.setattr(DocMetaPageCount, "pdf_facts", classmethod(tracking_facts))
    yield


def test_same_name_replacement_leaves_no_doc_meta_entry_for_its_temp_path(
    tmp_path, monkeypatch
) -> None:
    """Indexing the ``raw/.ocr-replace/<id>/`` copy must not create a catalogue entry."""
    from deeptutor.knowledge import add_documents as add_module

    class _FakedIndexService:
        def __init__(self, *_args, **_kwargs) -> None:
            pass

        async def add_documents(self, *_args, **_kwargs) -> bool:
            return True

    async def _inline_to_thread(func, *args, **kwargs):
        return func(*args, **kwargs)

    monkeypatch.setattr(add_module, "RAGService", _FakedIndexService)
    # This sandbox cannot start the default executor's worker thread; production
    # keeps the off-loop hops, the test runs them inline (as other suites do).
    monkeypatch.setattr(add_module.asyncio, "to_thread", _inline_to_thread)

    class _RecordingOps(steps_module.KbOps):
        """Index through the production path; removal only touches this run's records."""

        def __init__(self, job, provider) -> None:
            super().__init__(job, provider)
            self._indexed: dict[str, str] = {}

        def hashes(self) -> dict[str, str]:
            return dict(self._indexed)

        def index(self, path: Path, *, allow_duplicates: bool) -> None:
            super().index(path, allow_duplicates=allow_duplicates)
            self._indexed[path.relative_to(self.job.kb_dir / "raw").as_posix()] = sha(path)

        def unindex(self, raw_rel: str) -> None:
            self._indexed.pop(raw_rel, None)

        def remove_assets(self, raw_rel: str) -> None:
            pass

        def remove_raw(self, raw_rel: str) -> None:
            (self.job.kb_dir / "raw" / raw_rel).unlink(missing_ok=True)
            self._indexed.pop(raw_rel, None)

    base = kb(tmp_path)
    old = make_pdf(base / "kb1" / "raw" / "a.pdf", 2, "old")
    (base / "kb1" / "metadata.json").write_text(
        json.dumps(
            {
                "library_search_label": "synthetic-kb1",
                "file_hashes": {"a.pdf": sha(old)},
            }
        ),
        encoding="utf-8",
    )
    new = make_pdf(tmp_path / "new.pdf", 5, "new")
    steps = steps_module.ProductionSteps(
        ops_factory=lambda job, provider: _RecordingOps(job, provider)
    )

    steps.add_documents(
        job_for(base, new, "a.pdf", replaces="a.pdf", replaces_sha256=sha(old), file_id="F")
    )

    meta = _doc_meta(base)
    hidden = [key for key in meta if any(part.startswith(".") for part in Path(key).parts)]
    assert hidden == []
    document_id = document_id_for_path(base / "kb1" / "metadata.json", "a.pdf")
    assert set(meta) == {document_id}
    assert meta[document_id]["bib"]["page_count"] == 5


def test_pdf_facts_are_measured_before_the_doc_meta_lock(tmp_path, monkeypatch) -> None:
    base = kb(tmp_path)
    pdf = make_pdf(base / "kb1" / "raw" / "a.pdf", 3, "new")
    events: list[str] = []

    with _tracked_sequence(monkeypatch, events):
        ingest.write_doc_meta(job_for(base, pdf, "a.pdf"))

    assert events == ["facts", "lock:enter", "lock:exit"]
    document_id = document_id_for_path(base / "kb1" / "metadata.json", "a.pdf")
    assert _doc_meta(base)[document_id]["bib"]["page_count"] == 3
