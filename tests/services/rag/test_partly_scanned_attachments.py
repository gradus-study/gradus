# MIT-licensed project file (not derived from DeepTutor sources).
"""A PDF with some scanned pages: only those cost OCR, and their loss costs nothing else."""

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from deeptutor.services.ocr import retention
from deeptutor.services.ocr.provider import SqliteOcrService
from deeptutor.services.rag import (
    attachment_execution,
    attachment_parse_attempt,
    attachment_parse_status,
    attachments,
    cleanup_inactive_attachment_products,
    parse_attachment_records,
    refresh_attachment_parse,
    request_attachment_parse,
    search_attachment_chunks,
    submit_attachment_parse,
)
from deeptutor.services.session.attachments import (
    attachment_is_image,
    resolve_attachment_original,
)
from tests._support.pdf_fixtures import PDFBuilder
from tests.services.rag.test_attachment_originals import (
    product,
    world,  # noqa: F401 - fixture
)
from tests.services.test_ocr_attachment_provider import FakeGradusOcr, provider

pytestmark = [pytest.mark.asyncio, pytest.mark.usefixtures("library_search")]


def mixed_pdf(pages: int, scanned: tuple[int, ...]) -> bytes:
    builder = PDFBuilder()
    for index in range(pages):
        text = "p. 7" if index in scanned else f"Digital resonance page {index} with enough letters"
        builder.add_page().text((72, 72), text)
    return builder.to_bytes()


async def send(world, content: bytes, **options) -> dict:  # noqa: F811
    if world.store.find(session_id="s", attachment_id="d") is None:
        await world.store.put(session_id="s", attachment_id="d", filename="n.pdf", data=content)
    return await submit_attachment_parse(
        "s", "d", filename="n.pdf", content=content, media_type="application/pdf", **options
    )


async def ended() -> dict:
    async with asyncio.timeout(30):
        while True:
            status = await refresh_attachment_parse("s", "d")
            if attachment_parse_attempt(status)["state"] in {"parsed", "failed"}:
                return status
            await asyncio.sleep(0)


async def turn(world) -> str:  # noqa: F811
    _records, contexts = await parse_attachment_records(
        [{"id": "d", "filename": "n.pdf", "mime_type": "application/pdf"}],
        attachment_store=world.store,
        session_id="s",
        document_texts=[],
        attachment_is_image=attachment_is_image,
        resolve_attachment_original=resolve_attachment_original,
        wait_timeout_s=10,
    )
    return "\n".join(contexts)


def paid_pages(world) -> list[int]:  # noqa: F811
    return [entry["pages"] for entry in world.ocr.accounting.ledger.entries()]


@pytest.mark.parametrize("pages", [4, 25])
async def test_only_scanned_pages_are_paid_for_and_keep_their_place(world, pages):  # noqa: F811
    status = await send(world, mixed_pdf(pages, scanned=(1, 3)))
    assert status["state"] in {"pending", "parsing"}
    status = await ended()
    assert (status["state"], status["page_count"], status["failure"]) == ("parsed", pages, None)
    assert "unread_pages" not in status
    assert paid_pages(world) == [2]
    texts = [product(world, status["request_id"], page).read_text() for page in range(pages)]
    assert "Digital resonance page 0" in texts[0] and "Digital resonance page 2" in texts[2]
    # The engine numbers the pages it received, 0 and 1.
    assert "synthetic resonance page 0" in texts[1] and "synthetic resonance page 1" in texts[3]
    found = search_attachment_chunks("s", "resonance", top_k=50)
    assert {hit["page_index"] for hit in found} == (set(range(pages)) if pages > 20 else set())


