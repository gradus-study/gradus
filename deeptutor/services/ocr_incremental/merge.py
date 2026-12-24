"""Merged v2 document, vendor archive and the server-side gate.

The server side only validates (``ConsistencyGate(strict=True)``); it never calls an engine
and never repairs a page.  ``page_problems`` is the per-page part of that gate, run on every engine's
pages before the merge (``engines.gate_pages``); ``validate_server_side``
still checks the whole book before it is stored.
"""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

import copy
import json
import os
from pathlib import Path
from typing import Any, Mapping
import uuid

from deeptutor.services.rag.tm_blocks.consistency import ERROR, ConsistencyGate
from deeptutor.services.rag.tm_blocks.page_elements import VENDOR_RAW_RE

DOC_ENGINE = "ovisocr"


def build_document(pages: Mapping[int, Any], *, page_count: int, engine_version: str) -> dict:
    """``ocr_pages`` v2 with one record per book page, ascending ``page_index``."""
    if not isinstance(page_count, int) or page_count < 1:
        raise ValueError(f"page_count must be a positive int: {page_count!r}")
    keys = set(pages)
    expected = set(range(page_count))
    if keys != expected:
        missing = sorted(expected - keys)
        extra = sorted(keys - expected)
        raise ValueError(f"document pages do not match page_count {page_count}: missing {missing}, extra {extra}")
    records: list[dict[str, Any]] = []
    for book in range(page_count):
        record = getattr(pages[book], "record", None)
        if not isinstance(record, dict):
            raise ValueError(f"page {book} has no record")
        record = copy.deepcopy(record)
        if record.get("page_index") != book:
            raise ValueError(f"page {book} record has page_index {record.get('page_index')!r}")
        records.append(record)
    return {
        "schema": "ocr_pages",
        "version": 2,
        "engine": DOC_ENGINE,
        "engine_version": str(engine_version),
        "pages": records,
    }


def _check_relpath(relpath: str) -> None:
    if not isinstance(relpath, str) or VENDOR_RAW_RE.fullmatch(relpath) is None:
        raise ValueError(f"invalid vendor archive path: {relpath!r}")


def atomic_write_json(target: Path, payload: Any, *, indent: int | None = 1) -> None:
    target = Path(target)
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(f".{target.name}.{os.getpid()}.{uuid.uuid4().hex[:8]}.tmp")
    try:
        with open(tmp, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, ensure_ascii=False, indent=indent)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, target)
    finally:
        try:
            tmp.unlink()
        except OSError:
            pass


def write_vendor_payloads(entry_dir: Path, archive: Mapping[str, dict]) -> None:
    """Write every archived vendor response to ``entry_dir/<relpath>`` (atomic per file)."""
    for relpath in archive:
        _check_relpath(relpath)
    for relpath, payload in archive.items():
        if not isinstance(payload, dict):
            raise ValueError(f"vendor payload for {relpath} must be an object")
        atomic_write_json(Path(entry_dir) / relpath, payload)


def validate_server_side(doc: dict, *, page_count: int, entry_dir: Path | None) -> list[str]:
    """Error-level problems of ``doc`` as ``"<code>@<page_index>: <detail>"`` (empty: ok)."""
    report = ConsistencyGate(strict=True).check(doc, page_count=page_count, entry_dir=entry_dir)
    return [
        f"{issue.code}@{issue.page_index}: {issue.detail}"
        for issue in report.issues
        if issue.severity == ERROR
    ]


def page_gate() -> ConsistencyGate:
    """The gate :func:`page_problems` uses (create once per engine result)."""
    return ConsistencyGate(strict=True)


def page_problems(record: Any, *, gate: ConsistencyGate | None = None) -> list[str]:
    """Error-level problems of ONE v2 page record, in the format of :func:`validate_server_side`.

    The per-page part of the server-side gate: the page is checked
    as a one-page document with ``page_count=None`` and ``entry_dir=None``.  Covered: the page's schema,
    ``bbox_space``, engine and ``vendor_raw`` path, and every element rule (vendor keys, category, empty
    content, boxes, formulas).  Not covered (book level, still run by :func:`validate_server_side` in
    ``_store``): page-index range and duplicates, and the archived vendor files on disk."""
    doc = {
        "schema": "ocr_pages",
        "version": 2,
        "engine": DOC_ENGINE,
        "engine_version": "page-check",
        "pages": [record],
    }
    report = (gate or page_gate()).check(doc, page_count=None, entry_dir=None)
    return [
        f"{issue.code}@{issue.page_index}: {issue.detail}"
        for issue in report.issues
        if issue.severity == ERROR
    ]


def canonical_sha256(payload: Any) -> str:
    """sha256 of the canonical JSON bytes (sorted keys, no whitespace, UTF-8)."""
    import hashlib

    data = json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(data).hexdigest()
