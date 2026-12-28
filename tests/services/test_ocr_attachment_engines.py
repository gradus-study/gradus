# MIT-licensed project file (not derived from DeepTutor sources).
"""Attachments use the engine chain of the library, and no engine reads a page twice.

The task store, the routing and the cloud engines are real; only the network is not.
"""

from __future__ import annotations

import asyncio
from dataclasses import replace
import hashlib
import http.client
import io
import json
import sqlite3
import threading
from types import SimpleNamespace
import zipfile

import pytest

from deeptutor.services.ocr import factory
from deeptutor.services.ocr import provider as ocr_provider
from deeptutor.services.ocr.billing import ServerBudget
from deeptutor.services.ocr.cloud import CloudCalls
from deeptutor.services.ocr.interface import BillingReceipt, OcrFailure
from deeptutor.services.ocr.retention import compact, discard_tasks
from deeptutor.services.ocr_incremental import cloud_http, config, service
from deeptutor.services.ocr_incremental import engines as eng
from deeptutor.services.ocr_incremental.cloud_types import CloudResult
from deeptutor.services.ocr_incremental.split import page_count
from deeptutor.services.path_service import PathService
from deeptutor.utils import pdf_backend
from tests._support.timing import eventually
from tests.services.test_ocr_attachment_provider import (
    FakeGradusOcr,
    finish,
    pdf,
    provider,
    request,
)

LIMIT = 4


class Killed(BaseException):
    """The process ends here."""


class Cloud:
    """The network side of one cloud engine; jobs live on when the caller does not."""

    resumable = True

    def __init__(self, name: str, order: list) -> None:
        self.name, self.order = name, order
        self.status, self.unread, self.dies = "ok", set(), False
        self.blank: set[int] = set()

    def convert(self, pdf_path, *, token, engine, resume=None, on_job_id=None):
        pages = page_count(pdf_path)
        self.order.append((self.name, pages, resume) if resume else (self.name, pages))
        if not resume:
            on_job_id(f"job-{self.name}")
        if self.dies:
            self.dies = False
            raise Killed
        if self.status != "ok":
            return CloudResult(self.status, None, self.status)
        rows = []
        for page in range(pages):
            if page in self.unread:
                continue
            elements = [
                {"category": "text", "content": f"{self.name} {page}", "bbox": [0, 0, 500, 500]},
                {"category": "display_formula", "content": "$$ E=mc^2 $$", "bbox": [0, 0, 9, 9]},
            ]
            if page in self.blank:
                elements = [{"category": "text", "content": " ", "bbox": [0, 0, 500, 500]}]
            rows.append((page, {"page_index": page, "bbox_space": "norm1000", "elements": elements}, {}))
        return CloudResult("ok", rows, None)


class Own(FakeGradusOcr):
    def __init__(self, order: list) -> None:
        super().__init__()
        self.order = order

    def run_job(self, pdfs, **kwargs):
        result = super().run_job(pdfs, **kwargs)
        pages = result.books[pdfs[0][0]]["ocr_pages"]["pages"]
        self.order.append(("own", len(pages)))
        return result


class Attachments:
    def __init__(self, root) -> None:
        self.root, self.order = root, []
        self.own = Own(self.order)
        self.mineru, self.paddle = Cloud("mineru", self.order), Cloud("paddle", self.order)
        self.budget = None
        self.start()

    def route(self, pages: int):
        chain = [
            SimpleNamespace(name=eng.OVIS),
            eng.mineru_engine(self.mineru),
            eng.SubstituteEngine(
                eng.paddle_engine(self.paddle), after=eng.MINERU, on=("auth_failed", "unavailable")
            ),
            eng.ManualEngine(),
        ]
        return eng.route_by_size(chain, pages, LIMIT)

    def start(self) -> None:
        """A new process on the same files."""
        self.service = provider(self.root, self.own, budget=self.budget)
        self.service.route = self.route
        self.work_finished = threading.Event()

    async def read(self, pages: int, key: str = "request-1", **kwargs):
        await self.service.submit(request(pdf(pages), key), **kwargs)
        return await finish(self.service, key)

    def spent(self) -> list[tuple]:
        rows = self.service.accounting.ledger.entries()
        return [(row.get("engine", "own"), row["pages"], row["status"]) for row in rows]