@pytest.mark.parametrize("failure", ["refused", "one page", "not configured"])
async def test_failed_ocr_keeps_the_text_and_names_the_unread_pages(world, monkeypatch, failure):  # noqa: F811
    transport = world.ocr.transport
    if failure == "refused":
        transport.status, transport.amount = "budget_exhausted", 0
        transport.missing = {0, 1}
    elif failure == "one page":
        transport.missing = {1}
    else:

        def unavailable():
            raise RuntimeError("no OCR service")

        monkeypatch.setattr("deeptutor.services.ocr.get_ocr_service", unavailable)
    await send(world, mixed_pdf(4, scanned=(1, 3)))
    status = await ended()
    assert (status["state"], status["page_count"]) == ("parsed", 4)
    assert status["failure"]["retryable"] is True
    assert status["unread_pages"] == ([3] if failure == "one page" else [1, 3])
    context = await turn(world)
    assert "Digital resonance page 0" in context and "Digital resonance page 2" in context
    assert ("第 4 页" if failure == "one page" else "第 2, 4 页") in context
    assert ("synthetic resonance page 0" in context) == (failure == "one page")

    # A retry pays again for the scanned pages only, and leaves no earlier product behind.
    monkeypatch.setattr("deeptutor.services.ocr.get_ocr_service", lambda: world.ocr)
    transport.status, transport.amount, transport.missing = "ok", 0.03, set()
    old = status["request_id"]
    await send(world, mixed_pdf(4, scanned=(1, 3)), request_id="again", retry_of=old)
    status = await ended()
    assert (status["request_id"], status["failure"]) == ("again", None)
    assert "unread_pages" not in status and "页没有" not in await turn(world)
    assert product(world, old) is None
    assert paid_pages(world)[-1] == (1 if failure == "one page" else 2)


async def partly_read(world) -> dict:  # noqa: F811
    """Pages 1, 3 and 22 of 25 are scanned; page 1 was recognized with a picture."""
    world.ocr.transport.missing = {1, 2}
    await send(world, mixed_pdf(25, scanned=(1, 3, 22)))
    status = await ended()
    assert status["unread_pages"] == [3, 22] and paid_pages(world) == [3]
    return status


async def retry(world, old: dict, request_id: str = "again") -> dict:  # noqa: F811
    return await send(
        world,
        mixed_pdf(25, scanned=(1, 3, 22)),
        request_id=request_id,
        retry_of=old["request_id"],
    )


def pictures(world) -> set[str]:  # noqa: F811
    return {path.name for path in world.store.root.rglob("*.png")}


async def test_the_read_pages_stay_in_use_until_a_retry_reads_more(world):  # noqa: F811
    old = await partly_read(world)
    assert len(pictures(world)) == 1
    world.ocr.transport.missing = {1}
    world.ocr.transport.gate.clear()
    try:
        status = await retry(world, old)
        async with asyncio.timeout(10):
            while len(world.ocr.transport.calls) < 2:
                await asyncio.sleep(0)
        attempt = attachment_parse_attempt(status)
        assert (attempt["request_id"], attempt["failure"]) == ("again", None)
        assert attempt["state"] in {"pending", "parsing"}
        # Readers still get the first result.
        assert (status["state"], status["request_id"]) == ("parsed", old["request_id"])
        pages = {hit["page_index"] for hit in search_attachment_chunks("s", "resonance", top_k=50)}
        assert pages == set(range(25)) - {3, 22}
        assert "第 4, 23 页" in await turn(world)
        with pytest.raises(ValueError):
            await retry(world, old, "in-another-tab")
    finally:
        world.ocr.transport.gate.set()
    status = await ended()
    assert (status["request_id"], status["unread_pages"]) == ("again", [22])
    assert paid_pages(world) == [3, 2]
    texts = [product(world, "again", page).read_text() for page in range(25)]
    assert "Digital resonance page 2 " in texts[2] and "synthetic resonance page 0" in texts[3]
    # The picture of the page read first moved along; nothing of the first attempt is left.
    first, second = sorted(pictures(world))
    assert product(world, old["request_id"], 1) is None
    assert old["request_id"] not in texts[1]
    assert sum(name in texts[1] for name in (first[2:], second[2:])) == 1
    pages = {hit["page_index"] for hit in search_attachment_chunks("s", "resonance", top_k=50)}
    assert pages == set(range(25)) - {22}

    world.ocr.transport.missing = set()
    await retry(world, status, "third")
    status = await ended()
    assert (status["request_id"], status["failure"]) == ("third", None)
    assert paid_pages(world) == [3, 2, 1]


