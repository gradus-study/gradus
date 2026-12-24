# MIT-licensed project file (not derived from DeepTutor sources).
"""Turn-facing attachment parsing through the evidence and OCR ports."""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Collection
import logging
import os
from pathlib import Path

from .attachment_source import attachment_parse
from .attachments import (
    _database,
    _product_prefix,
    attachment_parse_status,
    refresh_attachment_parse,
    submit_attachment_parse,
)
from .library_copies import is_saved, status_with_library

logger = logging.getLogger(__name__)

#: Looking at all earlier files together may delay a turn this long.
EARLIER_CHECK_S = 1.0
# Keyed by the student's parse store as well: session IDs are unique only within one.
_earlier_checks: dict[tuple[Path, str, str], asyncio.Task] = {}


async def _check_earlier_file(slots, session_id, aid, filename, resolve_original, attachment_store):
    from deeptutor.utils.file_types import FileTypeRouter

    try:
        async with slots:
            status = await asyncio.to_thread(attachment_parse_status, session_id, aid)
            if status is None:
                return None
            original = await asyncio.to_thread(resolve_original, session_id, aid, filename)
            if original is None:
                return await refresh_attachment_parse(
                    session_id, aid, attachment_store=attachment_store
                )
            await attachment_parse(
                session_id,
                aid,
                filename=filename,
                media_type=status.get("mime_type") or FileTypeRouter.mime_type_for(filename),
                original=original,
            )
            return await asyncio.to_thread(attachment_parse_status, session_id, aid)
    except Exception as exc:  # noqa: BLE001 - an earlier file never costs the student this turn
        logger.warning("Earlier attachment could not be checked: %s", type(exc).__name__)
        return None


async def _check_earlier_files(session_id, records, resolve_original, attachment_store):
    """Ask once, for all files together, how their parses are going.

    A check that takes longer outlives the turn, so storing a long result is never cut short.
    """
    from .attachments import get_path_service

    root = get_path_service().get_parse_cache_root()
    # The checks write to one SQLite file and share the server's threads.
    slots = asyncio.Semaphore(4)
    checks = {}
    for record in records:
        aid = record["id"]
        key = (root, session_id, aid)
        task = _earlier_checks.get(key)
        if task is None:
            task = asyncio.create_task(
                _check_earlier_file(
                    slots, session_id, aid, record["filename"], resolve_original, attachment_store
                )
            )
            _earlier_checks[key] = task
            task.add_done_callback(lambda _done, key=key: _earlier_checks.pop(key, None))
        checks[aid] = task
    if checks:
        await asyncio.wait(checks.values(), timeout=EARLIER_CHECK_S)
    return {
        aid: task.result()
        for aid, task in checks.items()
        if task.done() and not task.cancelled() and task.result()
    }


async def _progress_detail(session_id: str, attachment_id: str, status: dict) -> dict:
    # Finding the copy asks the permission service, which refuses calls on the event loop.
    saved = await asyncio.to_thread(is_saved, session_id, attachment_id)
    return {
        "request_id": status["request_id"],
        "failure": status["failure"],
        "unread_pages": status.get("unread_pages") or [],
        "session_id": session_id,
        **({"saved_to_library": True} if saved else {}),
    }


def _session_records(session_id):
    from .attachments import get_path_service

    if not (get_path_service().get_parse_cache_root() / "chat_attachments.sqlite").is_file():
        return []
    with _database() as db:
        return [
            {"id": aid, "filename": filename}
            for aid, filename in db.execute(
                "SELECT attachment_id, filename FROM attachment_jobs WHERE session_id=?",
                (session_id,),
            )
        ]


