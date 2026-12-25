# MIT-licensed project file (not derived from DeepTutor sources).
"""Keep a sent file that is too long or too large for an attachment in the student's own library.

The conversation goes on using its own copy, so the file can be opened,
read and searched as something the student sent, before the library has indexed it. A long scan is
not read here; the library has it recognized like any other upload, and then it is searched there.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Collection
from dataclasses import dataclass, replace
import logging
from pathlib import Path
from typing import Literal

from deeptutor.access.account import current_principal
from deeptutor.access.knowledge import (
    account_kb_manager,
    admin_kb_base_dir,
    list_visible_knowledge_bases,
    manager_for_resource,
    resolve_kb,
)
from deeptutor.access.library import list_access
from deeptutor.core.errors import AccessError
from deeptutor.knowledge.kb_types import is_connected_kb
from deeptutor.knowledge.library_work import is_worked_on
from deeptutor.knowledge.unfinished import unfinished_files
from deeptutor.services.config.runtime_settings import get_chat_attachment_limits
from deeptutor.services.ocr_incremental.kb_hashes import stream_sha256
from deeptutor.services.path_service import get_path_service
from deeptutor.services.storage import get_attachment_store
from deeptutor.utils import pdf_backend
from deeptutor.utils.file_types import FileTypeRouter

from .attachment_library import (
    _metadata,
    find_same_file,
    recognition_of,
    save_attachment_to_library,
    saved_material,
)
from .attachments import (
    AttachmentSearchState,
    attachment_parse_status,
    attachment_search_state,
    library_copy,
    record_library_copy,
)
from .doc_weights import kb_config_entry
from .index_probe import latest_ready_provider_version
from .pipelines.cheap_first.coverage import indexed_and_unread_documents
from .upload_submission import UploadSubmission

logger = logging.getLogger(__name__)

LIBRARY_NAME = "我的资料"
#: The turn waits this long for the copy; it is finished in any case.
KEEP_WAIT_S = 5.0


@dataclass(frozen=True)
class LibraryPorts:
    """What the API layer supplies: it owns the background tasks and the creation of libraries."""

    submission: Callable[[], UploadSubmission]
    create_library: Callable[[str], Awaitable[None]]


_ports: LibraryPorts | None = None
# Keyed by the student's parse store as well: session IDs are unique only within one.
_running: dict[tuple[Path, str, str], asyncio.Task] = {}
#: One per account and process, so that two files sent together neither create two libraries nor
#: enter the same content twice.
_locks: dict[str, asyncio.Lock] = {}
#: Where the shared catalog has a sent file, by its original; finding it reads whole books.
_shared_books: dict[Path, tuple[str, str]] = {}
_MAX_SHARED_BOOKS = 1000


def install_library_ports(ports: LibraryPorts | None) -> None:
    global _ports
    _ports = ports


def _may_be_long_pdf(status: dict) -> bool:
    from deeptutor.utils.document_extractor import MAX_CHAT_PDF_PAGES

    if not str(status["filename"]).lower().endswith(".pdf"):
        return False
    if status["state"] == "failed":
        # A refused scan; its record has no page count.
        return status["failure"]["code"] == "limit_exceeded"
    return (status.get("page_count") or 0) > MAX_CHAT_PDF_PAGES


def _is_large(original: Path) -> bool:
    return original.stat().st_size > get_chat_attachment_limits().max_file_bytes


async def _belongs_in_library(status: dict, original: Path) -> bool:
    """Whether the file is over a limit of attachments and has a format that libraries take."""
    from deeptutor.utils.document_extractor import MAX_CHAT_PDF_PAGES

    if _is_large(original):
        return FileTypeRouter.has_supported_extension(original)
    count = status.get("page_count") or await pdf_backend.async_page_count(original)
    return count > MAX_CHAT_PDF_PAGES


async def keep_in_library(
    session_id: str, attachment_id: str, status: dict | None, *, wait: float = KEEP_WAIT_S
) -> None:
    """Copy the file into a library once, if it is one to keep.

    If that failed, or the server stopped before the library read the copy, the next use of the
    file tries again.
    """
    if _ports is None or status is None:
        return
    if not _may_be_long_pdf(status):
        path = await asyncio.to_thread(_original, session_id, attachment_id, status["filename"])
        if path is None or not await asyncio.to_thread(_is_large, path):
            return
    key = (get_path_service().get_parse_cache_root(), session_id, attachment_id)
    task = _running.get(key)
    if task is None:
        if await asyncio.to_thread(
            library_copy, session_id, attachment_id
        ) is not None and not await asyncio.to_thread(_was_left, session_id, attachment_id):
            return
        task = _running.get(key)
    if task is None:
        task = asyncio.create_task(_keep(_ports, session_id, attachment_id, status))
        _running[key] = task
        task.add_done_callback(lambda _done: _running.pop(key, None))
    if wait > 0:
        await asyncio.wait({task}, timeout=wait)


async def _keep(ports: LibraryPorts, session_id: str, attachment_id: str, status: dict) -> None:
    try:
        original = await asyncio.to_thread(_original, session_id, attachment_id, status["filename"])
        if original is None or not await _belongs_in_library(status, original):
            return
        async with _locks.setdefault(current_principal().user_id, asyncio.Lock()):
            ref = await asyncio.to_thread(library_copy, session_id, attachment_id)
            if not ref:
                ref = await _choose_library(ports, original)
            if ref is None:
                return
            if ref:
                await save_attachment_to_library(
                    session_id,
                    attachment_id,
                    ref,
                    submission=ports.submission(),
                    resolve_original=_original,
                )
            await asyncio.to_thread(record_library_copy, session_id, attachment_id, ref)
    except Exception as exc:  # noqa: BLE001 - the conversation can use the file without the copy
        logger.warning("Attachment was not kept in a library: %s", type(exc).__name__)


def _original(session_id: str, attachment_id: str, filename: str) -> Path | None:
    return get_attachment_store().resolve_path(
        session_id=session_id, attachment_id=attachment_id, filename=filename
    )


async def _choose_library(ports: LibraryPorts, original: Path) -> str | None:
    """The library for the file; empty if a shared one has it, None if it cannot be kept."""
    if await asyncio.to_thread(_stores_shared_catalog):
        return None
    if await asyncio.to_thread(_is_in_shared_library, original):
        return ""
    if ref := await asyncio.to_thread(_private_library):
        return ref
    taken = await asyncio.to_thread(lambda: set(account_kb_manager().list_knowledge_bases()))
    name = next(
        name
        for name in (LIBRARY_NAME, *(f"{LIBRARY_NAME} {n}" for n in range(2, len(taken) + 3)))
        if name not in taken
    )
    await ports.create_library(name)
    return f"account:kb:{name}"


def _stores_shared_catalog() -> bool:
    """An administrator's libraries are the shared catalog; a private file must not enter it."""
    return account_kb_manager().base_dir.resolve() == admin_kb_base_dir().resolve()


