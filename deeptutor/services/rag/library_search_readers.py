"""Synchronous helpers for backend reads through the library search service."""

from __future__ import annotations

import asyncio
from collections.abc import Iterable, Sequence
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

from deeptutor.knowledge.document_registry import (
    document_id_for_path,
    document_registry,
    ensure_library_label,
)
from deeptutor.knowledge.metadata import MetadataReadError
from deeptutor.services.file_io import shared_path_lock
from deeptutor.services.rag.library_search_client import (
    LibrarySearchServiceError,
    advance_read_cursor,
    from_env,
    read_documents_passages_batch,
)


def _run(coro: Any) -> Any:
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(coro)
    with ThreadPoolExecutor(max_workers=1) as executor:
        return executor.submit(asyncio.run, coro).result()


def _library_id(directory: Path) -> str:
    for parent in (Path(directory), *Path(directory).parents):
        metadata_file = parent / "metadata.json"
        if metadata_file.is_file():
            with shared_path_lock(metadata_file):
                return ensure_library_label(metadata_file)
    raise ValueError(
        "Library metadata.json was not found for the library search index; run the library migration."
    )


def has_library_identity(directory: str | Path) -> bool:
    """Whether backend metadata contains the stored service label for this library."""
    try:
        _library_id(Path(directory))
    except (MetadataReadError, ValueError):
        return False
    return True


def read_library_statuses(directories: Iterable[str | Path]) -> dict[Path, dict[str, Any]]:
    """Return service status by directory with one request for all stored labels.

    Full-text availability determines usability independently of vector readiness.
    Missing metadata, unavailable service, and incomplete responses raise.
    """
    labels = {Path(directory): _library_id(Path(directory)) for directory in directories}
    if not labels:
        return {}

    async def read() -> dict[str, Any]:
        return await from_env().status(
            {"schema_version": "lib.status.v2", "library_ids": list(dict.fromkeys(labels.values()))}
        )

    response = _run(read())
    rows = {row["library_id"]: row for row in response["libraries"]}
    if len(rows) != len(response["libraries"]) or set(rows) != set(labels.values()):
        raise LibrarySearchServiceError("status_response_libraries_invalid")
    return {
        directory: {**rows[label], "usable": rows[label]["fulltext_available"]}
        for directory, label in labels.items()
    }


async def read_library_statuses_async(
    directories: Iterable[str | Path],
) -> dict[Path, dict[str, Any]]:
    """Read service statuses from an async backend handler."""
    labels = {Path(directory): _library_id(Path(directory)) for directory in directories}
    if not labels:
        return {}
    response = await from_env().status(
        {"schema_version": "lib.status.v2", "library_ids": list(dict.fromkeys(labels.values()))}
    )
    rows = {row["library_id"]: row for row in response["libraries"]}
    if len(rows) != len(response["libraries"]) or set(rows) != set(labels.values()):
        raise LibrarySearchServiceError("status_response_libraries_invalid")
    return {
        directory: {**rows[label], "usable": rows[label]["fulltext_available"]}
        for directory, label in labels.items()
    }


async def read_library_vector_status_async(kb_dir: Path) -> dict[str, Any]:
    """Read normalized vector status fields for one library."""
    target = Path(kb_dir)
    status = (await read_library_statuses_async([target]))[target]
    return {
        "vector_state": status["vector_state"],
        "reason_code": status["reason_code"],
        "last_updated_at": status["last_updated_at"],
        "clipped_ratio": status["clipped_ratio"],
        "operation_id": status["operation_id"],
        "document_count": status["document_count"],
        "vector_documents_disabled": status["vector_documents_disabled"],
        "vector_documents_complete": status["vector_documents_complete"],
        "vector_documents_backfilling": status["vector_documents_backfilling"],
    }


async def trigger_library_vector_rebuild_async(kb_dir: Path) -> dict[str, Any]:
    """Request a manual vector index rebuild for one library label."""
    response = await from_env().rebuild(_library_id(Path(kb_dir)))
    return {
        "operation_id": response["operation_id"],
        "state": response["state"],
    }


def status_version_entry(directory: Path, status: dict[str, Any], provider: str) -> dict[str, Any]:
    """Expose service status to callers that still consume a version entry.

    The directory locates backend metadata for service readers, never index files.
    """
    return {
        **status,
        "provider": provider,
        "signature": provider,
        "version": status["fulltext_version"],
        "storage_path": str(directory),
        "ready": status["usable"],
        "doc_count": status["document_count"],
        "failure_summary": (
            "" if status["usable"] else f"Full-text index unavailable: {status['reason_code']}."
        ),
        "probe_diagnostics": {
            "schema_version": status["fulltext_schema_version"],
            "vector_state": status["vector_state"],
            "reason_code": status["reason_code"],
        },
    }


