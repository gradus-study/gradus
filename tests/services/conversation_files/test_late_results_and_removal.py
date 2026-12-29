# MIT-licensed project file (not derived from DeepTutor sources).
"""Results that come late, and the files of conversations that were left alone or deleted."""

from __future__ import annotations

import asyncio
import sqlite3

import pytest

from deeptutor.adapters.tm_service.retrieval_grant import (
    RetrievalGrantSigner,
    RetrievalGrantVerifier,
)
from deeptutor.adapters.tm_service.retrieval_search_v5_contract import RetrievalSearchV5Request
from deeptutor.adapters.tm_service.retrieval_service import (
    LibrarySearchKbSearcher,
    TmRetrievalService,
)
from deeptutor.services.ocr import list_ocr_tasks
from deeptutor.services.rag import cleanup_inactive_attachment_products, search_attachment_chunks
from deeptutor.services.rag.attachments import AttachmentSearchState, attachment_search_state
from deeptutor.services.session import get_session_store
from tests._support.conversation_files import SlowDisk, events, pdf_of, replaced, scan

pytestmark = pytest.mark.asyncio

DAY = 86400


def passages(chat, words: str = "resonance") -> dict[int, str]:
    """The text a search in this conversation finds, by page."""
    return {
        hit["page_index"]: hit["text"] for hit in search_attachment_chunks(chat.id, words, top_k=50)
    }


async def partly_read(chat, recognition, pages: int) -> dict:
    """A scan of which the first attempt read all pages but the last; the result was not taken."""
    recognition.answer({page: f"FIRST resonance page {page}" for page in range(pages - 1)})
    recognition.answer({0: "SECOND resonance attempt"})
    sent = await chat.send_file("notes.pdf", scan(pages))
    await chat.recognized()
    return sent


@pytest.mark.parametrize("pages", [3, 22])
async def test_a_late_first_attempt_cannot_replace_the_completed_retry(
    start, recognition, monkeypatch, pages
):
    """Files of 22 pages are searched, those of 3 are given to the tutor whole."""
    chat = await start("session-a")
    first = await partly_read(chat, recognition, pages)
    disk = SlowDisk(monkeypatch, "-p0.md")
    late = asyncio.create_task(chat.status())
    try:
        await disk.reached()
        assert (await chat.ended())["unread_pages"] == [pages - 1]
        retried = events(await chat.retry(first["request_id"]))
        assert retried[-1]["metadata"]["phase"] == "parsed"
        files, found = chat.products(), passages(chat)
    finally:
        disk.answer()
    assert (await late)["request_id"] == "retry-1"

    status = await chat.status()
    assert (status["request_id"], status["state"]) == ("retry-1", "parsed")
    assert (status["failure"], status["unread_pages"]) == (None, [])
    assert chat.products() == files
    assert chat.products(first["request_id"]) == {}
    kept = chat.products("retry-1")
    assert len(kept) == len(files)
    assert b"FIRST resonance page 1" in kept["-p1.md"]
    assert b"SECOND resonance attempt" in kept[f"-p{pages - 1}.md"]
    assert passages(chat) == found
    [record], texts = await chat.ask({"id": "doc", "filename": "notes.pdf"})
    assert record["parse_request_id"] == "retry-1"
    if pages > 20:
        assert texts == [] and found.keys() == set(range(pages))
        assert "SECOND resonance attempt" in found[pages - 1]
    else:
        assert found == {} and "FIRST resonance page 0" in texts[0]
        assert "SECOND resonance attempt" in texts[0]


@pytest.mark.parametrize("attempt", ["first", "retry"])
async def test_two_requests_may_take_the_same_result(start, recognition, monkeypatch, attempt):
    """A page and a turn often ask at the same moment; the slower one must not remove the text."""
    chat = await start("session-a")
    if attempt == "first":
        sent = await chat.send_file("notes.pdf", scan(3))
        await chat.recognized()
        disk = SlowDisk(monkeypatch, "-p0.md")
        slow = asyncio.create_task(chat.status())
        request_id, last_page = sent["request_id"], "synthetic resonance page 2"
    else:
        sent = await partly_read(chat, recognition, 3)
        await chat.ended()
        disk = SlowDisk(monkeypatch, "-p2.md")
        slow = asyncio.create_task(chat.retry(sent["request_id"]))
        request_id, last_page = "retry-1", "SECOND resonance attempt"
    try:
        await disk.reached()
        status = await chat.ended()
        assert (status["request_id"], status["state"]) == (request_id, "parsed")
        files = chat.products()
    finally:
        disk.answer()
    await slow
    assert chat.products() == files and len(chat.products(request_id)) == len(files)
    assert await chat.status() == status
    _records, [text] = await chat.ask({"id": "doc", "filename": "notes.pdf"})
    assert "resonance page 0" in text and "resonance page 1" in text and last_page in text


