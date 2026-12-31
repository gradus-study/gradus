"""Evidence-owned conversation originals, parsing and retrieval."""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

import asyncio
from collections.abc import Collection, Sequence
from contextlib import closing, contextmanager, nullcontext
from dataclasses import asdict, dataclass
import hashlib
from io import BytesIO
import json
import logging
import os
from pathlib import Path
import re
import sqlite3
import time
from types import SimpleNamespace
from typing import Iterator, Literal, NamedTuple
import uuid

from deeptutor.services.path_service import PathService, get_path_service
from deeptutor.services.rag.attachment_catalog import (
    DeletedConversation,
    DeletionScope,
    _run_async,
    catalog,
    conversation_library,
    conversation_library_references,
    delete_conversation_library,
    owned_document,
)

ATTACHMENT_KEY_PREFIX = "attachment:"

logger = logging.getLogger(__name__)

DEFAULT_ATTACHMENT_RETENTION_DAYS = 30
DEFAULT_ATTACHMENT_PARSE_MAX_WAIT_S = 24 * 60 * 60
#: How long an old .ppt may queue for one of the document processes all students share. The
#: conversion has its own limit of 45 seconds after that.
OFFICE_QUEUE_WAIT_S = 40.0
#: This limit includes queueing.
NATIVE_READ_WAIT_S = 115.0
#: The part of the read limit that one process may use.
NATIVE_READ_TIMEOUT_S = 90.0
#: Local work before an attempt parses or reaches OCR: the conversion and the read above, plus
#: a margin for the database.
SUBMISSION_LEASE_S = 210.0
#: A retry waits this long for the unknown charge of the attempt it continues.
SETTLEMENT_WAIT_S = 60.0
#: The web client recognizes this sentence and shows it translated.
READER_BUSY = "Many files are being read right now. Please try again later."


@contextmanager
def _database() -> Iterator[sqlite3.Connection]:
    path = get_path_service().get_parse_cache_root() / "chat_attachments.sqlite"
    path.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(path)
    try:
        with db:
            db.execute("""CREATE TABLE IF NOT EXISTS attachment_parses (
            session_id TEXT NOT NULL, attachment_id TEXT NOT NULL,
            state TEXT NOT NULL, PRIMARY KEY (session_id, attachment_id))""")
            db.execute("CREATE TABLE IF NOT EXISTS deleted_sessions (session_id TEXT PRIMARY KEY)")
            db.execute("""CREATE TABLE IF NOT EXISTS attachment_jobs (
                session_id TEXT, attachment_id TEXT, filename TEXT, request_id TEXT,
                snapshot TEXT, PRIMARY KEY(session_id, attachment_id))""")
            db.execute("""CREATE TABLE IF NOT EXISTS attachment_copies (
                session_id TEXT, attachment_id TEXT, library_ref TEXT NOT NULL,
                PRIMARY KEY(session_id, attachment_id))""")
            yield db
    finally:
        db.close()


def request_attachment_parse(session_id: str, attachment_id: str) -> None:
    """Idempotently record pending work; never parse on the upload path."""
    with _database() as db:
        db.execute(
            "INSERT OR IGNORE INTO attachment_parses SELECT ?, ?, 'pending' "
            "WHERE NOT EXISTS (SELECT 1 FROM deleted_sessions WHERE session_id = ?)",
            (session_id, attachment_id, session_id),
        )
        db.commit()


def _scope(session_id: str, attachment_id: str) -> str:
    # Issued internally, never accepted from a student or forwarded to the conversion service.
    return hashlib.sha256(json.dumps([session_id, attachment_id]).encode()).hexdigest()


class AttachmentOwner(NamedTuple):
    """The attachment an OCR scope belongs to."""

    session_id: str
    attachment_id: str
    #: The attempt whose result evidence has not taken from OCR yet.
    unfinished: str | None


def attachment_ocr_scopes(paths: PathService | None = None) -> dict[str, AttachmentOwner] | None:
    """Owner of every OCR scope that still has one; None if the records prove nothing.

    That is the case without a registry, and for one without any row: it was created again after
    a loss, because a deleted conversation leaves its mark. Changes nothing.
    """
    path = (paths or get_path_service()).get_parse_cache_root() / "chat_attachments.sqlite"
    if not path.is_file():
        return None
    with closing(sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True)) as db:
        rows = db.execute(
            "SELECT session_id, attachment_id, snapshot FROM attachment_jobs"
        ).fetchall()
        if not rows and not db.execute("SELECT 1 FROM deleted_sessions LIMIT 1").fetchone():
            return None
    owners = {}
    for session_id, attachment_id, snapshot in rows:
        attempt = attachment_parse_attempt(json.loads(snapshot))
        unfinished = attempt["state"] in {"pending", "parsing"} and not attempt.get("needs_reparse")
        owners[_scope(session_id, attachment_id)] = AttachmentOwner(
            session_id, attachment_id, attempt["request_id"] if unfinished else None
        )
    return owners


def attachment_parse_attempt(status: dict) -> dict:
    """The attempt a student is waiting for: a retry of the unread pages, or else the only one.

    During such a retry ``status`` itself still describes the earlier text, which stays readable.
    """
    status = dict(status)
    retry = status.pop("retry", None)
    if retry is None:
        return status
    return {**status, "failure": None, **retry, "earlier_request_id": status["request_id"]}


def attachment_parse_status(session_id: str, attachment_id: str) -> dict | None:
    """Detached durable state; called only inside an authorized conversation scope."""
    with _database() as db:
        if db.execute(
            "SELECT 1 FROM deleted_sessions WHERE session_id=?", (session_id,)
        ).fetchone():
            return None
        row = db.execute(
            "SELECT snapshot FROM attachment_jobs WHERE session_id=? AND attachment_id=?",
            (session_id, attachment_id),
        ).fetchone()
        return json.loads(row[0]) if row else None


def attachment_filename(session_id: str, attachment_id: str) -> str | None:
    """Return the original filename recorded for an attachment."""
    with _database() as db:
        row = db.execute(
            "SELECT filename FROM attachment_jobs WHERE session_id=? AND attachment_id=?",
            (session_id, attachment_id),
        ).fetchone()
        return str(row[0]) if row and row[0] else None


def library_copy(session_id: str, attachment_id: str) -> str | None:
    """The library that was given a copy of a long PDF; empty if a shared library has the file.

    None: nothing was decided yet. The answer stays after the student deletes the copy.
    """
    with _database() as db:
        row = db.execute(
            "SELECT library_ref FROM attachment_copies WHERE session_id=? AND attachment_id=?",
            (session_id, attachment_id),
        ).fetchone()
        return row[0] if row else None


def record_library_copy(session_id: str, attachment_id: str, library_ref: str) -> None:
    with _database() as db:
        db.execute(
            "INSERT OR IGNORE INTO attachment_copies SELECT ?, ?, ? "
            "WHERE NOT EXISTS (SELECT 1 FROM deleted_sessions WHERE session_id=?)",
            (session_id, attachment_id, library_ref, session_id),
        )


def _parse_max_wait_s() -> float:
    raw = os.environ.get(
        "DEEPTUTOR_ATTACHMENT_PARSE_MAX_WAIT_S",
        str(DEFAULT_ATTACHMENT_PARSE_MAX_WAIT_S),
    )
    try:
        return max(0.0, float(raw))
    except (TypeError, ValueError):
        return float(DEFAULT_ATTACHMENT_PARSE_MAX_WAIT_S)


def _parse_wait_expired(status: dict, *, now: float | None = None) -> bool:
    started_at = status.get("started_at")
    if not isinstance(started_at, (int, float)):
        return False
    return (time.time() if now is None else now) - started_at >= _parse_max_wait_s()