def _is_in_shared_library(original: Path) -> bool:
    """Whether a book of the shared catalog has exactly this content."""
    return _find_shared(original) is not None


def _find_shared(original: Path) -> tuple[str, str] | None:
    """The shared library that has exactly this content, and the name of the book in it."""
    digest = stream_sha256(original)
    try:
        rows = list_visible_knowledge_bases()
    except AccessError as exc:
        if exc.status_code != 503:
            raise
        rows = []  # Undecided: a second copy does less harm than none.
    for row in rows:
        if row.get("source") != "admin":
            continue
        ref = str(row["id"])
        raw = _shared_raw(ref)
        if raw is not None and raw.is_dir() and (name := find_same_file(raw, original, digest)):
            return ref, name
    return None


def _shared_raw(ref: str) -> Path | None:
    """The files of the library; None if this account may not read it."""
    try:
        resource = resolve_kb(ref)
    except AccessError as exc:
        if exc.status_code in {403, 404}:
            return None
        raise
    return manager_for_resource(resource).get_knowledge_base_path(resource.name) / "raw"


def _shared_book(session_id: str, attachment_id: str, filename: str) -> tuple[Path, str] | None:
    """The folder of the shared library that has this file, and the name of the book in it."""
    original = _original(session_id, attachment_id, filename)
    if original is None:
        return None
    for place in (_shared_books.get(original), None):
        place = place or _find_shared(original)
        if place is None:
            break
        raw = _shared_raw(place[0])
        book = raw / place[1] if raw is not None else None
        if book is not None and book.is_file() and book.stat().st_size == original.stat().st_size:
            if len(_shared_books) >= _MAX_SHARED_BOOKS:
                _shared_books.clear()
            _shared_books[original] = place
            return raw.parent, place[1]
    _shared_books.pop(original, None)
    return None


def _private_library() -> str | None:
    """An own library that can take the file: read by nobody else.

    One with ``ocr_mode`` would have every PDF recognized, even those with text.
    """
    manager = account_kb_manager()
    names = manager.list_knowledge_bases()
    default = manager.get_default(available_names=names)
    for name in dict.fromkeys([*([default] if default else []), *names]):
        entry = manager.get_kb_entry(name) or {}
        if (
            is_connected_kb(entry)
            or entry.get("ocr_mode") == "modal_batch"
            or (
                entry.get("needs_reindex")
                and not is_worked_on(manager.get_knowledge_base_path(name), entry)
            )
            or entry.get("owner_id") not in {None, current_principal().user_id}
        ):
            continue
        ref = f"account:kb:{name}"
        if not list_access(ref):
            return ref
    return None