@pytest.mark.parametrize("failure", ["refused", "not configured", "disk"])
async def test_a_failed_retry_changes_nothing(world, monkeypatch, failure):  # noqa: F811
    old = await partly_read(world)
    before = {path.name: path.read_bytes() for path in world.store.root.rglob("*parsed-*")}
    with monkeypatch.context() as patch:
        if failure == "refused":
            world.ocr.transport.status, world.ocr.transport.amount = "budget_exhausted", 0
            world.ocr.transport.missing = {0, 1}
        elif failure == "not configured":
            patch.setattr("deeptutor.services.ocr.get_ocr_service", lambda: 1 / 0)
        else:
            patch.setattr(
                "deeptutor.services.rag.attachments._retain_products",
                AsyncMock(side_effect=OSError("No space left on device")),
            )
            world.ocr.transport.missing = set()
        await retry(world, old)
        for _ in range(20 if failure == "disk" else 0):
            await refresh_attachment_parse("s", "d")
            await asyncio.sleep(0)
        if failure != "disk":
            status = await ended()
            for key in ("request_id", "state", "unread_pages", "page_count"):
                assert status[key] == old[key]
            assert status["failure"]["retryable"] and "retry" not in status
    after = {path.name: path.read_bytes() for path in world.store.root.rglob("*parsed-*")}
    assert after == before
    # Another retry works; after the full disk the finished one is simply taken.
    transport = world.ocr.transport
    transport.status, transport.amount, transport.missing = "ok", 0.03, set()
    if failure != "disk":
        await retry(world, old, "third")
    assert (await ended())["failure"] is None
    assert paid_pages(world)[-1] == 2


async def test_an_abandoned_retry_does_not_keep_an_inactive_document(world, monkeypatch):  # noqa: F811
    request_attachment_parse("s", "d")
    old = await partly_read(world)
    monkeypatch.setattr(world.ocr, "_schedule", lambda _key: None)
    await retry(world, old)
    options = {"now": 4e9, "activity_lookup": lambda _sid: 0.0, "attachment_store": world.store}
    assert await cleanup_inactive_attachment_products(**options) == 1
    assert not list(world.store.root.rglob("*parsed-*"))
    assert attachment_parse_attempt(attachment_parse_status("s", "d"))["needs_reparse"] is True


async def test_a_retry_with_an_unknown_charge_is_continued_not_repeated(world):  # noqa: F811
    old = await partly_read(world)
    world.ocr.transport.amount, world.ocr.transport.missing = None, {0, 1}
    await retry(world, old)
    assert (await ended())["unread_pages"] == [3, 22]
    world.ocr.transport.amount, world.ocr.transport.missing = 0.03, set()
    await retry(world, old, "third")
    after = await ended()
    # Asking for the unknown charge repeats a call under its own key; there is no third key.
    assert len({call["client_job_id"] for call in world.ocr.transport.calls}) == 2
    assert (after["request_id"], after["failure"]) == ("again", None)


async def test_the_page_sees_the_unread_pages_and_a_running_retry(world, monkeypatch):  # noqa: F811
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
    old = await partly_read(world)
    app = FastAPI()
    app.include_router(router, prefix="/files/attachments")
    path = "/files/attachments/s/d/parse"
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://offline") as client:
        shown = (await client.get(path)).json()
        assert (shown["state"], shown["unread_pages"]) == ("parsed", [3, 22])
        assert shown["failure"]["retryable"] is True
        world.ocr.transport.gate.clear()
        world.ocr.transport.missing = {0}
        retrying = asyncio.create_task(
            client.post(
                f"{path}/retry",
                json={"request_id": "again", "retry_of": old["request_id"], "turn_id": "t"},
            )
        )
        async with asyncio.timeout(10):
            while len(world.ocr.transport.calls) < 2:
                await asyncio.sleep(0)
        shown = (await client.get(path)).json()
        assert shown["state"] in {"pending", "parsing"} and shown["request_id"] == "again"
        world.ocr.transport.gate.set()
        last = json.loads((await retrying).text.splitlines()[-1])["metadata"]
    assert (last["phase"], last["unread_pages"], last["request_id"]) == ("parsed", [3], "again")


async def test_a_later_turn_still_names_the_unread_pages(world, monkeypatch):  # noqa: F811
    await partly_read(world)
    shown = []
    await parse_attachment_records(
        [],
        attachment_store=world.store,
        session_id="s",
        document_texts=[],
        attachment_is_image=attachment_is_image,
        resolve_attachment_original=resolve_attachment_original,
        on_progress=lambda aid, state, _message, detail: shown.append((aid, state, detail)),
        wait_for_earlier=False,
    )
    ((aid, state, detail),) = shown
    assert (aid, state, detail["unread_pages"]) == ("d", "parsed", [3, 22])


