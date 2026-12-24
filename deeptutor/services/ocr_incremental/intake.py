"""Upload intake for the incremental OCR queue."""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

from pathlib import Path
from typing import Any

from .queue import IncrementalQueue, QueuedFile

PDF_MAGIC = b"%PDF-"


def has_pdf_magic(path: Path) -> bool:
    try:
        with Path(path).open("rb") as handle:
            return handle.read(len(PDF_MAGIC)) == PDF_MAGIC
    except OSError:
        return False


def accept_pdf_uploads(
    queue: IncrementalQueue,
    kb_name: str,
    items: list[tuple],
    *,
    base_dir: str | None = None,
    owner: str | None = None,
    kb_ref: str | None = None,
    owner_role: str | None = None,
    owner_username: str | None = None,
    in_library: bool = False,
    rebuild: bool = False,
) -> list[QueuedFile]:
    """Enqueue ``(path, display_name, upload_ref[, sha256])`` items, all or nothing.

    Every item is validated first (``.pdf`` name and ``%PDF-`` header); a bad one
    raises ``ValueError`` and nothing is enqueued.  The records are then added in one
    queue transaction (``enqueue_many``): an error while staging or saving enqueues none
    of them.  ``display_name`` may carry a relative path and is kept as the record's ``name``.
    ``rebuild``: see ``IncrementalQueue.enqueue_many``.
    """
    for item in items:
        path, name = item[0], item[1]
        if Path(name).suffix.lower() != ".pdf" or Path(path).suffix.lower() != ".pdf":
            raise ValueError(f"only PDF uploads can enter the OCR queue: {name!r}")
        if not has_pdf_magic(Path(path)):
            raise ValueError(f"not a PDF file (missing %PDF- header): {name!r}")
    if not items:
        return []
    if not hasattr(queue, "enqueue_many"):  # a minimal queue double: one by one
        return [
            queue.enqueue(
                kb_name,
                Path(item[0]),
                name=item[1],
                upload_ref=item[2],
                base_dir=base_dir,
                owner=owner,
                kb_ref=kb_ref,
            )
            for item in items
        ]
    return queue.enqueue_many(
        kb_name,
        [(Path(item[0]), *item[1:]) for item in items],
        base_dir=base_dir,
        owner=owner,
        kb_ref=kb_ref,
        owner_role=owner_role,
        owner_username=owner_username,
        in_library=in_library,
        rebuild=rebuild,
    )


def record_to_json(row: QueuedFile) -> dict[str, Any]:
    return {
        "file_id": row.file_id,
        "kb_name": row.kb_name,
        "sha256": row.sha256,
        "name": row.name,
        "state": row.state,
        "batch_id": row.batch_id,
        "enqueued_at": row.enqueued_at,
        "updated_at": row.updated_at,
        "error": row.error,
        "upload_refs": [dict(r) for r in row.upload_refs],
        "attempts": row.attempts,
        "dispatched_at": row.dispatched_at,
        "previous_errors": [dict(r) for r in row.previous_errors],
        "has_gaps": bool(row.has_gaps),
        "gap_pages": list(row.gap_pages),
        "replaces": row.replaces,
        #: ingested as a duplicate of this raw name of the KB (refs only)
        "duplicate_of": getattr(row, "duplicate_of", None),
    }