def library_copy_state(session_id: str, attachment_id: str) -> Literal["kept", "deleted"] | None:
    """Whether the student still has the copy; None if there never was one."""
    ref = library_copy(session_id, attachment_id)
    if not ref:
        return None
    try:
        return "kept" if _find_copy(ref, attachment_id) else "deleted"
    except (AccessError, ValueError) as exc:
        return "deleted" if getattr(exc, "status_code", 404) == 404 else "kept"


def _find_copy(ref: str, attachment_id: str) -> tuple[Path, str] | None:
    """The folder of the library and the name of the copy in it."""
    folder = account_kb_manager().base_dir / ref.removeprefix("account:kb:")
    if name := saved_material(folder, attachment_id):
        return folder, name
    # The library may have been moved to a workspace.
    resource = resolve_kb(ref)
    folder = manager_for_resource(resource).get_knowledge_base_path(resource.name)
    name = saved_material(folder, attachment_id)
    return (folder, name) if name else None


def _was_left(session_id: str, attachment_id: str) -> bool:
    """Whether the copy was never read in and no task is at it."""
    ref = library_copy(session_id, attachment_id)
    try:
        found = _find_copy(ref, attachment_id) if ref else None
    except (AccessError, ValueError):
        return False
    if found is None:
        return False
    folder, name = found
    return name in unfinished_files(folder) and not is_worked_on(
        folder, kb_config_entry(folder.parent, folder.name)
    )


@dataclass(frozen=True)
class _Reading:
    state: Literal["running", "done", "failed"]
    #: Zero-based pages that recognition could not read.
    unread_pages: tuple[int, ...] = ()


def _library_reading(session_id: str, attachment_id: str, filename: str) -> _Reading | None:
    """How a library fares with its copy; None if it does not have it or never read it."""
    ref = library_copy(session_id, attachment_id)
    if ref is None:
        return None
    try:
        found = (
            _find_copy(ref, attachment_id)
            if ref
            else _shared_book(session_id, attachment_id, filename)
        )
    except (AccessError, ValueError):
        return None
    if found is None:
        return None
    folder, name = found
    row = recognition_of(folder, name)
    if name in (_metadata(folder).get("file_hashes") or {}):
        return _Reading("done", tuple(row.gap_pages) if row else ())
    if row and row.state != "ingested":
        return _Reading("running" if row.state in {"queued", "ocr_running"} else "failed")
    if is_worked_on(folder, kb_config_entry(folder.parent, folder.name)):
        return _Reading("running")
    # Shared libraries built by other tools record no hashes.
    return _Reading("done") if not ref and name in _searchable(folder) else None


def _searchable(kb_dir: Path) -> Collection[str]:
    version = latest_ready_provider_version(kb_dir, "cheap_first")
    directory = Path(str(version["storage_path"])) if version else None
    return indexed_and_unread_documents(kb_dir, directory)[0]


def status_with_library(session_id: str, attachment_id: str, status: dict) -> dict:
    """``status`` of a file refused for its length or size, as its copy in the library fares."""
    if status["state"] != "failed" or (status.get("failure") or {}).get("code") != "limit_exceeded":
        return status
    reading = _library_reading(session_id, attachment_id, status["filename"])
    if reading is None or reading.state == "failed":
        return status
    return {
        **status,
        "state": "parsing" if reading.state == "running" else "parsed",
        "failure": None,
        "unread_pages": list(reading.unread_pages),
    }


def recognition_failed(session_id: str, attachment_id: str, filename: str) -> bool:
    """Whether the library has the file and no text could be recognized in it."""
    reading = _library_reading(session_id, attachment_id, filename)
    return reading is not None and reading.state == "failed"


def student_files_state(session_id: str, attachment_ids: Collection[str]) -> AttachmentSearchState:
    """``attachment_search_state``, in which a scan that the library reads is not unreadable."""
    state = attachment_search_state(session_id, attachment_ids)
    if not state.unreadable:
        return state
    shown = [
        status_with_library(session_id, name, status)
        for name in attachment_ids
        if (status := attachment_parse_status(session_id, name)) and status["state"] == "failed"
    ]
    states = [status["state"] for status in shown]
    running, done = states.count("parsing"), states.count("parsed")
    return replace(
        state,
        unfinished=state.unfinished + running,
        unreadable=max(0, state.unreadable - running - done),
        unread_pages=state.unread_pages + sum(len(s.get("unread_pages") or ()) for s in shown),
    )


def is_saved(session_id: str, attachment_id: str) -> bool:
    """Whether to tell the student that the file is among their materials."""
    return library_copy_state(session_id, attachment_id) == "kept"
