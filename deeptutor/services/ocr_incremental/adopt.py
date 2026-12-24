"""Adoption of left-over complete paid OCR books.

A shared ``ocr_serving`` invocation writes one book directory per part PDF
(``<out>/<run_id>/<part sha16>/`` with ``ocr_pages.json``, ``status.json`` and ``raw/vendor/``).
If the batch stopped before the runner published them, those paid pages stay in
``work_root/.work/batch-*``.  :func:`adopt_books` turns every complete one into the runner's
OCR cache entry ``work_root/<sha16>/`` so the book is never paid for again.

- Source sha: ``status.json`` ``name`` is ``<64 hex sha>.part<3 digits>.pdf`` (the staged PDF is
  named after its sha256); anything else is skipped.  Parts ``000..n-1`` of one source are
  joined in order (book page = pages of the earlier parts + local page).
- Complete: ``failed_pages == 0``, ``failed_page_indexes`` empty, ``ok_pages == pages``, and
  every page reads back with its vendor payload.
- Gate: the merged document passes the same ``validate_server_side`` (``ConsistencyGate``) as
  the runner's ``_store``.
- An existing ``work_root/<sha16>/`` is never overwritten (that sha is not reported).
- The source directory is only read.
"""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
import fcntl
import json
import logging
import os
from pathlib import Path
import re
import shutil
from typing import Iterator, Mapping
import uuid

from .engines import OVIS, ChainResult, PageOutcome, read_ocr_book
from .merge import atomic_write_json, build_document, validate_server_side, write_vendor_payloads

logger = logging.getLogger(__name__)

DEFAULT_ENGINE_VERSION = "ovisocr3"
_NAME_RE = re.compile(r"([0-9a-f]{64})\.part(\d{3})\.pdf")


@dataclass(frozen=True)
class BookPart:
    sha256: str
    number: int
    book_dir: Path
    pages: int


@dataclass
class Assembled:
    sha256: str
    page_count: int
    doc: dict
    archive: dict
    engine_version: str
    sources: tuple[str, ...]


def _read_json(path: Path) -> dict | None:
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _int(value: object) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def complete_status(status: Mapping) -> int | None:
    """The page count of a complete book's ``status.json`` (``None``: not complete)."""
    pages = _int(status.get("pages"))
    ok = _int(status.get("ok_pages"))
    failed = _int(status.get("failed_pages"))
    if pages is None or pages < 1 or ok != pages or failed != 0:
        return None
    failed_indexes = status.get("failed_page_indexes")
    if not isinstance(failed_indexes, list) or failed_indexes:
        return None  # missing or malformed is not "no failed pages" (batch contract requires the list)
    return pages


def scan_parts(source_dir: Path) -> dict[str, dict[int, list[BookPart]]]:
    """Complete-status book directories under ``source_dir`` (recursive, no symlinks followed):
    ``{source sha: {part number: [candidates]}}``."""
    found: dict[str, dict[int, list[BookPart]]] = {}
    root = Path(source_dir)
    if not root.is_dir():
        return found
    for current, dirs, files in os.walk(root, followlinks=False):
        dirs.sort()
        if "ocr_pages.json" not in files or "status.json" not in files:
            continue
        book = Path(current)
        status = _read_json(book / "status.json")
        if status is None:
            continue
        match = _NAME_RE.fullmatch(str(status.get("name") or ""))
        pages = complete_status(status)
        if match is None or pages is None:
            continue
        sha, number = match.group(1), int(match.group(2))
        found.setdefault(sha, {}).setdefault(number, []).append(BookPart(sha, number, book, pages))
    return found


def _read_part(part: BookPart, offset: int) -> tuple[dict[int, PageOutcome], dict, str | None] | None:
    books = [offset + k for k in range(part.pages)]
    pages, archive, version = read_ocr_book(part.book_dir, books)
    if set(pages) != set(books) or any(o.status != "ok" for o in pages.values()):
        return None
    return pages, archive, version