def passage_row(item: dict[str, Any]) -> dict[str, Any]:
    passage = item["passage"]
    return {
        "chunk_id": passage["chunk_id"],
        "row_id": item["row_id"],
        "document_key": item["document_key"],
        "file_name": passage["file_name"],
        "source_digest": passage["source_digest"],
        "page": passage["page"],
        "page_label": passage["page_label"],
        "page_index": passage["page_index"],
        "section": passage["section"],
        "locator_kind": passage["locator_kind"],
        "content": passage["text"],
        "block_ids": passage["block_ids"],
        "page_source": passage["page_source"],
        "alignment_score": passage["alignment_score"],
        "alignment_method": passage["alignment_method"],
        "reference_text": passage["reference_text"],
        "score": 0.0,
        "snippet": "",
        "ordinal": int(passage["ordinal"]),
    }


def read_document_passages(
    directory: Path,
    document_key: str,
    *,
    source_digest: str | None = None,
    section_contains: Sequence[str] = (),
    text_prefix_contains: Sequence[str] = (),
) -> list[dict[str, Any]]:
    async def read() -> list[dict[str, Any]]:
        client = from_env()
        rows: list[dict[str, Any]] = []
        cursor: int | None = None
        digest = source_digest
        while True:
            response = await client.read(
                {
                    "schema_version": "lib.read.v1",
                    "kind": "document_passages",
                    "library_id": _library_id(directory),
                    "document_key": str(document_key),
                    "source_digest": digest,
                    "start_ordinal": cursor,
                    "direction": "forward",
                    "section_contains": list(section_contains),
                    "text_prefix_contains": list(text_prefix_contains),
                    "limit": 500,
                }
            )
            digest = response["source_digest"]
            rows.extend(passage_row(item) for item in response["passages"])
            if not response["truncated"]:
                return rows
            cursor = advance_read_cursor(cursor, response["next_start_ordinal"])

    return _run(read())


def read_documents_passages(
    directory: Path,
    document_keys: Sequence[str],
) -> list[dict[str, Any]]:
    """Read passages for multiple documents reusing one HTTP client."""
    keys = [str(key) for key in document_keys]
    if not keys:
        return []
    return _run(read_documents_passages_batch(_library_id(directory), keys))


def read_document_page_count(
    directory: Path,
    document_key: str,
    source_digest: str,
) -> int | None:
    """Highest printed page among the service passages for one document version."""

    async def read() -> int | None:
        client = from_env()
        cursor: int | None = None
        highest: int | None = None
        while True:
            response = await client.read(
                {
                    "schema_version": "lib.read.v1",
                    "kind": "document_passages",
                    "library_id": _library_id(directory),
                    "document_key": str(document_key),
                    "source_digest": source_digest,
                    "start_ordinal": cursor,
                    "direction": "forward",
                    "section_contains": [],
                    "text_prefix_contains": [],
                    "limit": 500,
                }
            )
            for item in response["passages"]:
                page = item["passage"]["page"]
                if type(page) is int:
                    highest = page if highest is None else max(highest, page)
            if not response["truncated"]:
                return highest
            cursor = advance_read_cursor(cursor, response["next_start_ordinal"])

    try:
        return _run(read())
    except (LibrarySearchServiceError, OSError, ValueError):
        return None


def read_documents(directory: Path) -> list[str]:
    return [str(row["document_key"]) for row in read_document_inventory(directory)]


def read_document_inventory(directory: Path) -> list[dict[str, Any]]:
    async def read() -> list[dict[str, Any]]:
        client = from_env()
        documents: list[dict[str, Any]] = []
        cursor: str | None = None
        while True:
            response = await client.read(
                {
                    "schema_version": "lib.read.v1",
                    "kind": "documents",
                    "library_id": _library_id(directory),
                    "after_document_key": cursor,
                    "limit": 500,
                }
            )
            documents.extend(response["documents"])
            if not response["truncated"]:
                return documents
            cursor = response["next_document_key"]

    return _run(read())