@pytest.fixture
def files(tmp_path, monkeypatch) -> Attachments:
    for name in ("MINERU_API_KEY", "PADDLE_OCR_TOKEN"):
        monkeypatch.setenv(name, "not-a-real-key")
    attachments = Attachments(tmp_path)
    executor = ocr_provider._JOBS
    submit = executor.submit

    def tracked_submit(*args, **kwargs):
        future = submit(*args, **kwargs)
        future.add_done_callback(lambda _future: attachments.work_finished.set())
        return future

    monkeypatch.setattr(ocr_provider, "_JOBS", SimpleNamespace(submit=tracked_submit))
    return attachments


@pytest.mark.asyncio
async def test_a_small_attachment_is_read_by_the_cloud_without_the_own_service(files):
    task = await files.read(LIMIT)
    assert (task.state, task.failure, files.order) == ("parsed", None, [("mineru", LIMIT)])
    page = task.result.pages[2]
    assert page.markdown == "mineru 2\n\n$$\nE=mc^2\n$$"
    assert page.elements[0].bbox == (0, 0, 0.5, 0.5)
    # Settled, or every look at the task would start it again; the price stays unknown on record.
    assert task.billing.state == "settled" and task.expires_at
    assert files.spent() == [(eng.MINERU, LIMIT, "ok")]
    (row,) = files.service.accounting.ledger.entries()
    assert row["actual_usd"] is None and task.billing.entry_refs == (row["entry_id"],)
    await files.service.submit(request(pdf(LIMIT), "other"))
    files.start()
    assert (await files.service.get("request-1", billing_context="opaque-scope")) == task


@pytest.mark.asyncio
async def test_a_large_attachment_starts_with_the_own_service(files):
    task = await files.read(LIMIT + 1)
    assert (task.state, files.order) == ("parsed", [("own", LIMIT + 1)])
    assert float(task.billing.amount) == 0.03


@pytest.mark.asyncio
async def test_a_large_attachment_falls_back_for_the_pages_left_open(files):
    files.own.missing = {1, 3}
    task = await files.read(LIMIT + 1)
    assert (task.state, files.order) == ("parsed", [("own", 3), ("mineru", 2)])
    texts = [page.markdown.split("\n")[0] for page in task.result.pages]
    assert texts[1] == "mineru 0" and texts[3] == "mineru 1" and "synthetic" in texts[4]
    assert files.spent() == [("own", 5, "ok"), (eng.MINERU, 2, "ok")]


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["error", "auth_failed"])
async def test_a_small_attachment_falls_back_engine_by_engine(files, failure):
    files.mineru.status = failure
    files.paddle.unread = {0}
    task = await files.read(3)
    assert (task.state, task.failure) == ("parsed", None)
    assert files.order == [("mineru", 3), ("paddle", 3), ("own", 1)]
    assert "synthetic" in task.result.pages[0].markdown
    assert "paddle 1" in task.result.pages[1].markdown
    # The own service refuses one job id for two different files.
    assert files.own.calls[0]["client_job_id"] != files.service._key("request-1", "opaque-scope")
    assert files.spent() == [
        (eng.MINERU, 3, failure),
        (eng.PADDLE, 3, "ok"),
        ("own", 1, "ok"),
    ]


@pytest.mark.asyncio
async def test_without_cloud_keys_the_own_service_reads_a_small_attachment(files, monkeypatch):
    monkeypatch.delenv("MINERU_API_KEY")
    monkeypatch.delenv("PADDLE_OCR_TOKEN")
    task = await files.read(2)
    assert (task.state, files.order) == ("parsed", [("own", 2)])
    # Nothing was sent to the clouds, so there is nothing to record.
    assert files.spent() == [("own", 2, "ok")]


