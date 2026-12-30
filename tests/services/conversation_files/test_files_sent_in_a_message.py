# MIT-licensed project file (not derived from DeepTutor sources).
"""A student sends a file: what the page shows about it, and the text the tutor gets."""

from __future__ import annotations

from contextlib import AsyncExitStack, asynccontextmanager, nullcontext
import hashlib
import io
import sys
from unittest.mock import Mock, call

from docx import Document
from pptx import Presentation
import pytest

from deeptutor.runtime.isolated_worker import MAX_CONCURRENT_ISOLATED_WORKERS, worker_slot
from deeptutor.services import office_preview
from deeptutor.services.ocr import list_ocr_tasks
from deeptutor.services.rag import attachments, search_attachment_chunks
from deeptutor.services.rag.attachment_store import get_attachment_store
from deeptutor.services.session import get_session_store
from deeptutor.services.session.attachments import (
    attachment_is_image,
    resolve_attachment_original,
)
from deeptutor.utils.document_validator import DocumentValidator
from tests._support.conversation_files import SlowDisk, pdf_of, scan

pytestmark = pytest.mark.asyncio

TEXT = "Native resonance notes with enough readable text for this page."
#: The web client recognizes this sentence and shows it translated.
TOO_MANY_FILES = "Many files are being read right now. Please try again later."
OLD_POWERPOINT = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1 synthetic slides"
STILL_READING = (
    "附件仍在解析中（Attachment is still being parsed）；可先继续，下一轮再使用解析结果。"
)


def products(chat, file_id: str = "doc") -> dict[str, bytes]:
    folder = get_attachment_store().root / file_id
    return {
        path.name.removeprefix("parsed-"): path.read_bytes() for path in folder.glob("parsed-*")
    }


def slides(titles) -> bytes:
    document, out = Presentation(), io.BytesIO()
    for title in titles:
        document.slides.add_slide(document.slide_layouts[5]).shapes.title.text = title
    document.save(out)
    return out.getvalue()


def document(kind: str) -> bytes:
    if kind == "docx":
        file, out = Document(), io.BytesIO()
        file.add_paragraph(TEXT)
        file.save(out)
        return out.getvalue()
    return {"txt": TEXT.encode(), "pdf": pdf_of([TEXT])}[kind]


@asynccontextmanager
async def no_free_process():
    """Other students' files occupy every process that reads documents."""
    async with AsyncExitStack() as others:
        for _ in range(MAX_CONCURRENT_ISOLATED_WORKERS):
            await others.enter_async_context(worker_slot(5))
        yield


@pytest.mark.parametrize("kind", ["txt", "docx", "pdf"])
async def test_a_short_file_with_text_reaches_the_tutor_whole(start, kind):
    chat = await start("native")
    status = await chat.send_file(f"notes.{kind}", document(kind))
    assert (status["state"], status["page_count"], status["failure"]) == ("parsed", 1, None)
    [record], [text] = await chat.ask({"id": "doc", "filename": f"notes.{kind}"})
    assert (record["parse_state"], record["parse_request_id"]) == ("parsed", status["request_id"])
    assert text.startswith(f"[File: notes.{kind}]\n[Attachment ID: doc]\n") and TEXT in text
    # The tutor has the whole text already.
    assert search_attachment_chunks("native", "resonance") == []
    assert (await chat.status())["state"] == "parsed"
    assert list_ocr_tasks() == []


async def test_a_long_file_with_text_is_searched_instead(start):
    chat = await start("native")
    status = await chat.send_file("notes.pptx", slides([TEXT] * 20 + ["The last resonance slide"]))
    assert (status["state"], status["page_count"]) == ("parsed", 21)
    [record], texts = await chat.ask({"id": "doc", "filename": "notes.pptx"})
    assert (record["parse_state"], texts) == ("parsed", [])
    [found] = search_attachment_chunks("native", "last resonance slide", top_k=1)
    assert (found["attachment_id"], found["page"], found["title"]) == ("doc", 21, "notes.pptx")
    assert "The last resonance slide" in found["text"]
    assert (await chat.status())["state"] == "parsed"
    assert list_ocr_tasks() == []