def _is_transient_lookup_error(exc: BaseException) -> bool:
    """Classify transport outages separately from explicit task failures.

    A timeout or connection error means ``get`` returned no task
    result, so the durable task remains pending/parsing. Explicit OCR failures
    (including quota, access and not_found) are terminal lookup outcomes;
    malformed adapters and other exceptions are deterministic failures.
    """
    from deeptutor.services.ocr.interface import OcrError

    if isinstance(exc, OcrError):
        return exc.failure.code in {"timeout", "dependency_unavailable"}
    # A full disk or a busy database here loses nothing: OCR still holds the paid result.
    if isinstance(exc, (OSError, sqlite3.OperationalError)):
        return True
    return False


async def submit_attachment_parse(
    session_id: str,
    attachment_id: str,
    *,
    filename: str,
    media_type: str,
    content: bytes | Path,
    request_id: str | None = None,
    retry_of: str | None = None,
    ocr=None,
) -> dict:
    """Extract native text or accept one OCR attempt; retries require a new caller key.

    Pass a stored file as its path, so that this process does not hold a large one in memory.

    A retry of a partly read file sends only its unread pages. The earlier text stays readable and
    is replaced once the retry has read more. While OCR has not settled the last attempt, or its
    result was never taken, the retry continues that attempt under its own ID and pays nothing new.

    Only the pages of a PDF without readable text are sent to OCR. If OCR fails, the text of the
    other pages is kept: the state is "parsed", with ``failure`` and ``unread_pages`` in the status.
    """
    from deeptutor.services.ocr import discard_ocr_scopes, get_ocr_service
    from deeptutor.services.ocr.interface import OcrDocument, OcrError, OcrRequest
    from deeptutor.services.rag.attachment_store import get_attachment_store
    from deeptutor.utils.document_extractor import CorruptDocumentError

    scope = _scope(session_id, attachment_id)
    existing = await asyncio.to_thread(attachment_parse_status, session_id, attachment_id)
    unsettled = None
    if retry_of and existing and existing["request_id"] == retry_of and not existing.get("retry"):
        unsettled = await asyncio.to_thread(_unsettled_attempt, scope, existing)
        request_id = unsettled or request_id
    if request_id is None and existing and existing.get("state") in {"pending", "parsing"}:
        request_id = existing.get("request_id") or None
    request_id = request_id or await asyncio.to_thread(
        _content_key, session_id, attachment_id, content
    )
    initial = {
        "request_id": request_id,
        "state": "pending",
        "failure": None,
        "filename": filename,
        "page_count": None,
        "mime_type": media_type,
        "started_at": time.time(),
        # OCR does not know this attempt yet. Readers in any process must not ask it before this
        # time; afterwards the submitting process counts as lost.
        "submitting_until": time.time() + SUBMISSION_LEASE_S,
    }
    if unsettled:
        initial["continued"] = True

    def reserve() -> None:
        with _database() as db:
            # Held from here, so that no deletion can slip between the check and the record.
            db.execute("BEGIN IMMEDIATE")
            if db.execute(
                "SELECT 1 FROM deleted_sessions WHERE session_id=?", (session_id,)
            ).fetchone():
                raise ValueError("Conversation deleted")
            current = db.execute(
                "SELECT request_id, snapshot FROM attachment_jobs "
                "WHERE session_id=? AND attachment_id=?",
                (session_id, attachment_id),
            ).fetchone()
            if current and current[0] != request_id and current[0] != retry_of:
                raise ValueError("Attachment attempt changed")
            if retry_of and (not current or current[0] not in {retry_of, request_id}):
                raise ValueError("Invalid retry lineage")
            earlier = json.loads(current[1]) if current else {}
            if retry_of and current[0] == retry_of and earlier["state"] == "parsed":
                if running := earlier.get("retry"):
                    if running["request_id"] != request_id:
                        raise ValueError("Attachment attempt changed")
                    return
                if not earlier.get("unread_pages"):
                    raise ValueError("Every page was read")
                earlier["retry"] = {
                    key: initial[key]
                    for key in (
                        "request_id",
                        "state",
                        "started_at",
                        "submitting_until",
                        "continued",
                    )
                    if key in initial
                } | {"ocr_pages": earlier["unread_pages"]}
                db.execute(
                    "UPDATE attachment_jobs SET snapshot=? WHERE session_id=? AND attachment_id=?",
                    (json.dumps(earlier), session_id, attachment_id),
                )
            elif not current:
                db.execute(
                    "INSERT INTO attachment_jobs VALUES (?, ?, ?, ?, ?)",
                    (session_id, attachment_id, filename, request_id, json.dumps(initial)),
                )
            elif retry_of and current[0] == retry_of:
                db.execute(
                    "UPDATE attachment_jobs SET request_id=?, snapshot=?, filename=? "
                    "WHERE session_id=? AND attachment_id=?",
                    (
                        request_id,
                        json.dumps(initial),
                        filename,
                        session_id,
                        attachment_id,
                    ),
                )

    await asyncio.to_thread(reserve)
    current = await asyncio.to_thread(attachment_parse_status, session_id, attachment_id)
    again: list[int] | None = None  # The unread pages, when the others were read before.
    ocr_retry_of = retry_of
    if current and current["state"] == "parsed":
        attempt = attachment_parse_attempt(current)
        if "earlier_request_id" not in attempt or attempt["request_id"] != request_id:
            return current
        initial, again = attempt, attempt["ocr_pages"]
        # OCR refuses a new attempt while the charge of the last one is unknown.
        ocr_retry_of = current.get("last_retry") or retry_of
    elif retry_of and not unsettled:
        # The replaced attempt read nothing; whatever it left would stay on the disk.
        await get_attachment_store().delete_parse_products(
            session_id, attachment_id, original_filename=filename, request_id=retry_of
        )
    if unsettled:
        return await _continue_attempt(session_id, attachment_id, initial, ocr)
    parse_content, parse_media_type = content, media_type
    if filename.lower().endswith(".ppt"):
        try:
            from deeptutor.services.office_preview import MAX_OFFICE_BYTES, render_office_pdf

            parse_content = await render_office_pdf(
                # One byte over the limit is enough to be refused.
                await asyncio.to_thread(_read, content, MAX_OFFICE_BYTES + 1),
                filename,
                get_path_service().get_parse_cache_root() / "office_preview",
                wait=OFFICE_QUEUE_WAIT_S,
            )
            parse_media_type = "application/pdf"
        except Exception as exc:
            from deeptutor.services.office_preview import (
                OfficePreviewConversionFailed,
                OfficePreviewInvalid,
                OfficePreviewTimeout,
            )

            return await _record_failure(
                session_id,
                attachment_id,
                initial,
                exc,
                retry_of=retry_of,
                default_code=(
                    "timeout"
                    if isinstance(exc, OfficePreviewTimeout)
                    else "invalid_document"
                    if isinstance(exc, (OfficePreviewConversionFailed, OfficePreviewInvalid))
                    else "dependency_unavailable"
                ),
            )
    native_name = filename if parse_content is content else "converted.pdf"
    try:
        native = [] if again else await _native_pages(native_name, parse_content)
        damaged, native = native is None, native or []
    except Exception as exc:
        return await _record_failure(
            session_id,
            attachment_id,
            initial,
            exc,
            retry_of=retry_of,
        )
    # Other formats have no scanned pages.
    ocr_pages = again or [
        index
        for index, text in enumerate(native)
        if native_name.lower().endswith(".pdf") and not _is_readable(text)
    ]
    if native and not ocr_pages:
        task = SimpleNamespace(
            request_id=request_id,
            state="parsed",
            failure=None,
            result=SimpleNamespace(
                page_count=len(native),
                pages=[
                    SimpleNamespace(page_index=index, markdown=text, elements=())
                    for index, text in enumerate(native)
                ],
            ),
        )
        return await _retain_products(
            session_id, attachment_id, initial, task, None, None, retry_of=retry_of
        )
    try:
        if ocr_pages and not again:
            initial["ocr_pages"], initial["page_count"] = ocr_pages, len(native)
            await _keep_native_pages(session_id, attachment_id, initial, native)
        if parse_content is content and native_name.lower().endswith(".pdf"):
            # A long PDF keeps its own text but is not recognized. Slides have no page limit;
            # only the pages to recognize count, as the OCR service checks.
            try:
                _check_page_limit(len(native) or await _pdf_page_count(parse_content))
            except OcrError as exc:
                if damaged:
                    # Its length is not why there is no text.
                    raise CorruptDocumentError(
                        f"{filename}: the PDF is damaged", filename=filename
                    ) from exc
                raise
        await asyncio.to_thread(_check_ocr_size, parse_content)
        ocr = ocr or get_ocr_service()
        task = await ocr.submit(
            OcrRequest(
                request_id,
                scope,
                OcrDocument(await asyncio.to_thread(_read, parse_content), parse_media_type),
                page_indexes=tuple(ocr_pages) or None,
            ),
            retry_of=ocr_retry_of,
        )
    except Exception as exc:
        return await _record_failure(session_id, attachment_id, initial, exc, retry_of=retry_of)
    # A deletion marks the conversation before it removes the OCR tasks, so a task it did not see
    # was accepted after the mark.
    if await asyncio.to_thread(_is_deleted, session_id):
        await asyncio.to_thread(discard_ocr_scopes, [scope])
        await get_attachment_store().delete_attachment(session_id, attachment_id)
        return initial
    if task.state in {"parsed", "failed"}:
        return await _retain_products(
            session_id,
            attachment_id,
            initial,
            task,
            ocr,
            None,
            retry_of=retry_of,
        )
    await asyncio.to_thread(
        _record_task, session_id, attachment_id, filename, task, retry_of=retry_of
    )
    status = await asyncio.to_thread(attachment_parse_status, session_id, attachment_id)
    return status or initial