async def test_a_long_document_stays_searchable_when_ocr_fails(world):  # noqa: F811
    world.ocr.transport.status = "timeout"
    world.ocr.transport.missing = {0}
    await send(world, mixed_pdf(25, scanned=(5,)))
    status = await ended()
    assert (status["state"], status["unread_pages"]) == ("parsed", [5])
    found = search_attachment_chunks("s", "digital resonance", top_k=50)
    assert {hit["page_index"] for hit in found} == set(range(25)) - {5}
    assert "第 6 页" in await turn(world)


async def test_the_local_text_survives_a_restart_and_a_lost_ocr_task(world, monkeypatch):  # noqa: F811
    monkeypatch.setattr(world.ocr, "_schedule", lambda _key: None)
    status = await send(world, mixed_pdf(3, scanned=(2,)))
    assert status["state"] == "pending"
    retention.discard_tasks(
        world.ocr.root, [task.key for task in retention.stored_tasks(world.ocr.root)]
    )
    status = await ended()
    assert (status["state"], status["unread_pages"]) == ("parsed", [2])
    assert status["failure"]["code"] == "not_found"
    assert "Digital resonance page 1" in await turn(world)


async def test_a_file_scanned_throughout_still_fails_as_a_whole(world):  # noqa: F811
    world.ocr.transport.status = "timeout"
    world.ocr.transport.missing = {0, 1}
    await send(world, mixed_pdf(2, scanned=(0, 1)))
    assert (await ended())["state"] == "failed"


async def test_reading_again_after_cleanup_forgets_the_old_gaps(world):  # noqa: F811
    request_attachment_parse("s", "d")
    world.ocr.transport.missing = {0}
    await send(world, mixed_pdf(3, scanned=(1,)))
    assert (await ended())["unread_pages"] == [1]
    options = {"now": 4e9, "activity_lookup": lambda _sid: 0.0, "attachment_store": world.store}
    assert await cleanup_inactive_attachment_products(**options) == 1
    assert "unread_pages" not in attachment_parse_status("s", "d")
    world.ocr.transport.missing = set()
    assert "synthetic resonance page 0" in await turn(world)
    assert attachment_parse_status("s", "d")["failure"] is None


async def test_a_picture_that_cannot_be_kept_does_not_cost_the_text(world, monkeypatch):  # noqa: F811
    put = world.store.put

    async def full(**kwargs):
        if kwargs["filename"].endswith(".png"):
            raise OSError("No space left on device")
        return await put(**kwargs)

    monkeypatch.setattr(world.store, "put", full)
    await send(world, mixed_pdf(1, scanned=(0,)))
    assert (await ended())["state"] == "parsed"
    context = await turn(world)
    assert "synthetic resonance page 0" in context
    assert "[The picture on page 1 could not be saved.]" in context and "ocr-asset" not in context


async def test_a_full_disk_while_keeping_the_text_loses_nothing_paid(world, monkeypatch):  # noqa: F811
    await send(world, mixed_pdf(1, scanned=(0,)))
    put = world.store.put

    async def full(**_kwargs):
        raise OSError("No space left on device")

    monkeypatch.setattr(world.store, "put", full)
    async with asyncio.timeout(10):
        while not world.ocr.accounting.ledger.entries():
            await asyncio.sleep(0)
    for _ in range(20):
        assert (await refresh_attachment_parse("s", "d"))["state"] in {"pending", "parsing"}
        await asyncio.sleep(0)
    monkeypatch.setattr(world.store, "put", put)
    assert (await ended())["state"] == "parsed"
    assert len(world.ocr.transport.calls) == 1


def restarted(world, monkeypatch) -> SqliteOcrService:  # noqa: F811
    """The OCR service of the next process, on the same stored tasks."""
    service = provider(world.ocr.root, FakeGradusOcr())
    monkeypatch.setattr("deeptutor.services.ocr.get_ocr_service", lambda: service)
    return service


def a_day_later() -> None:
    with attachments._database() as db:
        for path in ("$.started_at", "$.retry.started_at"):
            db.execute("UPDATE attachment_jobs SET snapshot=json_replace(snapshot, ?, 1)", (path,))


