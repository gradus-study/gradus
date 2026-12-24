# MIT-licensed project file (not derived from DeepTutor sources).
"""Which stored files of a library nobody has finished reading in.

A file is named in ``metadata.json`` from its upload until its task has indexed it, failed to
read it, or queued it for recognition. It stays named if only the index could not be written. One
that is still named when no task runs was left by a server that stopped, and is taken up again
without a new upload.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
import json
from pathlib import Path
import time
from typing import Any

from deeptutor.knowledge.library_work import has_task, is_worked_on
from deeptutor.services.file_io import atomic_write_json, shared_path_lock

UNFINISHED_KEY = "unfinished_files"
#: The task of a file starts a little after the file is stored.
_STARTING_S = 30.0


def _metadata(metadata_file: Path) -> dict:
    try:
        value = json.loads(metadata_file.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    return value if isinstance(value, dict) else {}


def _change(kb_dir: Path, *, add: Iterable[str] = (), remove: Iterable[str] = ()) -> None:
    metadata_file = kb_dir / "metadata.json"
    with shared_path_lock(metadata_file):
        metadata = _metadata(metadata_file)
        known = set(metadata.get(UNFINISHED_KEY, ()))
        now = (known | set(add)) - set(remove)
        if now != known:
            metadata[UNFINISHED_KEY] = sorted(now)
            atomic_write_json(metadata_file, metadata)


def start_files(kb_dir: Path, names: Iterable[str]) -> None:
    _change(kb_dir, add=names)


def finish_files(kb_dir: Path, names: Iterable[str]) -> None:
    _change(kb_dir, remove=names)


def mark_unread(error: Exception) -> None:
    """Note on ``error`` that reading a file raised it, and not writing the index."""
    error.unread_file = True  # type: ignore[attr-defined]


def could_not_read(error: Exception) -> bool:
    return getattr(error, "unread_file", False)


def _lacks(recorded: Mapping[str, str], kb_dir: Path, name: str) -> bool:
    """Whether the file exists, but not with the content recorded under its name."""
    path = kb_dir / "raw" / name
    if not path.is_file():
        return False
    if name not in recorded:
        return True
    # That package imports this one.
    from deeptutor.services.ocr_incremental.kb_hashes import stream_sha256

    try:
        return stream_sha256(path) != recorded[name]
    except FileNotFoundError:  # Deleted meanwhile.
        return False


def unfinished_files(kb_dir: Path) -> list[str]:
    """Those that still exist and are not in the index as they are now."""
    try:
        metadata = _metadata(kb_dir / "metadata.json")
    except (OSError, ValueError):
        return []
    indexed = metadata.get("file_hashes") or {}
    return [name for name in metadata.get(UNFINISHED_KEY, ()) if _lacks(indexed, kb_dir, name)]


def files_in_progress(kb_dir: Path, entry: Mapping[str, Any]) -> set[str]:
    """The files a running task still has to read; ``entry`` as for ``is_worked_on``.

    A file whose reading failed is not among them: only sending it again names it again.
    """
    waiting = unfinished_files(kb_dir)
    if not waiting or not is_worked_on(kb_dir, entry):
        return set()
    # The catalog imports the index pipelines, which import this package.
    from deeptutor.services.kb_catalog.books import RecordedHashes

    recorded = RecordedHashes.of(kb_dir)
    return {name for name in waiting if _lacks(recorded, kb_dir, name)}


def abandoned_files(kb_dir: Path) -> list[str]:
    """The unfinished files that no task will take up by itself."""
    if has_task(kb_dir):
        return []
    latest = time.time() - _STARTING_S
    try:
        return [
            name
            for name in unfinished_files(kb_dir)
            if (kb_dir / "raw" / name).stat().st_mtime < latest
        ]
    except FileNotFoundError:  # Deleted meanwhile; the next task looks again.
        return []


__all__ = [
    "UNFINISHED_KEY",
    "abandoned_files",
    "could_not_read",
    "files_in_progress",
    "finish_files",
    "mark_unread",
    "start_files",
    "unfinished_files",
]