def _unsettled_attempt(scope: str, status: dict) -> str | None:
    """The last OCR attempt, if its result or its charge is still open; it is paid only once."""
    from deeptutor.services.ocr import list_ocr_tasks

    last = status.get("last_retry") or status["request_id"]
    for task in list_ocr_tasks(billing_context=scope):
        if task.request_id == last and (
            task.expires_at is None or task.state == "parsed" or status.get("untaken")
        ):
            return last
    return None


async def _continue_attempt(session_id: str, attachment_id: str, attempt: dict, ocr) -> dict | None:
    """Take the result of an attempt OCR already has, or let OCR go on with it."""
    from deeptutor.services.ocr import get_ocr_service

    try:
        ocr = ocr or get_ocr_service()
        scope = _scope(session_id, attachment_id)
        # OCR resumes it here, or asks once more for its charge, under the key of the first call.
        task = await ocr.get(attempt["request_id"], billing_context=scope)
    except Exception as exc:
        return await _record_failure(session_id, attachment_id, attempt, exc)
    if task.state in {"parsed", "failed"} and task.billing.state == "settled":
        return await _retain_products(session_id, attachment_id, attempt, task, ocr, None)
    running = SimpleNamespace(
        request_id=task.request_id, state="parsing", failure=None, result=None
    )
    await asyncio.to_thread(_record_task, session_id, attachment_id, attempt["filename"], running)
    return await asyncio.to_thread(attachment_parse_status, session_id, attachment_id)


def _is_untaken(task) -> bool:
    """Whether OCR may still have more to say about an attempt that ended here."""
    if hasattr(task, "untaken"):
        return task.untaken
    return hasattr(task, "billing") and task.billing.state == "pending"


def _is_deleted(session_id: str) -> bool:
    with _database() as db:
        found = db.execute("SELECT 1 FROM deleted_sessions WHERE session_id=?", (session_id,))
        return found.fetchone() is not None


def _is_readable(text: str) -> bool:
    # Sparse pages still require OCR; page headers added by a reader must not pass for text.
    return sum(c.isalnum() for c in text) >= 20


async def _keep_native_pages(
    session_id: str, attachment_id: str, status: dict, pages: Sequence[str]
) -> None:
    """Store the text found locally before OCR starts: OCR may end in another process, or fail."""
    from deeptutor.services.rag.attachment_store import get_attachment_store

    prefix = _product_prefix(status["request_id"])
    for index, text in enumerate(pages):
        await get_attachment_store().put(
            session_id=session_id,
            attachment_id=attachment_id,
            filename=f"{prefix}-p{index}.md",
            data=text.encode(),
            mime_type="text/markdown",
        )

    def record() -> None:
        with _database() as db:
            db.execute(
                "UPDATE attachment_jobs SET snapshot=json_set(snapshot, '$.ocr_pages', json(?), "
                "'$.page_count', ?) WHERE session_id=? AND attachment_id=? AND request_id=?",
                (
                    json.dumps(status["ocr_pages"]),
                    len(pages),
                    session_id,
                    attachment_id,
                    status["request_id"],
                ),
            )

    await asyncio.to_thread(record)


def _content_key(session_id: str, attachment_id: str, content: bytes | Path) -> str:
    digest = hashlib.sha256(json.dumps([session_id, attachment_id]).encode())
    with content.open("rb") if isinstance(content, Path) else BytesIO(content) as source:
        while block := source.read(1024 * 1024):
            digest.update(block)
    return digest.hexdigest()


def _read(content: bytes | Path, limit: int = -1) -> bytes:
    if isinstance(content, bytes):
        return content
    with content.open("rb") as source:
        return source.read(limit)


def _check_ocr_size(content: bytes | Path) -> None:
    """Refuse here what recognition would refuse, before the file is read into memory."""
    from deeptutor.services.config.runtime_settings import get_chat_attachment_limits
    from deeptutor.services.ocr.interface import OcrError, OcrFailure

    limit = get_chat_attachment_limits().max_file_bytes
    if isinstance(content, Path) and content.stat().st_size > limit:
        message = f"Files over {limit // (1024 * 1024)} MB are not recognized."
        raise OcrError(OcrFailure("limit_exceeded", message, False))


async def _native_pages(filename: str, content: bytes | Path) -> list[str] | None:
    """Text read locally, always in an isolated process; empty for a PDF that needs OCR whole.

    None for a PDF in which no local reader finds a page.
    """
    from deeptutor.utils.document_extractor import extract_native_pages_isolated
    from deeptutor.utils.document_validator import DocumentValidator

    # Waiting for a free process counts, so the attempt ends inside its submission lease.
    pages = await extract_native_pages_isolated(
        filename,
        content,
        max_bytes=DocumentValidator.MAX_FILE_SIZE,
        timeout=NATIVE_READ_TIMEOUT_S,
        wait=NATIVE_READ_WAIT_S,
    )
    if not pages:
        return None
    if not filename.lower().endswith(".pdf"):
        return pages
    return pages if any(map(_is_readable, pages)) else []


async def _pdf_page_count(content: bytes | Path) -> int:
    """Pages of a PDF without readable text; 0 if they cannot be counted, which OCR reports."""
    from deeptutor.utils import pdf_backend

    try:
        return await pdf_backend.async_page_count(content)
    except Exception:  # noqa: BLE001 - a damaged file
        return 0


