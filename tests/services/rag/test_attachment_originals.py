"""A student's original disappears only when the student deletes it or its conversation."""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

import asyncio
from dataclasses import replace
import json
import threading
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from deeptutor.access.account import current_principal
from deeptutor.services.ocr.retention import stored_tasks
from deeptutor.services.path_service import PathService
from deeptutor.services.rag import (
    attachment_parse_attempt,
    attachment_parse_status,
    attachments,
    parse_attachment_records,
    refresh_attachment_parse,
    search_attachment_chunks,
    submit_attachment_parse,
)
from deeptutor.services.rag.attachment_store import LocalDiskAttachmentStore
from deeptutor.services.session.attachments import (
    attachment_is_image,
    resolve_attachment_original,
)
from deeptutor.services.workspace.context import current_workspace_id
from tests._support.pdf_fixtures import PDFBuilder
from tests.services.test_ocr_attachment_provider import FakeGradusOcr, provider
from tests.services.test_ocr_attachment_provider import pdf as blank_pdf

pytestmark = [pytest.mark.asyncio, pytest.mark.usefixtures("library_search")]
ORIGINAL = {"session_id": "s", "attachment_id": "d", "filename": "n.pdf"}


class FakeClock:
    def __init__(self):
        self.now = 1_700_000_000.0

    def time(self):
        return self.now

    def advance(self, seconds):
        self.now += seconds


def text_pdf(pages=2):
    builder = PDFBuilder()
    for index in range(pages):
        builder.add_page().text((72, 72), f"Synthetic resonance page {index} with enough letters")
    return builder.to_bytes()


@pytest.fixture
def world(tmp_path, monkeypatch):
    paths = PathService(workspace_root=tmp_path / "data")
    monkeypatch.setattr(attachments, "get_path_service", lambda: paths)
    store = LocalDiskAttachmentStore(tmp_path / "attachments")
    monkeypatch.setattr(
        "deeptutor.services.session.attachments.get_attachment_store", lambda: store
    )
    monkeypatch.setattr(
        "deeptutor.services.rag.attachment_store.get_attachment_store", lambda: store
    )
    # The real service, so a task it never accepted answers not_found.
    ocr = provider(tmp_path / "ocr", FakeGradusOcr())
    monkeypatch.setattr("deeptutor.services.ocr.get_ocr_service", lambda: ocr)
    monkeypatch.setattr(
        "deeptutor.services.ocr.list_ocr_tasks",
        lambda *, billing_context=None: stored_tasks(ocr.root, billing_context),
    )
    return SimpleNamespace(store=store, ocr=ocr)


def product(world, request_id, page=0):
    return world.store.resolve_path(
        session_id="s",
        attachment_id="d",
        filename=f"{attachments._product_prefix(request_id)}-p{page}.md",
    )


def products(world, request_id):
    prefix = attachments._product_prefix(request_id)
    return {path.name: path.read_bytes() for path in (world.store.root / "d").glob(f"{prefix}*")}


async def test_original_store_rejects_symlinked_attachment_directory(world, tmp_path):
    target = tmp_path / "outside"
    target.mkdir()
    world.store.root.mkdir(parents=True)
    (world.store.root / "d").symlink_to(target, target_is_directory=True)

    with pytest.raises(ValueError, match="Symbolic attachment paths"):
        await world.store.put(
            session_id="s",
            attachment_id="d",
            filename="notes.txt",
            data=b"synthetic",
        )


async def test_original_store_rejects_reusing_a_document_id(world):
    await world.store.put(
        session_id="s",
        attachment_id="d",
        filename="notes.txt",
        data=b"first synthetic file",
    )

    with pytest.raises(ValueError, match="Document id already exists"):
        await world.store.put(
            session_id="s",
            attachment_id="d",
            filename="other.txt",
            data=b"second synthetic file",
        )


