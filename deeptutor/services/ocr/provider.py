# MIT-licensed project file (not derived from DeepTutor sources).
"""Durable OCR provider. Only the private adapter knows the gradus-ocr wire format."""

from __future__ import annotations

import asyncio
import base64
from collections import deque
from concurrent.futures import Future, ThreadPoolExecutor
from contextlib import AbstractContextManager
import contextvars
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import hashlib
import json
import logging
from pathlib import Path
import shutil
import sqlite3
import threading
import time
from typing import Any, Callable, Sequence

from pydantic import TypeAdapter

from deeptutor.runtime.isolated_worker import (
    IsolatedWorkerCrashed,
    IsolatedWorkerTimeout,
    run_in_isolated_process_sync,
    worker_directory,
)
from deeptutor.utils import pdf_backend
from deeptutor.utils.document_extractor import MAX_CHAT_PDF_PAGES, MAX_DOC_BYTES

from .billing import Accounting, BudgetCheck
from .cloud import OWN_SERVICE, CloudCalls
from .interface import (
    BillingReceipt,
    LayoutElement,
    OcrDocument,
    OcrError,
    OcrFailure,
    OcrPage,
    OcrRequest,
    OcrResult,
    OcrTask,
    PageQuality,
)
from .prepare import Refusal
from .retention import create_tables, discard_tasks, is_discarded, lock_task, open_tasks

logger = logging.getLogger(__name__)

_TASK = TypeAdapter(OcrTask)
_FREE = BillingReceipt("settled", (), Decimal("0"), "USD")
#: One recognition may wait 25 minutes for the remote engine, so these jobs have threads of their
#: own: the shared pool serves every other request. One student never holds more than two of them;
#: further jobs wait, and each student's own run in order of arrival.
MAX_CONCURRENT_JOBS = 4
MAX_JOBS_PER_OWNER = 2
PREPARE_TIMEOUT_S = 90.0
MISSING_PICTURE = "[The picture on page {page} could not be saved.]"
_COPY_BYTES = 1024 * 1024
#: The engine works on this many pages at once. The service refuses a file with more pages than
#: one call may hold, so a longer file raises the number instead.
PAGES_PER_CALL = 60
#: The own service forgets a finished job after this time, and with it what the job cost.
OWN_JOB_KEPT_S = 7 * 24 * 60 * 60
#: Engine states in which an engine answered, and in which it never looked at the file.
_READ = frozenset({"ok", "partial"})
_NOT_ASKED = frozenset({"unavailable", "auth_failed", "cost_refused", "budget_exhausted"})
_KINDS = {
    "equation": "formula",
    "formula": "formula",
    "display_formula": "formula",
    "inline_formula": "formula",
    "table": "table",
    "figure": "figure",
    "image": "figure",
    "chart": "figure",
    "header_image": "figure",
    "footer_image": "figure",
}
#: More than the page indexes of the longest accepted document need.
_HEADER_BYTES = 256 * 1024
_JOBS = ThreadPoolExecutor(max_workers=MAX_CONCURRENT_JOBS, thread_name_prefix="ocr-job")
_scheduled: set[tuple[Path, str]] = set()
_running: dict[str, int] = {}
_waiting: dict[str, deque[Callable[[], None]]] = {}
_scheduled_lock = threading.Lock()


def _error(code, message: str, retryable: bool = False) -> OcrError:
    return OcrError(OcrFailure(code, message, retryable))


def _drop_delimiters(latex: str) -> str:
    """The formula alone; cloud engines return it inside ``$$``."""
    text = latex.strip()
    if len(text) >= 4 and text.startswith("$$") and text.endswith("$$"):
        return text[2:-2].strip()
    return latex


def _is_blank(record: dict) -> bool:
    """Whether an engine saw nothing on the page; a picture without text is something."""
    return not any(
        _KINDS.get(element.get("category", "text"), "text") in {"table", "figure"}
        or _drop_delimiters(str(element.get("content") or "")).strip()
        for element in record.get("elements", [])
    )


def _is_locked(exc: Exception) -> bool:
    return isinstance(exc, sqlite3.OperationalError) and "locked" in str(exc)


def _log_failure(job: Future) -> None:
    if job.exception() is not None:
        logger.error("OCR job stopped", exc_info=job.exception())


def _start(run: Callable[[], None]) -> None:
    _JOBS.submit(run).add_done_callback(_log_failure)