def _check_page_limit(count: int) -> None:
    from deeptutor.services.ocr.interface import OcrError, OcrFailure
    from deeptutor.utils.document_extractor import MAX_CHAT_PDF_PAGES

    if count > MAX_CHAT_PDF_PAGES:
        message = f"The PDF has more than {MAX_CHAT_PDF_PAGES} pages."
        raise OcrError(OcrFailure("limit_exceeded", message, False))


def _product_prefix(request_id: str) -> str:
    # Different attempts may finish concurrently; their files must never overwrite each other.
    return f"parsed-{hashlib.sha256(request_id.encode()).hexdigest()}"


def _record_task(
    session_id, attachment_id, filename, task, *, retry_of=None, db=None, unread_pages=()
) -> bool:
    snapshot = {
        "request_id": task.request_id,
        "state": task.state,
        "filename": filename,
        "failure": asdict(task.failure) if task.failure else None,
        "page_count": task.result.page_count if task.result else None,
        **({"unread_pages": list(unread_pages)} if unread_pages else {}),
        **({"untaken": True} if task.failure and _is_untaken(task) else {}),
    }
    with _database() if db is None else nullcontext(db) as db:
        if db.execute(
            "SELECT 1 FROM deleted_sessions WHERE session_id=?", (session_id,)
        ).fetchone():
            return False
        current = db.execute(
            "SELECT request_id, snapshot FROM attachment_jobs WHERE session_id=? AND attachment_id=?",
            (session_id, attachment_id),
        ).fetchone()
        if not current:
            return False
        current_snapshot = json.loads(current[1])
        retry = current_snapshot.pop("retry", None)
        if retry:
            if retry["request_id"] != task.request_id:
                return False
            if task.state != "parsed":
                _record_retry(current_snapshot, retry, task)
                db.execute(
                    "UPDATE attachment_jobs SET snapshot=? WHERE session_id=? AND attachment_id=?",
                    (json.dumps(current_snapshot), session_id, attachment_id),
                )
                return True
        elif current[0] not in {task.request_id, retry_of}:
            return False
        if (
            current[0] == task.request_id
            and current_snapshot.get("state") in {"parsed", "failed"}
            and task.state != current_snapshot.get("state")
        ):
            return False
        snapshot["mime_type"] = current_snapshot.get("mime_type")
        # Cleanup may have been long ago; the wait limit counts from the new submission.
        snapshot["started_at"] = (
            time.time()
            if current_snapshot.get("needs_reparse")
            else current_snapshot.get("started_at", time.time())
        )
        if current[0] == task.request_id and "ocr_pages" in current_snapshot:
            snapshot["ocr_pages"] = current_snapshot["ocr_pages"]
            snapshot["page_count"] = snapshot["page_count"] or current_snapshot["page_count"]
        if task.state in {"pending", "parsing"} and current_snapshot.get("continued"):
            snapshot["continued"] = True
        if current_snapshot.get("cleanup_request_id"):
            snapshot["cleanup_request_id"] = current_snapshot["cleanup_request_id"]
        db.execute(
            "UPDATE attachment_jobs SET snapshot=?, request_id=? "
            "WHERE session_id=? AND attachment_id=?",
            (json.dumps(snapshot), task.request_id, session_id, attachment_id),
        )
        db.execute(
            "UPDATE attachment_parses SET state=? WHERE session_id=? AND attachment_id=?",
            (task.state, session_id, attachment_id),
        )
        return True


def _record_retry(status: dict, retry: dict, task) -> None:
    """Put a retry that is running or read nothing on record; the earlier text keeps its place."""
    accepted = "submitting_until" not in retry or hasattr(task, "billing")
    if task.state != "failed":
        retry.pop("submitting_until", None)
        status["retry"] = {**retry, "state": task.state}
        return
    if accepted:
        status["last_retry"], status["untaken"] = task.request_id, _is_untaken(task)
    if task.failure.retryable:
        status["failure"] = asdict(task.failure)
    # Otherwise the retry was refused, which says nothing new about the unread pages.


async def _record_failure(
    session_id, attachment_id, old, exc, *, retry_of=None, default_code="dependency_unavailable"
):
    from deeptutor.services.ocr.interface import OcrError, OcrFailure
    from deeptutor.services.office_preview import OfficePreviewBusy
    from deeptutor.utils.document_extractor import (
        CorruptDocumentError,
        DocumentReaderBusyError,
        DocumentTimeoutError,
        DocumentTooLargeError,
        EmptyDocumentError,
        UnsupportedDocumentError,
    )

    if await asyncio.to_thread(_is_deleted, session_id):
        from deeptutor.services.ocr import discard_ocr_scopes
        from deeptutor.services.rag.attachment_store import get_attachment_store

        await asyncio.to_thread(discard_ocr_scopes, [_scope(session_id, attachment_id)])
        await get_attachment_store().delete_parse_products(
            session_id, attachment_id, original_filename=old["filename"]
        )
        return None

    # Never expose arbitrary exception text (which may contain document data or credentials).
    if isinstance(exc, OcrError):
        failure = exc.failure
    elif isinstance(exc, DocumentTooLargeError):
        # These messages hold only the filename and our own limits. A retry would end the same way.
        failure = OcrFailure("invalid_document", str(exc), False)
    elif isinstance(exc, (DocumentReaderBusyError, OfficePreviewBusy)):
        failure = OcrFailure("dependency_unavailable", READER_BUSY, True)
    elif isinstance(exc, (DocumentTimeoutError, TimeoutError)):
        failure = OcrFailure("timeout", "Reading this file took too long. Please retry.", True)
    else:
        # Only a reader that finished can blame the file. One that was killed or could not start
        # says nothing about it.
        if isinstance(exc, (CorruptDocumentError, EmptyDocumentError, UnsupportedDocumentError)):
            default_code = "invalid_document"
        failure = OcrFailure(default_code, "Attachment parsing failed. Please retry.", True)
    if failure.code == "not_found":
        failure = OcrFailure(failure.code, failure.message, True)
    task = SimpleNamespace(
        request_id=old["request_id"], state="failed", failure=failure, result=None, untaken=True
    )
    if old.get("ocr_pages"):
        return await _retain_products(
            session_id, attachment_id, old, task, None, None, retry_of=retry_of
        )
    await asyncio.to_thread(
        _record_task, session_id, attachment_id, old["filename"], task, retry_of=retry_of
    )
    if await asyncio.to_thread(_is_deleted, session_id):
        with _database() as db:
            db.execute(
                "DELETE FROM attachment_parses WHERE session_id=? AND attachment_id=?",
                (session_id, attachment_id),
            )
            db.execute(
                "DELETE FROM attachment_jobs WHERE session_id=? AND attachment_id=?",
                (session_id, attachment_id),
            )
    return await asyncio.to_thread(attachment_parse_status, session_id, attachment_id)