async def test_put_file_removes_copy_when_deleted_conversation_rejects_registration(
    world, tmp_path, monkeypatch
):
    import deeptutor.services.rag.attachment_store as attachment_store

    source = tmp_path / "generated.txt"
    source.write_bytes(b"synthetic generated content")
    monkeypatch.setattr(attachment_store, "uuid4", lambda: SimpleNamespace(hex="generated-id"))
    from deeptutor.services.rag.attachment_catalog import catalog

    with catalog() as db:
        db.execute(
            "INSERT INTO deleted_conversations VALUES (?, ?, ?)",
            (current_principal().user_id, "s", current_workspace_id()),
        )

    with pytest.raises(FileNotFoundError, match="Attachment not found"):
        await world.store.put_file(
            session_id="s",
            filename="generated.txt",
            original=source,
            mime_type="text/plain",
        )

    assert list((world.store.root / "generated-id").iterdir()) == []


async def test_original_store_removes_file_when_catalog_registration_fails(world, monkeypatch):
    def fail(*_args, **_kwargs):
        raise RuntimeError("synthetic catalog failure")

    monkeypatch.setattr("deeptutor.services.rag.attachment_store.register_original", fail)
    with pytest.raises(RuntimeError, match="synthetic catalog failure"):
        await world.store.put(
            session_id="s",
            attachment_id="d",
            filename="notes.txt",
            data=b"synthetic",
        )
    assert not (world.store.root / "d" / "notes.txt").exists()


def mark_each_recognition_attempt(world, monkeypatch):
    transport = world.ocr.transport
    real_run_job = transport.run_job
    attempt = 0

    def run_job(*args, **kwargs):
        nonlocal attempt
        result = real_run_job(*args, **kwargs)
        marker = "firstrevision" if attempt == 0 else "secondrevision"
        attempt += 1
        pages = next(iter(result.books.values()))["ocr_pages"]["pages"]
        for page in pages:
            page["elements"][0]["content"] = f"{marker} page {page['page_index']}"
        return result

    monkeypatch.setattr(transport, "run_job", run_job)


async def next_turn(world):
    await parse_attachment_records(
        [{"id": "d", "filename": "n.pdf", "mime_type": "application/pdf"}],
        attachment_store=world.store,
        session_id="s",
        document_texts=[],
        attachment_is_image=attachment_is_image,
        resolve_attachment_original=resolve_attachment_original,
        wait_timeout_s=0.3,
    )


async def poll(_world):
    await refresh_attachment_parse("s", "d")


def slow_extraction(monkeypatch):
    real, started, gate = attachments._native_pages, threading.Event(), threading.Event()

    async def slow(*args):
        started.set()
        assert await asyncio.to_thread(gate.wait, 20)
        return await real(*args)

    monkeypatch.setattr(attachments, "_native_pages", slow)
    return started, gate


async def submit(content, **kwargs):
    return await submit_attachment_parse(
        "s", "d", filename="n.pdf", media_type="application/pdf", content=content, **kwargs
    )


async def ended():
    async with asyncio.timeout(30):
        while True:
            status = await refresh_attachment_parse("s", "d")
            if attachment_parse_attempt(status)["state"] in {"parsed", "failed"}:
                return status
            await asyncio.sleep(0)


async def failed_attempt(monkeypatch, content):
    """A first attempt that broke before recognition, so the student may retry it."""
    with monkeypatch.context() as patch:
        patch.setattr(attachments, "_native_pages", AsyncMock(side_effect=RuntimeError("x")))
        old = await submit(content)
    assert old["state"] == "failed"
    return old


@pytest.mark.parametrize("reader", [poll, next_turn])
@pytest.mark.parametrize("retry", [False, True])
async def test_reading_during_extraction_neither_fails_it_nor_deletes_the_original(
    world, monkeypatch, reader, retry
):
    content = text_pdf()
    await world.store.put(**ORIGINAL, data=content)
    attempt = {}
    if retry:
        old = await failed_attempt(monkeypatch, content)
        attempt = {"request_id": "again", "retry_of": old["request_id"]}
    started, gate = slow_extraction(monkeypatch)
    submitting = asyncio.create_task(submit(content, **attempt))
    await asyncio.to_thread(started.wait, 20)
    await reader(world)
    during = attachment_parse_status("s", "d")["state"]
    gate.set()
    result = await submitting
    assert world.store.resolve_path(**ORIGINAL).read_bytes() == content
    assert during == "pending" and result["state"] == "parsed"
    assert product(world, result["request_id"], 1).is_file()


