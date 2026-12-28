# MIT-licensed project file (not derived from DeepTutor sources).
"""OCR of chat attachments, offline: durable conversion, budgets, assets and shared threads."""

import asyncio
import base64
import errno
import io
import json
import os
from pathlib import Path
import shutil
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
from tests._support.pdf_fixtures import PDFBuilder
from tests._support.timing import HANG_GUARD_S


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
        self.calls_lock = threading.Lock()
        self.calls_changed = threading.Event()
        self.gate = threading.Event()
        self.gate.set()
        # Cleared, a job that has started waits here before it reaches the OCR service.
        self.entry = threading.Event()
        self.entry.set()
        self.status = "ok"
        self.amount = 0.03
        self.missing = set()

    def run_job(self, pdfs, **kwargs):
        assert self.entry.wait(HANG_GUARD_S)
        with self.calls_lock:
            self.calls.append(kwargs)
            self.calls_changed.set()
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
            await asyncio.sleep(0)


class _ShutilWith:
    """The provider's shutil with some functions replaced; the module itself stays untouched."""

    def __init__(self, **replaced):
        self._replaced = replaced

    def __getattr__(self, name):
        return self._replaced.get(name) or getattr(shutil, name)


async def wait_for_calls(transport, count):
    async with asyncio.timeout(10):
        while True:
            with transport.calls_lock:
                if len(transport.calls) >= count:
                    return
                transport.calls_changed.clear()
            assert await asyncio.to_thread(transport.calls_changed.wait, 10)


@pytest.mark.asyncio
async def test_three_pages_states_assets_restart_and_idempotency(tmp_path):
    transport = FakeGradusOcr()
    transport.gate.clear()
    service = provider(tmp_path, transport)
    submitted = await service.submit(request(pdf(3)))
    assert submitted.state == "pending"
    async with asyncio.timeout(10):
        while (await service.get("request-1", billing_context="opaque-scope")).state != "parsing":
            await asyncio.sleep(0)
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
async def test_ocr_accepts_the_largest_file_that_can_be_uploaded(tmp_path):
    from deeptutor.services.config.runtime_settings import get_chat_attachment_limits
    from deeptutor.services.ocr import factory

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
async def test_a_failed_page_picture_keeps_the_paid_text(tmp_path):
    with pikepdf.Pdf.open(io.BytesIO(pdf(2))) as document:
        # No machine has the memory for a picture of a page of this size.
        document.pages[0].MediaBox = pikepdf.Array([0, 0, 200_000, 200_000])
        document.save(content := io.BytesIO())
    transport = FakeGradusOcr()
    service = provider(tmp_path, transport)
    await service.submit(request(content.getvalue()))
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
async def test_recover_pending_after_recreation(tmp_path):
    busy = FakeGradusOcr()
    busy.gate.clear()
    service = provider(tmp_path / "before", busy)
    try:
        # Two jobs of one student run at once; the third one waits.
        for key in ("running-1", "running-2", "request-1"):
            await service.submit(request(pdf(3), key))
        assert (await service.get("request-1", billing_context="opaque-scope")).state == "pending"
        # What the next process finds if the server stops now.
        shutil.copytree(tmp_path / "before", tmp_path / "after")
    finally:
        busy.gate.set()
    for key in ("running-1", "running-2", "request-1"):
        await finish(service, key)
    transport = FakeGradusOcr()
    assert (await finish(provider(tmp_path / "after", transport))).state == "parsed"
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


def test_native_pages_fall_back_to_pypdf_inside_the_reading_process():
    from deeptutor.utils import document_extractor, pdf_backend

    with PDFBuilder() as document:
        for text in ("first page", "second page"):
            document.add_page().text((72, 72), text)
    # PDFium looks for the start of a PDF in the first 1024 bytes only.
    late_start = b"%" + b"-" * 1500 + b"\n" + document.to_bytes()
    with pytest.raises(ValueError, match="Data format error"):
        pdf_backend.page_texts(late_start)
    read = document_extractor.extract_native_pages
    pages = read("n.pdf", late_start, max_bytes=len(late_start))
    assert [page.strip() for page in pages] == ["first page", "second page"]
    assert read("n.pdf", b"x", max_bytes=10) is None


