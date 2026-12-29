"""Read-side sha256 of a KB's raw documents.

Stock-built KBs have no ``metadata.json`` ``file_hashes`` (that field is only written by the
incremental add path), so the translation decision and the duplicate check need other records.
:func:`kb_content_hashes` reads, per raw name, the first valid value of:

1. ``metadata.json`` ``file_hashes``;
2. ``parse_artifacts/parse_signatures.json`` ``source_digest``.
3. ``.indexing-run.json`` ``documents[raw].source_hash`` of entries with status ``completed``;
4. a streamed sha256 of the raw file, memoised in-process by ``(path, size, mtime_ns)`` -- only
   in a KB without any index record (sources 1-3 all empty), or for a file a record names with
   an unusable value.  A file read without finding text is never listed: it is not a document
   yet, and recognizing it must not take it for its own duplicate.  In a KB with index records, a
   raw file no record names is not a document (not a duplicate target either).

Only top-level regular files of ``raw/`` are listed (no symlinks, no sub-directories, no
traversal).  A file this pipeline placed but has not indexed yet (named in the placement marker)
is not a KB document: it is listed only when sources 1-3 record it.  Read-only: nothing is
written and no directory is created.

Staleness is accepted: sources 2 and 3 are trusted as recorded; a raw
file overwritten outside the pipeline after indexing is out of scope.
"""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

import hashlib
import json
import logging
import os
from pathlib import Path
import re
import stat
import threading

from deeptutor.knowledge.document_registry import document_registry
from deeptutor.knowledge.textless import textless_files

logger = logging.getLogger(__name__)

#: same name as ``steps.PLACED_MARKER`` (kept here so this module stays import-light)
PLACED_MARKER = ".ocr_incremental_placed.json"
#: ``.indexing-run.json`` document status of a finished document (``knowledge/indexing_run.py``;
#: ``rag/service.py`` writes it after the index step)
COMPLETED = "completed"
_SHA_RE = re.compile(r"[0-9a-f]{64}")
_READ_CHUNK = 1 << 20

_memo: dict[tuple[str, int, int], str] = {}
_memo_lock = threading.Lock()


def _valid_sha(value: object) -> str | None:
    return value if isinstance(value, str) and _SHA_RE.fullmatch(value) else None


def _safe_name(name: object) -> bool:
    """A plain file name: no separator, no traversal, not absolute, not empty."""
    if not isinstance(name, str) or not name or name in (".", ".."):
        return False
    return "/" not in name and "\\" not in name and "\x00" not in name


def _read_json(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _regular_file(path: Path) -> os.stat_result | None:
    try:
        info = os.lstat(path)
    except OSError:
        return None
    return info if stat.S_ISREG(info.st_mode) else None


def _active_signatures(kb_dir: Path) -> dict[str, str]:
    """``raw name -> source_digest`` of the active (newest ready flat) index version."""
    try:
        from deeptutor.services.rag.pipelines.library_search.fulltext_index.storage import (
            read_parse_signatures,
        )
        from deeptutor.services.rag.source_pages import parse_artifacts_dir

        records = read_parse_signatures(parse_artifacts_dir(kb_dir))
        if not records:
            legacy_versions = sorted(
                (
                    p
                    for p in kb_dir.glob("version-*")
                    if p.name.removeprefix("version-").isdigit()
                    and (p / "parse_signatures.json").is_file()
                ),
                key=lambda p: int(p.name.removeprefix("version-")),
                reverse=True,
            )
            if legacy_versions:
                records = read_parse_signatures(legacy_versions[0])
        try:
            paths = {
                document_id: str(entry.get("path"))
                for document_id, entry in document_registry(kb_dir / "metadata.json").items()
                if isinstance(entry.get("path"), str)
            }
        except Exception:  # noqa: BLE001 - fall back to document_id keys when metadata is damaged
            paths = {}
        return {
            paths.get(document_id, document_id): str(value.get("source_digest") or "")
            for document_id, value in records.items()
        }
    except Exception:  # noqa: BLE001 - a broken version store only removes this source
        logger.warning(
            "ocr_incremental: could not read the active parse signatures of %s", kb_dir.name
        )
    return {}


def stream_sha256(path: Path, info: os.stat_result | None = None) -> str:
    """sha256 of ``path``'s bytes, memoised by ``(absolute path, size, mtime_ns)``."""
    path = Path(path)
    info = info if info is not None else os.stat(path)
    key = (str(path.absolute()), int(info.st_size), int(info.st_mtime_ns))
    with _memo_lock:
        cached = _memo.get(key)
    if cached is not None:
        return cached
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for block in iter(lambda: handle.read(_READ_CHUNK), b""):
            digest.update(block)
    value = digest.hexdigest()
    with _memo_lock:
        _memo[key] = value
    return value


def kb_content_hashes(kb_dir: Path) -> dict[str, str]:
    """``{raw name: sha256}`` of the KB's top-level raw files (see the module docstring)."""
    kb_dir = Path(kb_dir)
    raw = kb_dir / "raw"
    if not kb_dir.is_dir() or not raw.is_dir():
        return {}
    meta = _read_json(kb_dir / "metadata.json").get("file_hashes")
    run_docs = _read_json(kb_dir / ".indexing-run.json").get("documents")
    sources: list[dict] = [
        meta if isinstance(meta, dict) else {},
        _active_signatures(kb_dir),
        {  # only documents whose indexing completed (knowledge/indexing_run.py)
            k: v.get("source_hash")
            for k, v in (run_docs.items() if isinstance(run_docs, dict) else ())
            if isinstance(v, dict) and v.get("status") == COMPLETED
        },
    ]
    out: dict[str, str] = {}
    for source in sources:
        for name, value in source.items():
            if name in out or not _safe_name(name):
                continue
            sha = _valid_sha(value)
            if sha is not None and _regular_file(raw / name) is not None:
                out[name] = sha
    # Source 4 (streamed sha): a KB WITH index records lists only the files those records name
    # (a record whose value is unusable); an unrecorded raw file there is not a document.  A KB
    # without any index record (no file_hashes, no active signatures, no completed journal
    # entry) is streamed whole.
    recorded = {name for source in sources for name in source}
    has_records = bool(recorded)
    unread = {*_read_json(kb_dir / PLACED_MARKER), *textless_files(kb_dir)}
    try:
        entries = sorted(os.scandir(raw), key=lambda e: e.name)
    except OSError:
        entries = []
    for entry in entries:
        name = entry.name
        if name in out or name in unread or not _safe_name(name):
            continue
        if has_records and name not in recorded:
            continue
        info = _regular_file(Path(entry.path))
        if info is None:
            continue
        try:
            out[name] = stream_sha256(Path(entry.path), info)
        except OSError:
            continue
    return dict(sorted(out.items()))


__all__ = ["kb_content_hashes", "stream_sha256"]
