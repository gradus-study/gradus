# MIT-licensed project file (not derived from DeepTutor sources).
"""Which files of a library were read without finding text, such as scans and pictures.

They are kept and can be opened. Search leaves them out, and they do not count as files that the
index failed to take in. ``metadata.json`` names them by their path below ``raw/``.
"""

from __future__ import annotations

from collections.abc import Iterable
import json
from pathlib import Path

from deeptutor.knowledge.staging import content_hash
from deeptutor.services.file_io import atomic_write_json, shared_path_lock

TEXTLESS_KEY = "textless_files"
#: Set once the slides stored before libraries could read them have been read.
SLIDES_READ_KEY = "slides_read"


def textless_files(kb_dir: Path) -> set[str]:
    try:
        metadata = json.loads((kb_dir / "metadata.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return set()
    named = metadata.get(TEXTLESS_KEY) if isinstance(metadata, dict) else None
    return {str(name) for name in named} if isinstance(named, list) else set()


def record_textless_files(kb_dir: Path, *, read: Iterable[str], textless: Iterable[str]) -> None:
    """Replace what is known about the files just ``read``."""
    metadata_file = kb_dir / "metadata.json"
    with shared_path_lock(metadata_file):
        try:
            metadata = json.loads(metadata_file.read_text(encoding="utf-8"))
        except FileNotFoundError:
            metadata = {}
        known = textless_files(kb_dir)
        now = (known - set(read)) | set(textless)
        if now == known:
            return
        metadata[TEXTLESS_KEY] = sorted(now)
        atomic_write_json(metadata_file, metadata)


def slides_to_read_again(kb_dir: Path) -> set[str]:
    """The slides that are not in the index, unless a reader of slides has seen them already."""
    metadata, hashes = _hashes(kb_dir)
    if metadata.get(SLIDES_READ_KEY):
        return set()
    # The index pipelines import this package.
    from deeptutor.services.rag.linked_kb import files_inside
    from deeptutor.services.rag.pipelines.library_search.fulltext_index.slides import SLIDE_SUFFIXES

    raw = kb_dir / "raw"
    slides = [path for path in raw.rglob("*") if path.suffix.lower() in SLIDE_SUFFIXES]
    stored = [path.relative_to(raw) for path in files_inside(raw, slides) if path.is_file()]
    return {
        name.as_posix() for name in stored if not any(part.startswith(".") for part in name.parts)
    } - hashes.keys()


def record_slides_read(kb_dir: Path) -> None:
    metadata_file = kb_dir / "metadata.json"
    with shared_path_lock(metadata_file):
        metadata, _ = _hashes(kb_dir)
        if metadata and not metadata.get(SLIDES_READ_KEY):
            atomic_write_json(metadata_file, metadata | {SLIDES_READ_KEY: True})


def _hashes(kb_dir: Path) -> tuple[dict, dict]:
    try:
        metadata = json.loads((kb_dir / "metadata.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}, {}
    return metadata, metadata.get("file_hashes") or {}


def was_indexed(kb_dir: Path, name: str, path: Path) -> bool:
    """Whether exactly this content was indexed under this name."""
    recorded = _hashes(kb_dir)[1].get(name)
    return recorded is not None and recorded == content_hash(path)


def forget_hashes(kb_dir: Path, names: Iterable[str]) -> None:
    """Take files out of the record of what the index holds."""
    metadata_file = kb_dir / "metadata.json"
    with shared_path_lock(metadata_file):
        metadata, hashes = _hashes(kb_dir)
        stale = hashes.keys() & set(names)
        for name in stale:
            del hashes[name]
        if stale:
            atomic_write_json(metadata_file, metadata)


__all__ = [
    "SLIDES_READ_KEY",
    "TEXTLESS_KEY",
    "forget_hashes",
    "record_slides_read",
    "record_textless_files",
    "slides_to_read_again",
    "textless_files",
    "was_indexed",
]
