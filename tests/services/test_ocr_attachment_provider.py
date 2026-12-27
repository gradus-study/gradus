# MIT-licensed project file (not derived from DeepTutor sources).
"""OCR of chat attachments, offline: durable conversion, budgets, assets and conversation retrieval."""

import asyncio
import base64
import errno
import io
import json
import os
import sqlite3
import sys
import threading
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pikepdf
import pytest

from deeptutor.services.ocr import provider as ocr_provider
from deeptutor.services.ocr.billing import LedgerAccounting, ServerBudget
from deeptutor.services.ocr.interface import OcrDocument, OcrError, OcrFailure, OcrRequest
from deeptutor.services.ocr.provider import SqliteOcrService
from deeptutor.services.ocr.retention import discard_billing_contexts, stored_tasks
from deeptutor.services.path_service import PathService
from deeptutor.services.rag import (
    attachment_parse_status,
    refresh_attachment_parse,
    request_attachment_parse,
    search_attachment_chunks,
    submit_attachment_parse,
)
from deeptutor.services.session.attachments import (
    attachment_is_image,
    resolve_attachment_original,
)
from deeptutor.services.storage.attachment_store import LocalDiskAttachmentStore


def pdf(pages):
    with pikepdf.Pdf.new() as document:
        for _ in range(pages):
            document.add_blank_page()
        out = io.BytesIO()
        document.save(out)
        return out.getvalue()


class FakeGradusOcr:
    def __init__(self):
        self.calls = []
        self.gate = threading.Event()
        self.gate.set()
        self.status = "ok"
        self.amount = 0.03
        self.missing = set()

    def run_job(self, pdfs, **kwargs):
        self.calls.append(kwargs)
        assert self.gate.wait(10)
        with pikepdf.Pdf.open(io.BytesIO(pdfs[0][1])) as source:
            pages = len(source.pages)
        if pages > kwargs["max_pages_per_call"]:
            # The service never splits a file over calls and answers HTTP 400.
            return SimpleNamespace(
                actual_usd=0.0, status="error", job_id=None, needs_reconcile=False, books={}
            )
        return SimpleNamespace(
            actual_usd=self.amount,
            status=self.status,
            job_id="fake-job",
            needs_reconcile=self.amount is None,
            books={
                pdfs[0][0]: {
                    "ocr_pages": {
                        "pages": [
                            {
                                "page_index": index,
                                "bbox_space": "norm1000",
                                "elements": [
                                    {
                                        "category": "text",
                                        "content": f"synthetic resonance page {index}",
                                        "bbox": [0, 0, 500, 500],
                                    },
                                    {"category": "formula", "content": "E=mc^2"},
                                    *(
                                        [{"category": "figure", "content": "circuit"}]
                                        if index == 0
                                        else []
                                    ),
                                ],
                            }
                            for index in range(pages)
                            if index not in self.missing
                        ]
                    },
                    "status": {"failed_page_indexes": list(self.missing)},
                }
            },
        )


def provider(root, transport, *, budget=None, max_pages=150, owner=None):
    return SqliteOcrService(
        root,
        accounting=LedgerAccounting(root / "spend.json"),
        budget=budget or ServerBudget(0.5, 1),
        transport=transport,
        token="fake-token",
        max_usd=0.5,
        max_usd_worst=1,
        max_pages=max_pages,
        owner=owner,
    )


def request(content, key="request-1", **kwargs):
    return OcrRequest(key, "opaque-scope", OcrDocument(content, "application/pdf"), **kwargs)


async def finish(service, key="request-1", scope="opaque-scope"):
    async with asyncio.timeout(60):
        while True:
            task = await service.get(key, billing_context=scope)
            if task.state in {"parsed", "failed"}:
                return task
            await asyncio.sleep(0.01)


@pytest.mark.asyncio
async def test_three_pages_states_assets_restart_and_idempotency(tmp_path):
    transport = FakeGradusOcr()
    transport.gate.clear()
    service = provider(tmp_path, transport)
    submitted = await service.submit(request(pdf(3)))
    assert submitted.state == "pending"
    async with asyncio.timeout(10):
        while (await service.get("request-1", billing_context="opaque-scope")).state != "parsing":
            await asyncio.sleep(0.01)
    transport.gate.set()
    task = await finish(service)
    assert task.state == "parsed"
    assert [p.page_index for p in task.result.pages] == [0, 1, 2]
    assert "resonance" in task.result.pages[2].markdown
    assert "$$\nE=mc^2\n$$" in task.result.pages[0].markdown
    asset = task.result.pages[0].elements[-1].asset_ref
    assert (
        await service.read_asset("request-1", asset, billing_context="opaque-scope")
    ).startswith(b"\x89PNG")
    restarted = provider(tmp_path, transport)
    assert await restarted.get("request-1", billing_context="opaque-scope") == task
    # Replay exactly the same persisted input, not a newly serialized PDF.
    with sqlite3.connect(tmp_path / "tasks.sqlite") as db:
        content = db.execute("SELECT content FROM tasks").fetchone()[0]
    await asyncio.gather(*(restarted.submit(request(content)) for _ in range(5)))
    assert len(transport.calls) == 1
    assert len(service.accounting.ledger.entries()) == 1
    with pytest.raises(OcrError) as caught:
        await service.submit(request(pdf(1)))
    assert caught.value.failure.code == "idempotency_conflict"
    with pytest.raises(OcrError) as caught:
        await service.get("request-1", billing_context="foreign")
    assert caught.value.failure.code == "not_found"


@pytest.mark.asyncio
@pytest.mark.parametrize("max_pages,count", [(150, 151), (2, 3)])
async def test_page_cap_before_any_paid_work(tmp_path, max_pages, count):
    transport = FakeGradusOcr()
    service = provider(tmp_path, transport, max_pages=max_pages)
    await service.submit(request(pdf(count)))
    task = await finish(service)
    assert task.state == "failed" and task.failure.code == "limit_exceeded"
    assert str(max_pages) in task.failure.message and "资料" not in task.failure.message
    assert task.billing.amount == 0 and transport.calls == []
    assert service.accounting.ledger.entries() == []


@pytest.mark.asyncio
async def test_only_the_pages_to_recognize_count_towards_the_cap(tmp_path):
    transport = FakeGradusOcr()
    service = provider(tmp_path, transport, max_pages=2)
    await service.submit(request(pdf(5), page_indexes=(0, 4)))
    assert (await finish(service)).state == "parsed"
    await service.submit(request(pdf(5), key="request-2", page_indexes=(0, 1, 4)))
    task = await finish(service, "request-2")
    assert (task.state, task.failure.code) == ("failed", "limit_exceeded")
    assert len(transport.calls) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("count", [60, 61, 150])
async def test_every_accepted_page_count_reaches_the_engine_in_one_call(tmp_path, count):
    transport = FakeGradusOcr()
    service = provider(tmp_path, transport)
    await service.submit(request(pdf(count)))
    task = await finish(service)
    assert task.state == "parsed" and len(task.result.pages) == count
    assert transport.calls[0]["max_pages_per_call"] == max(60, count)


@pytest.mark.asyncio
async def test_ocr_accepts_the_largest_file_that_can_be_uploaded(tmp_path, monkeypatch):
    from deeptutor.services.config.runtime_settings import get_chat_attachment_limits
    from deeptutor.services.ocr import factory

    monkeypatch.setattr(factory, "get_path_service", lambda: PathService(workspace_root=tmp_path))
    limit = get_chat_attachment_limits().max_file_bytes
    assert limit == factory.get_ocr_service().max_bytes == 80 * 1024 * 1024
    service = provider(tmp_path / "ocr", FakeGradusOcr())
    source, target = tmp_path / "scan.pdf", tmp_path / "pages.pdf"
    content = pdf(1)
    source.write_bytes(content + b"%" + bytes(limit - len(content) - 1))
    assert service._prepare(source, "application/pdf", None, target) == (1, (0,), False)
    with source.open("ab") as file:
        file.write(b"%")
    with pytest.raises(OcrError, match="80 MiB"):
        service._prepare(source, "application/pdf", None, target)


@pytest.mark.asyncio
async def test_a_failed_page_picture_keeps_the_paid_text(tmp_path, monkeypatch):
    from deeptutor.utils import pdf_backend

    def broken(*_args, **_kwargs):
        raise RuntimeError("renderer stopped")

    monkeypatch.setattr(pdf_backend, "render_page", broken)
    transport = FakeGradusOcr()
    service = provider(tmp_path, transport)
    await service.submit(request(pdf(2)))
    task = await finish(service)
    assert task.state == "parsed" and task.failure is None
    page = task.result.pages[0]
    assert "synthetic resonance page 0" in page.markdown and "circuit" in page.markdown
    assert "[The picture on page 1 could not be saved.]" in page.markdown
    assert page.quality.issues == ("missing_picture",)
    assert "ocr-asset" not in page.markdown


@pytest.mark.asyncio
async def test_a_retry_of_an_attempt_ocr_never_saw_is_accepted(tmp_path):
    service = provider(tmp_path, FakeGradusOcr())
    await service.submit(request(pdf(1), "second"), retry_of="refused-before-ocr")
    assert (await finish(service, "second")).state == "parsed"