async def refresh_attachment_parse(
    session_id: str,
    attachment_id: str,
    *,
    ocr=None,
    attachment_store=None,
) -> dict | None:
    """Recover a task, retain complete page/asset products in the original's store."""
    from deeptutor.services.ocr import get_ocr_service
    from deeptutor.services.ocr.interface import OcrError, OcrFailure

    status = await asyncio.to_thread(attachment_parse_status, session_id, attachment_id)
    if not status:
        return None
    old = attachment_parse_attempt(status)
    if old["state"] in {"parsed", "failed"}:
        return status
    if old.get("needs_reparse"):
        # Cleanup leaves a placeholder request id until the attachment is used
        # again. It was never submitted to OCR, so polling it would turn a
        # valid pending state into a terminal not_found failure.
        return old
    if old.get("submitting_until", 0) > time.time():
        return status
    if not isinstance(old.get("started_at"), (int, float)):
        # Older durable snapshots predate the total-wait clock. Give them one
        # bounded window from their first refresh, then persist that clock.
        started_at = time.time()

        def initialize_clock() -> None:
            with _database() as db:
                row = db.execute(
                    "SELECT request_id, snapshot FROM attachment_jobs "
                    "WHERE session_id=? AND attachment_id=?",
                    (session_id, attachment_id),
                ).fetchone()
                if not row or row[0] != old.get("request_id"):
                    return
                snapshot = json.loads(row[1])
                if not isinstance(snapshot.get("started_at"), (int, float)):
                    snapshot["started_at"] = started_at
                    db.execute(
                        "UPDATE attachment_jobs SET snapshot=? "
                        "WHERE session_id=? AND attachment_id=?",
                        (json.dumps(snapshot), session_id, attachment_id),
                    )

        await asyncio.to_thread(initialize_clock)
        status = await asyncio.to_thread(attachment_parse_status, session_id, attachment_id)
        if not status or status["state"] in {"parsed", "failed"}:
            return status
        old = status
    scope = _scope(session_id, attachment_id)
    too_late = OcrError(
        OcrFailure(
            "timeout", "Attachment parsing exceeded its total wait limit. Please retry.", True
        )
    )
    # A result that is already paid for is taken however late somebody asks for it.
    finished = _parse_wait_expired(old) and await asyncio.to_thread(
        _is_recognized, scope, old["request_id"]
    )
    if old.get("continued") and time.time() - old["started_at"] < SETTLEMENT_WAIT_S:
        if await asyncio.to_thread(_awaits_charge, scope, old["request_id"]):
            return status
    if _parse_wait_expired(old) and not finished:
        return await _record_failure(session_id, attachment_id, old, too_late)
    try:
        service = ocr or get_ocr_service()
        task = await service.get(old["request_id"], billing_context=scope)
        if task.state in {"pending", "parsing"} and _parse_wait_expired(old):
            return await _record_failure(session_id, attachment_id, old, too_late)
        return await _retain_products(
            session_id, attachment_id, old, task, service, attachment_store
        )
    except Exception as exc:
        if _is_transient_lookup_error(exc) and (finished or not _parse_wait_expired(old)):
            logger.info(
                "Transient attachment parse lookup failure for %s/%s; retaining %s",
                session_id,
                attachment_id,
                old["state"],
            )
            return status
        return await _record_failure(session_id, attachment_id, old, exc)


def _is_recognized(scope: str, request_id: str) -> bool:
    """Whether OCR holds the final result; asking the service would resume an unfinished task."""
    from deeptutor.services.ocr import list_ocr_tasks

    return any(
        task.request_id == request_id and task.expires_at is not None
        for task in list_ocr_tasks(billing_context=scope)
    )


def _awaits_charge(scope: str, request_id: str) -> bool:
    from deeptutor.services.ocr import list_ocr_tasks

    return any(
        task.request_id == request_id and task.expires_at is None and task.state == "failed"
        for task in list_ocr_tasks(billing_context=scope)
    )


async def _retain_products(
    session_id, attachment_id, old, task, service, attachment_store, *, retry_of=None
):
    from deeptutor.adapters.tm_service.source_text_v3_contract import SHORT_MATERIAL_MAX_PAGES
    from deeptutor.services.ocr import discard_ocr_scopes
    from deeptutor.services.rag.attachment_store import get_attachment_store

    store = attachment_store or get_attachment_store()
    prefix = _product_prefix(task.request_id)
    #: Set for a retry of unread pages: the attempt that read the others.
    #: It is this same attempt when that one is continued.
    earlier = old.get("earlier_request_id")
    # Pages OCR recognized; an unfinished or failed task may have some or none.
    recognized = [
        page
        for page in (task.result.pages if task.result else ())
        if task.state == "parsed" or page.quality.status != "missing"
    ]
    texts: dict[int, str] = {}
    for page in recognized:
        markdown = page.markdown
        for element in page.elements:
            if element.asset_ref:
                try:
                    data = await service.read_asset(
                        task.request_id,
                        element.asset_ref,
                        billing_context=_scope(session_id, attachment_id),
                    )
                    url = await store.put(
                        session_id=session_id,
                        attachment_id=attachment_id,
                        filename=f"{prefix}-{element.asset_ref}.png",
                        data=data,
                        mime_type="image/png",
                    )
                except sqlite3.OperationalError:
                    raise  # Busy, not lost: the next request takes the result again.
                except Exception as exc:  # noqa: BLE001 - the page text was paid for
                    logger.warning("Attachment picture could not be kept: %s", type(exc).__name__)
                    markdown = re.sub(
                        rf"!\[\w*\]\(ocr-asset:{re.escape(element.asset_ref)}\)",
                        f"[The picture on page {page.page_index + 1} could not be saved.]",
                        markdown,
                    )
                else:
                    markdown = markdown.replace(f"ocr-asset:{element.asset_ref}", url)
        await store.put(
            session_id=session_id,
            attachment_id=attachment_id,
            filename=f"{prefix}-p{page.page_index}.md",
            data=markdown.encode(),
            mime_type="text/markdown",
        )
        texts[page.page_index] = markdown
    unread: list[int] = []
    if task.state in {"parsed", "failed"} and (texts or not earlier):
        page_count = task.result.page_count if task.result else old.get("page_count") or 0
        sent = old.get("ocr_pages")
        for index in sorted(set(range(page_count)) - texts.keys()):
            if earlier:
                text = await _carry_page(
                    store, session_id, attachment_id, index, _product_prefix(earlier), prefix
                )
            else:
                text = await _stored_page(store, session_id, attachment_id, f"{prefix}-p{index}.md")
            if text is not None:
                texts[index] = text
            if text is None or sent is None or index in sent:
                unread.append(index)
        if task.state == "parsed" or len(unread) < page_count:
            # Some text was read: usable, with the failure and the unread pages on record.
            task = SimpleNamespace(
                request_id=task.request_id,
                state="parsed",
                failure=task.failure if unread else None,
                result=SimpleNamespace(page_count=page_count),
                untaken=_is_untaken(task),
            )

    def retain() -> Literal["current", "superseded", "deleted"]:
        from deeptutor.services.rag.library_search_client import from_env

        # Serialize publication with moves and conversation deletion.
        with catalog(), _database() as db:
            db.execute("BEGIN IMMEDIATE")
            if db.execute(
                "SELECT 1 FROM deleted_sessions WHERE session_id=?", (session_id,)
            ).fetchone():
                return "deleted"
            current = db.execute(
                "SELECT request_id, json_extract(snapshot, '$.retry.request_id') "
                "FROM attachment_jobs WHERE session_id=? AND attachment_id=?",
                (session_id, attachment_id),
            ).fetchone()
            if not current:
                return "superseded"
            if earlier:
                if current[1] != task.request_id:
                    return "superseded"
            elif current[0] not in {task.request_id, retry_of}:
                return "superseded"
            if not _record_task(
                session_id,
                attachment_id,
                old["filename"],
                task,
                retry_of=retry_of,
                db=db,
                unread_pages=unread,
            ):
                db.rollback()
                return "superseded"
            passages = []
            if task.state == "parsed" and task.result.page_count > SHORT_MATERIAL_MAX_PAGES:
                for page_index, text in sorted(texts.items()):
                    for part, offset in enumerate(range(0, len(text), 1600)):
                        passages.append(
                            {
                                "chunk_id": f"{ATTACHMENT_KEY_PREFIX}{attachment_id}:{page_index}:{part}",
                                "text": text[offset : offset + 1800],
                                "search_view": text[offset : offset + 1800],
                                "page_index": page_index,
                                "page": page_index + 1,
                                "page_label": str(page_index + 1),
                                "ordinal": len(passages),
                                "locator_kind": "page",
                                "block_ids": [],
                                "page_source": None,
                                "alignment_score": None,
                                "alignment_method": None,
                                "reference_text": "",
                                "section": None,
                                "metadata": {},
                            }
                        )
                document = owned_document(session_id, attachment_id)
                if document is None or document["saved_reference"]:
                    db.rollback()
                    return "superseded"
                for passage in passages:
                    passage.update(source_digest=document["sha256"], file_name=old["filename"])
                _run_async(
                    lambda: from_env().add_document(
                        {
                            "schema_version": "lib.add_document.v1",
                            "library_id": document["library_id"],
                            "document_key": attachment_id,
                            "vector_enabled": False,
                            "passages": passages,
                        }
                    )
                )
            if task.state == "parsed" or not earlier:
                db.execute(
                    "UPDATE attachment_jobs SET snapshot=json_set(snapshot, '$.passage_count', ?) "
                    "WHERE session_id=? AND attachment_id=?",
                    (len(passages), session_id, attachment_id),
                )
            return "current"

    outcome = await asyncio.to_thread(retain)
    if outcome == "deleted":
        # The tombstone fences a late completion; remove late product writes as well. This is the
        # only place evidence removes an original, and only for a conversation already deleted.
        await asyncio.to_thread(discard_ocr_scopes, [_scope(session_id, attachment_id)])
        await store.delete_attachment(session_id, attachment_id)
        return None
    current = await asyncio.to_thread(attachment_parse_status, session_id, attachment_id)
    if outcome == "current" and task.state == "parsed" and earlier not in {None, task.request_id}:
        await store.delete_parse_products(
            session_id, attachment_id, original_filename=old["filename"], request_id=earlier
        )
    if outcome == "superseded" and not (
        # A finished parse of this same attempt owns these files.
        current and current["request_id"] == task.request_id and current["state"] == "parsed"
    ):
        await store.delete_parse_products(
            session_id,
            attachment_id,
            original_filename=old.get("filename", ""),
            request_id=task.request_id,
        )
    return current