def _read_pages(store, session_id: str, attachment_id: str, status: dict) -> tuple[list[str], bool]:
    """The stored pages in order, and whether every page that was read is among them."""
    pages, complete = [], True
    for index in range(status["page_count"]):
        path = store.resolve_path(
            session_id=session_id,
            attachment_id=attachment_id,
            filename=f"{_product_prefix(status['request_id'])}-p{index}.md",
        )
        try:
            if path is not None:
                pages.append(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            path = None
        if path is None and index not in (status.get("unread_pages") or ()):
            complete = False
    return pages, complete


async def parse_attachment_records(
    records,
    *,
    attachment_store,
    session_id: str,
    document_texts,
    attachment_is_image: Callable[[str, str], bool],
    resolve_attachment_original: Callable[[str, str, str], Path | None],
    on_progress=None,
    wait_timeout_s: float | None = None,
    wait_for_earlier: bool = True,
    earlier_ids: Collection[str] | None = None,
):
    """Parse the files of this turn and bring those of earlier turns up to date.

    With ``wait_for_earlier=False`` the wait is for ``records`` only; files of earlier turns are
    checked once and their text is not returned.

    ``earlier_ids`` are the files of earlier turns this turn may read. Parses outlive an edited or
    deleted question, so without it every file the conversation ever held counts.
    """
    from deeptutor.adapters.tm_service.source_text_v2_contract import SHORT_MATERIAL_MAX_PAGES
    from deeptutor.utils.file_types import FileTypeRouter

    # Session-owned policy and original lookup are supplied by the caller.
    updated, contexts = [dict(record) for record in records], list(document_texts)
    timeout = (
        float(os.environ.get("DEEPTUTOR_ATTACHMENT_PARSE_WAIT_S", "60"))
        if wait_timeout_s is None
        else wait_timeout_s
    )
    loop = asyncio.get_running_loop()
    deadline = loop.time() + max(0, timeout)
    known = {record.get("id") for record in updated}
    previous = [
        record
        for record in await asyncio.to_thread(_session_records, session_id)
        if record["id"] not in known and (earlier_ids is None or record["id"] in earlier_ids)
    ]
    if not wait_for_earlier:
        earlier = [r for r in previous if not attachment_is_image(str(r["filename"] or ""), "")]
        statuses = await _check_earlier_files(
            session_id, earlier, resolve_attachment_original, attachment_store
        )
        for aid, status in statuses.items() if on_progress else ():
            status = await asyncio.to_thread(status_with_library, session_id, aid, status)
            on_progress(
                aid,
                status["state"],
                "",
                await _progress_detail(session_id, aid, status),
            )
        previous = []
        # The time is for the files this turn brings.
        deadline = loop.time() + max(0, timeout)
    # Recover earlier uploads even when the next turn carries no new attachments.
    for record in updated + previous:
        filename, aid = str(record.get("filename") or ""), str(record.get("id") or "")
        previous_text = record.get("extracted_text")
        record.pop("_native_pdf_markdown", None)
        if not aid or attachment_is_image(filename, str(record.get("mime_type") or "")):
            continue
        if record.get("type") == "quote":
            continue
        status = await asyncio.to_thread(attachment_parse_status, session_id, aid)
        if status is None:
            path = resolve_attachment_original(session_id, aid, filename)
            if path is None:
                continue
            status = await submit_attachment_parse(
                session_id,
                aid,
                filename=filename,
                content=path,
                media_type=record.get("mime_type") or FileTypeRouter.mime_type_for(filename),
            )
        elif status.get("needs_reparse"):
            path = resolve_attachment_original(session_id, aid, filename)
            if path is None:
                continue
            status = await submit_attachment_parse(
                session_id,
                aid,
                filename=filename,
                content=path,
                media_type=status.get("mime_type")
                or record.get("mime_type")
                or FileTypeRouter.mime_type_for(filename),
            )
        if status and status.get("retry"):
            # The earlier text is readable now; take the pages of a finished retry if there are any.
            status = await refresh_attachment_parse(
                session_id, aid, attachment_store=attachment_store
            )
        last_state = shown = None
        while status:
            shown = await asyncio.to_thread(status_with_library, session_id, aid, status)
            if shown["state"] != last_state and on_progress:
                on_progress(
                    aid,
                    shown["state"],
                    "",
                    await _progress_detail(session_id, aid, shown),
                )
            last_state = shown["state"]
            if status["state"] in {"parsed", "failed"}:
                break
            remaining = deadline - loop.time()
            if remaining <= 0:
                break
            try:
                async with asyncio.timeout(remaining):
                    await asyncio.sleep(min(0.05, remaining))
                    status = await refresh_attachment_parse(
                        session_id, aid, attachment_store=attachment_store
                    )
            except TimeoutError:
                break
        if status is None:
            continue
        if status["state"] == "failed":
            # Recognition in the library takes long, and the turn does not wait for it.
            status = shown or status
        record["parse_state"] = status["state"]
        record["parse_request_id"] = status["request_id"]
        text = ""
        if status["state"] == "parsed":
            pages: list[str] = []
            # Without a count the text is in the library.
            if (status["page_count"] or SHORT_MATERIAL_MAX_PAGES + 1) <= SHORT_MATERIAL_MAX_PAGES:
                pages, complete = await asyncio.to_thread(
                    _read_pages, attachment_store, session_id, aid, status
                )
                if not complete:
                    # A retry may have replaced the files since the status was read.
                    latest = await asyncio.to_thread(attachment_parse_status, session_id, aid)
                    if latest and latest["state"] == "parsed":
                        status = latest
                        record["parse_request_id"] = status["request_id"]
                        pages, _complete = await asyncio.to_thread(
                            _read_pages, attachment_store, session_id, aid, status
                        )
            unread = ", ".join(str(index + 1) for index in status.get("unread_pages") or ())
            if unread:
                text = f"[第 {unread} 页没有识别出文字（No text could be read on these pages）]"
            text = "\n\n".join([text, *pages] if text else pages)
            record.pop("extraction_error", None)
            if pages and not text.strip():
                record["extraction_error"] = "No text was found in this file."
        elif status["state"] == "failed":
            record["extraction_error"] = status["failure"]["message"]
        else:
            record.pop("extraction_error", None)
            text = "附件仍在解析中（Attachment is still being parsed）；可先继续，下一轮再使用解析结果。"
        # Long documents are retrieved rather than injected into the prompt.
        record["extracted_text"], record["extracted_chars"] = text, len(text)
        header = f"[File: {filename}]\n[Attachment ID: {aid}]\n"
        contexts = [c for c in contexts if not c.startswith(header)]
        # Legacy contexts have no identity: remove at most this record's exact old value.
        legacy = f"[File: {filename}]\n{previous_text}"
        if previous_text is not None and legacy in contexts:
            contexts.remove(legacy)
        if text:
            contexts.append(f"{header}{text}")
    return updated, contexts