def test_provider_default_page_cap_is_150(tmp_path):
    service = SqliteOcrService(
        tmp_path,
        accounting=LedgerAccounting(tmp_path / "spend.json"),
        budget=ServerBudget(0.5, 1),
        transport=FakeGradusOcr(),
        token="fake-token",
        max_usd=0.5,
        max_usd_worst=1,
    )
    assert service.max_pages == 150


@pytest.mark.asyncio
@pytest.mark.parametrize("cause", ["local_budget", "vendor_budget", "quota"])
async def test_budget_or_quota_failed_retry_new_attempt(tmp_path, cause):
    transport = FakeGradusOcr()

    class Quota:
        blocked = True

        def check(self, context):
            if self.blocked:
                raise OcrError(OcrFailure("quota_exceeded", "Quota exceeded.", True))

    quota = Quota()
    budget = ServerBudget(0, 0) if cause == "local_budget" else quota if cause == "quota" else None
    service = provider(tmp_path, transport, budget=budget)
    if cause == "vendor_budget":
        transport.status, transport.amount = "budget_exhausted", 0
    content = pdf(3)
    await service.submit(request(content))
    task = await finish(service)
    assert task.state == "failed" and task.failure.code == "quota_exceeded"
    assert task.failure.retryable
    service.budget = ServerBudget(0.5, 1)
    transport.status, transport.amount = "ok", 0.03
    await service.submit(request(content, "retry-1"), retry_of="request-1")
    task = await finish(service, "retry-1")
    assert task.state == "parsed"
    assert transport.calls[-1]["client_job_id"] != service._key("request-1", "opaque-scope")


@pytest.mark.asyncio
async def test_missing_pages_and_pending_billing_block_retry(tmp_path):
    transport = FakeGradusOcr()
    transport.missing = {1}
    transport.amount = None
    service = provider(tmp_path, transport)
    content = pdf(3)
    await service.submit(request(content))
    task = await finish(service)
    assert task.state == "failed"
    assert task.result.pages[1].quality.status == "missing"
    assert task.billing.state == "pending" and task.billing.amount is None
    assert task.expires_at is None
    with pytest.raises(OcrError):
        await service.submit(request(content, "retry-1"), retry_of="request-1")


@pytest.mark.asyncio
async def test_recover_pending_after_recreation(tmp_path, monkeypatch):
    transport = FakeGradusOcr()
    service = provider(tmp_path, transport)
    monkeypatch.setattr(service, "_schedule", lambda key: None)
    await service.submit(request(pdf(3)))
    restarted = provider(tmp_path, transport)
    assert (await finish(restarted)).state == "parsed"
    assert len(transport.calls) == 1


@pytest.mark.asyncio
async def test_immediate_selection_timeout_and_replay(tmp_path):
    transport = FakeGradusOcr()
    service = provider(tmp_path, transport)
    content = pdf(9)
    with pytest.raises(OcrError) as caught:
        await service.recognize(request(content))
    assert caught.value.failure.code == "limit_exceeded" and not transport.calls
    task = await service.recognize(request(content, page_indexes=(1, 4, 8)), timeout_s=10)
    assert task.state == "parsed"
    assert task.result.page_count == 9
    assert [p.page_index for p in task.result.pages] == [1, 4, 8]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "failure_kind",
    ["timeout", "connection", "server_error"],
)
async def test_transient_get_failure_preserves_state_and_later_success_parses(
    attachment_environment,
    monkeypatch,
    failure_kind,
):
    from deeptutor.services.ocr.interface import OcrError, OcrFailure

    # OcrService implementations report outages as these; raw HTTP errors never cross.
    if failure_kind == "timeout":
        failure = TimeoutError("temporary timeout")
    elif failure_kind == "connection":
        failure = ConnectionError("temporary connection failure")
    else:
        failure = OcrError(
            OcrFailure("dependency_unavailable", "temporary server failure", True), "r1"
        )

    class Service:
        lookups = 0

        async def submit(self, request, *, retry_of=None):
            del retry_of
            return SimpleNamespace(
                request_id=request.request_id,
                state="pending",
                failure=None,
                result=None,
            )

        async def get(self, request_id, *, billing_context):
            del billing_context
            self.lookups += 1
            if self.lookups == 1:
                raise failure
            return SimpleNamespace(
                request_id=request_id,
                state="parsed",
                failure=None,
                result=SimpleNamespace(
                    page_count=1,
                    pages=[
                        SimpleNamespace(page_index=0, markdown="parsed after retry", elements=[])
                    ],
                ),
            )

    service = Service()
    monkeypatch.setattr("deeptutor.services.ocr.get_ocr_service", lambda: service)
    initial = await submit_attachment_parse(
        "transient",
        "doc",
        filename="scan.pdf",
        content=pdf(1),
        media_type="application/pdf",
        request_id="transient-request",
        ocr=service,
    )
    assert initial["state"] == "pending"

    after_failure = await refresh_attachment_parse(
        "transient", "doc", ocr=service, attachment_store=attachment_environment
    )
    assert after_failure["state"] == "pending"
    assert after_failure["failure"] is None

    after_recovery = await refresh_attachment_parse(
        "transient", "doc", ocr=service, attachment_store=attachment_environment
    )
    assert after_recovery["state"] == "parsed"
    assert service.lookups == 2


@pytest.mark.asyncio
async def test_total_attachment_parse_wait_limit_marks_failed(attachment_environment, monkeypatch):
    service = SimpleNamespace(
        submit=AsyncMock(
            return_value=SimpleNamespace(
                request_id="expired",
                state="pending",
                failure=None,
                result=None,
            )
        ),
        get=AsyncMock(),
    )
    monkeypatch.setenv("DEEPTUTOR_ATTACHMENT_PARSE_MAX_WAIT_S", "10")
    monkeypatch.setattr("deeptutor.services.rag.attachments.time.time", lambda: 0)
    await submit_attachment_parse(
        "expired",
        "doc",
        filename="scan.pdf",
        content=pdf(1),
        media_type="application/pdf",
        request_id="expired",
        ocr=service,
    )
    monkeypatch.setattr("deeptutor.services.rag.attachments.time.time", lambda: 300)

    result = await refresh_attachment_parse("expired", "doc", ocr=service)
    assert result["state"] == "failed"
    assert result["failure"]["code"] == "timeout"
    service.get.assert_not_awaited()


@pytest.mark.asyncio
async def test_inactive_attachment_cleanup_preserves_original_and_reparses(
    attachment_environment,
):
    from deeptutor.services.rag import (
        cleanup_inactive_attachment_products,
        parse_attachment_records,
    )
    from tests.attachments import accept_attachment

    text = "long attachment cleanup resonance content for indexing and retrieval"
    document = pikepdf.Pdf.new()
    for page_index in range(21):
        page = document.add_blank_page()
        page.Resources = pikepdf.Dictionary(
            Font=pikepdf.Dictionary(
                F1=pikepdf.Dictionary(
                    Type=pikepdf.Name.Font,
                    Subtype=pikepdf.Name.Type1,
                    BaseFont=pikepdf.Name.Helvetica,
                )
            )
        )
        page.Contents = document.make_stream(
            f"BT /F1 12 Tf 20 200 Td ({text} page {page_index}) Tj ET".encode()
        )
    output = io.BytesIO()
    document.save(output)
    content = output.getvalue()

    now = 2_000_000_000.0
    last_active = {
        "inactive": now - 31 * 86400,
        "recent": now - 29 * 86400,
    }
    filename = "notes.pdf"
    for session_id in last_active:
        await accept_attachment(
            session_id=session_id,
            attachment_id="doc",
            filename=filename,
            data=content,
            mime_type="application/pdf",
        )
        assert attachment_parse_status(session_id, "doc")["state"] == "parsed"
        assert search_attachment_chunks(session_id, "resonance")

    inactive_original = attachment_environment.resolve_path(
        session_id="inactive", attachment_id="doc", filename=filename
    )
    inactive_products = tuple(inactive_original.parent.glob("doc_parsed-*"))
    recent_original = attachment_environment.resolve_path(
        session_id="recent", attachment_id="doc", filename=filename
    )
    recent_products = tuple(recent_original.parent.glob("doc_parsed-*"))
    assert inactive_original.is_file() and inactive_products
    assert recent_original.is_file() and recent_products

    cleaned = await cleanup_inactive_attachment_products(
        now=now,
        retention_days=30,
        activity_lookup=lambda session_id: last_active[session_id],
        attachment_store=attachment_environment,
    )

    assert cleaned == 1
    inactive_status = attachment_parse_status("inactive", "doc")
    assert inactive_status["state"] == "pending"
    assert inactive_status["needs_reparse"] is True
    assert inactive_original.is_file()
    assert not tuple(inactive_original.parent.glob("doc_parsed-*"))
    assert search_attachment_chunks("inactive", "resonance") == []

    ocr = SimpleNamespace(get=AsyncMock(side_effect=AssertionError("must not poll placeholder")))
    pending = await refresh_attachment_parse(
        "inactive",
        "doc",
        ocr=ocr,
        attachment_store=attachment_environment,
    )
    assert pending["state"] == "pending"
    assert pending["needs_reparse"] is True
    ocr.get.assert_not_awaited()

    recent_status = attachment_parse_status("recent", "doc")
    assert recent_status["state"] == "parsed"
    assert recent_original.is_file()
    assert all(path.is_file() for path in recent_products)
    assert search_attachment_chunks("recent", "resonance")

    records, _ = await parse_attachment_records(
        [{"id": "doc", "filename": filename}],
        session_id="inactive",
        attachment_store=attachment_environment,
        document_texts=[],
        attachment_is_image=attachment_is_image,
        resolve_attachment_original=resolve_attachment_original,
        wait_timeout_s=1,
    )
    reparsed = attachment_parse_status("inactive", "doc")
    assert records[0]["parse_state"] == "parsed"
    assert reparsed["state"] == "parsed"
    assert not reparsed.get("needs_reparse")
    assert search_attachment_chunks("inactive", "resonance")