@pytest.mark.parametrize("interrupted", ["first attempt", "retry"])
@pytest.mark.parametrize("scanned", [(1, 3, 22), tuple(range(25))])
async def test_an_attempt_interrupted_by_a_restart_goes_on_a_day_later(
    world,  # noqa: F811
    monkeypatch,
    interrupted,
    scanned,
):
    content = mixed_pdf(25, scanned=scanned)
    old = None
    if interrupted == "retry":
        world.ocr.transport.missing = {2}
        await send(world, content)
        old = await ended()
        assert len(old["unread_pages"]) == 1
    with monkeypatch.context() as patch:
        patch.setattr(world.ocr, "_schedule", lambda _key: None)  # The process ends here.
        options = {"request_id": "again", "retry_of": old["request_id"]} if old else {}
        await send(world, content, **options)
    service = restarted(world, monkeypatch)
    a_day_later()
    status = await ended()
    assert status["failure"]["code"] == "timeout" and service.transport.calls == []

    await send(world, content, request_id="later", retry_of=status["request_id"])
    status = await ended()
    assert (status["state"], status["failure"]) == ("parsed", None)
    assert "unread_pages" not in status and "synthetic resonance page 0" in str(
        product(world, status["request_id"], scanned[0]).read_text()
    )
    assert len(service.transport.calls) == 1
    # The new request made no second task, so nothing can be paid twice.
    assert len(retention.stored_tasks(world.ocr.root)) == (2 if old else 1)


@pytest.mark.parametrize("scanned", [(1, 3), (0, 1, 2, 3)])
async def test_a_result_that_came_after_the_time_limit_is_taken_not_paid_again(world, scanned):  # noqa: F811
    content = mixed_pdf(4, scanned=scanned)
    world.ocr.transport.gate.clear()
    try:
        await send(world, content)
        a_day_later()
        old = await ended()
        assert old["failure"]["code"] == "timeout"
    finally:
        world.ocr.transport.gate.set()
    async with asyncio.timeout(10):
        while not any(task.expires_at for task in retention.stored_tasks(world.ocr.root)):
            await asyncio.sleep(0)
    await send(world, content, request_id="later", retry_of=old["request_id"])
    status = await ended()
    assert (status["state"], status["failure"]) == ("parsed", None)
    assert paid_pages(world) == [len(scanned)] and len(world.ocr.transport.calls) == 1


async def test_a_charge_that_stays_unknown_is_never_doubled(world, monkeypatch):  # noqa: F811
    monkeypatch.setattr(attachments, "SETTLEMENT_WAIT_S", 0.5)
    content = mixed_pdf(2, scanned=(0, 1))
    world.ocr.transport.amount, world.ocr.transport.missing = None, {0, 1}
    await send(world, content)
    old = await ended()
    for request_id in ("second", "third"):
        await send(world, content, request_id=request_id, retry_of=old["request_id"])
        old = await ended()
        assert old["state"] == "failed" and old["failure"]["retryable"]
    assert len({call["client_job_id"] for call in world.ocr.transport.calls}) == 1
    # Once the charge is known, a retry can be paid.
    world.ocr.transport.amount, world.ocr.transport.missing = 0.03, set()
    await send(world, content, request_id="fourth", retry_of=old["request_id"])
    assert (await ended())["failure"] is None
    assert len({call["client_job_id"] for call in world.ocr.transport.calls}) == 1


async def test_a_turn_reads_the_pages_a_retry_just_replaced(world, monkeypatch):  # noqa: F811
    content = mixed_pdf(4, scanned=(1, 3))
    world.ocr.transport.missing = {1}
    await send(world, content)
    old = await ended()
    world.ocr.transport.missing = set()
    world.ocr.transport.gate.clear()
    await send(world, content, request_id="again", retry_of=old["request_id"])

    async def then_replaced(*args, **kwargs):
        status = await refresh_attachment_parse(*args, **kwargs)
        world.ocr.transport.gate.set()
        await ended()  # The status page takes the retry before this turn reads the files.
        return status

    monkeypatch.setattr(attachment_execution, "refresh_attachment_parse", then_replaced)
    context = await turn(world)
    assert "Digital resonance page 0" in context and "Digital resonance page 2" in context
    assert context.count("synthetic resonance") == 2 and "页没有" not in context