async def test_status_requests_during_a_retry_keep_the_original(world, monkeypatch):
    """The two HTTP endpoints the page uses: retry in one tab, status polling in another."""
    from fastapi import FastAPI
    from httpx import ASGITransport, AsyncClient

    from deeptutor.api.routers.attachments import router

    monkeypatch.setattr(
        "deeptutor.services.session.ports.session_is_open", lambda owner: owner == "s"
    )
    monkeypatch.setattr(
        "deeptutor.services.session.ports.session_reader",
        lambda: SimpleNamespace(get_turn=AsyncMock(return_value={"session_id": "s"})),
    )
    content = text_pdf()
    await world.store.put(**ORIGINAL, data=content)
    old = await failed_attempt(monkeypatch, content)
    started, gate = slow_extraction(monkeypatch)
    app = FastAPI()
    app.include_router(router, prefix="/files/attachments")
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://offline") as client:
        retry = asyncio.create_task(
            client.post(
                "/files/attachments/s/d/parse/retry",
                json={"request_id": "again", "retry_of": old["request_id"], "turn_id": "t"},
            )
        )
        await asyncio.to_thread(started.wait, 20)
        during = (await client.get("/files/attachments/s/d/parse")).json()["state"]
        gate.set()
        response = await retry
    assert world.store.resolve_path(**ORIGINAL) is not None
    assert during == "pending"
    assert json.loads(response.text.splitlines()[-1])["metadata"]["phase"] == "parsed"


async def test_replacing_recognition_rebuilds_the_current_search_chunks(world, monkeypatch):
    mark_each_recognition_attempt(world, monkeypatch)
    world.ocr.transport.missing = {24}
    content = blank_pdf(25)
    await world.store.put(**ORIGINAL, data=content)

    first = await submit(content)
    scope = attachments._scope("s", "d")
    completed = await world.ocr.get(first["request_id"], billing_context=scope)
    async with asyncio.timeout(30):
        while completed.state not in {"parsed", "failed"}:
            await asyncio.sleep(0)
            completed = await world.ocr.get(first["request_id"], billing_context=scope)
    assert completed.state in {"parsed", "failed"}, completed.failure
    await refresh_attachment_parse("s", "d")
    assert len(search_attachment_chunks("s", "firstrevision", top_k=50)) == 24
    world.ocr.transport.missing = set()
    await submit(content, request_id="retry", retry_of=first["request_id"])
    arrived, release = asyncio.Event(), asyncio.Event()

    async def delayed_get(*_args, **_kwargs):
        arrived.set()
        await release.wait()
        return completed

    late = asyncio.create_task(
        refresh_attachment_parse("s", "d", ocr=SimpleNamespace(get=delayed_get))
    )
    await arrived.wait()

    current = await ended()

    assert current["request_id"] == "retry"
    carried = search_attachment_chunks("s", "firstrevision", top_k=50)
    recognized = search_attachment_chunks("s", "secondrevision", top_k=50)
    assert {hit["page_index"] for hit in carried} == set(range(24))
    assert {hit["page_index"] for hit in recognized} == {24}
    before_late_result = {hit["chunk_id"]: hit["text"] for hit in [*carried, *recognized]}
    release.set()
    assert (await late)["request_id"] == "retry"
    after_late_result = {
        hit["chunk_id"]: hit["text"]
        for hit in [
            *search_attachment_chunks("s", "firstrevision", top_k=50),
            *search_attachment_chunks("s", "secondrevision", top_k=50),
        ]
    }
    assert after_late_result == before_late_result


async def test_successful_retry_removes_all_products_of_the_replaced_attempt(world):
    content = blank_pdf(2)
    await world.store.put(**ORIGINAL, data=content)

    world.ocr.transport.missing = {1}
    first = await submit(content)
    first = await ended()
    assert products(world, first["request_id"])

    world.ocr.transport.missing = set()
    await submit(content, request_id="retry", retry_of=first["request_id"])
    current = await ended()

    assert current["request_id"] == "retry"
    assert products(world, first["request_id"]) == {}
    assert products(world, current["request_id"])
    assert world.store.resolve_path(**ORIGINAL).read_bytes() == content