@pytest.mark.asyncio
async def test_retry_api_uses_new_attempt_and_streams_browser_events(tmp_path, monkeypatch):
    import json
    from unittest.mock import AsyncMock

    from fastapi import FastAPI
    from httpx import ASGITransport, AsyncClient

    from deeptutor.api.routers.attachments import router

    paths = PathService(workspace_root=tmp_path / "data")
    monkeypatch.setattr("deeptutor.services.rag.attachments.get_path_service", lambda: paths)
    transport = FakeGradusOcr()
    service = provider(tmp_path / "ocr", transport, budget=ServerBudget(0, 0))
    store = LocalDiskAttachmentStore(tmp_path / "attachments")
    monkeypatch.setattr("deeptutor.services.ocr.get_ocr_service", lambda: service)
    monkeypatch.setattr(
        "deeptutor.services.session.attachments.get_attachment_store", lambda: store
    )
    monkeypatch.setattr("deeptutor.services.storage.get_attachment_store", lambda: store)
    monkeypatch.setattr(
        "deeptutor.api.routers.attachments.attachments_open", lambda owner: owner == "session-a"
    )
    monkeypatch.setattr(
        "deeptutor.services.session.ports.session_reader",
        lambda: SimpleNamespace(get_turn=AsyncMock(return_value={"session_id": "session-a"})),
    )
    content = pdf(3)
    await store.put(session_id="session-a", attachment_id="doc", filename="notes.pdf", data=content)
    request_attachment_parse("session-a", "doc")
    initial = await submit_attachment_parse(
        "session-a",
        "doc",
        filename="notes.pdf",
        content=content,
        media_type="application/pdf",
        ocr=service,
    )
    async with asyncio.timeout(15):
        while True:
            old = await refresh_attachment_parse(
                "session-a", "doc", ocr=service, attachment_store=store
            )
            if old["state"] == "failed":
                break
            await asyncio.sleep(0.01)
    assert old["failure"]["retryable"]
    service.budget = ServerBudget(0.5, 1)
    app = FastAPI()
    app.include_router(router, prefix="/files/attachments")
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://offline") as client:
        response = await client.post(
            "/files/attachments/session-a/doc/parse/retry",
            json={"request_id": "retry-1", "retry_of": initial["request_id"], "turn_id": "turn-a"},
        )
        assert response.status_code == 200
        events = [json.loads(line) for line in response.text.splitlines()]
        assert events[0]["metadata"]["phase"] == "pending"
        assert events[-1]["metadata"]["phase"] == "parsed"
        assert all(event["protocol_version"] == "8.0" for event in events)
        assert all(event["metadata"]["request_id"] == "retry-1" for event in events)
        assert all(event["turn_id"] == "turn-a" for event in events)
        status = await client.get("/files/attachments/session-a/doc/parse")
        assert status.json()["request_id"] == "retry-1" and status.json()["state"] == "parsed"
        # The same explicit retry key replays; it cannot create another billed invocation.
        replay = await client.post(
            "/files/attachments/session-a/doc/parse/retry",
            json={"request_id": "retry-1", "retry_of": initial["request_id"], "turn_id": "turn-a"},
        )
        assert replay.status_code == 200 and len(transport.calls) == 1
        denied = await client.post(
            "/files/attachments/session-a/doc/parse/retry",
            json={"request_id": "retry-2", "retry_of": "retry-1", "turn_id": "turn-a"},
        )
        assert denied.status_code == 409


class SequencedAttachmentOcr:
    def __init__(self, *, whole_document=False):
        self.calls = []
        self.started = [threading.Event(), threading.Event()]
        self.release = [threading.Event(), threading.Event()]
        self.whole_document = whole_document
        self.lock = threading.Lock()

    def run_job(self, pdfs, **_kwargs):
        with self.lock:
            index = len(self.calls)
            self.calls.append(pdfs[0][1])
        self.started[index].set()
        assert self.release[index].wait(10)
        with pikepdf.Pdf.open(io.BytesIO(pdfs[0][1])) as document:
            pages = len(document.pages)
        partial = index == 0 and not self.whole_document and pages == 2
        digest = pdfs[0][0]
        return SimpleNamespace(
            actual_usd=0.03,
            status="partial" if partial else "ok",
            job_id=f"synthetic-job-{index}",
            needs_reconcile=False,
            books={
                digest: {
                    "ocr_pages": {
                        "pages": [
                            {
                                "page_index": 0,
                                "elements": [
                                    {
                                        "category": "text",
                                        "content": (
                                            "FIRST_ATTEMPT_PAGE_1"
                                            if index == 0
                                            else "SECOND_ATTEMPT_PAGE_2"
                                        ),
                                    }
                                ],
                            }
                        ]
                    },
                    "status": {"failed_page_indexes": [1] if partial else []},
                }
            },
        )


def attachment_retry_app(tmp_path, monkeypatch, transport):
    from fastapi import FastAPI
    from unittest.mock import AsyncMock

    from deeptutor.api.routers import attachments as router

    paths = PathService(workspace_root=tmp_path / "data")
    store = LocalDiskAttachmentStore(tmp_path / "attachments")
    service = provider(tmp_path / "ocr", transport)
    monkeypatch.setattr("deeptutor.services.rag.attachments.get_path_service", lambda: paths)
    monkeypatch.setattr("deeptutor.services.ocr.get_ocr_service", lambda: service)
    monkeypatch.setattr(
        "deeptutor.services.session.attachments.get_attachment_store", lambda: store
    )
    monkeypatch.setattr("deeptutor.services.storage.get_attachment_store", lambda: store)
    monkeypatch.setattr(router, "attachments_open", lambda owner: owner == "session-a")
    monkeypatch.setattr(
        "deeptutor.services.session.ports.session_reader",
        lambda: SimpleNamespace(get_turn=AsyncMock(return_value={"session_id": "session-a"})),
    )
    app = FastAPI()
    app.include_router(router.router, prefix="/files/attachments")
    return service, store, app


async def upload_for_recognition(service):
    from tests.attachments import accept_attachment

    content = pdf(1 if getattr(service.transport, "whole_document", False) else 2)
    await accept_attachment(
        session_id="session-a",
        attachment_id="doc",
        filename="notes.pdf",
        data=content,
        mime_type="application/pdf",
    )
    status = attachment_parse_status("session-a", "doc")
    assert status is not None
    return status


async def refresh_until_terminal(service, store):
    async with asyncio.timeout(10):
        while True:
            status = await refresh_attachment_parse(
                "session-a", "doc", ocr=service, attachment_store=store
            )
            if status and status["state"] in {"parsed", "failed"}:
                return status
            await asyncio.sleep(0)


async def post_attachment_retry(client, transport, request_id):
    response = asyncio.create_task(
        client.post(
            "/files/attachments/session-a/doc/parse/retry",
            json={"request_id": "retry-1", "retry_of": request_id, "turn_id": "turn-a"},
        )
    )
    assert await asyncio.to_thread(transport.started[1].wait, 10)
    transport.release[1].set()
    return await response


async def tutor_attachment_text(store):
    from deeptutor.services.rag import parse_attachment_records

    records, contexts = await parse_attachment_records(
        [{"id": "doc", "filename": "notes.pdf"}],
        session_id="session-a",
        attachment_store=store,
        document_texts=[],
        attachment_is_image=attachment_is_image,
        resolve_attachment_original=resolve_attachment_original,
    )
    return records[0], contexts[0]


def attachment_product_texts(tmp_path):
    return [path.read_text(encoding="utf-8") for path in (tmp_path / "attachments").rglob("*.md")]


def hold_late_old_result(service, store, request_id):
    from types import SimpleNamespace

    entered, release = asyncio.Event(), asyncio.Event()
    original_get = service.get
    first = True

    async def delayed_answer(key, *, billing_context):
        nonlocal first
        if key == request_id and first:
            first = False
            return SimpleNamespace(
                request_id=key,
                state="parsed",
                failure=None,
                result=SimpleNamespace(
                    page_count=2,
                    pages=[
                        SimpleNamespace(page_index=0, markdown="LATE_OLD_RESULT", elements=()),
                        SimpleNamespace(page_index=1, markdown="LATE_OLD_PAGE_2", elements=()),
                    ],
                ),
            )
        return await original_get(key, billing_context=billing_context)

    original_put = store.put

    async def paused_put(**kwargs):
        if b"LATE_OLD_RESULT" in kwargs["data"]:
            entered.set()
            await release.wait()
        return await original_put(**kwargs)

    service.get = delayed_answer
    store.put = paused_put
    return entered, release