def assemble(sha256: str, parts: Mapping[int, list[BookPart]]) -> Assembled | None:
    """The merged document of one source from its parts ``0..n-1`` (first readable candidate of
    each part); ``None`` when a part is missing or unreadable."""
    numbers = sorted(parts)
    if not numbers or numbers != list(range(len(numbers))):
        return None
    pages: dict[int, PageOutcome] = {}
    archive: dict[str, dict] = {}
    version: str | None = None
    sources: list[str] = []
    offset = 0
    for number in numbers:
        chosen = None
        for candidate in parts[number]:
            chosen = _read_part(candidate, offset)
            if chosen is not None:
                sources.append(str(candidate.book_dir))
                offset += candidate.pages
                break
        if chosen is None:
            return None
        got, arch, ver = chosen
        pages.update(got)
        archive.update(arch)
        version = version or ver
    engine_version = version or DEFAULT_ENGINE_VERSION
    try:
        doc = build_document(pages, page_count=offset, engine_version=engine_version)
    except ValueError:
        return None
    return Assembled(sha256, offset, doc, archive, engine_version, tuple(sources))


def _archive_files(archive: Mapping[str, dict]) -> dict[str, dict]:
    from .runner import archive_files

    return archive_files(dict(archive))


def _gate(item: Assembled, entry_dir: Path) -> list[str]:
    """Write the vendor payloads to ``entry_dir`` and run the runner's server-side gate."""
    write_vendor_payloads(entry_dir, _archive_files(item.archive))
    return validate_server_side(item.doc, page_count=item.page_count, entry_dir=entry_dir)


@contextmanager
def _sha_lock(work_root: Path, sha256: str, *, wait: bool = True) -> Iterator[bool]:
    """The runner's per-sha lock (``work_root/.locks/<sha16>.lock``); yields whether it is held.

    Only with ``wait=False`` can that be False."""
    locks = Path(work_root) / ".locks"
    locks.mkdir(parents=True, exist_ok=True)
    fd = os.open(locks / f"{sha256[:16]}.lock", os.O_RDWR | os.O_CREAT, 0o600)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX if wait else fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            yield False
        else:
            yield True
    finally:
        try:
            fcntl.flock(fd, fcntl.LOCK_UN)
        finally:
            os.close(fd)


def _tmp_dir(work_root: Path, sha256: str, kind: str = "tmp") -> Path:
    # ``.<sha16>.tmp-<hex>``: the runner's swap sweep removes a leftover
    return Path(work_root) / f".{sha256[:16]}.{kind}-{uuid.uuid4().hex[:8]}"


