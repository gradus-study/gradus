"""Persistent service identities for one knowledge library."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Callable, Iterator
from contextlib import asynccontextmanager, contextmanager
from pathlib import Path
import threading
from typing import Any
from uuid import uuid4

from deeptutor.knowledge.metadata import read_library_metadata
from deeptutor.services.file_io import atomic_write_json, shared_path_lock

_LABEL_KEY = "library_search_label"
_DOCUMENTS_KEY = "library_search_documents"


def _relative_path(value: str) -> str:
    path = Path(value)
    if path.is_absolute() or ".." in path.parts:
        raise ValueError("Document path must be relative to its library.")
    return path.as_posix()


def register_library_document(
    metadata_file: Path,
    relative_path: str,
) -> tuple[str, str]:
    """Return stored identities, creating a document id atomically."""
    path = _relative_path(relative_path)
    with shared_path_lock(metadata_file):
        metadata = read_library_metadata(metadata_file)
        label = metadata.get(_LABEL_KEY)
        if not isinstance(label, str) or not label:
            raise ValueError(
                "Library search label is missing from metadata.json; run the library migration."
            )
        documents = metadata.setdefault(_DOCUMENTS_KEY, {})
        if not isinstance(documents, dict):
            raise ValueError("Library document registry is invalid.")
        entry = documents.get(path)
        if not isinstance(entry, dict):
            entry = {"document_id": str(uuid4()), "path": path}
            documents[path] = entry
        else:
            entry["path"] = path
        document_id = entry.get("document_id")
        if not isinstance(document_id, str):
            raise ValueError("Library document id is invalid.")
        atomic_write_json(metadata_file, metadata)
        return label, document_id


def ensure_library_label(metadata_file: Path) -> str:
    """Return the label created with the library or fail before migration."""
    metadata = read_library_metadata(metadata_file)
    label = metadata.get(_LABEL_KEY)
    if not isinstance(label, str) or not label:
        raise ValueError(
            "Library search label is missing from metadata.json; run the library migration."
        )
    return label


def document_registry(metadata_file: Path) -> dict[str, dict[str, Any]]:
    """Read entries keyed by their stored document id."""
    metadata = read_library_metadata(metadata_file)
    documents = metadata.get(_DOCUMENTS_KEY, {})
    if not isinstance(documents, dict):
        return {}
    return {
        entry["document_id"]: entry
        for entry in documents.values()
        if isinstance(entry, dict) and isinstance(entry.get("document_id"), str)
    }


@contextmanager
def document_operation_lock(metadata_file: Path) -> Iterator[None]:
    """Serialize document listing, move, and delete operations for one library.

    Always acquire this outside ``shared_path_lock(metadata_file)`` so
    filesystem mutations and registry updates commit together without deadlock.
    """
    with shared_path_lock(metadata_file.with_name(metadata_file.name + ".docs")):
        yield


@asynccontextmanager
async def async_document_operation_lock(
    metadata_file: Path,
) -> AsyncIterator[Callable[[threading.Event], None]]:
    """Hold :func:`document_operation_lock` on one thread across async awaits.

    ``shared_path_lock`` uses a thread-local ``RLock``, so acquiring and
    releasing it on the same dedicated thread avoids cross-thread lock errors.
    Callers may register ``threading.Event`` objects via the yielded callback so
    the holder waits for in-flight worker threads before releasing even if the
    surrounding coroutine is cancelled.
    """
    loop = asyncio.get_running_loop()
    acquired_fut: asyncio.Future[None] = loop.create_future()
    acquired = threading.Event()
    release = threading.Event()
    wait_before_release: list[threading.Event] = []

    def _notify_acquired(exc: BaseException | None = None) -> None:
        if acquired_fut.done():
            return
        if exc is not None:
            acquired_fut.set_exception(exc)
        else:
            acquired_fut.set_result(None)

    def _hold() -> None:
        try:
            with document_operation_lock(metadata_file):
                acquired.set()
                if not loop.is_closed():
                    try:
                        loop.call_soon_threadsafe(_notify_acquired)
                    except RuntimeError:
                        pass
                release.wait()
                for event in list(wait_before_release):
                    event.wait()
        except BaseException as exc:  # noqa: BLE001
            if not loop.is_closed():
                try:
                    loop.call_soon_threadsafe(_notify_acquired, exc)
                except RuntimeError:
                    pass

    holder = threading.Thread(target=_hold, daemon=True)
    holder.start()
    try:
        await acquired_fut
        yield wait_before_release.append
    finally:
        release.set()
        # Only join once the lock was acquired and all deferred events are set;
        # joining while a prior holder or deferred worker is still running would
        # block cancellation indefinitely.
        if acquired.is_set() and all(event.is_set() for event in wait_before_release):
            try:
                await asyncio.shield(asyncio.to_thread(holder.join))
            except asyncio.CancelledError:
                pass


def ensure_document_ids(
    metadata_file: Path,
    relative_paths: list[str],
    *,
    raw_dir: Path | None = None,
) -> dict[str, str]:
    """Ensure every path in ``relative_paths`` has a stored document id.

    Unlike :func:`register_library_document`, this does not require
    ``library_search_label`` so non-``library_search`` libraries also expose
    stable document identities for file operations. When ``raw_dir`` is given,
    each path is re-checked under the document operation lock so a concurrent
    move or delete never gets a duplicate id or resurrected entry.
    """
    if not relative_paths:
        return {}
    normalized = [_relative_path(item) for item in relative_paths]
    with document_operation_lock(metadata_file):
        with shared_path_lock(metadata_file):
            metadata = read_library_metadata(metadata_file) if metadata_file.exists() else {}
            documents = metadata.setdefault(_DOCUMENTS_KEY, {})
            if not isinstance(documents, dict):
                raise ValueError("Library document registry is invalid.")
            changed = False
            result: dict[str, str] = {}
            for path in normalized:
                if raw_dir is not None and not (raw_dir / path).is_file():
                    continue
                entry = documents.get(path)
                if not isinstance(entry, dict):
                    entry = {"document_id": str(uuid4()), "path": path}
                    documents[path] = entry
                    changed = True
                elif entry.get("path") != path:
                    entry["path"] = path
                    changed = True
                document_id = entry.get("document_id")
                if not isinstance(document_id, str) or not document_id:
                    raise ValueError("Library document id is invalid.")
                result[path] = document_id
            if changed:
                atomic_write_json(metadata_file, metadata)
            return result


def document_path_for_id(metadata_file: Path, document_id: str) -> str:
    """Resolve a stored ``document_id`` to its current relative POSIX path."""
    if not metadata_file.exists():
        raise KeyError("Document is missing from the library registry.")
    entry = document_registry(metadata_file).get(document_id)
    if entry is None:
        raise KeyError("Document is missing from the library registry.")
    raw_path = entry.get("path")
    if not isinstance(raw_path, str) or not raw_path:
        raise KeyError("Document is missing from the library registry.")
    return _relative_path(raw_path)


def document_id_for_path(metadata_file: Path, relative_path: str) -> str:
    path = _relative_path(relative_path)
    for document_id, entry in document_registry(metadata_file).items():
        if entry.get("path") == path:
            return document_id
    raise KeyError(f"Document is missing from the library registry: {path}")


def remove_library_document(metadata_file: Path, document_id: str) -> None:
    """Remove a document entry after its service record has been deleted."""
    with shared_path_lock(metadata_file):
        metadata = read_library_metadata(metadata_file)
        documents = metadata.get(_DOCUMENTS_KEY, {})
        if isinstance(documents, dict):
            metadata[_DOCUMENTS_KEY] = {
                path: entry
                for path, entry in documents.items()
                if not isinstance(entry, dict) or entry.get("document_id") != document_id
            }
            atomic_write_json(metadata_file, metadata)


def move_library_document(metadata_file: Path, document_id: str, new_relative_path: str) -> None:
    """Update the stored path while retaining the document id."""
    new_path = _relative_path(new_relative_path)
    with shared_path_lock(metadata_file):
        metadata = read_library_metadata(metadata_file)
        documents = metadata.get(_DOCUMENTS_KEY, {})
        if not isinstance(documents, dict):
            raise ValueError("Library document registry is invalid.")
        entry = next(
            (
                value
                for value in documents.values()
                if isinstance(value, dict) and value.get("document_id") == document_id
            ),
            None,
        )
        if entry is None:
            raise KeyError("Document is missing from the library registry.")
        existing = documents.get(new_path)
        if isinstance(existing, dict) and existing.get("document_id") != document_id:
            raise ValueError(f"Destination path is already registered: {new_path}")
        documents.pop(entry.get("path"), None)
        entry["path"] = new_path
        documents[new_path] = entry
        atomic_write_json(metadata_file, metadata)