async def pause_session_deletion(session_id, monkeypatch):
    from deeptutor.services.rag import session_deletion_consumer
    from deeptutor.services.session.events import SessionDeleted, SessionScope

    deletion_paused, finish_deletion = threading.Event(), threading.Event()
    calls = 0

    def hold_deletion_cleanup(_scopes):
        nonlocal calls
        calls += 1
        if calls == 1:
            deletion_paused.set()
            assert finish_deletion.wait(10)

    monkeypatch.setattr("deeptutor.services.ocr.discard_ocr_scopes", hold_deletion_cleanup)
    deletion = asyncio.create_task(
        asyncio.to_thread(
            session_deletion_consumer(SessionScope(user_id="u", workspace_id="w")),
            SessionDeleted(
                event_id="delete-late-parse",
                session_id=session_id,
                user_id="u",
                workspace_id="w",
                occurred_at="2026-12-20T00:00:00Z",
            ),
        )
    )
    assert await asyncio.to_thread(deletion_paused.wait, 10)
    return finish_deletion, deletion


class MismatchedAttemptOcr:
    def __init__(self, reported_request_id):
        self.reported_request_id = reported_request_id
        self.retry_of = None

    async def submit(self, request, *, retry_of=None):
        self.retry_of = retry_of
        return SimpleNamespace(
            request_id=self.reported_request_id,
            state="parsing",
            failure=None,
            result=None,
        )


@pytest.mark.asyncio
async def test_an_ocr_response_for_another_request_cannot_replace_the_uploaded_attempt(
    tmp_path, monkeypatch
):
    paths = PathService(workspace_root=tmp_path / "data")
    monkeypatch.setattr("deeptutor.services.rag.attachments.get_path_service", lambda: paths)
    store = LocalDiskAttachmentStore(tmp_path / "attachments")
    content = pdf(1)
    await store.put(
        session_id="session-a",
        attachment_id="doc",
        filename="notes.pdf",
        data=content,
        mime_type="application/pdf",
    )
    request_attachment_parse("session-a", "doc")
    ocr = MismatchedAttemptOcr("another-request")
    status = await submit_attachment_parse(
        "session-a",
        "doc",
        filename="notes.pdf",
        content=content,
        media_type="application/pdf",
        request_id="requested-attempt",
        ocr=ocr,
    )
    assert (status["request_id"], status["state"]) == ("requested-attempt", "pending")


@pytest.mark.asyncio
async def test_an_ocr_response_cannot_record_a_retry_under_its_previous_request_id(
    tmp_path, monkeypatch
):
    transport = SequencedAttachmentOcr()
    transport.release[0].set()
    service, store, _app = attachment_retry_app(tmp_path, monkeypatch, transport)
    initial = await upload_for_recognition(service)
    assert await asyncio.to_thread(transport.started[0].wait, 10)
    previous = await refresh_until_terminal(service, store)
    assert previous["state"] == "parsed" and previous["unread_pages"] == [1]

    wrong_ocr = MismatchedAttemptOcr(initial["request_id"])
    status = await submit_attachment_parse(
        "session-a",
        "doc",
        filename="notes.pdf",
        content=store.resolve_path(
            session_id="session-a", attachment_id="doc", filename="notes.pdf"
        ),
        media_type="application/pdf",
        request_id="retry-1",
        retry_of=initial["request_id"],
        ocr=wrong_ocr,
    )
    durable = attachment_parse_status("session-a", "doc")
    assert wrong_ocr.retry_of == initial["request_id"]
    assert status["request_id"] == initial["request_id"]
    assert durable["retry"]["request_id"] == "retry-1"
    assert durable["retry"]["state"] == "pending"


@pytest.mark.asyncio
async def test_a_retry_replaces_partial_recognition_in_the_attachment_api_and_tutor_text(
    tmp_path, monkeypatch
):
    from httpx import ASGITransport, AsyncClient

    transport = SequencedAttachmentOcr()
    transport.release[0].set()
    service, store, app = attachment_retry_app(tmp_path, monkeypatch, transport)
    initial = await upload_for_recognition(service)
    assert await asyncio.to_thread(transport.started[0].wait, 10)
    status = await refresh_until_terminal(service, store)
    assert status["failure"]["retryable"] and status["unread_pages"] == [1]

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://offline") as client:
        response = await post_attachment_retry(client, transport, initial["request_id"])
        assert response.status_code == 200
        page = (await client.get("/files/attachments/session-a/doc/parse")).json()

    record, text = await tutor_attachment_text(store)
    assert (page["request_id"], page["state"]) == ("retry-1", "parsed")
    assert record["parse_request_id"] == "retry-1"
    assert "FIRST_ATTEMPT_PAGE_1" in text and "SECOND_ATTEMPT_PAGE_2" in text
    products = "\n".join(attachment_product_texts(tmp_path))
    assert "FIRST_ATTEMPT_PAGE_1" in products and "SECOND_ATTEMPT_PAGE_2" in products


@pytest.mark.asyncio
async def test_a_late_first_attempt_cannot_replace_the_completed_retry(tmp_path, monkeypatch):
    from httpx import ASGITransport, AsyncClient

    transport = SequencedAttachmentOcr()
    transport.release[0].set()
    service, store, app = attachment_retry_app(tmp_path, monkeypatch, transport)
    initial = await upload_for_recognition(service)
    assert await asyncio.to_thread(transport.started[0].wait, 10)
    entered, release = hold_late_old_result(service, store, initial["request_id"])
    old_refresh = asyncio.create_task(
        refresh_attachment_parse("session-a", "doc", ocr=service, attachment_store=store)
    )
    await entered.wait()
    status = await refresh_until_terminal(service, store)
    assert status["unread_pages"] == [1]

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://offline") as client:
        assert (
            await post_attachment_retry(client, transport, initial["request_id"])
        ).status_code == 200
        release.set()
        await old_refresh
        page = (await client.get("/files/attachments/session-a/doc/parse")).json()

    record, text = await tutor_attachment_text(store)
    assert (page["request_id"], page["state"]) == ("retry-1", "parsed")
    assert record["parse_request_id"] == "retry-1"
    assert "FIRST_ATTEMPT_PAGE_1" in text and "SECOND_ATTEMPT_PAGE_2" in text
    assert "LATE_OLD_RESULT" not in text
    products = "\n".join(attachment_product_texts(tmp_path))
    assert "FIRST_ATTEMPT_PAGE_1" in products and "SECOND_ATTEMPT_PAGE_2" in products
    assert "LATE_OLD_RESULT" not in products


@pytest.mark.asyncio
async def test_a_late_parse_result_does_not_restore_a_deleted_conversation(tmp_path, monkeypatch):
    from types import SimpleNamespace

    transport = SequencedAttachmentOcr(whole_document=True)
    transport.release[0].set()
    service, store, _app = attachment_retry_app(tmp_path, monkeypatch, transport)
    await upload_for_recognition(service)
    assert await asyncio.to_thread(transport.started[0].wait, 10)

    entered, release = asyncio.Event(), asyncio.Event()

    async def delayed_answer(request_id, *, billing_context):
        entered.set()
        await release.wait()
        return SimpleNamespace(
            request_id=request_id,
            state="parsed",
            failure=None,
            result=SimpleNamespace(
                page_count=1,
                pages=[SimpleNamespace(page_index=0, markdown="LATE_AFTER_DELETE", elements=())],
            ),
        )

    monkeypatch.setattr(service, "get", delayed_answer)
    late_refresh = asyncio.create_task(
        refresh_attachment_parse("session-a", "doc", ocr=service, attachment_store=store)
    )
    await entered.wait()

    finish_deletion, deletion = await pause_session_deletion("session-a", monkeypatch)
    await store.delete_session("session-a")
    release.set()
    await late_refresh
    assert attachment_product_texts(tmp_path) == []
    finish_deletion.set()
    await deletion
    assert attachment_parse_status("session-a", "doc") is None
    assert (
        store.resolve_path(session_id="session-a", attachment_id="doc", filename="notes.pdf")
        is None
    )
    assert search_attachment_chunks("session-a", "LATE_AFTER_DELETE") == []