@pytest.mark.asyncio
async def test_an_unavailable_own_service_does_not_stop_the_cloud(files):
    files.service.budget = ServerBudget(0, 0)
    assert (await files.read(LIMIT + 1)).state == "parsed"
    assert files.order == [("mineru", LIMIT + 1)]
    files.mineru.status = files.paddle.status = "error"
    task = await files.read(2, "request-2")
    assert (task.state, task.failure.code, task.failure.retryable) == (
        "failed",
        "quota_exceeded",
        True,
    )
    assert task.failure.message == "OCR server budget exceeded."
    # The student can try again: nothing is waiting for a bill.
    files.mineru.status = "ok"
    assert (await files.read(2, "request-3", retry_of="request-2")).state == "parsed"


@pytest.mark.asyncio
@pytest.mark.parametrize("dies", ["mineru", "paddle"])
async def test_a_restart_waits_for_the_running_job_instead_of_paying_again(files, dies):
    files.mineru.unread = {1}
    # The second cloud runs after any failed page of a small file.
    getattr(files, dies).dies = True
    await files.service.submit(request(pdf(3)))
    key = files.service._key("request-1", "opaque-scope")
    assert await asyncio.to_thread(files.work_finished.wait, 30)
    assert (await asyncio.to_thread(files.service._load, key)).state == "parsing"
    files.start()
    task = await finish(files.service)
    assert task.state == "parsed" and len(task.result.pages) == 3
    if dies == "mineru":
        assert files.order == [("mineru", 3), ("mineru", 3, "job-mineru"), ("paddle", 1)]
    else:
        assert files.order == [("mineru", 3), ("paddle", 1), ("paddle", 1, "job-paddle")]
    assert files.spent() == [(eng.MINERU, 3, "ok"), (eng.PADDLE, 1, "ok")]


@pytest.mark.asyncio
async def test_an_unknown_charge_asks_only_the_own_service_again(files):
    files.mineru.unread = files.paddle.unread = {0}
    files.own.amount = None
    await files.service.submit(request(pdf(2)))
    assert await asyncio.to_thread(files.work_finished.wait, 30)
    assert [name for name, *_ in files.order].count("own") == 1

    # A completed sweep is the signal to ask again; each next call is released by its own
    # completion event instead of polling the worker's state.
    files.work_finished.clear()
    await files.service.get("request-1", billing_context="opaque-scope")
    assert await asyncio.to_thread(files.work_finished.wait, 30)
    assert [name for name, *_ in files.order[:3]] == ["mineru", "paddle", "own"]
    assert {name for name, *_ in files.order[3:]} == {"own"}
    # The same job, although its file was cut again.
    assert len({call["client_job_id"] for call in files.own.calls}) == 1
    files.own.amount = 0.01
    files.work_finished.clear()
    task = await files.service.get("request-1", billing_context="opaque-scope")
    assert task.billing.state == "pending"
    assert await asyncio.to_thread(files.work_finished.wait, 30)
    task = await files.service.get("request-1", billing_context="opaque-scope")
    assert (task.state, task.billing.state) == ("parsed", "settled")


@pytest.mark.asyncio
async def test_a_removed_task_takes_the_stored_engine_results_along(files):
    await files.read(2)
    key = files.service._key("request-1", "opaque-scope")
    with sqlite3.connect(files.root / "tasks.sqlite") as db:
        assert db.execute("SELECT count(*) FROM engine_calls").fetchone()[0] == 1
        assert discard_tasks(files.root, [key]) == 1
        assert db.execute("SELECT count(*) FROM engine_calls").fetchone()[0] == 0


def test_the_same_pages_are_cut_into_the_same_bytes(tmp_path):
    source = tmp_path / "source.pdf"
    source.write_bytes(pdf(3))
    digests = set()
    for name in ("a.pdf", "b.pdf"):
        pdf_backend.split_pages(source, [(0, 1), (2, 3)], tmp_path / name)
        digests.add(hashlib.sha256((tmp_path / name).read_bytes()).hexdigest())
    assert len(digests) == 1


