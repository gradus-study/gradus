"""KB-level coverage audit for the embedding-free ``library_search`` provider."""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

from collections.abc import Collection, Mapping
from pathlib import Path
import time
from typing import Any

from deeptutor.knowledge.document_registry import document_registry
from deeptutor.knowledge.indexing_run import visible_run
from deeptutor.knowledge.library_work import is_worked_on
from deeptutor.knowledge.textless import textless_files
from deeptutor.knowledge.unfinished import unfinished_files
from deeptutor.services.rag.doc_weights import kb_config_entry
from deeptutor.services.rag.index_probe import (
    latest_published_fulltext_index_version,
    latest_ready_provider_version,
)
from deeptutor.services.rag.library_search_readers import read_documents
from deeptutor.services.rag.pipelines.library_search.fulltext_index.slides import SLIDE_SUFFIXES

SUPPORTED_SUFFIXES = SLIDE_SUFFIXES | {".pdf", ".md", ".markdown", ".txt", ".text", ".docx"}


class LibrarySearchCoverageError(RuntimeError):
    """An index build completed without full KB coverage."""

    def __init__(self, coverage: dict[str, Any], *, rolled_back: bool = True) -> None:
        self.coverage = coverage
        self.rolled_back = bool(rolled_back)
        message = (
            "library_search indexing did not cover every supported source document; "
            "the knowledge base needs a reindex."
        )
        if not self.rolled_back:
            message += " The previous ready index could not be restored automatically."
        super().__init__(message)


#: An answer names this many of the files that were not read.
_NAMED_UNREAD = 3


def _cov(
    status: str,
    *,
    storage_dir: Path | None,
    source_documents: int = 0,
    indexed_documents: int = 0,
    covered_documents: int = 0,
    missing: list[str] | None = None,
    unsupported: list[str] | None = None,
    stale: list[str] | None = None,
    textless: Collection[str] = (),
    detail: str = "",
) -> dict[str, Any]:
    source = max(0, int(source_documents))
    covered = max(0, min(int(covered_documents), source))
    missing_rows = sorted(str(value) for value in (missing or []))
    unsupported_rows = sorted(str(value) for value in (unsupported or []))
    stale_rows = sorted(str(value) for value in (stale or []))
    return {
        "status": status,
        "source_documents": source,
        "indexed_documents": max(0, int(indexed_documents)),
        "covered_documents": covered,
        "missing_document_keys": missing_rows[:20],
        "missing_document_count": len(missing_rows),
        "unsupported_document_keys": unsupported_rows[:20],
        "unsupported_document_count": len(unsupported_rows),
        "textless_document_count": len(textless),
        "unread_documents": sorted({*missing_rows, *textless})[:_NAMED_UNREAD],
        "unread_document_count": len({*missing_rows, *textless}),
        "stale_document_keys": stale_rows[:20],
        "stale_document_count": len(stale_rows),
        "coverage_ratio": 1.0 if source == 0 else round(covered / source, 6),
        "storage_dir": str(storage_dir) if storage_dir is not None else "",
        "detail": detail,
    }


def _fulltext_index_storage(kb_dir: Path) -> Path | None:
    """Return a stable backend cache location for the service-owned inventory."""
    entry = latest_ready_provider_version(
        kb_dir, "library_search"
    ) or latest_published_fulltext_index_version(kb_dir)
    if entry is None:
        return kb_dir / ".library_search_service"
    storage_dir = Path(str(entry.get("storage_path") or ""))
    return storage_dir


def _source_inventory(raw_dir: Path) -> tuple[list[str], list[str]]:
    supported: list[str] = []
    unsupported: list[str] = []
    for path in sorted(raw_dir.rglob("*")):
        relative = path.relative_to(raw_dir)
        if any(part.startswith(".") for part in relative.parts):
            continue
        if not path.is_file():
            continue
        key = relative.as_posix()
        if path.suffix.lower() in SUPPORTED_SUFFIXES:
            supported.append(key)
        else:
            unsupported.append(key)
    return supported, unsupported


def _indexed_documents(storage_dir: Path) -> set[str]:
    kb_dir = storage_dir.parent
    registry = document_registry(kb_dir / "metadata.json")
    paths = {
        str(entry["path"]): document_id
        for document_id, entry in registry.items()
        if isinstance(entry.get("path"), str)
    }
    indexed_ids = set(read_documents(kb_dir))
    return {path for path, document_id in paths.items() if document_id in indexed_ids}


def indexed_and_unread_documents(
    kb_dir: Path, storage_dir: Path | None
) -> tuple[list[str], int, int]:
    """The library's present files that the index holds, how many it lacks, and how many it cannot hold.

    Unlike :func:`audit_kb_coverage`, one missing file does not rule out the others. Files that
    are only in the index were deleted and are not named.
    """
    raw_dir = kb_dir / "raw"
    if not raw_dir.is_dir():
        return [], 0, 0
    supported, unsupported = _source_inventory(raw_dir)
    if not supported or storage_dir is None:
        return [], len(supported), len(unsupported)
    present = _indexed_documents(storage_dir) & set(supported)
    return sorted(present), len(supported) - len(present), len(unsupported)


#: A file is stored before the task that reads it is announced.
_JUST_STORED_S = 30.0