@pytest.mark.asyncio
async def test_many_ocr_jobs_leave_the_shared_threads_free(tmp_path):
    transport = FakeGradusOcr()
    transport.gate.clear()
    transport.entry.clear()
    services = [
        provider(tmp_path / str(index), transport, budget=ServerBudget(50, 100))
        for index in range(ocr_provider.MAX_CONCURRENT_JOBS + 6)
    ]
    item = request(pdf(1))
    try:
        for service in services:
            await service.submit(item)
        # No job has reached the OCR service yet: polling every job now must not queue any again.
        for service in services:
            await service.get(item.request_id, billing_context=item.billing_context)
        assert transport.calls == []
        transport.entry.set()
        async with asyncio.timeout(HANG_GUARD_S):
            while True:
                with transport.calls_lock:
                    if len(transport.calls) >= ocr_provider.MAX_CONCURRENT_JOBS:
                        break
                    transport.calls_changed.clear()
                # Polling the status of waiting jobs while they start must not queue them again.
                for service in services:
                    await service.get(item.request_id, billing_context=item.billing_context)
                await asyncio.to_thread(transport.calls_changed.wait, HANG_GUARD_S)
        assert len(transport.calls) == ocr_provider.MAX_CONCURRENT_JOBS
        states = [
            (await service.get(item.request_id, billing_context=item.billing_context)).state
            for service in services
        ]
        assert states.count("pending") == 6
        # Asking about waiting jobs did not queue them again: one running job per owner, none waiting.
        with ocr_provider._scheduled_lock:
            for service in services:
                assert ocr_provider._running[service.owner] == 1
                assert not ocr_provider._waiting.get(service.owner)
        # Held OCR jobs must not take the shared threads: if they did, these calls would wait for
        # the gate, which only opens below, and the guard would end the test.
        async with asyncio.timeout(HANG_GUARD_S):
            results = await asyncio.gather(*(asyncio.to_thread(int, "1") for _ in range(40)))
        assert results == [1] * 40
        assert not transport.gate.is_set()
        assert len(transport.calls) == ocr_provider.MAX_CONCURRENT_JOBS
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
        await wait_for_calls(transport, 2)
        await other.submit(request(pdf(1), "other"))
        await wait_for_calls(transport, 3)
        # The other three of this student are queued, not started: that is why no fourth call comes.
        with ocr_provider._scheduled_lock:
            assert len(ocr_provider._waiting["student-1"]) == 3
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
        await wait_for_calls(transport, 8)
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
            await asyncio.sleep(0)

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


def test_the_configured_service_counts_jobs_by_account(explicit_account, make_user):
    from deeptutor.access.account import account_context
    from deeptutor.services.ocr import factory

    assert factory.get_ocr_service().owner == explicit_account.id
    with account_context(make_user("u-7").id):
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
    copy = shutil.copyfileobj

    def full(source, target, *args):
        if Path(target.name).name == "pages.pdf":
            raise OSError(errno.ENOSPC, "No space left on device")
        copy(source, target, *args)

    with monkeypatch.context() as disk:
        disk.setattr(ocr_provider, "shutil", _ShutilWith(copyfileobj=full))
        await service.submit(request(pdf(1)))
        task = await finish(service)
    assert task.state == "failed" and task.failure.retryable
    assert (task.billing.state, task.billing.amount) == ("settled", 0)
    assert service.accounting.ledger.entries() == [] and transport.calls == []
    await service.submit(request(pdf(1), key="request-2"), retry_of="request-1")
    assert (await finish(service, "request-2")).state == "parsed"
    assert len(service.accounting.ledger.entries()) == len(transport.calls) == 1


@pytest.mark.asyncio
async def test_no_large_file_is_written_after_the_payment(tmp_path, monkeypatch):
    order = []
    copy = shutil.copyfileobj

    def spending():
        return [entry["status"] for entry in service.accounting.ledger.entries()]

    def recorded(source, target, *args):
        order.append((Path(target.name).name, spending()))
        copy(source, target, *args)

    class Paid(FakeGradusOcr):
        def run_job(self, pdfs, **kwargs):
            order.append(("paid", spending()))
            return super().run_job(pdfs, **kwargs)

    monkeypatch.setattr(ocr_provider, "shutil", _ShutilWith(copyfileobj=recorded))
    service = provider(tmp_path, Paid())
    await service.submit(request(pdf(1)))
    task = await finish(service)
    # The figure of the page is cut from the file written before the payment.
    assert task.state == "parsed" and task.result.pages[0].elements[-1].asset_ref
    # The spend record is made after the files and before the payment.
    assert order == [("source", []), ("pages.pdf", []), ("paid", ["pending"])]


class StoppedServer(BaseException):
    """The process ends here."""


@pytest.mark.asyncio
@pytest.mark.parametrize("earlier_format", [False, True])
async def test_an_interrupted_job_sends_exactly_the_same_pages_again(tmp_path, earlier_format):
    sent = []
    sent_event = threading.Event()

    class Recording(FakeGradusOcr):
        def run_job(self, pdfs, **kwargs):
            sent.append((kwargs["client_job_id"], pdfs[0][1]))
            sent_event.set()
            if len(sent) == 1:
                raise StoppedServer
            return super().run_job(pdfs, **kwargs)

    service = provider(tmp_path, Recording())
    await service.submit(request(pdf(3), page_indexes=(0, 2)))
    async with asyncio.timeout(20):
        assert await asyncio.to_thread(sent_event.wait, 20)
    job, pages = sent[0]
    with pikepdf.Pdf.open(io.BytesIO(pages)) as document:
        assert len(document.pages) == 2
    # Preparing the pages again would not give this last line, so only the stored ones have it.
    pages += b"% stored before the interruption\n"
    header = {"count": 3, "indices": [0, 2]}
    if earlier_format:
        stored = json.dumps(header | {"pdf": base64.b64encode(pages).decode()}).encode()
    else:
        stored = json.dumps(header | {"whole": False}).encode() + b"\n" + pages
    with sqlite3.connect(tmp_path / "tasks.sqlite") as db:
        db.execute("UPDATE tasks SET prepared=?", (stored,))
    task = await finish(provider(tmp_path, service.transport))
    assert task.state == "parsed"
    assert [page.page_index for page in task.result.pages] == [0, 2]
    assert task.result.page_count == 3
    assert sent[1:] == [(job, pages)]