@pytest.mark.asyncio
async def test_the_configured_service_reads_a_small_scan_in_the_cloud(files, tmp_path, monkeypatch):
    settings = tmp_path / "ocr_incremental.json"
    settings.write_text(json.dumps({"modal": {"max_usd": 0.5, "max_usd_worst": 1}}))
    monkeypatch.setenv(config.ENV_FILE, str(settings))
    monkeypatch.setenv("DEEPTUTOR_OCR_ENGINES_FILE", str(tmp_path / "none.json"))
    monkeypatch.delenv("GRADUS_OCR_URL", raising=False)
    monkeypatch.setattr(service, "get_credential_registry", lambda: None)
    paths = PathService(workspace_root=tmp_path / "data")
    monkeypatch.setattr(factory, "get_path_service", lambda: paths)
    monkeypatch.setattr(
        cloud_http.MinerUHttpTransport,
        "convert",
        lambda _self, *args, **kwargs: files.mineru.convert(*args, **kwargs),
    )
    names = [engine.name for engine in factory._engine_route(60)]
    assert names == [eng.MINERU, eng.PADDLE, eng.OVIS, eng.MANUAL]
    assert factory._engine_route(61)[0].name == eng.OVIS
    ocr = factory.get_ocr_service()
    await ocr.submit(request(pdf(2)))
    task = await finish(ocr)
    assert (task.state, files.order) == ("parsed", [("mineru", 2)])
    settings.unlink()
    assert factory._engine_route(1) == []


def blank_own(files, pages) -> None:
    """The own service sees nothing on these pages of the file it gets."""
    run = files.own.run_job

    def run_job(pdfs, **kwargs):
        result = run(pdfs, **kwargs)
        for record in result.books[pdfs[0][0]]["ocr_pages"]["pages"]:
            if record["page_index"] in pages:
                record["elements"] = []
        return result

    files.own.run_job = run_job


@pytest.mark.asyncio
async def test_a_page_on_which_one_engine_saw_nothing_goes_to_the_next(files):
    files.mineru.blank = {1}
    task = await files.read(3)
    assert (task.state, files.order) == ("parsed", [("mineru", 3), ("paddle", 1)])
    assert "paddle 0" in task.result.pages[1].markdown


@pytest.mark.asyncio
@pytest.mark.parametrize("own", [True, False])
async def test_a_page_on_which_every_engine_saw_nothing_is_blank_and_no_failure(files, own):
    files.mineru.blank, files.paddle.blank = {1}, {0}
    blank_own(files, {0})
    if not own:
        files.service.budget = ServerBudget(0, 0)
    task = await files.read(3)
    assert (task.state, task.failure) == ("parsed", None)
    assert files.order == [("mineru", 3), ("paddle", 1), *([("own", 1)] if own else [])]
    page = task.result.pages[1]
    assert (page.markdown.strip(), page.quality.status) == ("", "unmeasured")


@pytest.mark.asyncio
@pytest.mark.parametrize("status", ["error", "timeout", "auth_failed"])
async def test_a_blank_page_stays_blank_when_the_other_engines_only_fail(files, status):
    """A large file: the own service answers first, then the clouds fail on its blank page."""
    blank_own(files, {1})
    files.mineru.status = files.paddle.status = status
    task = await files.read(LIMIT + 1)
    assert (task.state, task.failure) == ("parsed", None)
    assert files.order[:2] == [("own", LIMIT + 1), ("mineru", 1)]
    assert task.result.pages[1].quality.status == "unmeasured"


@pytest.mark.asyncio
async def test_a_page_nobody_read_is_still_missing_beside_a_blank_one(files):
    files.mineru.blank, files.mineru.unread = {1}, {2}
    files.paddle.status = "error"
    files.service.budget = ServerBudget(0, 0)
    task = await files.read(3)
    assert (task.state, task.failure.retryable) == ("failed", True)
    quality = [page.quality.status for page in task.result.pages]
    assert quality == ["unmeasured", "unmeasured", "missing"]


@pytest.mark.asyncio
async def test_a_substitute_replaces_an_own_service_that_is_not_there(files):
    files.service.budget = ServerBudget(0, 0)
    files.service.route = lambda _pages: [
        SimpleNamespace(name=eng.OVIS),
        eng.SubstituteEngine(eng.paddle_engine(files.paddle), after=eng.OVIS, on=("unavailable",)),
    ]
    task = await files.read(LIMIT + 1)
    assert (task.state, files.order) == ("parsed", [("paddle", LIMIT + 1)])


