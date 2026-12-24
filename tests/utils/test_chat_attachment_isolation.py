"""A large chat PDF must never stall the server's event loop."""

from __future__ import annotations

import asyncio
import time

import pytest

from deeptutor.services.session import attachment_parsing
from deeptutor.utils import document_extractor as de
from tests.attachments import stored


def _pdf(pages: int) -> bytes:
    from tests._support.pdf_fixtures import PDFBuilder

    doc = PDFBuilder()
    for i in range(pages):
        doc.add_page().text((40, 782), f"page {i} text")
    return doc.to_bytes()


def _record(data: bytes, name: str = "book.pdf") -> dict:
    return {"id": "a", "filename": name, "path": stored(data)}


def test_pdf_over_page_limit_is_rejected_before_text_and_image_passes(monkeypatch) -> None:
    monkeypatch.setattr(
        de, "_extract_pdf", lambda *a, **k: pytest.fail("must not parse over-limit PDF")
    )
    texts, updated = de.extract_documents_from_records([_record(_pdf(5))], max_pdf_pages=3)
    assert "could not be read" in texts[0] and "page limit" in texts[0]
    assert updated[0]["too_large"] is True
    assert updated[0]["base64"] == ""
    assert "page limit" in updated[0]["extraction_error"]


def test_kb_text_extraction_has_no_page_cap() -> None:
    assert "page 0 text" in de.extract_text_from_bytes("b.pdf", _pdf(5))


def test_chat_cap_is_applied_by_the_isolated_call(monkeypatch) -> None:
    seen: dict = {}

    async def fake_run(path, *args, timeout, wait, kwargs=None):
        seen.update(path=path, timeout=timeout, wait=wait, kwargs=kwargs)
        return ([], list(args[0]))

    monkeypatch.setattr("deeptutor.runtime.isolated_worker.run_in_isolated_process", fake_run)
    asyncio.run(de.extract_chat_documents([_record(b"%PDF-x")]))
    assert seen["kwargs"]["max_pdf_pages"] == de.MAX_CHAT_PDF_PAGES == 150
    assert seen["timeout"] == seen["wait"] == de.CHAT_EXTRACTION_TIMEOUT_SECONDS
    assert seen["kwargs"]["retain_native_pdf_markdown"] is True

    # Callers that skip the configured parser must not retain the Markdown,
    # or it is persisted with the records.
    asyncio.run(de.extract_chat_documents([_record(b"%PDF-x")], retain_native_pdf_markdown=False))
    assert seen["kwargs"]["retain_native_pdf_markdown"] is False


@pytest.mark.wall_clock
@pytest.mark.asyncio
async def test_isolated_extraction_keeps_loop_responsive_and_returns_text() -> None:
    ticks: list[float] = []

    async def ticker() -> None:
        while True:
            ticks.append(time.perf_counter())
            await asyncio.sleep(0.01)

    task = asyncio.create_task(ticker())
    await asyncio.sleep(0.05)
    start = time.perf_counter()
    texts, updated = await de.extract_chat_documents([_record(_pdf(30))])
    end = time.perf_counter()
    task.cancel()
    assert "page 0 text" in texts[0]
    assert updated[0]["extracted_chars"] > 0
    inside = [t for t in ticks if start <= t <= end]
    # The child takes well over 100ms to start; the loop must keep ticking.
    assert len(inside) >= 3
    gaps = [b - a for a, b in zip(inside, inside[1:])]
    assert max(gaps, default=0) < 0.25


@pytest.mark.asyncio
async def test_over_page_cap_pdf_degrades_through_the_real_worker(monkeypatch) -> None:
    monkeypatch.setattr(de, "MAX_CHAT_PDF_PAGES", 3)
    texts, updated = await de.extract_chat_documents([_record(_pdf(5))])
    assert "page limit" in texts[0]
    assert updated[0]["too_large"] is True


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("exc", "expected"),
    [
        (TimeoutError("slow"), "0.5 seconds"),
        (None, "stopped before it finished"),  # IsolatedWorkerCrashed
        (OSError("spawn failed"), "could not be started"),
        (TypeError("cannot pickle"), "could not be started"),
    ],
)
async def test_worker_failure_degrades_per_document_and_parser_skips(
    monkeypatch, exc, expected
) -> None:
    from deeptutor.runtime.isolated_worker import IsolatedWorkerCrashed

    async def broken(*a, **k):
        raise exc or IsolatedWorkerCrashed("exited")

    monkeypatch.setattr("deeptutor.runtime.isolated_worker.run_in_isolated_process", broken)
    notes = {"id": "n", "filename": "photo.png", "base64": "AAAA"}
    texts, updated = await de.extract_chat_documents([_record(b"%PDF-x"), notes], timeout=0.5)
    assert "could not be read" in texts[0] and expected in texts[0]
    assert len(texts) == 1
    assert updated[0]["base64"] == "" and updated[0]["extracted_chars"] == 0
    assert updated[0]["too_large"] is True
    assert updated[1] == notes

    class _Store:
        def resolve_path(self, **_):
            return "/stored/book.pdf"

    class _Parser:
        def parse(self, *a, **k):
            pytest.fail("configured parser must skip a record that could not be read")

        def active_engine(self):
            return "mineru"

    monkeypatch.setattr("deeptutor.services.parsing.get_parse_service", lambda: _Parser())
    parsed, contexts = await attachment_parsing.parse_chat_pdf_attachments(
        updated, session_id="s", attachment_store=_Store(), document_texts=texts
    )
    assert parsed[0]["extraction_error"]
    assert "could not be read" in contexts[0]


@pytest.mark.asyncio
async def test_slot_wait_counts_toward_the_deadline(monkeypatch) -> None:
    from deeptutor.runtime import isolated_worker as iw

    held = [
        iw._WORKER_SLOTS.acquire(blocking=False) for _ in range(iw.MAX_CONCURRENT_ISOLATED_WORKERS)
    ]
    try:
        start = time.perf_counter()
        texts, updated = await de.extract_chat_documents([_record(_pdf(1))], timeout=0.3)
        assert time.perf_counter() - start < 3
        assert "many files are being read" in texts[0]
        assert updated[0]["too_large"] is True
    finally:
        for ok in held:
            if ok:
                iw._WORKER_SLOTS.release()


@pytest.mark.asyncio
async def test_real_timeout_kills_child() -> None:
    # 1 ms cannot even start a fresh interpreter: exercises the real spawn path.
    start = time.perf_counter()
    texts, updated = await de.extract_chat_documents([_record(_pdf(1))], timeout=0.001)
    assert time.perf_counter() - start < 25
    assert "could not be read" in texts[0]
    assert updated[0]["too_large"] is True