async def test_a_late_result_does_not_restore_a_deleted_conversation(start, monkeypatch):
    chat = await start("session-a")
    await chat.send_file("notes.pdf", scan(22))
    await chat.recognized()
    disk = SlowDisk(monkeypatch, "-p0.md")
    late = asyncio.create_task(chat.request("GET", "session-a/doc/parse"))
    try:
        await disk.reached()
        # The deletion is on record but stops half-way, before the records are gone.
        damaged = replaced(chat.ocr_folder() / "tasks.sqlite", b"damaged" * 100)
        with damaged, pytest.raises(sqlite3.DatabaseError, match="not a database"):
            chat.announce_deletion()
        assert chat.record() is not None
        await chat.delete_files()
    finally:
        disk.answer()
    assert (await late).status_code == 404
    assert chat.products() == {} and passages(chat) == {}
    assert list_ocr_tasks() == []

    chat.announce_deletion()
    assert chat.record() is None
    assert chat.original("notes.pdf") is None
    assert passages(chat) == {}


@pytest.mark.parametrize("pages", [3, 20, 40])
async def test_pages_and_pictures_stay_until_the_conversation_is_deleted(start, pages):
    chat, other = await start("session-a"), await start("session-b")
    await chat.send_file("notes.pdf", scan(pages))
    kept = await other.send_file("other.txt", b"resonance elsewhere")
    status = await chat.ended()
    assert (status["state"], status["page_count"]) == ("parsed", pages)
    files = chat.products(status["request_id"])
    assert "synthetic resonance page 2" in files["-p2.md"].decode()
    [picture] = [content for name, content in files.items() if name.endswith(".png")]
    assert picture.startswith(b"\x89PNG")
    assert passages(chat).keys() == (set(range(pages)) if pages > 20 else set())
    assert passages(other) == {}

    chat.announce_deletion()
    await chat.delete_files()
    assert chat.record() is None and chat.original("notes.pdf") is None
    assert passages(chat) == {} and chat.products() == {}
    assert attachment_search_state(chat.id) == AttachmentSearchState()
    assert other.record()["state"] == "parsed" and other.original("other.txt").is_file()
    assert other.products(kept["request_id"]) == {"-p0.md": b"resonance elsewhere"}


async def test_the_tutor_finds_passages_of_a_long_file_of_the_turn(start, explicit_account):
    chat = await start("session-a")
    await chat.send_file("notes.pdf", scan(40))
    await chat.ended()
    await get_session_store().add_message(
        chat.id,
        "user",
        "What does it say about resonance?",
        attachments=[{"id": "doc", "filename": "notes.pdf", "mime_type": "application/pdf"}],
        metadata={"turn_id": chat.turn_id},
    )
    secret = "offline-retrieval-secret"
    grant = RetrievalGrantSigner(secret).issue(explicit_account.id, "", [], chat.turn_id, 60)
    response = await TmRetrievalService(
        RetrievalGrantVerifier(secret), LibrarySearchKbSearcher()
    ).handle(
        RetrievalSearchV5Request(
            schema_version="dt.retrieval_search.v5",
            material_kind="from_student",
            user_id=explicit_account.id,
            workspace="",
            turn_id=chat.turn_id,
            kb_names=[],
            query="resonance",
            grant=grant,
        )
    )
    assert response.sources
    for source in response.sources:
        assert source.source_identity == "from_student"
        assert "synthetic resonance page" in source.text


async def test_cleanup_keeps_the_original_and_the_next_use_reads_it_again(start, clock):
    text = "long attachment cleanup resonance content for indexing"
    data = pdf_of([f"{text}, page {page}" for page in range(21)])
    inactive = await start("inactive")
    await inactive.send_file("notes.pdf", data)
    clock.forward(2 * DAY)
    recent = await start("recent")
    await recent.send_file("notes.pdf", data)
    for chat in (inactive, recent):
        assert chat.record()["state"] == "parsed"
        assert passages(chat).keys() == set(range(21)) and len(chat.products()) == 21
    before, found = recent.products(), passages(recent)

    # Files are kept for 30 days after the last use of the conversation.
    from deeptutor.services.session import conversation_last_active_at

    clock.forward(29 * DAY)
    assert (
        await cleanup_inactive_attachment_products(activity_lookup=conversation_last_active_at) == 1
    )
    record = inactive.record()
    assert (record["state"], record["needs_reparse"], record["page_count"]) == (
        "pending",
        True,
        None,
    )
    assert inactive.products() == {} and passages(inactive) == {}
    assert attachment_search_state("inactive") == AttachmentSearchState(passages=0, unfinished=1)
    assert inactive.original("notes.pdf").read_bytes() == data
    assert recent.record()["state"] == "parsed" and recent.original("notes.pdf").is_file()
    assert recent.products() == before and passages(recent) == found

    # Recognition never had this file, so looking at the page does not ask for it.
    shown = await inactive.status()
    assert (shown["state"], shown["failure"]) == ("pending", None)
    assert inactive.record() == record
    [record], _texts = await inactive.ask({"id": "doc", "filename": "notes.pdf"})
    assert record["parse_state"] == inactive.record()["state"] == "parsed"
    assert not inactive.record().get("needs_reparse")
    assert passages(inactive) == found and len(inactive.products()) == 21