def _enqueue(owner: str, job: tuple[Path, str], work: Callable[[], None]) -> None:
    """Run ``work`` on a job thread, or after an earlier job of the same student."""

    def run() -> None:
        try:
            work()
        finally:
            with _scheduled_lock:
                _scheduled.discard(job)
                if waiting := _waiting.get(owner):
                    following = waiting.popleft()
                    if not waiting:
                        del _waiting[owner]
                    _start(following)
                elif _running[owner] > 1:
                    _running[owner] -= 1
                else:
                    del _running[owner]

    # Every status poll comes through here, so a waiting or running job is queued only once.
    with _scheduled_lock:
        if job in _scheduled:
            return
        _scheduled.add(job)
        if _running.get(owner, 0) < MAX_JOBS_PER_OWNER:
            _running[owner] = _running.get(owner, 0) + 1
            _start(run)
        else:
            _waiting.setdefault(owner, deque()).append(run)


@dataclass
class _Reading:
    """What the engines did so far for one task."""

    billing: BillingReceipt
    #: By page of the PDF that is sent, not of the student's file.
    records: dict[int, dict] = field(default_factory=dict)
    #: Pages on which some engine saw nothing.
    blank: dict[int, dict] = field(default_factory=dict)
    #: Of the last engine that looked at the file, or of the last one if none did.
    status: str | None = None
    #: Why the own service was not asked.
    refused: OcrError | None = None
    cloud_refs: list[str] = field(default_factory=list)

    def add(self, status: str, read: dict[int, dict]) -> None:
        if status not in _NOT_ASKED or self.status not in _READ:
            self.status = status
        for page, record in read.items():
            (self.blank if _is_blank(record) else self.records)[page] = record

    def finish(self, count: int) -> None:
        """A page is blank if an engine found nothing on it and no other one could read it."""
        if self.blank.keys() - self.records.keys():
            self.records = {**self.blank, **self.records}
            if len(self.records) == count:
                self.status = "ok"  # Engines that only failed on blank pages do not count.

    def receipt(self) -> BillingReceipt:
        refs = self.billing.entry_refs
        return replace(
            self.billing, entry_refs=refs + tuple(r for r in self.cloud_refs if r not in refs)
        )