@pytest.mark.asyncio
@pytest.mark.parametrize("pages", [3, 20, 40])
async def test_evidence_page_products_chunks_isolation_and_deletion(tmp_path, monkeypatch, pages):
    from deeptutor.services.rag import session_deletion_consumer
    from deeptutor.services.session.events import SessionDeleted, SessionScope

    paths = PathService(workspace_root=tmp_path / "data")
    monkeypatch.setattr("deeptutor.services.rag.attachments.get_path_service", lambda: paths)
    service = provider(tmp_path / "ocr", FakeGradusOcr())
    store = LocalDiskAttachmentStore(tmp_path / "attachments")
    content = pdf(pages)
    await store.put(session_id="session-a", attachment_id="doc", filename="notes.pdf", data=content)
    request_attachment_parse("session-a", "doc")
    initial = await submit_attachment_parse(
        "session-a",
        "doc",
        filename="notes.pdf",
        content=content,
        media_type="application/pdf",
        ocr=service,
    )
    assert initial["state"] == "pending"
    async with asyncio.timeout(15):
        while True:
            status = await refresh_attachment_parse(
                "session-a", "doc", ocr=service, attachment_store=store
            )
            if status["state"] in {"parsed", "failed"}:
                break
            await asyncio.sleep(0.01)
    assert status["state"] == "parsed"
    path = next((tmp_path / "attachments").rglob("*-p2.md"))
    assert "resonance page 2" in path.read_text()
    found = search_attachment_chunks("session-a", "resonance")
    assert bool(found) == (pages > 20)
    assert search_attachment_chunks("session-other", "resonance") == []
    assert next((tmp_path / "attachments").rglob("*.png")).read_bytes().startswith(b"\x89PNG")
    if pages == 40:
        from unittest.mock import AsyncMock

        from deeptutor.adapters.tm_service.retrieval_grant import (
            RetrievalGrantSigner,
            RetrievalGrantVerifier,
        )
        from deeptutor.adapters.tm_service.retrieval_search_v5_contract import (
            RetrievalSearchV5Request,
        )
        from deeptutor.adapters.tm_service.retrieval_service import TmRetrievalService

        secret = "offline-retrieval-secret"
        signer = RetrievalGrantSigner(secret)
        retrieval = TmRetrievalService(
            RetrievalGrantVerifier(secret),
            SimpleNamespace(search=AsyncMock(return_value={"sources": []})),
            course_books=SimpleNamespace(books_for_turn=lambda *args: []),
        )
        monkeypatch.setattr(
            "deeptutor.services.session.ports.session_reader",
            lambda: SimpleNamespace(
                list_turn_attachments=AsyncMock(
                    return_value=[{"session_id": "session-a", "attachment_id": "doc"}]
                )
            ),
        )
        wire = RetrievalSearchV5Request(
            schema_version="dt.retrieval_search.v5",
            material_kind="from_student",
            user_id="test-admin",
            workspace="",
            turn_id="turn-a",
            kb_names=[],
            query="resonance",
            grant=signer.issue("test-admin", "", [], "turn-a", 60),
        )
        response = await retrieval.handle(wire)
        assert any(source.source_identity == "from_student" for source in response.sources)
        assert any("resonance" in source.text for source in response.sources)
    scope = SessionScope(user_id="u", workspace_id="w")
    event = SessionDeleted(
        event_id="delete-a",
        session_id="session-a",
        user_id="u",
        workspace_id="w",
        occurred_at="2026-12-20T00:00:00Z",
    )
    session_deletion_consumer(scope)(event)
    await store.delete_session("session-a")
    assert attachment_parse_status("session-a", "doc") is None
    assert search_attachment_chunks("session-a", "resonance") == []
    assert not path.exists()


@pytest.fixture
def attachment_environment(tmp_path, monkeypatch):
    paths = PathService(workspace_root=tmp_path / "data")
    monkeypatch.setattr("deeptutor.services.rag.attachments.get_path_service", lambda: paths)
    store = LocalDiskAttachmentStore(tmp_path / "attachments")
    monkeypatch.setattr(
        "deeptutor.services.session.attachments.get_attachment_store", lambda: store
    )
    monkeypatch.setattr("deeptutor.services.storage.get_attachment_store", lambda: store)
    return store


@pytest.mark.asyncio
@pytest.mark.parametrize("extension", ["txt", "docx", "pdf", "pptx"])
async def test_native_attachment_is_parsed_without_ocr(
    attachment_environment, monkeypatch, extension
):
    from deeptutor.services.rag import parse_attachment_records
    from tests.attachments import accept_attachment

    text = "Native resonance notes with enough readable text for this page."
    content = text.encode()
    if extension == "docx":
        from docx import Document

        document = Document()
        document.add_paragraph(text)
        out = io.BytesIO()
        document.save(out)
        content = out.getvalue()
    elif extension == "pptx":
        from pptx import Presentation

        document = Presentation()
        for _ in range(21):
            slide = document.slides.add_slide(document.slide_layouts[1])
            slide.shapes.title.text = text
        out = io.BytesIO()
        document.save(out)
        content = out.getvalue()
    elif extension == "pdf":
        with pikepdf.Pdf.new() as document:
            page = document.add_blank_page()
            page.Resources = pikepdf.Dictionary(
                Font=pikepdf.Dictionary(
                    F1=pikepdf.Dictionary(
                        Type=pikepdf.Name.Font,
                        Subtype=pikepdf.Name.Type1,
                        BaseFont=pikepdf.Name.Helvetica,
                    )
                )
            )
            page.Contents = document.make_stream(f"BT /F1 12 Tf 20 200 Td ({text}) Tj ET".encode())
            out = io.BytesIO()
            document.save(out)
            content = out.getvalue()

    def no_ocr():
        pytest.fail("Native attachments must never instantiate OCR")

    monkeypatch.setattr("deeptutor.services.ocr.get_ocr_service", no_ocr)
    filename = f"notes.{extension}"
    await accept_attachment(
        session_id="native", attachment_id="doc", filename=filename, data=content
    )
    status = attachment_parse_status("native", "doc")
    assert status["state"] == "parsed"
    assert status["page_count"] == (21 if extension == "pptx" else 1)
    records, contexts = await parse_attachment_records(
        [{"id": "doc", "filename": filename}],
        session_id="native",
        attachment_store=attachment_environment,
        document_texts=[],
        attachment_is_image=attachment_is_image,
        resolve_attachment_original=resolve_attachment_original,
    )
    assert records[0]["parse_state"] == "parsed"
    if extension == "pptx":
        assert not contexts
        assert search_attachment_chunks("native", "resonance")
    else:
        assert text in contexts[0]
        assert search_attachment_chunks("native", "resonance") == []
    assert (await refresh_attachment_parse("native", "doc"))["state"] == "parsed"


@pytest.mark.asyncio
@pytest.mark.parametrize("extension", ["ppt", "pptx"])
async def test_presentation_attachment_parses_with_supported_conversion(
    attachment_environment, monkeypatch, extension
):
    from types import SimpleNamespace

    from deeptutor.services.rag import attachments as attachment_module
    from deeptutor.services.rag import submit_attachment_parse

    converted = pdf(1)
    seen = {}

    async def render(data, filename, _cache_dir, *, wait):
        seen["source"] = (data, filename)
        return converted

    async def direct_to_thread(function, *args, **kwargs):
        return function(*args, **kwargs)

    async def retain(*_args, **_kwargs):
        return {"state": "parsed", "page_count": 1}

    async def native(filename, content):
        seen["converted"] = (filename, content)
        return ["Converted presentation text"]

    monkeypatch.setattr("deeptutor.services.office_preview.render_office_pdf", render)
    monkeypatch.setattr(attachment_module, "_native_pages", native)
    monkeypatch.setattr(attachment_module, "_retain_products", retain)
    monkeypatch.setattr(
        attachment_module,
        "asyncio",
        SimpleNamespace(to_thread=direct_to_thread, timeout=asyncio.timeout),
    )

    status = await submit_attachment_parse(
        "ppt",
        "deck",
        filename=f"deck.{extension}",
        media_type=(
            "application/vnd.ms-powerpoint"
            if extension == "ppt"
            else "application/vnd.openxmlformats-officedocument.presentationml.presentation"
        ),
        content=b"legacy presentation",
    )
    assert status["state"] == "parsed"
    assert status["page_count"] == 1
    if extension == "ppt":
        assert seen["source"] == (b"legacy presentation", "deck.ppt")
        assert seen["converted"] == ("converted.pdf", converted)
    else:
        assert "source" not in seen
        assert seen["converted"] == ("deck.pptx", b"legacy presentation")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "exception,code",
    [
        ("OfficePreviewUnavailable", "dependency_unavailable"),
        ("OfficePreviewTimeout", "timeout"),
        ("OfficePreviewBusy", "dependency_unavailable"),
        ("OfficePreviewConversionFailed", "invalid_document"),
        ("OfficePreviewInvalid", "invalid_document"),
    ],
)
async def test_ppt_conversion_failure_codes(attachment_environment, monkeypatch, exception, code):
    from deeptutor.services import office_preview

    async def render(*_args, **_kwargs):
        raise getattr(office_preview, exception)("private conversion detail")

    monkeypatch.setattr(office_preview, "render_office_pdf", render)
    status = await submit_attachment_parse(
        "ppt-failure",
        "deck",
        filename="deck.ppt",
        media_type="application/vnd.ms-powerpoint",
        content=b"legacy presentation",
    )
    assert status["state"] == "failed"
    assert status["failure"]["code"] == code
    assert status["failure"]["retryable"] is True
    assert attachment_parse_status("ppt-failure", "deck") == status