@pytest.mark.parametrize("kind", ["ppt", "pptx"])
async def test_only_old_slides_are_converted_before_they_are_read(start, office, kind):
    chat = await start("slides")
    office.converts_to(pdf_of(["Converted presentation text"]))
    data = OLD_POWERPOINT if kind == "ppt" else slides(["Slide text read directly"])
    status = await chat.send_file(f"deck.{kind}", data)
    assert (status["state"], status["page_count"]) == ("parsed", 1)
    _records, [text] = await chat.ask({"id": "doc", "filename": f"deck.{kind}"})
    if kind == "ppt":
        assert office.given == OLD_POWERPOINT
        assert "Converted presentation text" in text
    else:
        assert office.given is None
        assert "Slide text read directly" in text


@pytest.mark.parametrize(
    "cause,code",
    [
        ("not installed", "dependency_unavailable"),
        ("too slow", "timeout"),
        ("no free process", "dependency_unavailable"),
        ("gives up", "invalid_document"),
        ("not slides", "invalid_document"),
    ],
)
async def test_a_failed_conversion_says_whether_the_file_is_to_blame(
    start, office, monkeypatch, cause, code
):
    chat = await start("slides")
    office.converts_to(pdf_of(["Converted presentation text"]))
    others = nullcontext()
    if cause == "not installed":
        monkeypatch.setenv("PATH", "")
    elif cause == "too slow":
        monkeypatch.setattr(office_preview, "CONVERSION_TIMEOUT_SECONDS", 0.3)
        office.run("exec sleep 60")
    elif cause == "no free process":
        monkeypatch.setattr(attachments, "OFFICE_QUEUE_WAIT_S", 0.05)
        others = no_free_process()
    elif cause == "gives up":
        office.run("echo private conversion detail >&2; false")
    async with others:
        data = b"plain text" if cause == "not slides" else OLD_POWERPOINT
        status = await chat.send_file("deck.ppt", data)
    assert status["state"] == "failed"
    assert (status["failure"]["code"], status["failure"]["retryable"]) == (code, True)
    busy = cause == "no free process"
    assert status["failure"]["message"] == (
        TOO_MANY_FILES if busy else "Attachment parsing failed. Please retry."
    )
    assert (await chat.status())["failure"] == status["failure"]


@pytest.mark.parametrize(
    "cause,code,retryable",
    [
        ("stops", "dependency_unavailable", True),
        ("does not start", "dependency_unavailable", True),
        ("no free process", "dependency_unavailable", True),
        ("damaged file", "invalid_document", True),
        ("too slow", "timeout", True),
        ("too large", "invalid_document", False),
    ],
)
async def test_a_failed_reading_process_fails_the_file_and_nothing_else_reads_it(
    start, tmp_path, monkeypatch, cause, code, retryable
):
    chat = await start("stopped")
    filename, data, others = "notes.pdf", pdf_of([TEXT]), nullcontext()
    process = tmp_path / "python"
    process.write_text("#!/bin/sh\n" + ("exec sleep 60" if cause == "too slow" else "exit 3"))
    process.chmod(0o755)
    if cause in {"stops", "too slow"}:
        monkeypatch.setattr(sys, "executable", str(process))
        if cause == "too slow":
            monkeypatch.setattr(attachments, "NATIVE_READ_TIMEOUT_S", 0.3)
    elif cause == "does not start":
        monkeypatch.setattr(sys, "executable", str(tmp_path / "missing"))
    elif cause == "no free process":
        monkeypatch.setattr(attachments, "NATIVE_READ_WAIT_S", 0.05)
        others = no_free_process()
    else:
        filename, data = "notes.docx", b"damaged" if cause == "damaged file" else document("docx")
        if cause == "too large":
            monkeypatch.setattr(DocumentValidator, "MAX_FILE_SIZE", 1000)
    async with others:
        status = await chat.send_file(filename, data)
    assert status["state"] == "failed"
    assert (status["failure"]["code"], status["failure"]["retryable"]) == (code, retryable)
    message = status["failure"]["message"]
    assert (message == TOO_MANY_FILES) == (cause == "no free process")
    assert ("notes.docx" in message) == (cause == "too large")
    # The text could be read here, or recognition paid for; neither may happen.
    assert products(chat) == {} and list_ocr_tasks() == []