class ServiceVisualBlockReader:
    """Adapt ``lib.read`` visual blocks to the figure candidate builder."""

    def __init__(self, directory: Path) -> None:
        self.directory = Path(directory)

    def _read(
        self,
        *,
        document_keys: Sequence[str],
        source_digest: str | None = None,
        pages: Sequence[int] = (),
        labels: Sequence[tuple[str, str]] = (),
        block_ids: Sequence[str] = (),
    ) -> list[dict[str, Any]]:
        queries = [{"kind": kind, "label_key": label} for kind, label in labels]
        entries = document_registry(self.directory / "metadata.json")
        service_document_keys = [
            key if key in entries else document_id_for_path(self.directory / "metadata.json", key)
            for key in document_keys
        ]

        async def read() -> list[dict[str, Any]]:
            client = from_env()
            offset = 0
            found: list[dict[str, Any]] = []
            while True:
                payload: dict[str, Any] = {
                    "schema_version": "lib.read.v1",
                    "kind": "visual_blocks",
                    "library_id": _library_id(self.directory),
                    "document_keys": service_document_keys,
                    "labels": queries,
                    "exclude_front_matter": True,
                    "offset": offset,
                    "limit": 500,
                }
                if pages:
                    payload["page_index_start"] = min(pages)
                    payload["page_index_end"] = max(pages)
                response = await client.read(payload)
                found.extend(response["visual_blocks"])
                if response["next_offset"] is None:
                    return found
                offset = response["next_offset"]

        rows = _run(read())
        wanted_blocks = set(str(value) for value in block_ids)
        wanted_labels = set((str(kind), str(label)) for kind, label in labels)
        result = []
        for item in rows:
            visual = item["visual"]
            if source_digest is not None and visual["source_digest"] != source_digest:
                continue
            if wanted_blocks and str(visual.get("block_id") or "") not in wanted_blocks:
                continue
            if wanted_labels and not any(
                (label["kind"], label["label_key"]) in wanted_labels for label in visual["labels"]
            ):
                continue
            result.append(
                {
                    "asset_id": visual["asset_id"],
                    "document_key": item["document_key"],
                    "source_hash": visual["source_digest"],
                    "parser_signature": visual["parser_signature"],
                    "file_name": visual["file_name"],
                    "block_id": visual["block_id"],
                    "block_order": visual["block_order"],
                    "kind": visual["kind"],
                    "page_index": visual["page_index"],
                    "page": visual["page"],
                    "caption": visual["caption"],
                    "page_context": visual["page_context"],
                    "bbox_json": visual["bbox"],
                    "figure_label": visual["figure_label_display"],
                    "image_sha256": visual["image_sha256"],
                    "mime_type": visual["mime_type"],
                    "size": visual["size"],
                    "bound_caption": visual["extras"]["bound_caption"],
                    "caption_source": visual["extras"]["caption_source"],
                    "bind_side": visual["extras"]["bind_side"],
                    "bind_gap": visual["extras"]["bind_gap"],
                    "bind_panel": visual["extras"]["bind_panel"],
                    "weak_candidate": visual["extras"]["weak_candidate"],
                    "labels": visual["labels"],
                }
            )
        return result

    def image_digests(self, asset_ids: Iterable[str]) -> set[str]:
        wanted = {str(value) for value in asset_ids}
        return {
            str(row["image_sha256"])
            for row in self._read(document_keys=())
            if row["asset_id"] in wanted and row["image_sha256"]
        }

    def page_window(
        self, document_key: str, source_digest: str, pages: Iterable[int]
    ) -> list[dict[str, Any]]:
        wanted = tuple(
            sorted(
                {
                    int(value) + offset
                    for page in pages
                    for value in (int(page),)
                    for offset in (-1, 0, 1)
                    if int(value) + offset >= 0
                }
            )
        )
        return self._read(document_keys=(document_key,), source_digest=source_digest, pages=wanted)

    def block_ids(
        self, document_key: str, source_digest: str, block_ids: Iterable[str]
    ) -> list[dict[str, Any]]:
        return self._read(
            document_keys=(document_key,),
            source_digest=source_digest,
            block_ids=tuple(block_ids),
        )

    def labels(
        self,
        document_key: str,
        source_digest: str,
        references: Iterable[tuple[str, str]],
    ) -> list[dict[str, Any]]:
        return self._read(
            document_keys=(document_key,),
            source_digest=source_digest,
            labels=tuple(references),
        )

    def label_matches(
        self,
        document_key: str,
        source_digest: str,
        references: Iterable[tuple[str, str]],
    ) -> list[tuple[str, str, str]]:
        wanted = set((str(kind), str(label)) for kind, label in references)
        return [
            (row["asset_id"], label["kind"], label["label_key"])
            for row in self.labels(document_key, source_digest, wanted)
            for label in row["labels"]
            if (label["kind"], label["label_key"]) in wanted
        ]