@pytest.mark.asyncio
@pytest.mark.parametrize("pages", [2, 21])
async def test_scanned_attachment_timeout_and_next_turn(
    attachment_environment, tmp_path, monkeypatch, pages
):
    from deeptutor.services.rag import parse_attachment_records
    from tests.attachments import accept_attachment

    transport = FakeGradusOcr()
    transport.gate.clear()
    service = provider(tmp_path / "ocr", transport)
    monkeypatch.setattr("deeptutor.services.ocr.get_ocr_service", lambda: service)
    await accept_attachment(
        session_id="scanned",
        attachment_id="doc",
        filename="scan.pdf",
        data=pdf(pages),
        mime_type="application/pdf",
    )
    progress = []
    monkeypatch.setenv("DEEPTUTOR_ATTACHMENT_PARSE_WAIT_S", "0.02")
    try:
        async with asyncio.timeout(2):
            records, contexts = await parse_attachment_records(
                [{"id": "doc", "filename": "scan.pdf", "extracted_text": "stale preview"}],
                session_id="scanned",
                attachment_store=attachment_environment,
                document_texts=["[File: scan.pdf]\nstale preview"],
                attachment_is_image=attachment_is_image,
                resolve_attachment_original=resolve_attachment_original,
                on_progress=lambda *args: progress.append(args),
            )
        assert records[0]["parse_state"] in {"pending", "parsing"}
        assert "extraction_error" not in records[0]
        assert "附件仍在解析中" in contexts[0]
        assert "stale preview" not in contexts[0]
        assert progress
    finally:
        transport.gate.set()
    # No new upload on the following turn: recover the existing task and its products.
    async with asyncio.timeout(15):
        records, contexts = await parse_attachment_records(
            [],
            session_id="scanned",
            attachment_store=attachment_environment,
            document_texts=[],
            attachment_is_image=attachment_is_image,
            resolve_attachment_original=resolve_attachment_original,
            wait_timeout_s=10,
        )
    assert records == []
    assert len(transport.calls) == 1
    assert attachment_parse_status("scanned", "doc")["state"] == "parsed"
    if pages > 20:
        assert search_attachment_chunks("scanned", "resonance")
        assert not contexts
    else:
        assert "resonance" in contexts[0]
    assert search_attachment_chunks("foreign-session", "resonance") == []


@pytest.mark.asyncio
async def test_attachment_execution_uses_injected_session_callbacks(tmp_path, monkeypatch):
    from unittest.mock import AsyncMock, Mock, call

    from deeptutor.services.rag import attachment_execution as execution

    original = tmp_path / "notes.txt"
    original.write_bytes(b"original notes")
    is_image = Mock(wraps=attachment_is_image)
    resolve_original = Mock(side_effect=[original, None])
    submit = AsyncMock(
        return_value={
            "request_id": "injected",
            "state": "parsed",
            "failure": None,
            "page_count": 0,
        }
    )
    monkeypatch.setattr(execution, "_session_records", lambda _: [])
    monkeypatch.setattr(execution, "attachment_parse_status", lambda *_: None)
    monkeypatch.setattr(execution, "submit_attachment_parse", submit)
    records, contexts = await execution.parse_attachment_records(
        [
            {"id": "mime-image", "filename": "picture", "mime_type": "image/png"},
            {"id": "extension-image", "filename": "picture.jpg"},
            {"id": "quote", "filename": "quote.txt", "type": "quote"},
            {"id": "doc", "filename": "notes.txt"},
            {"id": "missing", "filename": "missing.txt"},
        ],
        attachment_store=None,
        session_id="injected-session",
        document_texts=[],
        attachment_is_image=is_image,
        resolve_attachment_original=resolve_original,
    )
    assert is_image.call_count == 5
    assert resolve_original.call_args_list == [
        call("injected-session", "doc", "notes.txt"),
        call("injected-session", "missing", "missing.txt"),
    ]
    submit.assert_awaited_once_with(
        "injected-session",
        "doc",
        filename="notes.txt",
        content=tmp_path / "notes.txt",
        media_type="text/plain",
    )
    assert records[3]["parse_state"] == "parsed"
    assert all("parse_state" not in records[index] for index in (0, 1, 2, 4))
    assert contexts == []


@pytest.mark.asyncio
async def test_attachment_wait_budget_bounds_slow_refresh_for_entire_turn(monkeypatch):
    from unittest.mock import AsyncMock

    from deeptutor.services.rag import attachment_execution as execution

    status = {
        "request_id": "slow",
        "state": "parsing",
        "failure": None,
        "page_count": None,
    }

    loop = asyncio.get_running_loop()
    real_time, skipped = loop.time, 0.0
    monkeypatch.setattr(loop, "time", lambda: real_time() + skipped)

    async def slow_refresh(*args, **kwargs):
        nonlocal skipped
        skipped += 30  # The turn's time runs out while this query is blocked.
        await asyncio.sleep(60)
        pytest.fail("A turn must not wait for a blocked status query")

    refresh = AsyncMock(side_effect=slow_refresh)
    monkeypatch.setattr(execution, "_session_records", lambda _: [])
    monkeypatch.setattr(execution, "attachment_parse_status", lambda *_: status)
    monkeypatch.setattr(execution, "refresh_attachment_parse", refresh)
    # Far more than it takes to reach refresh on a slow machine; the clock then skips it.
    monkeypatch.setenv("DEEPTUTOR_ATTACHMENT_PARSE_WAIT_S", "30")
    async with asyncio.timeout(45):
        records, contexts = await execution.parse_attachment_records(
            [{"id": aid, "filename": f"{aid}.pdf"} for aid in ("first", "second")],
            attachment_store=None,
            session_id="slow",
            document_texts=[],
            attachment_is_image=attachment_is_image,
            resolve_attachment_original=resolve_attachment_original,
        )
    assert refresh.await_count == 1
    assert all(record["parse_state"] == "parsing" for record in records)
    assert len(contexts) == 2
    assert all("附件仍在解析中" in text for text in contexts)


@pytest.mark.asyncio
async def test_unreadable_native_attachment_fails_locally(attachment_environment, monkeypatch):
    from tests.attachments import accept_attachment

    def no_ocr():
        pytest.fail("Unreadable Office files cannot be sent to OCR")

    monkeypatch.setattr("deeptutor.services.ocr.get_ocr_service", no_ocr)
    await accept_attachment(
        session_id="unreadable", attachment_id="doc", filename="broken.docx", data=b"invalid"
    )
    status = await refresh_attachment_parse("unreadable", "doc")
    assert status["state"] == "failed"
    assert status["failure"]["code"] == "invalid_document"


@pytest.mark.asyncio
@pytest.mark.parametrize("typed_error", [True, False])
async def test_submit_exception_is_durable_failure_and_turn_continues(
    attachment_environment, monkeypatch, typed_error
):
    from unittest.mock import AsyncMock

    from deeptutor.services.rag import parse_attachment_records
    from tests.attachments import accept_attachment

    error = (
        OcrError(OcrFailure("dependency_unavailable", "OCR unavailable.", True))
        if typed_error
        else RuntimeError("secret transport diagnostics")
    )
    service = SimpleNamespace(submit=AsyncMock(side_effect=error))
    monkeypatch.setattr("deeptutor.services.ocr.get_ocr_service", lambda: service)
    await accept_attachment(
        session_id="submit-error",
        attachment_id="bad",
        filename="scan.pdf",
        data=pdf(1),
        mime_type="application/pdf",
    )
    status = attachment_parse_status("submit-error", "bad")
    assert status["state"] == "failed"
    assert status["failure"]["retryable"] is True
    assert "secret" not in status["failure"]["message"]
    await accept_attachment(
        session_id="submit-error",
        attachment_id="good",
        filename="good.txt",
        data=b"Usable native text",
    )
    records, contexts = await parse_attachment_records(
        [{"id": "bad", "filename": "scan.pdf"}, {"id": "good", "filename": "good.txt"}],
        session_id="submit-error",
        attachment_store=attachment_environment,
        document_texts=[],
        attachment_is_image=attachment_is_image,
        resolve_attachment_original=resolve_attachment_original,
    )
    assert records[0]["parse_state"] == "failed"
    assert records[0]["extraction_error"] == status["failure"]["message"]
    assert records[1]["parse_state"] == "parsed"
    assert len(contexts) == 1 and "Usable native text" in contexts[0]
    service.submit.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("typed_error", [True, False])
async def test_missing_ocr_task_is_failed_and_turn_continues(
    attachment_environment, monkeypatch, typed_error
):
    from unittest.mock import AsyncMock

    from deeptutor.services.rag import parse_attachment_records

    service = SimpleNamespace(
        submit=AsyncMock(
            return_value=SimpleNamespace(
                request_id="missing-task",
                state="pending",
                failure=None,
                result=None,
            )
        ),
        get=AsyncMock(
            side_effect=(
                OcrError(OcrFailure("not_found", "OCR task not found.", False))
                if typed_error
                else RuntimeError("secret diagnostics")
            )
        ),
    )
    monkeypatch.setattr("deeptutor.services.ocr.get_ocr_service", lambda: service)
    await submit_attachment_parse(
        "missing",
        "bad",
        filename="scan.pdf",
        content=pdf(1),
        media_type="application/pdf",
        request_id="missing-task",
    )
    records, contexts = await parse_attachment_records(
        [{"id": "bad", "filename": "scan.pdf"}],
        session_id="missing",
        attachment_store=attachment_environment,
        document_texts=[],
        attachment_is_image=attachment_is_image,
        resolve_attachment_original=resolve_attachment_original,
        wait_timeout_s=1,
    )
    status = attachment_parse_status("missing", "bad")
    assert records[0]["parse_state"] == status["state"] == "failed"
    assert status["failure"]["retryable"] is True
    assert status["failure"]["code"] == ("not_found" if typed_error else "dependency_unavailable")
    assert contexts == []
    service.submit.assert_awaited_once()
    assert await refresh_attachment_parse("missing", "bad") == status
    service.get.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("unread", [[], [1, 149]])