@pytest.mark.parametrize("pages", [2, 21])
async def test_a_turn_goes_on_while_a_scan_is_recognized_and_the_next_one_has_it(
    start, recognition, monkeypatch, pages
):
    recognition.hold()
    chat = await start("scanned")
    await chat.send_file("scan.pdf", scan(pages))
    monkeypatch.setenv("DEEPTUTOR_ATTACHMENT_PARSE_WAIT_S", "0.02")
    shown = []
    [record], texts = await chat.ask(
        {"id": "doc", "filename": "scan.pdf", "extracted_text": "stale preview"},
        texts=["[File: scan.pdf]\nstale preview"],
        on_progress=lambda file, state, _text, detail: shown.append((file, state, detail)),
    )
    assert record["parse_state"] in {"pending", "parsing"}
    assert "extraction_error" not in record
    assert texts == [f"[File: scan.pdf]\n[Attachment ID: doc]\n{STILL_READING}"]
    file, state, detail = shown[0]
    assert (file, state, detail["session_id"]) == ("doc", record["parse_state"], "scanned")

    # The next message brings no file; the one sent before is ready by now.
    recognition.release()
    records, texts = await chat.ask(wait_timeout_s=20)
    assert records == []
    assert (chat.record()["state"], chat.record()["page_count"]) == ("parsed", pages)
    assert [job.pages for job in recognition.jobs] == [pages]
    found = search_attachment_chunks("scanned", "resonance", top_k=50)
    if pages > 20:
        assert texts == [] and {hit["page_index"] for hit in found} == set(range(pages))
    else:
        assert found == []
        assert "synthetic resonance page 0" in texts[0] and "resonance page 1" in texts[0]
    assert search_attachment_chunks("foreign-session", "resonance") == []


async def test_only_stored_documents_are_read(start):
    """Pictures go to the tutor as pictures, quotes are text already, and a lost file has none."""
    chat = await start("mixed")
    for file_id, filename in [("mime", "picture"), ("suffix", "picture.jpg")]:
        await chat.send_file(filename, b"synthetic picture", "image/png", file_id=file_id)
    await chat.send_file("notes.txt", b"original notes")
    with_text = {"id": "doc", "filename": "notes.txt"}
    is_image = Mock(wraps=attachment_is_image)
    find = Mock(wraps=resolve_attachment_original)
    # The conversation's record of the document is gone, so the turn itself reads the original.
    chat.forget_record()
    records, texts = await chat.ask(
        {"id": "mime", "filename": "picture", "mime_type": "image/png"},
        {"id": "suffix", "filename": "picture.jpg"},
        {"id": "quote", "filename": "quote.txt", "type": "quote"},
        with_text,
        {"id": "missing", "filename": "missing.txt"},
        attachment_is_image=is_image,
        resolve_attachment_original=find,
    )
    assert is_image.call_count == 5
    assert find.call_args_list == [
        call("mixed", "doc", "notes.txt"),
        call("mixed", "missing", "missing.txt"),
    ]
    assert [record.get("parse_state") for record in records] == [None, None, None, "parsed", None]
    assert texts == ["[File: notes.txt]\n[Attachment ID: doc]\noriginal notes"]
    assert chat.record()["mime_type"] == "text/plain"
    assert [chat.record(name) for name in ("mime", "suffix", "quote", "missing")] == [None] * 4


async def test_one_slow_file_uses_up_the_wait_of_the_whole_turn(start, monkeypatch):
    chat = await start("slow")
    for file_id in ("first", "second"):
        await chat.send_file(f"{file_id}.pdf", scan(1), file_id=file_id)
    await chat.recognized(2)
    disk = SlowDisk(monkeypatch, "-p0.md")
    monkeypatch.setenv("DEEPTUTOR_ATTACHMENT_PARSE_WAIT_S", "1")
    try:
        records, texts = await chat.ask(
            *({"id": file_id, "filename": f"{file_id}.pdf"} for file_id in ("first", "second"))
        )
        await disk.reached()
    finally:
        disk.answer()
    assert len(records) == len(texts) == 2
    assert all(record["parse_state"] in {"pending", "parsing"} for record in records)
    assert all(text.endswith(STILL_READING) for text in texts)
    # The second result was there to take, but no time was left for it.
    assert products(chat, "second") == {}
    assert (await chat.ended("second"))["state"] == "parsed"


async def test_a_damaged_document_fails_without_recognition(start):
    chat = await start("unreadable")
    await chat.send_file("broken.docx", b"invalid")
    status = await chat.status()
    assert (status["state"], status["failure"]["code"]) == ("failed", "invalid_document")
    [record], texts = await chat.ask({"id": "doc", "filename": "broken.docx"})
    assert (record["parse_state"], texts) == ("failed", [])
    assert record["extraction_error"] == "Attachment parsing failed. Please retry."
    assert list_ocr_tasks() == []