def is_cached(work_root: Path, sha256: str) -> bool:
    """``work_root/<sha16>/ocr_pages.json`` is a file and not an all-manual fallback."""
    book = Path(work_root) / sha256[:16]
    if not (book / "ocr_pages.json").is_file():
        return False
    try:
        meta = json.loads((book / "meta.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return True
    return not ChainResult.is_all_fallback(meta)


def valid_unadopted(source_dir: Path, *, work_root: Path) -> list[str]:
    """Shas of complete books under ``source_dir`` that pass the gate and are NOT cached in
    ``work_root`` yet (``cleanup_work`` keeps them).  Writes only a temporary gate directory,
    under the runner's sha lock (the swap sweep takes the same lock before it removes a
    ``.<sha16>.tmp-*`` directory).  ``OSError`` / ``ValueError`` propagate: the caller cannot
    tell whether the directory holds a paid book and must keep it."""
    out: list[str] = []
    for sha, parts in sorted(scan_parts(source_dir).items()):
        if is_cached(work_root, sha):
            continue
        item = assemble(sha, parts)
        if item is None:
            continue
        Path(work_root).mkdir(parents=True, exist_ok=True)
        with _sha_lock(work_root, sha):
            tmp = _tmp_dir(work_root, sha)
            try:
                tmp.mkdir(parents=True)
                if not _gate(item, tmp):
                    out.append(sha)
            finally:
                shutil.rmtree(tmp, ignore_errors=True)
    return out


def _single_part(parts: Mapping[int, list[BookPart]]) -> bool:
    return sorted(parts) == [0]


def adopt_books(
    source_dir: Path, *, work_root: Path, expected: Mapping[str, int] | None = None
) -> list[str]:
    """Adopt every complete, gate-passing book under ``source_dir`` into ``work_root/<sha16>/``.

    ``expected`` (the runner): only these shas, and only when the book has exactly that many
    pages (the staged PDF's page count); multi-part books are joined.  Without ``expected``
    (start-up ``adopt_dirs``, the admin script) only single-part books (exactly ``part000``) are
    adopted: a missing trailing part could not be noticed there, so a multi-part book is refused
    with a WARNING.  A stale ``work_root/<sha16>/`` without ``ocr_pages.json`` is replaced
    (moved aside, the book adopted, the old dir removed).  Returns the adopted sha256 values."""
    work_root = Path(work_root)
    adopted: list[str] = []
    for sha, parts in sorted(scan_parts(source_dir).items()):
        if expected is not None and sha not in expected:
            continue
        final = work_root / sha[:16]
        if is_cached(work_root, sha):
            continue  # already cached: never overwritten, not reported
        if expected is None and not _single_part(parts):
            logger.warning(
                "ocr_incremental: book %s under %s has parts %s; only single-part books are adopted "
                "without the source page count (the runner adopts it when the sha is uploaded)",
                sha[:16], source_dir, sorted(parts),
            )
            continue
        item = assemble(sha, parts)
        if item is None:
            logger.warning("ocr_incremental: book %s under %s is incomplete; not adopted", sha[:16], source_dir)
            continue
        if expected is not None and int(expected[sha]) != item.page_count:
            logger.warning(
                "ocr_incremental: book %s has %d pages, the source has %d; not adopted",
                sha[:16], item.page_count, int(expected[sha]),
            )
            continue
        work_root.mkdir(parents=True, exist_ok=True)
        with _sha_lock(work_root, sha):
            if is_cached(work_root, sha):
                continue
            tmp = _tmp_dir(work_root, sha)
            stale: Path | None = None
            try:
                tmp.mkdir(parents=True)
                issues = _gate(item, tmp)
                if issues:
                    logger.warning(
                        "ocr_incremental: book %s fails the server-side gate; not adopted: %s",
                        sha[:16], "; ".join(issues[:5]),
                    )
                    continue
                atomic_write_json(tmp / "ocr_pages.json", item.doc)
                atomic_write_json(
                    tmp / "meta.json",
                    {
                        "sha256": sha,
                        "page_count": item.page_count,
                        "adopted": True,
                        "adopted_from": list(item.sources),
                        "gap_pages": [],
                        "engine_calls": [OVIS],
                        "engine_versions": {OVIS: item.engine_version},
                        "page_engines": [OVIS],
                        "alerts": [],
                        "notices": [],
                    },
                )
                if os.path.lexists(final):  # stale: no ocr_pages.json (a crash before publish)
                    stale = _tmp_dir(work_root, sha, "old")
                    os.replace(final, stale)
                    logger.warning("ocr_incremental: stale OCR cache dir %s replaced by an adopted book", sha[:16])
                try:
                    os.replace(tmp, final)
                except BaseException:
                    if stale is not None and not os.path.lexists(final):
                        os.replace(stale, final)  # put the old dir back as it was
                        stale = None
                    raise
                tmp = None
            except (OSError, ValueError) as exc:
                logger.warning("ocr_incremental: adoption of %s failed: %s: %s", sha[:16], type(exc).__name__, exc)
                continue
            finally:
                if tmp is not None:
                    shutil.rmtree(tmp, ignore_errors=True)
                if stale is not None and is_cached(work_root, sha):
                    shutil.rmtree(stale, ignore_errors=True)
        adopted.append(sha)
        logger.info("ocr_incremental: adopted book %s (%d pages) from %s", sha[:16], item.page_count, source_dir)
    return adopted


__all__ = ["Assembled", "BookPart", "adopt_books", "assemble", "complete_status", "scan_parts", "valid_unadopted"]