async def _stored_page(store, session_id: str, attachment_id: str, filename: str) -> str | None:
    path = store.resolve_path(session_id=session_id, attachment_id=attachment_id, filename=filename)
    return None if path is None else await asyncio.to_thread(path.read_text, encoding="utf-8")


async def _carry_page(
    store, session_id: str, attachment_id: str, index: int, earlier: str, prefix: str
) -> str | None:
    """Copy one page and its pictures from the earlier attempt's files to those of this one."""
    text = await _stored_page(store, session_id, attachment_id, f"{earlier}-p{index}.md")
    if text is None or earlier == prefix:
        return text
    copies = [(f"-p{index}.md", text.replace(earlier, prefix).encode(), "text/markdown")]
    for name in sorted(set(re.findall(rf"{earlier}(-[\w-]+\.png)", text))):
        path = store.resolve_path(
            session_id=session_id, attachment_id=attachment_id, filename=f"{earlier}{name}"
        )
        if path is not None:
            copies.append((name, await asyncio.to_thread(path.read_bytes), "image/png"))
    for name, data, mime_type in copies:
        await store.put(
            session_id=session_id,
            attachment_id=attachment_id,
            filename=f"{prefix}{name}",
            data=data,
            mime_type=mime_type,
        )
    return text.replace(earlier, prefix)


#: Words that ask or connect but name nothing. Left in a question, they match almost any passage.
_FUNCTION_WORDS = re.compile(
    r"\b(?:a|an|the|this|that|these|those|it|its|i|me|my|we|our|you|your|he|she|they|them|their"
    r"|is|are|was|were|be|been|being|am|do|does|did|has|have|had|can|could|will|would|shall|should"
    r"|may|might|must|what|which|who|whose|when|where|why|how|and|or|but|if|then|than|so|as|of|in"
    r"|on|at|to|from|by|for|with|about|into|there|here|not|no|please|explain|tell)\b"
    r"|为什么会|是什么意思|为什么|是什么|什么是|什么叫|怎么样|怎样|怎么|如何|什么|哪些|哪个|哪里"
    r"|多少|是否|是不是|能不能|可不可以|可以|请问|帮我|给我|告诉我|讲一下|讲讲|解释一下|解释"
    r"|说明|一下|之间|以及|还是|这个|那个|这些|那些|我们|(?<!目)的"
    # Only as final particles: 吗啡 and 酒吧 are words.
    r"|[吗吧呢](?=\s*(?:[，。！？、；：,.!?;:…)）\"”']|$))",
    re.IGNORECASE,
)
_HAN = re.compile(r"[\u3400-\u9fff]")

#: Bound other-language reads; keyword recall is handled by the service.
MAX_SEARCHED_PASSAGES = 3000


def _search_text(question: str) -> str:
    """The question without function words, or the question itself if nothing else is left."""
    from deeptutor.services.rag.pipelines.library_search.tokenizer import tokenize

    words = [word for word in _FUNCTION_WORDS.findall(question) if word.isascii()]
    # CAN, AM or NOT in capitals is a name, unless the whole English sentence is in capitals.
    shouted = question.isupper() and len(words) > 1 and not _HAN.search(question)

    def drop(found: re.Match[str]) -> str:
        word = found.group()
        name = word.isascii() and len(word) > 1 and word.isupper() and not shouted
        return word if name else " "

    text = _FUNCTION_WORDS.sub(drop, question)
    return text if tokenize(text) else question


@dataclass(frozen=True)
class AttachmentSearchState:
    """What a search of one conversation's attachments can and cannot cover."""

    #: Passages of long attachments that finished parsing; short ones reach the tutor whole.
    passages: int = 0
    #: Attachments still being read, or waiting to be read again after cleanup.
    unfinished: int = 0
    unreadable: int = 0
    #: Pages missing from long attachments that were otherwise read.
    unread_pages: int = 0


#: Condition for the files named by a JSON list; a null list names every file of the conversation.
_AMONG = "(?2 IS NULL OR {column} IN (SELECT value FROM json_each(?2)))"


def _json_ids(attachment_ids: Collection[str] | None) -> str | None:
    return None if attachment_ids is None else json.dumps(sorted(attachment_ids))


def attachment_search_state(
    session_id: str, attachment_ids: Collection[str] | None = None
) -> AttachmentSearchState:
    """Counts for ``attachment_ids``; without them, for every file ever sent here.

    The records outlive a deleted or reworded message, so an answer for a student names the files.
    """
    from deeptutor.adapters.tm_service.source_text_v3_contract import SHORT_MATERIAL_MAX_PAGES

    if not session_id:
        return AttachmentSearchState()
    among = _AMONG.format(column="attachment_id")
    scope = (session_id, _json_ids(attachment_ids))
    with _database() as db:
        passages = db.execute(
            "SELECT coalesce(sum(json_extract(snapshot, '$.passage_count')), 0) "
            f"FROM attachment_jobs WHERE session_id=?1 AND {among}",
            scope,
        ).fetchone()[0]
        states = dict(
            db.execute(
                "SELECT state, count(*) FROM attachment_parses "
                f"WHERE session_id=?1 AND {among} GROUP BY state",
                scope,
            )
        )
        unread_pages = db.execute(
            "SELECT coalesce(sum(json_array_length(snapshot, '$.unread_pages')), 0) "
            f"FROM attachment_jobs WHERE session_id=?1 AND {among} "
            "AND json_extract(snapshot, '$.state')='parsed' "
            "AND json_extract(snapshot, '$.page_count') > ?3",
            (*scope, SHORT_MATERIAL_MAX_PAGES),
        ).fetchone()[0]
    unreadable = states.pop("failed", 0)
    states.pop("parsed", None)
    return AttachmentSearchState(passages, sum(states.values()), unreadable, unread_pages)


