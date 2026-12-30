# MIT-licensed project file (not derived from DeepTutor sources).
"""Recognition of a sent scan fails: what the student sees, and what a retry does."""

from __future__ import annotations

from contextlib import closing
import hashlib
import json
import sqlite3

import pytest

from deeptutor.services.ocr import get_ocr_service
from deeptutor.services.ocr.interface import OcrError, OcrFailure, OcrTask
from deeptutor.services.rag import refresh_attachment_parse, submit_attachment_parse
from deeptutor.services.rag.attachment_store import get_attachment_store
from tests._support.conversation_files import events, pdf_of, replaced, scan

pytestmark = pytest.mark.asyncio

PARSING_FAILED = {
    "code": "dependency_unavailable",
    "message": "Attachment parsing failed. Please retry.",
    "retryable": True,
}


def products(chat, request_id: str = "") -> dict[str, bytes]:
    prefix = (
        f"parsed-{hashlib.sha256(request_id.encode()).hexdigest()}" if request_id else "parsed-"
    )
    folder = get_attachment_store().root / "doc"
    return {path.name.removeprefix(prefix): path.read_bytes() for path in folder.glob(f"{prefix}*")}


async def send_in_vain(chat, filename: str, data: bytes, mime_type: str = "") -> dict:
    """An attempt that recognition never got, because its disk could not be used."""
    with replaced(chat.ocr_folder(), b"no folder"):
        failed = await chat.send_file(filename, data, mime_type)
    assert (failed["state"], failed["failure"]) == ("failed", PARSING_FAILED)
    return failed


class OutagesDuringLookups:
    """Stands in for the recognition port, which may report these outages.

    The service on this machine reports only those of its disk, tested below.
    """

    def __init__(self, *outages: Exception) -> None:
        self.outages = list(outages)

    async def get(self, request_id: str, *, billing_context: str) -> OcrTask:
        if self.outages:
            raise self.outages.pop(0)
        return await get_ocr_service().get(request_id, billing_context=billing_context)


async def test_outages_during_lookups_do_not_end_the_attempt(start):
    chat = await start("transient")
    before = await chat.send_file("scan.pdf", scan(1))
    assert (before["state"], before["failure"]) == ("pending", None)
    await chat.recognized()
    outages = [
        TimeoutError("temporary timeout"),
        ConnectionError("temporary connection failure"),
        OcrError(OcrFailure("dependency_unavailable", "temporary server failure", True), "r1"),
        OcrError(OcrFailure("timeout", "temporary server failure", True), "r1"),
    ]
    ocr = OutagesDuringLookups(*outages)
    for number, outage in enumerate(outages, start=1):
        assert await refresh_attachment_parse("transient", "doc", ocr=ocr) == before, outage
        assert len(ocr.outages) == len(outages) - number
    after = await refresh_attachment_parse("transient", "doc", ocr=ocr)
    assert (after["state"], after["request_id"]) == ("parsed", before["request_id"])
    _records, [text] = await chat.ask()
    assert "synthetic resonance page 0" in text


async def test_an_unusable_disk_does_not_end_the_attempt(start):
    chat = await start("transient")
    before = await chat.send_file("scan.pdf", scan(1))
    await chat.recognized()
    folder = chat.ocr_folder()
    for broken in (replaced(folder / "tasks.sqlite"), replaced(folder, b"no folder")):
        with broken:
            during = await chat.status()
            assert (during["state"], during["failure"]) == ("pending", None)
            assert chat.record() == before
    assert (await chat.ended())["request_id"] == before["request_id"]


@pytest.mark.parametrize("service", ["still working", "without an answer"])
async def test_waiting_for_recognition_ends_after_the_total_limit(
    start, recognition, clock, monkeypatch, service
):
    monkeypatch.setenv("DEEPTUTOR_ATTACHMENT_PARSE_MAX_WAIT_S", "10")
    if service == "still working":
        recognition.hold()
    else:
        recognition.answer(refusal=(404, "lost"))
    chat = await start("expired")
    sent = await chat.send_file("scan.pdf", scan(1))
    await recognition.received(1)
    if service == "without an answer":
        await chat.recognized()
    clock.forward(300)
    status = await chat.status()
    assert (status["request_id"], status["state"]) == (sent["request_id"], "failed")
    assert status["failure"] == {
        "code": "timeout",
        "message": "Attachment parsing exceeded its total wait limit. Please retry.",
        "retryable": True,
    }
    # The file was not sent again, and a result that comes later changes nothing.
    assert recognition.posts == 1
    recognition.release()
    await chat.recognized()
    assert await chat.status() == status