class SqliteOcrService:
    """SQLite snapshots plus process-shared worker locks and vendor idempotency.

    get/submit recover interrupted work using the persisted input and client_job_id.
    A lost response is never turned into a free failed attempt.

    ``route`` gives the engines for a number of pages in the order to try them. Each one gets the
    pages that no earlier one could read. Without engines the own service reads everything.
    """

    def __init__(
        self,
        root: Path,
        *,
        accounting: Accounting,
        budget: BudgetCheck,
        transport,
        token: str,
        max_usd: float,
        max_usd_worst: float,
        max_pages: int = MAX_CHAT_PDF_PAGES,
        max_bytes: int = MAX_DOC_BYTES,
        timeout_s: int = 1500,
        owner: str | None = None,
        route: Callable[[int], Sequence[Any]] | None = None,
    ) -> None:
        self.root = root
        self.route = route
        # Who shares the per-student limit; one account may have several workspaces.
        self.owner = owner or str(root)
        self.root.mkdir(parents=True, exist_ok=True)
        self.accounting, self.budget = accounting, budget
        self.transport, self.token = transport, token
        self.max_usd, self.max_usd_worst = max_usd, max_usd_worst
        self.max_pages, self.max_bytes, self.timeout_s = max_pages, max_bytes, timeout_s
        create_tables(root)

    def _db(self) -> AbstractContextManager[sqlite3.Connection]:
        return open_tasks(self.root)

    @staticmethod
    def _key(request_id: str, scope: str) -> str:
        return hashlib.sha256(json.dumps([scope, request_id]).encode()).hexdigest()

    def _load(self, key: str) -> OcrTask:
        with self._db() as db:
            row = db.execute("SELECT snapshot FROM tasks WHERE key=?", (key,)).fetchone()
        if row is None:
            raise _error("not_found", "OCR task not found.")
        # Past its expiry it may be deleted any time, but until then it can still be fetched.
        return _TASK.validate_json(row[0])

    def _save(self, key: str, task: OcrTask) -> None:
        with self._db() as db:
            db.execute(
                "UPDATE tasks SET snapshot=? WHERE key=?",
                (_TASK.dump_json(task).decode(), key),
            )

    def _schedule(self, key: str) -> None:
        context = contextvars.copy_context()
        _enqueue(self.owner, (self.root, key), lambda: context.run(self._work, key))

    async def submit(self, request: OcrRequest, *, retry_of: str | None = None) -> OcrTask:
        if (
            not request.request_id
            or not request.billing_context
            or request.mode not in {"fast", "accurate"}
        ):
            raise _error("invalid_document", "Invalid OCR request.")
        key = self._key(request.request_id, request.billing_context)
        metadata = {
            "request_id": request.request_id,
            "billing_context": request.billing_context,
            "media_type": request.document.media_type,
            "mode": request.mode,
            "page_indexes": request.page_indexes,
            "retry_of": retry_of,
        }
        encoded = json.dumps(metadata, sort_keys=True)
        task = OcrTask(request.request_id, "pending", None, None, _FREE, None)

        def accept() -> OcrTask:
            digest = hashlib.sha256(encoded.encode())
            digest.update(request.document.content)
            fingerprint = digest.hexdigest()
            with self._db() as db:
                db.execute("BEGIN IMMEDIATE")
                old = db.execute("SELECT * FROM tasks WHERE key=?", (key,)).fetchone()
                if old:
                    if old["fingerprint"] != fingerprint:
                        raise _error("idempotency_conflict", "OCR request_id already used.")
                    return _TASK.validate_json(old["snapshot"])
                if retry_of:
                    previous = db.execute(
                        "SELECT snapshot FROM tasks WHERE key=?",
                        (self._key(retry_of, request.billing_context),),
                    ).fetchone()
                    # An attempt may have failed before it reached OCR, or be removed since.
                    if previous and (
                        (last := _TASK.validate_json(previous[0])).state != "failed"
                        or last.billing.state != "settled"
                    ):
                        raise _error(
                            "invalid_document", "Original attempt is not settled and failed."
                        )
                db.execute(
                    "INSERT INTO tasks VALUES (?, ?, ?, ?, ?, NULL, ?)",
                    (
                        key,
                        request.billing_context,
                        fingerprint,
                        encoded,
                        request.document.content,
                        _TASK.dump_json(task).decode(),
                    ),
                )
                db.execute(
                    "INSERT OR REPLACE INTO task_retention VALUES (?, ?, 0)", (key, time.time())
                )
            return task

        snapshot = await asyncio.to_thread(accept)
        if snapshot.state in {"pending", "parsing"} or snapshot.billing.state == "pending":
            self._schedule(key)
        return snapshot

    async def get(self, request_id: str, *, billing_context: str) -> OcrTask:
        key = self._key(request_id, billing_context)
        task = await asyncio.to_thread(self._load, key)
        if task.state in {"pending", "parsing"} or task.billing.state == "pending":
            self._schedule(key)
        return task

    async def recognize(self, request: OcrRequest, *, timeout_s: float = 30.0) -> OcrTask:
        if timeout_s <= 0:
            raise _error("invalid_document", "OCR wait timeout must be positive.")
        # Immediate calls are bounded independently of the attachment business threshold.
        selected = request.page_indexes
        if selected is not None and len(selected) > 8:
            raise _error("limit_exceeded", "Use submit for more than eight pages.")
        if selected is None:
            count = await asyncio.to_thread(self._count_pages, request.document)
            if count > 8:
                raise _error("limit_exceeded", "Use submit for more than eight pages.")
        task = await self.submit(request)
        try:
            async with asyncio.timeout(timeout_s):
                while task.state not in {"parsed", "failed"}:
                    await asyncio.sleep(0.02)
                    task = await self.get(
                        request.request_id, billing_context=request.billing_context
                    )
        except TimeoutError:
            raise OcrError(
                OcrFailure("timeout", "OCR is still running; query the original request.", True),
                request.request_id,
            ) from None
        return task

    async def read_asset(self, request_id: str, asset_ref: str, *, billing_context: str) -> bytes:
        key = self._key(request_id, billing_context)
        await asyncio.to_thread(self._load, key)

        def read() -> bytes | None:
            with self._db() as db:
                row = db.execute(
                    "SELECT content FROM assets WHERE key=? AND ref=?", (key, asset_ref)
                ).fetchone()
            return bytes(row[0]) if row else None

        content = await asyncio.to_thread(read)
        if content is None:
            raise _error("not_found", "OCR asset not found.")
        return content

    def _count_pages(self, document: OcrDocument) -> int:
        with worker_directory() as (directory, _held):
            source = directory / "source"
            source.write_bytes(document.content)
            return self._prepare(source, document.media_type, None, directory / "pages.pdf")[0]

    def _prepare(
        self, source: Path, media_type: str, selection, target: Path
    ) -> tuple[int, tuple[int, ...], bool]:
        try:
            result = run_in_isolated_process_sync(
                "deeptutor.services.ocr.prepare:prepare_document",
                str(source),
                media_type,
                selection,
                self.max_pages,
                self.max_bytes,
                str(target),
                timeout=PREPARE_TIMEOUT_S,
            )
        except IsolatedWorkerTimeout:
            raise _error(
                "timeout", "Reading this file took too long. Please retry.", True
            ) from None
        except (IsolatedWorkerCrashed, OSError):
            raise _error(
                "dependency_unavailable", "Attachment parsing failed. Please retry.", True
            ) from None
        if isinstance(result, Refusal):
            raise _error(result.code, result.message)
        return result

    def _prepare_stored(self, key: str, meta: dict, directory: Path) -> tuple[tuple[int, ...], int]:
        """Record the PDF this task sends to OCR, unless an earlier attempt did.

        Whole PDFs are not stored twice. Returns the selected page indexes and the page count.
        """
        with self._db() as db:
            rowid, prepared = db.execute(
                "SELECT rowid, prepared IS NOT NULL FROM tasks WHERE key=?", (key,)
            ).fetchone()
            if prepared:
                return self._prepared_header(db, rowid)[0]
        source, target = directory / "source", directory / "selected.pdf"
        with self._db() as db, db.blobopen("tasks", "content", rowid, readonly=True) as blob:
            with source.open("wb") as output:
                shutil.copyfileobj(blob, output, _COPY_BYTES)
        count, indices, written = self._prepare(
            source, meta["media_type"], meta["page_indexes"], target
        )
        header = json.dumps({"count": count, "indices": indices, "whole": not written})
        head = header.encode() + b"\n"
        size = len(head) + (target.stat().st_size if written else 0)
        with self._db() as db:
            db.execute("UPDATE tasks SET prepared=zeroblob(?) WHERE key=?", (size, key))
            with db.blobopen("tasks", "prepared", rowid) as blob:
                blob.write(head)
                if written:
                    with target.open("rb") as pages:
                        shutil.copyfileobj(pages, blob, _COPY_BYTES)
        source.unlink()
        target.unlink(missing_ok=True)
        return indices, count

    @staticmethod
    def _prepared_header(
        db: sqlite3.Connection, rowid: int
    ) -> tuple[tuple[tuple[int, ...], int], bool, int]:
        """(Page indexes, page count), whether they are the original file, and where they start."""
        with db.blobopen("tasks", "prepared", rowid, readonly=True) as blob:
            head, newline, _pages = blob.read(_HEADER_BYTES).partition(b"\n")
            if not newline:
                # An older record: the PDF is base64 inside the JSON. Such a task may
                # have been paid for already, so its exact file must be sent again.
                prepared, whole, start = json.loads(head + blob.read()), False, 0
            else:
                prepared, start = json.loads(head), len(head) + 1
                whole = prepared["whole"]
        return (tuple(prepared["indices"]), prepared["count"]), whole, start

    def _write_prepared(self, key: str, target: Path) -> None:
        """Copy the PDF sent to OCR out of the database without holding it in memory."""
        with self._db() as db:
            (rowid,) = db.execute("SELECT rowid FROM tasks WHERE key=?", (key,)).fetchone()
            _pages, whole, start = self._prepared_header(db, rowid)
            column = "content" if whole else "prepared"
            with db.blobopen("tasks", column, rowid, readonly=True) as blob:
                if start == 0:
                    target.write_bytes(base64.b64decode(json.loads(blob.read())["pdf"]))
                    return
                blob.seek(0 if whole else start)
                with target.open("wb") as output:
                    shutil.copyfileobj(blob, output, _COPY_BYTES)

    def _work(self, key: str) -> None:
        with lock_task(self.root, key) as owned:
            if not owned:
                return
            self._convert(key)
        # Only after the lock is free: from here on, whoever discards the task can do it alone.
        if is_discarded(self.root, key):
            discard_tasks(self.root, [key])

    def _convert(self, key: str) -> None:
        with self._db() as db:
            row = db.execute("SELECT request, snapshot FROM tasks WHERE key=?", (key,)).fetchone()
        if row is None:  # Deleted while it was waiting for a thread.
            return
        task = _TASK.validate_json(row["snapshot"])
        if task.state in {"parsed", "failed"} and task.billing.state == "settled":
            return
        meta = json.loads(row["request"])
        if task.billing.state == "pending":
            if self._job_is_forgotten(key):
                self._leave_charge_open(key, task)
                return
            if task.state == "parsed":
                self._ask_for_charge(key, meta, task)
                return
        reading = _Reading(task.billing)
        result = None
        failure = None
        try:
            with worker_directory() as (directory, _held):
                indices, count = self._prepare_stored(key, meta, directory)
                # Every large write comes before the payment: on a full disk the student has paid
                # nothing and can simply retry. Page pictures are later cut from the same file.
                pages_pdf = directory / "pages.pdf"
                self._write_prepared(key, pages_pdf)
                if not self._recognize_pages(key, meta, task, pages_pdf, len(indices), reading):
                    return
                status, records = reading.status, reading.records
                if status is None:
                    raise reading.refused or _error(
                        "dependency_unavailable", "OCR service is not configured.", True
                    )
                pages = self._translate(key, pages_pdf, indices, records)
                result = OcrResult(count, pages, reading.receipt())
                if status not in {"ok", "partial"} or len(records) < len(indices):
                    if reading.refused is not None and len(records) < len(indices):
                        failure = reading.refused.failure
                    else:
                        code = {
                            "cost_refused": "quota_exceeded",
                            "budget_exhausted": "quota_exceeded",
                            "auth_failed": "dependency_unavailable",
                            "unavailable": "dependency_unavailable",
                            "timeout": "timeout",
                        }.get(status, "recognition_failed")
                        failure = OcrFailure(code, "OCR could not complete this document.", True)
        except OcrError as exc:
            failure = exc.failure
        except sqlite3.OperationalError as exc:
            if _is_locked(exc):
                # The task stays as recorded. The next request resumes it under the same key, so
                # a finished conversion is fetched again and not lost.
                raise
            failure = OcrFailure("recognition_failed", "OCR conversion failed.", True)
        except Exception:
            failure = OcrFailure("recognition_failed", "OCR conversion failed.", True)
        billing = reading.receipt()
        expires = self._expiry() if billing.state == "settled" else None
        self._save(
            key,
            OcrTask(
                task.request_id,
                "failed" if failure else "parsed",
                result,
                failure,
                billing,
                expires,
            ),
        )

    def _job_is_forgotten(self, key: str) -> bool:
        now = time.time()
        with self._db() as db:
            # Tasks from before this time was recorded count from now on.
            db.execute(
                "INSERT INTO task_retention (key, created_at) VALUES (?, ?) ON CONFLICT(key) "
                "DO UPDATE SET created_at=coalesce(created_at, excluded.created_at)",
                (key, now),
            )
            (created_at,) = db.execute(
                "SELECT created_at FROM task_retention WHERE key=?", (key,)
            ).fetchone()
        return now - created_at > OWN_JOB_KEPT_S

    def _leave_charge_open(self, key: str, task: OcrTask) -> None:
        """Do no work for a task whose charge nobody can tell; asking again would pay again.

        An unknown charge is never zero, so the task and its spend record stay to be reconciled.
        """
        if task.state not in {"parsed", "failed"}:
            failure = OcrFailure("timeout", "OCR could not complete this document.", True)
            self._save(key, replace(task, state="failed", failure=failure))

    def _ask_for_charge(self, key: str, meta: dict, task: OcrTask) -> None:
        """Settle a task whose text is complete; a failure leaves it for the next request."""
        reading = _Reading(task.billing)
        calls = CloudCalls(self.root / "tasks.sqlite", key, self.accounting.ledger)
        try:
            with worker_directory() as (directory, _held):
                indices, _count = self._prepare_stored(key, meta, directory)
                pdf = directory / "pages.pdf"
                self._write_prepared(key, pdf)
                pages = calls.own_pages() or list(range(len(indices)))
                if is_discarded(self.root, key) or self._refusal(key, meta, len(pages)):
                    return
                self._run_own(key, meta, task, pdf, pages, len(indices), reading)
        except Exception as exc:
            if _is_locked(exc):
                raise
            logger.warning("the charge of an OCR task is still unknown: %s", type(exc).__name__)
            return
        billing = replace(reading.billing, entry_refs=task.billing.entry_refs)
        self._save(
            key,
            replace(
                task,
                billing=billing,
                result=replace(task.result, billing=billing) if task.result else None,
                expires_at=self._expiry() if billing.state == "settled" else None,
            ),
        )

    @staticmethod
    def _expiry() -> str:
        return (datetime.now(timezone.utc) + timedelta(days=7)).isoformat()

    def _refusal(self, key: str, meta: dict, pages: int) -> OcrError | None:
        """Why the own service must not be asked; otherwise the intent to pay is on record."""
        try:
            self.budget.check(meta["billing_context"])
            # A persisted intent precedes every possibly paid exchange.
            self.accounting.begin(key, pages)
        except OcrError as exc:
            return exc
        except Exception:
            return _error("accounting_unavailable", "OCR accounting unavailable.", True)
        return None

    def _recognize_pages(
        self, key: str, meta: dict, task: OcrTask, pdf: Path, count: int, reading: _Reading
    ) -> bool:
        """Ask the engines in order for the pages of ``pdf`` that are still open.

        False if there is nothing to record: the task was discarded, or stays as it was.
        """
        engines = [e for e in (self.route(count) if self.route else ()) if e.name != "manual"]
        order = [(engine.name, engine) for engine in engines] or [(OWN_SERVICE, None)]
        calls = CloudCalls(self.root / "tasks.sqlite", key, self.accounting.ledger)
        reading.cloud_refs = calls.entry_ids()
        unsettled = task.billing.state == "pending"
        if unsettled and not reading.cloud_refs:
            # The own service has the whole file already; another engine would be paid as well.
            order = [(OWN_SERVICE, None)] + [step for step in order if step[0] != OWN_SERVICE]
        statuses: dict[str, str] = {}
        for name, engine in order:
            left = [page for page in range(count) if page not in reading.records]
            if not left:
                break
            run_if = getattr(engine, "run_if", None)
            if run_if is not None and not run_if(statuses):
                continue
            if is_discarded(self.root, key):
                return False
            if name == OWN_SERVICE:
                refusal = self._refusal(key, meta, len(left))
                if refusal is not None and unsettled:
                    if task.state != "failed":
                        raise refusal
                    self._save(key, task)
                    return False
                if refusal is not None:
                    reading.refused = refusal
                    statuses[name] = "unavailable"
                    continue
                calls.remember_own(left)
                status, read = self._run_own(key, meta, task, pdf, left, count, reading)
            else:
                self._save(
                    key,
                    replace(
                        task,
                        state="parsing",
                        failure=None,
                        billing=reading.billing,
                        expires_at=None,
                    ),
                )
                status, read = self._run_cloud(calls.recorded(engine), pdf, left, count)
                reading.cloud_refs = calls.entry_ids()
            statuses[name] = status
            reading.add(status, {left[page]: read[page] for page in read if page < len(left)})
        reading.finish(count)
        return True

    @staticmethod
    def _cut(pdf: Path, name: str, pages: list[int], count: int) -> Path:
        """The pages to send to one engine, in the same bytes every time."""
        if len(pages) == count:
            return pdf
        part = pdf.with_name(f"{name}.pdf")
        pdf_backend.split_pages(pdf, [(page, page + 1) for page in pages], part)
        return part

    def _run_cloud(
        self, engine: Any, pdf: Path, pages: list[int], count: int
    ) -> tuple[str, dict[int, dict]]:
        """The status of a cloud engine, and its records by position in ``pages``."""
        source = self._cut(pdf, engine.name, pages, count)
        try:
            result = engine.run(source, list(range(len(pages))), pdf.with_name(f"{engine.name}-work"))
        except Exception as exc:  # noqa: BLE001 - another engine can still read the pages
            logger.warning("OCR engine %s stopped: %s", engine.name, type(exc).__name__)
            return "error", {}
        if result.status not in _READ:
            logger.warning("OCR engine %s failed: %s", engine.name, result.error or result.status)
        return result.status, {
            page: outcome.record for page, outcome in result.pages.items() if outcome.status == "ok"
        }

    def _run_own(
        self,
        key: str,
        meta: dict,
        task: OcrTask,
        pdf_path: Path,
        pages: list[int],
        count: int,
        reading: _Reading,
    ) -> tuple[str, dict[int, dict]]:
        """The status of the own service, and its records by position in ``pages``."""
        pdf = self._cut(pdf_path, OWN_SERVICE, pages, count).read_bytes()
        digest = hashlib.sha256(pdf).hexdigest()
        upload = [(digest, pdf)]
        del pdf
        reading.billing = BillingReceipt("pending", (key,), None, None)
        if task.state != "parsed":
            self._save(
                key,
                replace(
                    task, state="parsing", failure=None, billing=reading.billing, expires_at=None
                ),
            )
        whole = len(pages) == count
        response = self.transport.run_job(
            upload,
            token=self.token,
            # The service refuses one id with two different files.
            client_job_id=key if whole else hashlib.sha256(f"{key}{digest}".encode()).hexdigest(),
            max_usd=self.max_usd,
            max_usd_worst=self.max_usd_worst,
            # Both modes use the currently deployed engine; fast reduces parallelism.
            max_pages_per_call=max(PAGES_PER_CALL, len(pages)),
            max_containers=1 if meta["mode"] == "fast" else 2,
            timeout_s=self.timeout_s,
            # The remote engine may take 25 minutes; the file stays on disk.
            on_job_id=lambda _job_id: upload.clear(),
        )
        upload.clear()
        amount = response.actual_usd
        if (
            response.status in {"cost_refused", "budget_exhausted", "auth_failed"}
            and not response.needs_reconcile
        ):
            amount = 0.0
        try:
            reading.billing = self.accounting.finish(
                key, status=response.status, amount=amount, job_id=response.job_id
            )
        except Exception:
            raise _error("accounting_unavailable", "OCR accounting needs reconciliation.", True)
        book = response.books.get(digest, {})
        failed = set(book.get("status", {}).get("failed_page_indexes", []))
        return response.status, {
            record["page_index"]: record
            for record in book.get("ocr_pages", {}).get("pages", [])
            if record["page_index"] not in failed
        }

    def _save_picture(self, key: str, ref: str, pdf: Path, page_index: int) -> bool:
        """Keep the page picture of one figure; its loss must not cost the recognized text."""
        try:
            # Render locally rather than trusting vendor paths or credential-bearing URLs.
            image = pdf_backend.render_page(pdf, page_index)
            with self._db() as db:
                db.execute("INSERT OR REPLACE INTO assets VALUES (?, ?, ?)", (key, ref, image))
        except Exception as exc:  # noqa: BLE001 - the text was paid for
            if _is_locked(exc):
                raise
            logger.warning("OCR page picture could not be kept: %s", type(exc).__name__)
            return False
        return True

    def _translate(
        self, key: str, pdf: Path, indices: tuple[int, ...], records: dict[int, dict]
    ) -> tuple[OcrPage, ...]:
        pages = []
        for local_index, physical_index in enumerate(indices):
            record = records.get(local_index)
            if record is None:
                pages.append(
                    OcrPage(physical_index, "", (), PageQuality("missing", None, ("missing_page",)))
                )
                continue
            elements, markdown, issues = [], [], ()
            for index, element in enumerate(record.get("elements", [])):
                category = element.get("category", "text")
                kind = _KINDS.get(category, "text")
                text = str(element.get("content") or "")
                if kind == "formula":
                    text = _drop_delimiters(text)
                box = element.get("bbox")
                bbox = None
                if box and len(box) == 4:
                    scale = 1000 if record.get("bbox_space") == "norm1000" else None
                    if scale:
                        values = tuple(max(0.0, min(1.0, float(v) / scale)) for v in box)
                        if values[0] < values[2] and values[1] < values[3]:
                            bbox = values
                ref = None
                if kind in {"table", "figure"}:
                    ref = f"p{physical_index}-e{index}"
                    if not self._save_picture(key, ref, pdf, local_index):
                        markdown.append(MISSING_PICTURE.format(page=physical_index + 1))
                        ref, issues = None, ("missing_picture",)
                elements.append(LayoutElement(kind, bbox, text or None, ref))
                if kind == "formula":
                    markdown.append(f"$$\n{text}\n$$")
                elif text:
                    markdown.append(text)
                if ref:
                    markdown.append(f"![{kind}](ocr-asset:{ref})")
            pages.append(
                OcrPage(
                    physical_index,
                    "\n\n".join(markdown),
                    tuple(elements),
                    PageQuality("unmeasured", None, issues),
                )
            )
        return tuple(pages)