async def test_a_long_pdf_keeps_its_own_text_and_is_never_recognized(
    attachment_environment, monkeypatch, unread
):
    pages = ["Native text with enough readable characters to avoid OCR."] * 151
    for index in unread:
        pages[index] = ""

    async def read(*_args, **_kwargs):
        return pages

    def no_ocr():
        pytest.fail("A long PDF must not reach paid recognition")

    monkeypatch.setattr("deeptutor.utils.document_extractor.extract_native_pages_isolated", read)
    monkeypatch.setattr("deeptutor.services.ocr.get_ocr_service", no_ocr)
    status = await submit_attachment_parse(
        "page-limit",
        "doc",
        filename="native.pdf",
        content=b"synthetic PDF",
        media_type="application/pdf",
    )
    assert (status["state"], status["page_count"]) == ("parsed", 151)
    assert (status.get("unread_pages") or []) == unread
    if unread:
        assert status["failure"]["code"] == "limit_exceeded"
        assert status["failure"]["retryable"] is False


@pytest.mark.asyncio
@pytest.mark.parametrize("extension", ["ppt", "pptx"])
async def test_the_page_limit_of_pdfs_does_not_apply_to_slides(
    attachment_environment, monkeypatch, extension
):
    async def read(*_args, **_kwargs):
        return ["Slide text with enough readable characters to avoid OCR."] * 151

    async def render(*_args, **_kwargs):
        return b"converted PDF"

    monkeypatch.setattr("deeptutor.utils.document_extractor.extract_native_pages_isolated", read)
    monkeypatch.setattr("deeptutor.services.office_preview.render_office_pdf", render)
    status = await submit_attachment_parse(
        "slides", "deck", filename=f"deck.{extension}", content=b"slides", media_type=""
    )
    assert (status["state"], status["page_count"]) == ("parsed", 151)


def test_native_pages_fall_back_to_pypdf_inside_the_reading_process(monkeypatch):
    import pypdf

    from deeptutor.utils import document_extractor, pdf_backend

    def broken(*_args):
        raise RuntimeError("PDFium stopped")

    monkeypatch.setattr(pdf_backend, "page_texts", broken)
    page = SimpleNamespace(extract_text=lambda: "text")
    monkeypatch.setattr(pypdf, "PdfReader", lambda _: SimpleNamespace(pages=[page, page]))
    read = document_extractor.extract_native_pages
    assert read("n.pdf", b"x", max_bytes=10) == ["text", "text"]
    monkeypatch.setattr(pypdf, "PdfReader", broken)
    assert read("n.pdf", b"x", max_bytes=10) is None


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "error,code,retryable",
    [
        ("IsolatedWorkerCrashed", "dependency_unavailable", True),
        ("OSError", "dependency_unavailable", True),
        ("IsolatedWorkerBusy", "dependency_unavailable", True),
        ("CorruptDocumentError", "invalid_document", True),
        ("IsolatedWorkerTimeout", "timeout", True),
        ("DocumentTooLargeError", "invalid_document", False),
    ],
)
async def test_a_failed_reading_process_fails_the_attachment_and_never_parses_here(
    attachment_environment, monkeypatch, error, code, retryable
):
    from deeptutor.runtime import isolated_worker
    from deeptutor.utils import document_extractor, pdf_backend

    async def stopped(*_args, **_kwargs):
        if error == "OSError":
            raise OSError("cannot start another process")
        if not error.startswith("Isolated"):
            raise isolated_worker.IsolatedWorkerError(
                "n.pdf needs too much memory to read", remote_type=error
            )
        raise getattr(isolated_worker, error)("stopped")

    def forbidden(*_args, **_kwargs):
        pytest.fail("parsed in the service, or sent to paid OCR")

    monkeypatch.setattr(isolated_worker, "run_in_isolated_process", stopped)
    monkeypatch.setattr(pdf_backend, "page_texts", forbidden)
    monkeypatch.setattr(document_extractor, "extract_native_pages", forbidden)
    monkeypatch.setattr("deeptutor.services.ocr.get_ocr_service", forbidden)
    status = await submit_attachment_parse(
        "stopped", "doc", filename="n.pdf", content=pdf(1), media_type="application/pdf"
    )
    assert status["state"] == "failed"
    assert (status["failure"]["code"], status["failure"]["retryable"]) == (code, retryable)
    assert (error == "IsolatedWorkerBusy") == (
        "being read right now" in status["failure"]["message"]
    )


@pytest.mark.asyncio
async def test_many_ocr_jobs_leave_the_shared_threads_free(tmp_path):
    transport = FakeGradusOcr()
    transport.gate.clear()
    services = [
        provider(tmp_path / str(index), transport, budget=ServerBudget(50, 100))
        for index in range(ocr_provider.MAX_CONCURRENT_JOBS + 6)
    ]
    item = request(pdf(1))
    try:
        for service in services:
            await service.submit(item)
        deadline = asyncio.get_running_loop().time() + 60
        while len(transport.calls) < ocr_provider.MAX_CONCURRENT_JOBS:
            assert asyncio.get_running_loop().time() < deadline
            # Polling the status of waiting jobs must not queue them again.
            for service in services:
                await service.get(item.request_id, billing_context=item.billing_context)
            await asyncio.sleep(0.05)
        assert len(transport.calls) == ocr_provider.MAX_CONCURRENT_JOBS
        states = [
            (await service.get(item.request_id, billing_context=item.billing_context)).state
            for service in services
        ]
        assert states.count("pending") == 6
        names = {thread.name for thread in threading.enumerate() if "asyncio_" in thread.name}
        started = asyncio.get_running_loop().time()
        await asyncio.gather(*(asyncio.to_thread(int, "1") for _ in range(40)))
        assert asyncio.get_running_loop().time() - started < 2, names
    finally:
        transport.gate.set()
    for service in services:
        assert (await finish(service)).state == "parsed"
    assert len(transport.calls) == len(services)


@pytest.mark.asyncio
async def test_one_student_leaves_ocr_threads_for_others(tmp_path):
    transport = FakeGradusOcr()
    transport.gate.clear()
    budget = ServerBudget(50, 100)
    # The same account in two workspaces is still one student.
    mine = [
        provider(tmp_path / name, transport, budget=budget, owner="student-1")
        for name in ("a", "b")
    ]
    other = provider(tmp_path / "c", transport, budget=budget)
    keys = [(mine[index % 2], f"job-{index}") for index in range(5)]
    try:
        for service, key in keys:
            await service.submit(request(pdf(1), key))
        async with asyncio.timeout(60):
            while len(transport.calls) < 2:
                await asyncio.sleep(0.02)
        await other.submit(request(pdf(1), "other"))
        async with asyncio.timeout(60):
            while len(transport.calls) < 3:
                await asyncio.sleep(0.02)
        await asyncio.sleep(0.3)
        assert len(transport.calls) == 3
        states = [(await s.get(k, billing_context="opaque-scope")).state for s, k in keys]
        assert states == ["parsing", "parsing", "pending", "pending", "pending"]
    finally:
        transport.gate.set()
    for service, key in [*keys, (other, "other")]:
        assert (await finish(service, key)).state == "parsed"
    assert len(transport.calls) == 6

    # Finished jobs gave their places back: the same student has two at once again.
    transport.gate.clear()
    again = [(mine[0], "again-0"), (mine[1], "again-1")]
    try:
        for service, key in again:
            await service.submit(request(pdf(1), key))
        async with asyncio.timeout(60):
            while len(transport.calls) < 8:
                await asyncio.sleep(0.02)
    finally:
        transport.gate.set()
    for service, key in again:
        assert (await finish(service, key)).state == "parsed"


@pytest.mark.asyncio
async def test_a_removed_file_can_be_recognised_again(tmp_path):
    transport = FakeGradusOcr()
    service = provider(tmp_path, transport)
    await service.submit(request(pdf(1)))
    assert (await finish(service)).state == "parsed"
    discard_billing_contexts(service.root, ["opaque-scope"])
    async with asyncio.timeout(10):
        while stored_tasks(service.root):
            await asyncio.sleep(0.01)

    await service.submit(request(pdf(1)))
    assert (await finish(service)).state == "parsed"
    assert len(transport.calls) == 2


@pytest.mark.asyncio
async def test_a_job_waiting_for_ocr_does_not_keep_the_file_in_memory(tmp_path):
    content = pdf(1) + b"%" + os.urandom(8 * 1024 * 1024)
    seen = {}

    class Waiting(FakeGradusOcr):
        def run_job(self, pdfs, *, on_job_id=lambda _: None, **kwargs):
            seen["sent"] = pdfs[0][1] == content
            digest = pdfs[0][0]
            on_job_id("fake-job")
            seen["held"] = [
                name
                for frame in _stack()
                for name, value in frame.f_locals.items()
                if isinstance(value, bytes) and len(value) > 1024 * 1024
            ]
            seen["left"] = len(pdfs)
            return SimpleNamespace(
                actual_usd=0.01,
                status="ok",
                job_id="fake-job",
                needs_reconcile=False,
                books={
                    digest: {
                        "ocr_pages": {
                            "pages": [
                                {
                                    "page_index": 0,
                                    "elements": [{"category": "figure", "content": "circuit"}],
                                }
                            ]
                        }
                    }
                },
            )

    service = provider(tmp_path, Waiting())
    await service.submit(request(content))
    task = await finish(service)
    assert seen == {"sent": True, "held": [], "left": 0}
    # The page picture is still rendered from the stored file afterwards.
    image = await service.read_asset("request-1", "p0-e0", billing_context="opaque-scope")
    assert task.state == "parsed" and image.startswith(b"\x89PNG")
    # A whole PDF is not stored a second time.
    with sqlite3.connect(tmp_path / "tasks.sqlite") as db:
        assert db.execute("SELECT length(prepared) FROM tasks").fetchone()[0] < 1000