@pytest.mark.parametrize("cause", ["not configured", "disk"])
async def test_a_scan_that_cannot_be_submitted_fails_and_the_turn_goes_on(
    start, recognition, monkeypatch, cause
):
    chat = await start("submit-error")
    if cause == "disk":
        with replaced(chat.ocr_folder(), b"no folder"):
            await chat.send_file("scan.pdf", scan(1), file_id="bad")
        # The system's message names a path on the server.
        failure = PARSING_FAILED
    else:
        monkeypatch.delenv("GRADUS_OCR_URL")
        await chat.send_file("scan.pdf", scan(1), file_id="bad")
        failure = PARSING_FAILED | {"message": "OCR service is not configured."}
    status = await chat.ended("bad")
    assert (status["state"], status["failure"]) == ("failed", failure)
    await chat.send_file("good.txt", b"Usable native text", file_id="good")
    records, texts = await chat.ask(
        {"id": "bad", "filename": "scan.pdf"}, {"id": "good", "filename": "good.txt"}
    )
    assert [record["parse_state"] for record in records] == ["failed", "parsed"]
    assert records[0]["extraction_error"] == failure["message"]
    assert texts == ["[File: good.txt]\n[Attachment ID: good]\nUsable native text"]
    assert recognition.posts == 0


@pytest.mark.parametrize("loss", ["gone", "damaged"])
async def test_a_lost_attempt_fails_once_and_the_turn_goes_on(start, loss):
    chat = await start("missing")
    await chat.send_file("scan.pdf", scan(1))
    await chat.recognized()
    jobs = chat.ocr_folder() / "tasks.sqlite"
    if loss == "gone":
        jobs.rename(jobs.with_name("lost"))
    else:
        jobs.rename(jobs.with_name("lost"))
        jobs.write_bytes(b"secret diagnostics, not a database" * 100)
    [record], texts = await chat.ask({"id": "doc", "filename": "scan.pdf"})
    status = await chat.status()
    not_found = {"code": "not_found", "message": "OCR task not found.", "retryable": True}
    assert status["failure"] == (not_found if loss == "gone" else PARSING_FAILED)
    assert record["parse_state"] == status["state"] == "failed"
    assert (record["extraction_error"], texts) == (status["failure"]["message"], [])
    # Nobody asks for a failed attempt again, even if its result comes back.
    jobs.with_name("lost").replace(jobs)
    assert await chat.status() == status


async def test_a_retry_streams_its_progress_and_is_paid_once(start, recognition, ocr_budget):
    ocr_budget(0)
    chat = await start("session-a")
    await chat.send_file("notes.pdf", scan(3))
    first = await chat.ended()
    assert (first["state"], first["failure"]["code"]) == ("failed", "quota_exceeded")
    assert first["failure"]["retryable"] and recognition.posts == 0

    ocr_budget(0.5)
    progress = events(await chat.retry(first["request_id"]))
    assert progress[0]["metadata"]["phase"] == "pending"
    assert progress[-1]["metadata"]["phase"] == "parsed"
    for event in progress:
        assert (event["protocol_version"], event["turn_id"]) == ("8.0", chat.turn_id)
        assert event["metadata"]["request_id"] == "retry-1"
    status = await chat.status()
    assert (status["request_id"], status["state"], status["page_count"]) == ("retry-1", "parsed", 3)

    # The same retry again only shows the result.
    again = events(await chat.retry(first["request_id"]))
    assert [event["metadata"]["phase"] for event in again] == ["parsed"]
    assert recognition.posts == 1
    refused = await chat.retry("retry-1", "retry-2")
    assert (refused.status_code, refused.json()["detail"]) == (
        409,
        "Only failed attempts can be retried",
    )


async def test_a_retry_needs_a_turn_of_the_same_conversation(start, recognition):
    chat, other = await start("session-a"), await start("session-b")
    failed = await send_in_vain(chat, "notes.pdf", scan(1))
    chat.turn_id = other.turn_id
    response = await chat.retry(failed["request_id"])
    assert (response.status_code, response.json()["detail"]) == (404, "Attachment not found")
    assert recognition.posts == 0 and chat.record() == failed