def _passage_documents(session_id: str, attachment_ids: Collection[str] | None) -> dict[str, str]:
    """Resolve conversation files to their current labels, including saved materials."""
    from deeptutor.services.rag.attachment_catalog import conversation_documents
    from deeptutor.services.rag.library_search_client import from_env

    with _database() as db:
        rows = db.execute(
            "SELECT attachment_id, json_extract(snapshot, '$.state')='parsed' "
            "AND json_extract(snapshot, '$.passage_count') > 0 FROM attachment_jobs "
            "WHERE session_id=?1 "
            f"AND {_AMONG.format(column='attachment_id')} ORDER BY rowid DESC",
            (session_id, _json_ids(attachment_ids)),
        ).fetchall()
    parsed_ids = {aid for aid, parsed in rows if parsed}
    documents = [
        document
        for document in conversation_documents(session_id)
        if attachment_ids is None or document["document_id"] in attachment_ids
    ]

    async def indexed_saved_ids() -> set[str]:
        client = from_env()
        candidates = [
            document
            for document in documents
            if document["saved_reference"] and document["document_id"] not in parsed_ids
        ]
        indexed = await asyncio.gather(
            *(
                client.contains_document(document["library_id"], document["document_id"])
                for document in candidates
            )
        )
        return {
            document["document_id"]
            for document, present in zip(candidates, indexed, strict=True)
            if present
        }

    saved_ids = (
        _run_async(indexed_saved_ids) if any(d["saved_reference"] for d in documents) else set()
    )
    return {
        document["document_id"]: document["library_id"]
        for document in documents
        if document["document_id"] in parsed_ids or document["document_id"] in saved_ids
    }


def _parsed_passages(session_id: str, attachment_ids: Collection[str] | None) -> list[dict]:
    """Read authorized service passages, newest file first and in page order."""
    from deeptutor.services.rag.library_search_client import read_documents_passages_batch

    if conversation_library(session_id) is None:
        return []
    documents = _passage_documents(session_id, attachment_ids)
    passages = []
    for label in dict.fromkeys(documents.values()):
        keys = [aid for aid, library in documents.items() if library == label]
        passages.extend(_run_async(lambda: read_documents_passages_batch(label, keys)))
    order = {aid: index for index, aid in enumerate(documents)}
    passages.sort(key=lambda row: (order[row["document_key"]], row["ordinal"]))
    return [
        dict(
            row,
            text=row["content"],
            attachment_id=row["document_key"],
            title=row["file_name"],
            score=None,
        )
        for row in passages[:MAX_SEARCHED_PASSAGES]
    ]


def is_attachment_passage(chunk_id: str) -> bool:
    return chunk_id.startswith(ATTACHMENT_KEY_PREFIX)


def attachment_passage_texts(session_id: str, chunk_ids: Collection[str]) -> list[str]:
    """The texts of these passages of the conversation's attachments; other ids are ignored."""
    wanted = set(chunk_ids)
    return [row["text"] for row in _parsed_passages(session_id, None) if row["chunk_id"] in wanted]


def _not_held(
    rows: list[dict], held_ids: Collection[str], held_hashes: Collection[str]
) -> list[dict]:
    """Without the passages the caller holds and without copies of their text.

    ``held_hashes``: the texts of the passages it holds from elsewhere.
    """
    from .pipelines.library_search.final_sources import content_hash

    if not held_ids and not held_hashes:
        return rows
    texts = {content_hash(row["text"]) for row in rows if row["chunk_id"] in held_ids}
    texts |= set(held_hashes)
    return [
        row
        for row in rows
        if row["chunk_id"] not in held_ids and content_hash(row["text"]) not in texts
    ]


def search_attachment_chunks(
    session_id: str,
    query: str | Sequence[str],
    *,
    top_k: int = 10,
    attachment_ids: Collection[str] | None = None,
    exclude_chunk_ids: Collection[str] = (),
    exclude_hashes: Collection[str] = (),
    library_id: str | None = None,
    additional_chunk_ids: Collection[str] = (),
) -> list[dict]:
    """Passages of this conversation's long attachments, best first.

    A search for a student names the files they still see (see ``attachment_search_state``).

    The backend resolves the library from ownership records before calling the service.
    A supplied library label must belong to this exact conversation.
    """
    from deeptutor.services.rag.library_search_client import (
        LibrarySearchServiceError,
        from_env,
        project_passage,
    )

    label = conversation_library(session_id, library_id)
    documents = _passage_documents(session_id, attachment_ids) if label else {}
    questions = [query] if isinstance(query, str) else list(query)
    queries = [_search_text(text) for text in questions]
    if not label or not any(queries) or not documents:
        return []
    response = _run_async(
        lambda: from_env().search(
            {
                "schema_version": "lib.search.v2",
                "library_ids": list(dict.fromkeys(documents.values())),
                "required_document_keys": sorted(documents),
                "exclude_chunk_ids": list(exclude_chunk_ids),
                "exclude_content_hashes": list(exclude_hashes),
                "plan": {
                    "question": " ".join(questions),
                    "keyword_queries": [
                        {"query": text, "lane": "attachment"}
                        for text in dict.fromkeys(queries)
                        if text
                    ],
                    "vector_mode": "disabled",
                    "merge_mode": "keyword_groups",
                    "keyword_group_cap": min(top_k, 100),
                    "candidate_cap": 300,
                    "additional_chunk_ids": list(additional_chunk_ids)[:300],
                },
                "limit": min(top_k, 100),
            }
        )
    )
    if response["degradations"] and not response["results"]:
        raise LibrarySearchServiceError("attachment_rerank_unavailable")
    return [
        dict(
            project_passage(row),
            attachment_id=row["document_key"],
            title=row["passage"]["file_name"],
            library_ref=None,
            rerank_failed=bool(response["degradations"]),
        )
        for row in response["results"]
    ]


def other_language_passages(
    session_id: str,
    question: str,
    *,
    attachment_ids: Collection[str] | None = None,
    exclude_chunk_ids: Collection[str] = (),
    exclude_hashes: Collection[str] = (),
) -> list[dict]:
    """The passages that are not in the question's language, newest file first, unscored.

    The text index finds no English page for a Chinese question. A reranker reads both languages,
    so it can rank such a file without a translated question.
    """
    from deeptutor.services.rag.pipelines.library_search.other_language import other_language_test

    if not session_id:
        return []
    is_other = other_language_test(question)
    return [
        row
        for row in _not_held(
            _parsed_passages(session_id, attachment_ids), exclude_chunk_ids, exclude_hashes
        )
        if is_other(row["text"])
    ]


def _retention_days() -> float:
    raw = os.environ.get(
        "DEEPTUTOR_CHAT_ATTACHMENT_RETENTION_DAYS",
        str(DEFAULT_ATTACHMENT_RETENTION_DAYS),
    )
    try:
        return max(0.0, float(raw))
    except (TypeError, ValueError):
        return float(DEFAULT_ATTACHMENT_RETENTION_DAYS)


