#!/usr/bin/env python
# Modified by the Gradus project, 2026.
"""Shared staging rule for putting source documents into a KB's ``raw/`` tree.

Both ways of filling a knowledge base — creating one from a docs directory, and
adding documents to an existing one — flatten sources to their basename, so two
documents that share a name want the same path. Only one place should answer
what happens then, or the two entry points drift apart: the incremental path
kept both files while the create path copied straight onto the taken name and
indexed only the last one, silently losing the rest (#2041).
"""

from __future__ import annotations

from collections.abc import Collection, Mapping
import hashlib
import itertools
import json
import os
from pathlib import Path
import shutil
from typing import Any

#: In ``metadata.json``: files that are gone, by name, with their hash and the attachments saved
#: as them. A moved file has no hash, so nothing takes its old name.
DELETED_KEY = "deleted_files"


def content_hash(file_path: Path) -> str:
    """SHA-256 of a file, streamed in blocks so large documents stay off memory."""
    sha256_hash = hashlib.sha256()
    with open(file_path, "rb") as handle:
        for block in iter(lambda: handle.read(65536), b""):
            sha256_hash.update(block)
    return sha256_hash.hexdigest()


def non_colliding(dest_path: Path, refused: Collection[Path] = ()) -> Path:
    """A free sibling name for a *different* document that wants a taken one.

    Two files can legitimately share a name and hold different content — a
    docs tree with a README.md per folder is the ordinary case, and a book
    series saved with one ``full.md`` per volume is the same shape. Dropping
    the later one loses a document the user asked to index, silently.

    ``refused`` names may not be used either, although no file has them.
    """
    if not dest_path.exists() and dest_path not in refused:
        return dest_path
    for index in itertools.count(2):
        candidate = dest_path.with_name(f"{dest_path.stem} ({index}){dest_path.suffix}")
        if not candidate.exists() and candidate not in refused:
            return candidate
    raise AssertionError("unreachable")  # pragma: no cover


def deleted_files(kb_dir: Path) -> Mapping[str, Mapping[str, Any]]:
    try:
        metadata = json.loads((kb_dir / "metadata.json").read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    return metadata.get(DELETED_KEY) or {}


def refused_names(
    raw_dir: Path, digest: str, deleted: Mapping[str, Mapping[str, Any]]
) -> set[Path]:
    """The names of deleted files that a file with this hash may not take.

    Old conversations cite a deleted file by its name; only the same file may take it.
    """
    return {raw_dir / key for key, entry in deleted.items() if entry["hash"] != digest}


def _same_or_free(
    dest_path: Path, source: Path, digest: str, refused: Collection[Path] = ()
) -> Path:
    """The first numbered sibling of ``dest_path`` that has the content of ``source``, or is free."""
    size = source.stat().st_size
    for index in itertools.count(1):
        candidate = (
            dest_path
            if index == 1
            else dest_path.with_name(f"{dest_path.stem} ({index}){dest_path.suffix}")
        )
        if candidate in refused:
            continue
        try:
            if candidate.stat().st_size == size and content_hash(candidate) == digest:
                return candidate
        except FileNotFoundError:
            return candidate
    raise AssertionError("unreachable")  # pragma: no cover


def name_beside_deleted(
    raw_dir: Path,
    name: str,
    source: Path,
    deleted: Mapping[str, Mapping[str, Any]],
    others: Collection[str] = (),
) -> str:
    """The name below ``raw_dir`` for the new file ``source`` that wants ``name``.

    A stored file with the same content is reused, unless it is one of ``others``, which
    belong to other accounts. Not for a name that a stored file has: that file is replaced.
    """
    if name not in deleted:
        return name
    digest = content_hash(source)
    refused = refused_names(raw_dir, digest, deleted) | {raw_dir / other for other in others}
    return _same_or_free(raw_dir / name, source, digest, refused).relative_to(raw_dir).as_posix()


def leave_deleted_name(
    raw_dir: Path,
    path: Path,
    deleted: Mapping[str, Mapping[str, Any]],
    others: Collection[str] = (),
) -> tuple[Path, bool]:
    """Rename ``path``, just stored below ``raw_dir``, if its name is that of a deleted file.

    Returns where the content is now, and whether another file there had it already.
    """
    while True:
        wanted = path.relative_to(raw_dir).as_posix()
        if wanted not in deleted or deleted[wanted]["hash"] == content_hash(path):
            return path, False
        found = raw_dir / name_beside_deleted(raw_dir, wanted, path, deleted, others)
        reused = found.exists()
        if not reused:
            try:
                os.link(path, found)  # Never replaces a file that another upload stored meanwhile.
            except FileExistsError:
                continue
        path.unlink()
        return found, reused


def stage_source(
    source_path: Path,
    dest_path: Path,
    *,
    source_hash: str | None = None,
    refused: Collection[Path] = (),
) -> tuple[Path, bool]:
    """Copy *source_path* to *dest_path* without replacing a different document.

    Returns the path the document actually landed on, and whether a copy was
    made. A name already holding the *same* content is reused rather than
    written twice; a name holding a different document is left alone and the
    newcomer takes a free sibling name, so both get indexed. ``refused`` names
    are not used either.
    """
    digest = source_hash or content_hash(source_path)
    staged = _same_or_free(dest_path, source_path, digest, refused)
    if staged.exists():
        return staged, False
    staged.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(source_path, staged)
    return staged, True


__all__ = [
    "DELETED_KEY",
    "content_hash",
    "deleted_files",
    "leave_deleted_name",
    "name_beside_deleted",
    "non_colliding",
    "refused_names",
    "stage_source",
]