@pytest.mark.parametrize("state", ["pending", "parsing"])
async def test_a_late_answer_cannot_undo_a_finished_parse(world, state):
    """Two pollers overlap: the slower one still holds the answer from before completion."""
    content = blank_pdf(40)
    await world.store.put(**ORIGINAL, data=content)
    first = await submit(content)
    async with asyncio.timeout(15):
        while (
            task := await world.ocr.get(
                first["request_id"], billing_context=attachments._scope("s", "d")
            )
        ).state != "parsed":
            await asyncio.sleep(0)
    arrived, release = asyncio.Event(), asyncio.Event()

    async def slow_get(*_args, **_kwargs):
        arrived.set()
        await release.wait()
        return replace(task, state=state, result=None)

    late = asyncio.create_task(
        refresh_attachment_parse("s", "d", ocr=SimpleNamespace(get=slow_get))
    )
    await arrived.wait()
    assert (await refresh_attachment_parse("s", "d"))["state"] == "parsed"
    release.set()
    result = await late
    assert world.store.resolve_path(**ORIGINAL) is not None
    assert result["state"] == attachment_parse_status("s", "d")["state"] == "parsed"
    assert product(world, first["request_id"], 39).is_file()
    assert search_attachment_chunks("s", "resonance")


async def test_a_late_reader_of_one_recognition_keeps_its_completed_products(world):
    content = blank_pdf(25)
    await world.store.put(**ORIGINAL, data=content)
    submitted = await submit(content)
    scope = attachments._scope("s", "d")
    completed = await world.ocr.get(submitted["request_id"], billing_context=scope)
    async with asyncio.timeout(30):
        while completed.state != "parsed":
            await asyncio.sleep(0)
            completed = await world.ocr.get(submitted["request_id"], billing_context=scope)
    late_answer = replace(completed, state="parsing", result=None)
    arrived, release = asyncio.Event(), asyncio.Event()

    async def delayed_get(*_args, **_kwargs):
        arrived.set()
        await release.wait()
        return late_answer

    late = asyncio.create_task(
        refresh_attachment_parse("s", "d", ocr=SimpleNamespace(get=delayed_get))
    )
    await arrived.wait()

    current = await refresh_attachment_parse("s", "d")
    assert current["state"] == "parsed" and product(world, submitted["request_id"], 24).is_file()
    release.set()
    assert (await late)["state"] == "parsed"
    assert product(world, submitted["request_id"], 24).is_file()
    assert len(search_attachment_chunks("s", "resonance", top_k=50)) == 25


async def test_a_result_after_the_wait_limit_drops_only_its_own_products(world, monkeypatch):
    content = text_pdf()
    await world.store.put(**ORIGINAL, data=content)
    clock = FakeClock()
    monkeypatch.setattr(attachments, "time", SimpleNamespace(time=clock.time))
    started, gate = slow_extraction(monkeypatch)
    submitting = asyncio.create_task(submit(content))
    await asyncio.to_thread(started.wait, 20)
    clock.advance(3600)
    assert (await refresh_attachment_parse("s", "d"))["state"] == "failed"
    gate.set()
    result = await submitting
    assert world.store.resolve_path(**ORIGINAL).read_bytes() == content
    assert result["state"] == "failed" and result["failure"]["retryable"]
    assert product(world, result["request_id"]) is None


async def test_a_submission_lost_with_its_process_becomes_retryable(world, monkeypatch):
    content = text_pdf()
    await world.store.put(**ORIGINAL, data=content)
    clock = FakeClock()
    monkeypatch.setattr(attachments, "time", SimpleNamespace(time=clock.time))
    started, gate = slow_extraction(monkeypatch)
    submitting = asyncio.create_task(submit(content))
    await asyncio.to_thread(started.wait, 20)
    assert (await refresh_attachment_parse("s", "d"))["state"] == "pending"
    clock.advance(3600)
    lost = await refresh_attachment_parse("s", "d")
    assert lost["state"] == "failed" and lost["failure"]["retryable"]
    gate.set()
    await submitting
    assert world.store.resolve_path(**ORIGINAL) is not None