def _cleanup_candidates() -> tuple[tuple[str, str, str, str | None], ...]:
    path = get_path_service().get_parse_cache_root() / "chat_attachments.sqlite"
    if not path.is_file():
        return ()
    with _database() as db:
        rows = db.execute(
            """SELECT p.session_id, p.attachment_id, j.filename,
                      COALESCE(json_extract(j.snapshot, '$.cleanup_request_id'), j.request_id)
               FROM attachment_parses p
               LEFT JOIN attachment_jobs j
                 ON j.session_id=p.session_id AND j.attachment_id=p.attachment_id
               WHERE p.state='parsed'
                  OR json_extract(j.snapshot, '$.cleanup_request_id') IS NOT NULL
               ORDER BY p.session_id, p.attachment_id"""
        ).fetchall()
    return tuple((row[0], row[1], row[2] or "", row[3]) for row in rows if row[3])


def _reset_after_cleanup(
    session_id: str,
    attachment_id: str,
    *,
    request_id: str | None,
    now: float,
) -> bool:
    with _database() as db:
        row = db.execute(
            "SELECT request_id, snapshot FROM attachment_jobs "
            "WHERE session_id=? AND attachment_id=?",
            (session_id, attachment_id),
        ).fetchone()
        if not row:
            return False
        snapshot = json.loads(row[1])
        if snapshot.get("state") == "parsed" and row[0] == request_id:
            for key in (
                "ocr_pages",
                "unread_pages",
                "retry",
                "last_retry",
                "untaken",
                "passage_count",
            ):
                snapshot.pop(key, None)
            snapshot.update(
                {
                    "cleanup_request_id": request_id,
                    "request_id": f"reparse-{uuid.uuid4().hex}",
                    "state": "pending",
                    "failure": None,
                    "page_count": None,
                    "started_at": now,
                    "needs_reparse": True,
                }
            )
            db.execute(
                "UPDATE attachment_jobs SET request_id=?, snapshot=? "
                "WHERE session_id=? AND attachment_id=?",
                (snapshot["request_id"], json.dumps(snapshot), session_id, attachment_id),
            )
            db.execute(
                "UPDATE attachment_parses SET state='pending' "
                "WHERE session_id=? AND attachment_id=?",
                (session_id, attachment_id),
            )
            return True
        if snapshot.get("cleanup_request_id") == request_id and row[0] != request_id:
            return True
        if not (
            snapshot.get("state") == "pending"
            and snapshot.get("needs_reparse")
            and snapshot.get("cleanup_request_id") == request_id
        ):
            return False
        return True


def _finish_attachment_cleanup(session_id: str, attachment_id: str, request_id: str) -> None:
    with _database() as db:
        row = db.execute(
            "SELECT snapshot FROM attachment_jobs WHERE session_id=? AND attachment_id=?",
            (session_id, attachment_id),
        ).fetchone()
        if not row:
            return
        snapshot = json.loads(row[0])
        if snapshot.get("cleanup_request_id") == request_id:
            snapshot.pop("cleanup_request_id", None)
            db.execute(
                "UPDATE attachment_jobs SET snapshot=? WHERE session_id=? AND attachment_id=?",
                (json.dumps(snapshot), session_id, attachment_id),
            )


async def cleanup_inactive_attachment_products(
    *,
    now: float | None = None,
    retention_days: float | None = None,
    activity_lookup=None,
    attachment_store=None,
) -> int:
    """Remove derived products while preserving originals.

    The session module's activity query is the only source for last-active
    timestamps; evidence never opens or interprets session storage.
    """
    from deeptutor.services.rag.attachment_activity import attachment_last_active_at
    from deeptutor.services.rag.attachment_store import get_attachment_store

    now = time.time() if now is None else now
    days = _retention_days() if retention_days is None else max(0.0, float(retention_days))
    age_s = days * 86400
    lookup = activity_lookup or attachment_last_active_at
    store = attachment_store or get_attachment_store()

    def remove(session_id, attachment_id, request_id):
        from deeptutor.services.rag.library_search_client import from_env

        with catalog():
            document = owned_document(session_id, attachment_id)
            if document and document["saved_reference"]:
                return False
            current = attachment_parse_status(session_id, attachment_id)
            if not current or not (
                current["request_id"] == request_id
                or (
                    current.get("needs_reparse") and current.get("cleanup_request_id") == request_id
                )
            ):
                return False
            if document and conversation_library(session_id) == document["library_id"]:
                client = from_env()
                if _run_async(
                    lambda: client.contains_document(document["library_id"], attachment_id)
                ):
                    _run_async(
                        lambda: client.remove_document(
                            {
                                "schema_version": "lib.remove_document.v1",
                                "library_id": document["library_id"],
                                "document_key": attachment_id,
                            }
                        )
                    )
            return _reset_after_cleanup(session_id, attachment_id, request_id=request_id, now=now)

    cleaned = 0
    candidates = await asyncio.to_thread(_cleanup_candidates)
    for session_id, attachment_id, filename, request_id in candidates:
        try:
            last_active = await asyncio.to_thread(lookup, session_id)
        except Exception:
            logger.exception(
                "Could not read activity for attachment cleanup in session %s",
                session_id,
            )
            continue
        if last_active is None or now - float(last_active) < age_s:
            continue
        try:
            reset = await asyncio.to_thread(
                remove,
                session_id,
                attachment_id,
                request_id,
            )
            if not reset:
                continue
            await store.delete_parse_products(
                session_id,
                attachment_id,
                original_filename=filename,
                request_id=request_id,
            )
            await asyncio.to_thread(
                _finish_attachment_cleanup, session_id, attachment_id, request_id
            )
            cleaned += 1
        except Exception:
            logger.exception(
                "Could not clean attachment parse products for %s/%s",
                session_id,
                attachment_id,
            )
    return cleaned


class AttachmentSessionCleanup:
    """Idempotent consumer registered with session's durable deletion outbox."""

    def __init__(self, scope: DeletionScope) -> None:
        self.scope = scope

    def __call__(self, event: DeletedConversation) -> None:
        if (event.user_id, event.workspace_id) != (self.scope.user_id, self.scope.workspace_id):
            raise ValueError("Foreign attachment deletion scope")
        from deeptutor.services.ocr import discard_ocr_scopes

        with _database() as db:
            # Mark first: a parser finishing concurrently must not publish a new failure row.
            db.execute("INSERT OR IGNORE INTO deleted_sessions VALUES (?)", (event.session_id,))
        delete_conversation_library(event.session_id)
        with _database() as db:
            attachments = db.execute(
                "SELECT attachment_id FROM attachment_jobs WHERE session_id=?", (event.session_id,)
            ).fetchall()
        # The records below are the only way to find these tasks, so they go last: after a crash
        # the event is delivered again and finds them.
        discard_ocr_scopes([_scope(event.session_id, row[0]) for row in attachments])
        with _database() as db:
            db.execute("DELETE FROM attachment_parses WHERE session_id = ?", (event.session_id,))
            db.execute("DELETE FROM attachment_jobs WHERE session_id = ?", (event.session_id,))
            db.execute("DELETE FROM attachment_copies WHERE session_id = ?", (event.session_id,))
            db.commit()

    def references(self, after: str, limit: int) -> tuple[str, ...]:
        """Bounded session references for the existing periodic reconciliation."""
        with _database() as db:
            parses = tuple(
                row[0]
                for row in db.execute(
                    "SELECT DISTINCT session_id FROM attachment_parses "
                    "WHERE session_id > ? ORDER BY session_id LIMIT ?",
                    (after, limit),
                )
            )
        return tuple(
            sorted(set(parses) | set(conversation_library_references(after, limit)))[:limit]
        )


def session_deletion_consumer(scope: DeletionScope) -> AttachmentSessionCleanup:
    """Construct in the authorized scope; session restores that scope on delivery."""
    return AttachmentSessionCleanup(scope)