async def sent_before_the_upgrade(files, state: str = "parsing") -> str:
    """A task the previous release gave to the own service, without an answer it could settle."""
    schedule, files.service._schedule = files.service._schedule, lambda _key: None
    await files.service.submit(request(pdf(2)))
    files.service._schedule = schedule
    key = files.service._key("request-1", "opaque-scope")
    files.service.accounting.begin(key, 2)
    task = files.service._load(key)
    failure = OcrFailure("recognition_failed", "x", True) if state == "failed" else None
    billing = BillingReceipt("pending", (key,), None, None)
    files.service._save(key, replace(task, state=state, billing=billing, failure=failure))
    return key


async def idle(files, key: str) -> None:
    # The shared completion event may already be set by an earlier job of the same test.
    await eventually(lambda: (files.root, key) not in ocr_provider._scheduled)


@pytest.mark.asyncio
@pytest.mark.parametrize("state", ["parsing", "failed"])
async def test_a_file_the_own_service_already_has_is_not_sent_to_a_cloud(files, state):
    key = await sent_before_the_upgrade(files, state)
    task = await files.service.get("request-1", billing_context="opaque-scope")
    assert task.billing.state == "pending"
    assert await asyncio.to_thread(files.work_finished.wait, 30)
    task = await files.service.get("request-1", billing_context="opaque-scope")
    assert (task.state, task.billing.state, files.order) == ("parsed", "settled", [("own", 2)])
    assert files.own.calls[0]["client_job_id"] == key
    assert task.expires_at and files.spent() == [("own", 2, "ok")]


@pytest.mark.asyncio
@pytest.mark.parametrize("state", ["parsing", "failed"])
async def test_such_a_file_waits_while_the_own_service_cannot_be_asked(files, state):
    key = await sent_before_the_upgrade(files, state)
    before = files.service._load(key)
    files.service.budget = ServerBudget(0, 0)
    await files.service.get("request-1", billing_context="opaque-scope")
    await idle(files, key)
    after = files.service._load(key)
    assert (files.order, after.state, after.billing.state) == ([], "failed", "pending")
    if state == "failed":
        assert after == before


@pytest.mark.asyncio
@pytest.mark.parametrize("state", ["parsing", "failed", "parsed"])
async def test_nothing_is_done_for_a_charge_nobody_can_tell_any_more(files, monkeypatch, state):
    if state == "parsed":
        files.own.amount = None
        files.service.route = None
        await files.read(2)
        key = files.service._key("request-1", "opaque-scope")
        await idle(files, key)
    else:
        key = await sent_before_the_upgrade(files, state)
    calls = len(files.own.calls)
    with sqlite3.connect(files.root / "tasks.sqlite") as db:
        db.execute("UPDATE task_retention SET created_at=created_at-8*86400")
    monkeypatch.setattr(files.service, "_prepare_stored", lambda *_args: pytest.fail("no work"))
    files.service._convert(key)
    task = files.service._load(key)
    assert (task.billing.state, task.billing.amount, task.expires_at) == ("pending", None, None)
    assert task.state == ("parsed" if state == "parsed" else "failed")
    assert (task.result is not None) == (state == "parsed")
    # Asking the service after it forgot the job would start a new one.
    assert len(files.own.calls) == calls
    assert task.state == "parsed" or task.failure.retryable


@pytest.mark.asyncio
async def test_a_complete_text_is_not_converted_again_to_learn_the_charge(files, monkeypatch):
    files.own.amount = None
    task = await files.read(LIMIT + 1)
    key = files.service._key("request-1", "opaque-scope")
    await idle(files, key)
    monkeypatch.setattr(
        files.service, "_translate", lambda *_args: pytest.fail("the text is complete")
    )
    files.service._convert(key)
    assert files.service._load(key) == task
    files.own.amount = 0.02
    files.service._convert(key)
    settled = files.service._load(key)
    assert float(settled.billing.amount) == 0.02 and settled.expires_at
    assert settled.result.pages == task.result.pages


def test_calls_left_by_a_rollback_are_removed(files):
    calls = CloudCalls(files.root / "tasks.sqlite", "no-such-task")
    calls.begin(eng.MINERU, "digest")
    compact(files.root)
    assert calls.entry_ids() == []