async def test_deleting_the_conversation_still_removes_a_late_result(world, monkeypatch):
    content = text_pdf()
    await world.store.put(**ORIGINAL, data=content)
    started, gate = slow_extraction(monkeypatch)
    submitting = asyncio.create_task(submit(content))
    await asyncio.to_thread(started.wait, 20)
    with attachments._database() as db:
        db.execute("INSERT INTO deleted_sessions VALUES ('s')")
        db.execute("DELETE FROM attachment_jobs")
    world.store.delete_session_sync("s")
    gate.set()
    assert await submitting is None
    assert world.store.resolve_path(**ORIGINAL) is None
    assert list((world.store.root / "d").iterdir()) == []


async def test_a_scan_parsed_again_long_after_cleanup_gets_a_new_wait_limit(world):
    content = blank_pdf(2)
    await world.store.put(**ORIGINAL, data=content)
    first = await submit(content)
    with attachments._database() as db:
        db.execute("UPDATE attachment_parses SET state='parsed'")
        db.execute(
            "UPDATE attachment_jobs SET request_id='reparse-1', snapshot=?",
            (
                json.dumps(
                    {
                        **first,
                        "request_id": "reparse-1",
                        "needs_reparse": True,
                        "started_at": 1_800_000_000.0 - 10 * 86400,
                    }
                ),
            ),
        )
    status = await submit(content)
    async with asyncio.timeout(15):
        while status["state"] in {"pending", "parsing"}:
            await asyncio.sleep(0)
            status = await refresh_attachment_parse("s", "d")
    assert status["state"] == "parsed", status["failure"]


# ---- the other code that removes files ------------------------------------------------------------


async def test_traversal_ids_reach_no_other_conversation(world):
    await world.store.put(session_id="victim", attachment_id="v", filename="v.jpg", data=b"v")
    for aid in ("../victim/v", "sub/v", "../s/v"):
        with pytest.raises(ValueError):
            await world.store.put(session_id="s", attachment_id=aid, filename="v.jpg", data=b"x")
        assert world.store.resolve_path(session_id="s", attachment_id=aid, filename="v.jpg") is None
    # Shapes stored so far: server IDs, embedded pictures, browser UUIDs and quiz pictures.
    for aid in ("0f3a9c1b2d4e", "0f3a9c1b2d4e-e01", "answer-image-1", "legacy_id.2"):
        await world.store.put(session_id="s", attachment_id=aid, filename="讲 义.jpg", data=b"x")
        assert world.store.resolve_path(session_id="s", attachment_id=aid, filename="讲 义.jpg")


async def test_reconciliation_leaves_notebook_answer_photos_alone(world):
    owner = "question-notebook-" + "a" * 24
    await world.store.put(session_id=owner, attachment_id="i", filename="a.png", data=b"x")
    await world.store.put(session_id="unified_1_a", attachment_id="j", filename="a.png", data=b"x")
    assert world.store.session_references(after="", limit=10) == ("unified_1_a",)
    assert world.store.session_references(after="", limit=1) == ("unified_1_a",)
    assert (
        world.store.resolve_path(session_id=owner, attachment_id="i", filename="a.png").read_bytes()
        == b"x"
    )


async def test_failed_service_deletion_keeps_the_original_until_a_retry(world, monkeypatch):
    import httpx

    from deeptutor.services.rag.library_search_client import LibrarySearchServiceError

    content = text_pdf()
    await world.store.put(**ORIGINAL, data=content)

    async def disconnected(*_args, **_kwargs):
        raise httpx.ConnectError("Synthetic disconnected search service")

    with monkeypatch.context() as patch:
        patch.setattr(httpx.AsyncClient, "post", disconnected)
        with pytest.raises(LibrarySearchServiceError, match="delete_library_unavailable"):
            await world.store.delete_session("s")
    assert world.store.resolve_path(**ORIGINAL).read_bytes() == content
    assert world.store.session_references(after="", limit=10) == ("s",)
    await world.store.delete_session("s")
    assert world.store.resolve_path(**ORIGINAL) is None
    assert world.store.session_references(after="", limit=10) == ()