@pytest.mark.parametrize("unread", [[], [1, 149]])
async def test_a_long_pdf_keeps_its_own_text_and_is_never_recognized(start, unread):
    chat = await start("long")
    pages = ["" if page in unread else TEXT for page in range(151)]
    await chat.send_file("native.pdf", pdf_of(pages))
    status = await chat.status()
    assert (status["state"], status["page_count"]) == ("parsed", 151)
    assert status["unread_pages"] == unread
    failure = {
        "code": "limit_exceeded",
        "message": "The PDF has more than 150 pages.",
        "retryable": False,
    }
    assert status["failure"] == (failure if unread else None)
    assert list_ocr_tasks() == []


@pytest.mark.parametrize("kind", ["ppt", "pptx"])
async def test_the_page_limit_of_pdfs_does_not_apply_to_slides(start, recognition, office, kind):
    chat = await start("slides")
    if kind == "ppt":
        # A slide that is only a picture; the others have text.
        office.converts_to(pdf_of([TEXT, "", *[TEXT] * 149]))
        await chat.send_file("deck.ppt", OLD_POWERPOINT)
    else:
        await chat.send_file("deck.pptx", slides([TEXT] * 151))
    status = await chat.ended()
    assert (status["state"], status["page_count"]) == ("parsed", 151)
    assert (status["failure"], status["unread_pages"]) == (None, [])
    assert [job.pages for job in recognition.jobs] == ([1] if kind == "ppt" else [])


async def test_files_with_the_same_name_stay_apart_in_every_turn(start):
    chat = await start("dedup")
    files = [
        ("first", "a.pdf", "First distinct native attachment text."),
        ("second", "a.pdf", "Second distinct native attachment text."),
        ("backup", "a.pdf.bak", "Backup native attachment text."),
    ]
    for file_id, name, text in files:
        await chat.send_file("source.txt", text.encode(), file_id=file_id)
    records = [{"id": file, "filename": name, "extracted_text": text} for file, name, text in files]
    # Earlier releases gave the tutor the texts without the files' IDs.
    texts = [f"[File: {name}]\n{text}" for _file, name, text in files]
    for _turn in range(2):
        records, texts = await chat.ask(*records, texts=texts)
        assert texts == [
            f"[File: {name}]\n[Attachment ID: {file}]\n{text}" for file, name, text in files
        ]


async def test_a_scan_in_which_nothing_was_found_says_so(start, recognition):
    chat = await start("blank")
    recognition.answer({0: "", 1: ""})
    await chat.send_file("blank.pdf", scan(2))
    [record], texts = await chat.ask({"id": "doc", "filename": "blank.pdf"})
    assert (record["parse_state"], record.get("extraction_error")) == (
        "parsed",
        "No text was found in this file.",
    )


async def test_a_file_belongs_to_one_conversation_of_one_account(start, make_user):
    """Another student may use the same names; each sees only their own text."""
    other = await start("shared-name", make_user("u_other").id)
    mine = await start("shared-name")
    elsewhere = await start("elsewhere")
    await mine.send_file("notes.txt", b"Text of the first student")
    assert other.record() is None and elsewhere.record() is None
    for chat in (other, elsewhere):
        response = await chat.request("GET", f"{chat.id}/doc/parse")
        assert (response.status_code, response.json()["detail"]) == (404, "Attachment not found")
        assert await chat.ask({"id": "doc", "filename": "notes.txt"}) == (
            [{"id": "doc", "filename": "notes.txt"}],
            [],
        )
    await other.send_file("notes.txt", b"Text of the second student")
    for chat, text in ((mine, "first"), (other, "second")):
        _records, [found] = await chat.ask()
        assert found.endswith(f"Text of the {text} student")
        file = await chat.request("GET", f"{chat.id}/doc/notes.txt")
        assert file.content == f"Text of the {text} student".encode()


@pytest.mark.usefixtures("library_search")
async def test_files_of_a_conversation_in_the_recycle_bin_are_not_shown(start):
    chat = await start("binned")
    await chat.send_file("notes.txt", b"Text of the student")
    assert (await chat.status())["state"] == "parsed"
    chat.announce_deletion()
    await chat.delete_files()
    for path in ("binned/doc/parse", "binned/doc/notes.txt"):
        response = await chat.request("GET", path)
        assert (response.status_code, response.json()["detail"]) == (404, "Attachment not found")
    assert chat.record() is None and chat.original("notes.txt") is None