@pytest.mark.parametrize("saved", ["application/x-custom-pdf", None])
async def test_a_retry_sends_the_stored_type_of_the_file(start, saved):
    chat = await start("retry-mime")
    expected = saved or "application/pdf"
    first = await send_in_vain(chat, "scan.pdf", scan(1), saved or "")
    assert first["mime_type"] == expected
    if saved is None:
        # Files sent before the type was stored.
        chat.stored(
            "UPDATE attachment_jobs SET snapshot=json_remove(snapshot, '$.mime_type') "
            "WHERE session_id=?",
            chat.id,
        )
    last = events(await chat.retry(first["request_id"]))[-1]["metadata"]
    # Recognition itself refuses the unknown type; guessing one would hide that.
    assert last["phase"] == ("failed" if saved else "parsed")
    assert (last["failure"] or {}).get("code") == ("unsupported_format" if saved else None)
    with closing(sqlite3.connect(chat.ocr_folder() / "tasks.sqlite")) as db:
        types = [
            json.loads(row[0])["media_type"] for row in db.execute("SELECT request FROM tasks")
        ]
    assert types == [expected]


async def test_a_retry_adds_the_unread_pages_and_replaces_the_files_of_the_first_attempt(
    start, recognition
):
    recognition.answer({0: "FIRST_ATTEMPT_PAGE_1"})
    recognition.answer({0: "SECOND_ATTEMPT_PAGE_2"})
    chat = await start("session-a")
    await chat.send_file("notes.pdf", scan(2))
    first = await chat.ended()
    assert (first["state"], first["failure"]["retryable"]) == ("parsed", True)
    assert first["unread_pages"] == [1]
    _records, [text] = await chat.ask({"id": "doc", "filename": "notes.pdf"})
    assert "[第 2 页没有识别出文字" in text and "FIRST_ATTEMPT_PAGE_1" in text

    assert events(await chat.retry(first["request_id"]))[-1]["metadata"]["phase"] == "parsed"
    assert [job.pages for job in recognition.jobs] == [2, 1]
    status = await chat.status()
    assert (status["request_id"], status["state"]) == ("retry-1", "parsed")
    assert (status["failure"], status["unread_pages"]) == (None, [])
    [record], [text] = await chat.ask({"id": "doc", "filename": "notes.pdf"})
    assert record["parse_request_id"] == "retry-1"
    assert text.index("FIRST_ATTEMPT_PAGE_1") < text.index("SECOND_ATTEMPT_PAGE_2")
    assert "没有识别出文字" not in text

    kept = products(chat, "retry-1")
    assert b"FIRST_ATTEMPT_PAGE_1" in kept["-p0.md"] and b"SECOND_ATTEMPT_PAGE_2" in kept["-p1.md"]
    pictures = [name for name in kept if name.endswith(".png")]
    assert pictures and all(kept[name].startswith(b"\x89PNG") for name in pictures)
    assert products(chat, first["request_id"]) == {}
    assert len(products(chat)) == len(kept)


class AnswerForAnotherAttempt:
    """Stands in for the recognition port and confirms another attempt than the one submitted.

    The real service cannot do this; the attachment's record must not depend on that.
    """

    def __init__(self, request_id: str) -> None:
        self._request_id, self.retry_of = request_id, None

    async def submit(self, request, *, retry_of=None) -> OcrTask:
        self.retry_of = retry_of
        real = await get_ocr_service().submit(request, retry_of=retry_of)
        return OcrTask(self._request_id, "parsing", None, None, real.billing, None)


async def submit(chat, ocr, request_id: str, retry_of: str | None = None) -> dict:
    return await submit_attachment_parse(
        chat.id,
        "doc",
        filename="notes.pdf",
        content=chat.original("notes.pdf"),
        media_type="application/pdf",
        request_id=request_id,
        retry_of=retry_of,
        ocr=ocr,
    )


async def test_an_answer_for_another_request_cannot_replace_the_uploaded_attempt(start):
    chat = await start("session-a")
    failed = await send_in_vain(chat, "notes.pdf", scan(1))
    ocr = AnswerForAnotherAttempt("another-request")
    status = await submit(chat, ocr, "requested-attempt", failed["request_id"])
    assert (status["request_id"], status["state"]) == ("requested-attempt", "pending")
    assert chat.record() == status


async def test_an_answer_cannot_record_a_retry_under_the_earlier_request(start, recognition):
    recognition.answer({0: "FIRST_ATTEMPT_PAGE_1"})
    chat = await start("session-a")
    await chat.send_file("notes.pdf", scan(2))
    first = await chat.ended()
    assert (first["state"], first["unread_pages"]) == ("parsed", [1])
    ocr = AnswerForAnotherAttempt(first["request_id"])
    status = await submit(chat, ocr, "retry-1", first["request_id"])
    assert ocr.retry_of == first["request_id"]
    assert status["request_id"] == first["request_id"]
    assert chat.record() == status
    assert (status["retry"]["request_id"], status["retry"]["state"]) == ("retry-1", "pending")