def failed_documents(kb_dir: Path) -> set[str]:
    """The files whose reading failed; those without text are not among them.

    Neither is a file that is still waiting for the running task, or whose index is missing or
    outdated as a whole. Without an index, the record of the last task names those that it could
    not read; the others may only have lacked an index to go into.
    """
    entry = kb_config_entry(kb_dir.parent, kb_dir.name)
    if entry.get("rag_provider") != "library_search" or is_worked_on(kb_dir, entry):
        return set()
    storage_dir = _fulltext_index_storage(kb_dir)
    if storage_dir is None and entry.get("status") != "error":
        return set()
    supported, _ = _source_inventory(kb_dir / "raw")
    try:
        indexed = _indexed_documents(storage_dir) if storage_dir else set()
    except (OSError, ValueError, RuntimeError):
        return set()
    failed = set(supported) - indexed - textless_files(kb_dir)
    if storage_dir is None:
        return failed & _unread_by_last_run(kb_dir)
    if entry.get("status") == "error":
        # Those may be fine: only the index could not be written.
        return failed.difference(unfinished_files(kb_dir))
    return {name for name in failed if not _was_just_stored(kb_dir / "raw" / name)}


def _unread_by_last_run(kb_dir: Path) -> set[str]:
    try:
        run = visible_run(kb_dir)
    except OSError:
        return set()
    documents = run["documents"] if run else {}
    return {name for name, entry in documents.items() if entry.get("status") == "failed"}


def _was_just_stored(path: Path) -> bool:
    try:
        return time.time() - path.stat().st_mtime < _JUST_STORED_S
    except FileNotFoundError:  # Deleted meanwhile.
        return True


def can_search(coverage: dict[str, Any]) -> bool:
    """Whether the index serves the library, even if it lacks some files or still has deleted ones.

    An index that has none of the present files but some others belongs to something else.
    """
    if coverage["status"] == "partial":
        return bool(coverage["covered_documents"] or not coverage["stale_document_count"])
    return coverage["status"] == "complete"


def unread_note(result: Mapping[str, Any]) -> str:
    """What a search ``result`` could not cover, or an empty text."""
    coverage = (result.get("retrieval") or {}).get("coverage") or {}
    count = coverage.get("unread_document_count") or 0
    if not count:
        return ""
    named = [Path(key).name for key in coverage["unread_documents"]]
    files = "1 file in this library was" if count == 1 else f"{count} files in this library were"
    more = f" and {count - len(named)} more" if count > len(named) else ""
    return (
        f"{files} not read ({', '.join(named)}{more}), so this search did not cover "
        f"{'it' if count == 1 else 'them'}. Finding nothing does not show that the library "
        "lacks the content."
    )


def indexed_documents(kb_dir: Path) -> set[str]:
    """The files that the published index holds."""
    storage_dir = _fulltext_index_storage(kb_dir)
    return _indexed_documents(storage_dir) if storage_dir else set()


def audit_kb_coverage(
    kb_dir: str | Path,
    *,
    storage_dir: str | Path | None = None,
    expected: Collection[str] | None = None,
    prepared_document_keys: Collection[str] | None = None,
) -> dict[str, Any]:
    """Compare raw supported documents with the newest fulltext_index chunk inventory.

    Files without text and files of a format the index cannot hold are counted, but the library
    is complete without them. ``expected`` limits which files must be in the index.

    The audit deliberately reads only filenames and the SQLite chunk keys; it
    never reads document bodies, calls OCR, or invokes a model.
    """

    root = Path(kb_dir)
    raw_dir = root / "raw"
    if not raw_dir.is_dir():
        return _cov(
            "unsupported_layout",
            storage_dir=None,
            detail="The knowledge base has no readable raw/ directory.",
        )
    try:
        supported, unsupported = _source_inventory(raw_dir)
    except OSError as exc:
        return _cov(
            "unsupported_layout",
            storage_dir=None,
            detail=f"The raw/ directory could not be audited: {type(exc).__name__}",
        )

    audited_storage = (
        Path(storage_dir) if storage_dir is not None else _fulltext_index_storage(root)
    )
    if prepared_document_keys is not None:
        index_keys = {str(key) for key in prepared_document_keys}
    elif audited_storage is None:
        return _cov(
            "missing_index",
            storage_dir=None,
            source_documents=len(supported),
            unsupported=unsupported,
            missing=supported,
            detail="No ready fulltext_index SQLite index was found for this knowledge base.",
        )
    else:
        try:
            index_keys = _indexed_documents(audited_storage)
        except (OSError, ValueError, RuntimeError) as exc:
            return _cov(
                "schema_mismatch",
                storage_dir=audited_storage,
                source_documents=len(supported),
                unsupported=unsupported,
                missing=supported,
                detail=str(exc),
            )
        except (OSError, ValueError, RuntimeError) as exc:
            return _cov(
                "unsupported_layout",
                storage_dir=audited_storage,
                source_documents=len(supported),
                unsupported=unsupported,
                missing=supported,
                detail=f"The full-text index could not be audited: {type(exc).__name__}",
            )

    source_keys = set(supported)
    covered = source_keys & index_keys
    lacking = source_keys - index_keys
    textless = lacking & textless_files(root) if lacking else set()
    missing = sorted((lacking - textless) & set(source_keys if expected is None else expected))
    stale = sorted(index_keys - source_keys)
    if missing:
        status = "partial"
    elif stale:
        status = "partial"
    else:
        status = "complete"
    return _cov(
        status,
        storage_dir=audited_storage,
        source_documents=len(supported),
        indexed_documents=len(index_keys),
        covered_documents=len(covered),
        missing=missing,
        unsupported=unsupported,
        stale=stale,
        textless=textless,
        detail=(
            "Some supported raw documents have no indexed chunks."
            if missing
            else (
                "The index contains stale documents that no longer exist in raw/."
                if stale
                else ""
            )
        ),
    )


__all__ = [
    "LibrarySearchCoverageError",
    "SUPPORTED_SUFFIXES",
    "audit_kb_coverage",
    "can_search",
    "indexed_documents",
    "unread_note",
]