def test_the_configured_service_counts_jobs_by_account(monkeypatch, tmp_path):
    from deeptutor.access import account
    from deeptutor.services.ocr import factory

    monkeypatch.setattr(factory, "get_path_service", lambda: PathService(workspace_root=tmp_path))
    monkeypatch.setattr(account, "get_current_user_or_none", lambda: SimpleNamespace(id="u-7"))
    assert factory.get_ocr_service().owner == "u-7"


def _stack():
    """The frames of the service, without the fake engine that calls this."""
    frame = sys._getframe(2)
    while frame is not None:
        yield frame
        frame = frame.f_back


@pytest.mark.asyncio
async def test_a_full_disk_costs_nothing_and_the_student_can_retry(tmp_path, monkeypatch):
    transport = FakeGradusOcr()
    service = provider(tmp_path, transport)
    began = []
    monkeypatch.setattr(service.accounting, "begin", lambda *args: began.append(args))
    write = service._write_prepared

    def full(*_args):
        raise OSError(errno.ENOSPC, "No space left on device")

    monkeypatch.setattr(service, "_write_prepared", full)
    await service.submit(request(pdf(1)))
    task = await finish(service)
    assert task.state == "failed" and task.failure.retryable
    assert (task.billing.state, task.billing.amount) == ("settled", 0)
    assert began == [] and transport.calls == []
    monkeypatch.setattr(service, "_write_prepared", write)
    await service.submit(request(pdf(1), key="request-2"), retry_of="request-1")
    assert (await finish(service, "request-2")).state == "parsed"
    assert len(began) == len(transport.calls) == 1


@pytest.mark.asyncio
async def test_no_large_file_is_written_after_the_payment(tmp_path, monkeypatch):
    transport = FakeGradusOcr()
    service = provider(tmp_path, transport)
    order = []
    for owner, name in (
        (service, "_write_prepared"),
        (service.accounting, "begin"),
        (transport, "run_job"),
    ):
        real = getattr(owner, name)

        def recorded(*args, _real=real, _name=name, **kwargs):
            order.append(_name)
            return _real(*args, **kwargs)

        monkeypatch.setattr(owner, name, recorded)
    await service.submit(request(pdf(1)))
    task = await finish(service)
    # The figure of the page is cut from the file written before the payment.
    assert task.state == "parsed" and task.result.pages[0].elements[-1].asset_ref
    assert order == ["_write_prepared", "begin", "run_job"]


@pytest.mark.asyncio
@pytest.mark.parametrize("earlier_format", [False, True])
async def test_an_interrupted_job_sends_exactly_the_same_pages_again(
    tmp_path, monkeypatch, earlier_format
):
    sent = []

    class Recording(FakeGradusOcr):
        def run_job(self, pdfs, **kwargs):
            sent.append(pdfs[0][1])
            return super().run_job(pdfs, **kwargs)

    service = provider(tmp_path, Recording())
    monkeypatch.setattr(service, "_schedule", lambda _key: None)
    await service.submit(request(pdf(3), page_indexes=(0, 2)))
    key = service._key("request-1", "opaque-scope")
    meta = {"media_type": "application/pdf", "page_indexes": [0, 2]}
    assert service._prepare_stored(key, meta, tmp_path) == ((0, 2), 3)
    target = tmp_path / "expected.pdf"
    service._write_prepared(key, target)
    if earlier_format:
        old = {"count": 3, "indices": [0, 2], "pdf": base64.b64encode(target.read_bytes()).decode()}
        with sqlite3.connect(tmp_path / "tasks.sqlite") as db:
            db.execute("UPDATE tasks SET prepared=?", (json.dumps(old).encode(),))
    monkeypatch.setattr(service, "_prepare", lambda *_: pytest.fail("prepared again"))
    service._work(key)
    task = await service.get("request-1", billing_context="opaque-scope")
    assert task.state == "parsed"
    assert [page.page_index for page in task.result.pages] == [0, 2]
    assert task.result.page_count == 3
    assert sent == [target.read_bytes()]


@pytest.mark.asyncio
async def test_context_dedup_uses_attachment_identity(attachment_environment):
    from deeptutor.services.rag import parse_attachment_records
    from tests.attachments import accept_attachment

    attachments = [
        ("first", "a.pdf", "First distinct native attachment text."),
        ("second", "a.pdf", "Second distinct native attachment text."),
        ("backup", "a.pdf.bak", "Backup native attachment text."),
    ]
    # Native extraction is irrelevant here; .txt storage can supply the parsed products.
    for aid, _, text in attachments:
        await accept_attachment(
            session_id="dedup", attachment_id=aid, filename="source.txt", data=text.encode()
        )
    records = [
        {"id": aid, "filename": name, "extracted_text": text} for aid, name, text in attachments
    ]
    contexts = [f"[File: {name}]\n{text}" for _, name, text in attachments]
    for _ in range(2):
        records, contexts = await parse_attachment_records(
            records,
            session_id="dedup",
            attachment_store=attachment_environment,
            document_texts=contexts,
            attachment_is_image=attachment_is_image,
            resolve_attachment_original=resolve_attachment_original,
        )
        assert len(contexts) == 3
        for aid, name, text in attachments:
            assert f"[File: {name}]\n[Attachment ID: {aid}]\n{text}" in contexts


@pytest.mark.asyncio
@pytest.mark.parametrize("saved_mime", ["application/x-custom-pdf", None])
async def test_retry_uses_saved_mime_with_legacy_fallback(
    attachment_environment, monkeypatch, tmp_path, saved_mime
):
    from unittest.mock import AsyncMock

    from deeptutor.api.routers import attachments as router

    paths = PathService(workspace_root=tmp_path / "data")
    path = tmp_path / "scan.pdf"
    path.write_bytes(b"original")
    service = SimpleNamespace(
        submit=AsyncMock(
            side_effect=OcrError(OcrFailure("dependency_unavailable", "OCR unavailable.", True))
        )
    )
    monkeypatch.setattr("deeptutor.services.ocr.get_ocr_service", lambda: service)
    status = await submit_attachment_parse(
        "retry-mime",
        "doc",
        filename="scan.pdf",
        content=pdf(1),
        media_type=saved_mime or "application/pdf",
    )
    assert status["mime_type"] == (saved_mime or "application/pdf")
    if saved_mime is None:
        # Existing rows predate MIME persistence.
        database = paths.get_parse_cache_root() / "chat_attachments.sqlite"
        with sqlite3.connect(database) as db:
            (snapshot,) = db.execute(
                "SELECT snapshot FROM attachment_jobs WHERE session_id=? AND attachment_id=?",
                ("retry-mime", "doc"),
            ).fetchone()
            legacy = json.loads(snapshot)
            legacy.pop("mime_type")
            db.execute(
                "UPDATE attachment_jobs SET snapshot=? WHERE session_id=? AND attachment_id=?",
                (json.dumps(legacy), "retry-mime", "doc"),
            )
    monkeypatch.setattr(router, "attachments_open", lambda _session_id: True)
    monkeypatch.setattr(
        "deeptutor.services.session.ports.session_reader",
        lambda: SimpleNamespace(get_turn=AsyncMock(return_value={"session_id": "retry-mime"})),
    )
    monkeypatch.setattr(
        "deeptutor.services.session.attachments.resolve_attachment_original",
        lambda *_: path,
    )
    response = await router.retry_attachment_parse(
        "retry-mime",
        "doc",
        router.AttachmentParseRetry(
            request_id="retry", retry_of=status["request_id"], turn_id="turn"
        ),
    )
    events = [chunk async for chunk in response.body_iterator]
    assert events
    assert service.submit.call_args.args[0].document.media_type == (saved_mime or "application/pdf")


@pytest.mark.asyncio
async def test_a_short_file_without_text_says_so(attachment_environment, tmp_path, monkeypatch):
    from deeptutor.services.rag import parse_attachment_records
    from tests.attachments import accept_attachment

    class EmptyPages(FakeGradusOcr):
        def run_job(self, pdfs, **kwargs):
            result = super().run_job(pdfs, **kwargs)
            for page in result.books[pdfs[0][0]]["ocr_pages"]["pages"]:
                page["elements"] = []
            return result

    service = provider(tmp_path / "ocr", EmptyPages())
    monkeypatch.setattr("deeptutor.services.ocr.get_ocr_service", lambda: service)
    await accept_attachment(
        session_id="blank",
        attachment_id="note",
        filename="blank.pdf",
        data=pdf(2),
        mime_type="application/pdf",
    )
    records, _ = await parse_attachment_records(
        [{"id": "note", "filename": "blank.pdf"}],
        session_id="blank",
        attachment_store=attachment_environment,
        document_texts=[],
        attachment_is_image=attachment_is_image,
        resolve_attachment_original=resolve_attachment_original,
    )
    assert (records[0]["parse_state"], records[0].get("extraction_error")) == (
        "parsed",
        "No text was found in this file.",
    )