class _Http:
    """Answers of the two vendors, as their interfaces document them."""

    def __init__(self, monkeypatch) -> None:
        self.sent = []
        monkeypatch.setattr(cloud_http, "_json_request", self.json)
        monkeypatch.setattr(cloud_http, "_put_raw", lambda _url, _data: self.sent.append("file"))
        monkeypatch.setattr(cloud_http, "_download", self.download)
        monkeypatch.setattr(cloud_http._OPENER, "open", self.open)

    def json(self, method, url, _token, _body=None):
        if method == "POST":
            self.sent.append("job")
            return {"code": 0, "data": {"batch_id": "b-1", "file_urls": ["https://upload.example"]}}
        assert url.endswith("/b-1")
        return {"code": 0, "data": {"extract_result": [{"state": "failed"}]}}

    def download(self, url, **_kwargs):
        assert url.endswith("/p-1")
        return json.dumps({"data": {"state": "failed"}}).encode()

    def open(self, _request, timeout):
        self.sent.append("job")
        return io.BytesIO(json.dumps({"data": {"jobId": "p-1"}}).encode())


@pytest.mark.parametrize(
    ("transport", "job"),
    [(cloud_http.MinerUHttpTransport, "b-1"), (cloud_http.PaddleHttpTransport, "p-1")],
)
def test_a_resumed_job_is_asked_for_and_not_sent_again(tmp_path, monkeypatch, transport, job):
    http = _Http(monkeypatch)
    path = tmp_path / "scan.pdf"
    path.write_bytes(pdf(1))
    ids = []
    cloud = transport(poll_s=0)
    result = cloud.convert(path, token="t", engine="cloud", on_job_id=ids.append)
    assert ids == [job] and "failed" in result.error
    sent = list(http.sent)
    cloud.convert(path, token="t", engine="cloud", resume=job, on_job_id=ids.append)
    assert ids == [job] and http.sent == sent


PADDLE_RESULT = {
    "result": {
        "layoutParsingResults": [{"prunedResult": {"parsing_res_list": []}}],
        "dataInfo": {"numPages": 1, "pages": [{"width": 612, "height": 792}]},
    }
}


def _mineru_zip() -> bytes:
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as archive:
        archive.writestr("a.txt", "synthetic")
    return out.getvalue()


@pytest.mark.parametrize("transport", [cloud_http.MinerUHttpTransport, cloud_http.PaddleHttpTransport])
@pytest.mark.parametrize(
    "trouble",
    [
        ConnectionResetError("reset"),
        cloud_http._HttpStatus(502),
        cloud_http._HttpStatus(429),
        TimeoutError("read"),
        http.client.IncompleteRead(b""),
        "not json",
        "cut",
        "link expired",
    ],
)
def test_a_paid_job_is_not_given_up_for_a_temporary_failure(
    tmp_path, monkeypatch, transport, trouble
):
    """The first look at the job and the first download fail; the job itself is fine."""
    mineru = transport is cloud_http.MinerUHttpTransport
    vendor = _Http(monkeypatch)
    seen = {"poll": 0, "file": 0}

    def fail(where: str):
        seen[where] += 1
        if seen[where] > 1:
            return
        if isinstance(trouble, Exception):
            raise trouble
        if trouble == "not json":
            json.loads("<html>")

    def poll(method, url, token, body=None):
        if method == "POST":
            return vendor.json(method, url, token, body)
        fail("poll")
        result = {"state": "done", "full_zip_url": "https://result.example"}
        return {"code": 0, "data": {"extract_result": [result]}}

    def download(url, **_kwargs):
        if url.endswith("/p-1"):
            fail("poll")
            state = {"state": "done", "resultUrl": {"jsonUrl": "https://result.example"}}
            return json.dumps({"data": state}).encode()
        fail("file")
        if seen["file"] == 1 and trouble == "link expired":
            raise cloud_http._AuthFailed
        data = _mineru_zip() if mineru else json.dumps(PADDLE_RESULT).encode()
        return data[: len(data) // 2] if seen["file"] == 1 and trouble == "cut" else data

    monkeypatch.setattr(cloud_http, "_json_request", poll)
    monkeypatch.setattr(cloud_http, "_download", download)
    from scripts.rescan.vendors import mineru as mineru_vendor
    from scripts.rescan.vendors import paddle as paddle_vendor

    pages = [SimpleNamespace(page_index=0, record={}, payload={})]
    monkeypatch.setattr(
        mineru_vendor.MinerUVlmConverter, "convert_dir", lambda *_args, **_kwargs: pages
    )
    monkeypatch.setattr(
        paddle_vendor.PaddleVlConverter, "convert_job", lambda *_args, **_kwargs: pages
    )
    path = tmp_path / "scan.pdf"
    path.write_bytes(pdf(1))
    result = transport(poll_s=0).convert(path, token="t", engine="cloud")
    assert (result.status, result.error) == ("ok", None)
    assert vendor.sent.count("job") == 1 and seen["file"] == 2


@pytest.mark.parametrize("transport", [cloud_http.MinerUHttpTransport, cloud_http.PaddleHttpTransport])
@pytest.mark.parametrize(
    ("answer", "status"),
    [(cloud_http._AuthFailed(), "auth_failed"), (cloud_http._HttpStatus(404), "error")],
)
def test_a_refused_key_or_a_missing_job_ends_the_wait_at_once(
    tmp_path, monkeypatch, transport, answer, status
):
    vendor = _Http(monkeypatch)
    looks = []

    def refuse(*args, **_kwargs):
        if args[0] == "POST":
            return vendor.json(*args)
        looks.append(args)
        raise answer

    monkeypatch.setattr(cloud_http, "_json_request", refuse)
    monkeypatch.setattr(cloud_http, "_download", refuse)
    path = tmp_path / "scan.pdf"
    path.write_bytes(pdf(1))
    result = transport(poll_s=0).convert(path, token="t", engine="cloud")
    assert (result.status, len(looks)) == (status, 1)


@pytest.mark.parametrize("transport", [cloud_http.MinerUHttpTransport, cloud_http.PaddleHttpTransport])
@pytest.mark.parametrize(
    ("answer", "given_up"),
    [
        ({"code": -60012, "msg": "task not found", "data": None}, True),
        ({"code": 0, "data": {}}, True),
        ({"code": -60009, "msg": "queue full", "data": None}, False),
    ],
)
def test_a_job_the_vendor_does_not_know_is_given_up_after_a_few_looks(
    tmp_path, monkeypatch, transport, answer, given_up
):
    """Both vendors report such errors with HTTP 200; a full queue (MinerU) is no such error."""
    vendor = _Http(monkeypatch)
    looks = []

    def look(*args, **_kwargs):
        if args[0] == "POST":
            return vendor.json(*args)
        looks.append(args)
        return answer

    monkeypatch.setattr(cloud_http, "_json_request", look)
    monkeypatch.setattr(cloud_http, "_download", lambda *a, **k: json.dumps(look(*a, **k)).encode())
    path = tmp_path / "scan.pdf"
    path.write_bytes(pdf(1))
    result = transport(poll_s=0, timeout_s=0.5).convert(path, token="t", engine="cloud")
    assert result.status == "error"
    if given_up or transport is cloud_http.PaddleHttpTransport:
        assert len(looks) == cloud_http._Poller.MAX_REFUSALS
    else:
        assert "poll timeout" in result.error


@pytest.mark.parametrize("transport", [cloud_http.MinerUHttpTransport, cloud_http.PaddleHttpTransport])
def test_temporary_failures_end_at_the_deadline(tmp_path, monkeypatch, transport):
    vendor = _Http(monkeypatch)

    def down(*args, **_kwargs):
        if args[0] == "POST":
            return vendor.json(*args)
        raise ConnectionResetError("reset")

    monkeypatch.setattr(cloud_http, "_json_request", down)
    monkeypatch.setattr(cloud_http, "_download", down)
    path = tmp_path / "scan.pdf"
    path.write_bytes(pdf(1))
    result = transport(poll_s=0.01, timeout_s=0.2).convert(path, token="t", engine="cloud")
    assert result.status == "error" and "poll timeout" in result.error
