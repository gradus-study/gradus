# MIT-licensed project file (not derived from DeepTutor sources).
"""Archive the vendor responses of stock fallback pages and point their cache pages at them.

Dry run by default; ``--apply`` writes. No network, no keys, never prints page text.

For each manifest item the vendor file under ``WORK/<book>/raw/vendor/`` is copied BYTE FOR BYTE to
``<entry>/raw/vendor/pNNNN.<engine>.json`` and the cache page (``ocr_pages`` version 1, unchanged otherwise)
gets a page-level ``vendor_raw`` pointer. ``ocr_pages_digest`` ignores that key, so digests and stamps hold.
All checks run before the first write (all or nothing); the old ``ocr_pages.json`` is backed up first.
"""

from __future__ import annotations

import datetime
import hashlib
import json
import os
from pathlib import Path
import re
from typing import Any
import uuid

from deeptutor.services.rag.tm_blocks.ocr_adapters import ocr_pages_digest, validate_ocr_pages
from deeptutor.services.rag.tm_blocks.page_elements import VENDOR_ENGINES, VENDOR_RAW_RE

from .archive import VendorArchive

SIGNATURE = "b824bca31da7ef16"
_BOOK_RE = re.compile(r"[0-9a-f]{16}\Z")
_SHA_RE = re.compile(r"[0-9a-f]{64}\Z")
_DATE_RE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}\Z")
_TMP_RE = re.compile(r"\.[^/]+\.[0-9]+\.[0-9a-f]{8}\.tmp\Z")

# (indent, separators) styles tried, in order, to reproduce an existing ocr_pages.json byte for byte.
_STYLES: tuple[tuple[int | None, tuple[str, str] | None], ...] = (
    (1, None),
    (2, None),
    (4, None),
    (None, None),
    (None, (",", ":")),
)


class Refused(Exception):
    """A check failed; nothing has been written."""


def _fail(message: str) -> Refused:
    return Refused(message)


def _dumps(document: Any, style: tuple[int | None, tuple[str, str] | None]) -> str:
    indent, separators = style
    return json.dumps(document, ensure_ascii=False, indent=indent, separators=separators)


def _find_style(raw: bytes, document: Any) -> tuple[tuple[int | None, tuple[str, str] | None], str] | None:
    """The style and trailing text that re-serialise the UNCHANGED document to exactly ``raw``."""
    for style in _STYLES:
        text = _dumps(document, style)
        for tail in ("", "\n"):
            if (text + tail).encode("utf-8") == raw:
                return style, tail
    return None


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _fsync_dir(path: Path) -> None:
    fd = os.open(path, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _mkdirs(path: Path) -> None:
    """Create ``path`` and missing ancestors, fsyncing each new directory and its parent."""
    missing = []
    probe = path
    while not probe.exists():
        missing.append(probe)
        probe = probe.parent
    path.mkdir(parents=True, exist_ok=True)
    for created in reversed(missing):
        _fsync_dir(created)
        _fsync_dir(created.parent)


def _atomic_write(target: Path, data: bytes) -> None:
    _mkdirs(target.parent)
    temporary = target.with_name(f".{target.name}.{os.getpid()}.{uuid.uuid4().hex[:8]}.tmp")
    try:
        with open(temporary, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, target)
        _fsync_dir(target.parent)
    finally:
        temporary.unlink(missing_ok=True)


def _utc_now() -> str:
    return datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds")


def _inside(child: Path, parent: Path) -> bool:
    child, parent = child.resolve(), parent.resolve()
    return child == parent or parent in child.parents


class _Item:
    def __init__(self, raw: dict[str, Any]) -> None:
        self.book: str = raw["book"]
        self.page_index: int = raw["page_index"]
        self.engine: str = raw["engine"]
        self.source: str = raw["source"]
        self.bytes: int = raw["bytes"]
        self.sha256: str = raw["sha256"]
        self.rel: str = VendorArchive.rel_path(self.page_index, self.engine)
        self.source_data: bytes = b""
        self.source_path = Path()
        self.seq = 0
        self.need_archive = False
        self.need_pointer = False
        self.done = False


class _Book:
    def __init__(self, book: str, entry: Path) -> None:
        self.book = book
        self.entry = entry
        self.target = entry / "ocr_pages.json"
        self.raw = b""
        self.document: dict[str, Any] = {}
        self.new_bytes: bytes = b""
        self.raw_sha = ""
        self.backup_present = False
        self.items: list[_Item] = []

    @property
    def writes_pointer(self) -> bool:
        return any(item.need_pointer for item in self.items)


def _load_manifest(path: Path) -> list[_Item]:
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise _fail(f"cannot read manifest: {type(exc).__name__}") from exc
    if not isinstance(doc, dict):
        raise _fail("manifest is not an object")
    if doc.get("schema") != "mig13b2_manifest" or doc.get("version") != 1:
        raise _fail("manifest schema/version is not mig13b2_manifest/1")
    if doc.get("signature") != SIGNATURE:
        raise _fail(f"manifest signature is not {SIGNATURE}")
    entries = doc.get("items")
    if not isinstance(entries, list) or not entries:
        raise _fail("manifest has no items")
    items: list[_Item] = []
    seen: set[tuple[str, int]] = set()
    for number, raw in enumerate(entries):
        if not isinstance(raw, dict):
            raise _fail(f"manifest item {number} is not an object")
        book, page, engine = raw.get("book"), raw.get("page_index"), raw.get("engine")
        if not isinstance(book, str) or not _BOOK_RE.match(book):
            raise _fail(f"manifest item {number}: bad book")
        if not isinstance(page, int) or isinstance(page, bool) or page < 0:
            raise _fail(f"manifest item {number}: bad page_index")
        if engine not in VENDOR_ENGINES:
            raise _fail(f"manifest item {number}: engine is not a vendor engine")
        size, digest = raw.get("bytes"), raw.get("sha256")
        if not isinstance(size, int) or isinstance(size, bool) or size < 0:
            raise _fail(f"manifest item {number}: bad bytes")
        if not isinstance(digest, str) or not _SHA_RE.match(digest):
            raise _fail(f"manifest item {number}: bad sha256")
        item = _Item(raw)
        if item.source != item.rel.rsplit("/", 1)[-1]:
            raise _fail(f"manifest item {number}: source is not {item.rel.rsplit('/', 1)[-1]}")
        if (book, page) in seen:
            raise _fail(f"manifest item {number}: duplicate book/page")
        seen.add((book, page))
        item.seq = number
        items.append(item)
    return items


def _read_source(item: _Item, work_root: Path) -> None:
    path = work_root / item.book / "raw" / "vendor" / item.source
    try:
        data = path.read_bytes()
    except OSError as exc:
        raise _fail(f"{item.book} p{item.page_index}: source file unreadable ({type(exc).__name__})") from exc
    if len(data) != item.bytes or _sha256(data) != item.sha256:
        raise _fail(f"{item.book} p{item.page_index}: source bytes/sha256 differ from the manifest")
    try:
        top = json.loads(data.decode("utf-8"))
    except ValueError as exc:
        raise _fail(f"{item.book} p{item.page_index}: source is not JSON") from exc
    if not isinstance(top, dict) or top.get("engine") != item.engine:
        raise _fail(f"{item.book} p{item.page_index}: source engine differs from the manifest")
    item.source_data = data
    item.source_path = path


def _leftover_tmp(directories: list[Path]) -> list[str]:
    found: list[str] = []
    for directory in directories:
        if directory.is_dir():
            found += [str(entry) for entry in sorted(directory.iterdir()) if _TMP_RE.match(entry.name)]
    return found


def _prepare_book(book: _Book) -> None:
    guarded = [book.entry, book.entry / "raw", book.entry / "raw" / "vendor", book.target]
    guarded += [book.entry / item.rel for item in book.items]
    for path in guarded:
        if path.is_symlink():
            raise _fail(f"{book.book}: {path.relative_to(book.entry).as_posix()} is a symlink")
    if not book.entry.is_dir():
        raise _fail(f"{book.book}: cache entry directory missing")
    leftovers = _leftover_tmp([book.entry, book.entry / "raw" / "vendor"])
    if leftovers:
        raise _fail(f"{book.book}: leftover temp files from an interrupted run, remove them first: {', '.join(leftovers)}")
    try:
        book.raw = book.target.read_bytes()
        document = json.loads(book.raw.decode("utf-8"))
    except (OSError, ValueError) as exc:
        raise _fail(f"{book.book}: ocr_pages.json unreadable ({type(exc).__name__})") from exc
    if (
        not isinstance(document, dict)
        or document.get("schema") != "ocr_pages"
        or document.get("version") != 1
        or document.get("engine") != "ovisocr"
    ):
        raise _fail(f"{book.book}: ocr_pages is not schema ocr_pages / version 1 / engine ovisocr")
    pages = document.get("pages")
    if not isinstance(pages, list):
        raise _fail(f"{book.book}: ocr_pages has no pages list")
    book.raw_sha = _sha256(book.raw)
    digest = ocr_pages_digest(document)
    stamp_path = book.entry / "manifest.json"
    try:
        stamp = json.loads(stamp_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise _fail(f"{book.book}: entry manifest.json unreadable ({type(exc).__name__})") from exc
    if isinstance(stamp, dict) and "ocr_pages_sha256" in stamp and stamp["ocr_pages_sha256"] != digest:
        raise _fail(f"{book.book}: entry stamp ocr_pages_sha256 differs from the ocr_pages digest")

    new_pages: list[Any] = list(pages)
    for item in book.items:
        positions = [
            pos for pos, page in enumerate(pages) if isinstance(page, dict) and page.get("page_index") == item.page_index
        ]
        if len(positions) != 1:
            raise _fail(f"{book.book} p{item.page_index}: page_index occurs {len(positions)} times")
        page = pages[positions[0]]
        if page.get("engine") != item.engine:
            raise _fail(f"{book.book} p{item.page_index}: page engine differs from the manifest")
        existing = page.get("vendor_raw")
        if "vendor_raw" in page and existing != item.rel:
            raise _fail(f"{book.book} p{item.page_index}: page already has a different vendor_raw")
        archive = book.entry / item.rel
        if archive.exists():
            try:
                same = archive.read_bytes() == item.source_data
            except OSError as exc:
                raise _fail(f"{book.book} p{item.page_index}: archive target unreadable") from exc
            if not same:
                raise _fail(f"{book.book} p{item.page_index}: archive target exists with different bytes")
        item.need_archive = not archive.exists()
        item.need_pointer = existing != item.rel
        if item.need_pointer:
            new_pages[positions[0]] = {**page, "vendor_raw": item.rel}

    book.document = document
    if not book.writes_pointer:
        return
    found = _find_style(book.raw, document)
    if found is None:
        raise _fail(f"{book.book}: cannot reproduce the existing ocr_pages.json bytes with a known JSON style")
    style, tail = found
    new_document = {**document, "pages": new_pages}
    try:
        validate_ocr_pages(new_document)
    except ValueError as exc:
        raise _fail(f"{book.book}: validate_ocr_pages rejects the result ({type(exc).__name__})") from exc
    if ocr_pages_digest(new_document) != digest:
        raise _fail(f"{book.book}: ocr_pages_digest would change")
    stripped = [{k: v for k, v in p.items() if k != "vendor_raw"} if isinstance(p, dict) else p for p in new_pages]
    original = [{k: v for k, v in p.items() if k != "vendor_raw"} if isinstance(p, dict) else p for p in pages]
    if stripped != original or {k: v for k, v in new_document.items() if k != "pages"} != {
        k: v for k, v in document.items() if k != "pages"
    }:
        raise _fail(f"{book.book}: result differs beyond vendor_raw")
    book.new_bytes = (_dumps(new_document, style) + tail).encode("utf-8")


def plan(
    manifest: Path, cache_root: Path, work_root: Path, backup_root: Path, utc_date: str, inventory: bool = False
) -> tuple[list[_Book], Path]:
    """Run every check; return the books and the backup directory. Raises ``Refused``; writes nothing."""
    if not _DATE_RE.match(utc_date):
        raise _fail("--utc-date must be YYYY-MM-DD")
    try:
        datetime.datetime.strptime(utc_date, "%Y-%m-%d")
    except ValueError as exc:
        raise _fail("--utc-date is not a valid calendar date") from exc
    items = _load_manifest(manifest)
    for item in items:
        _read_source(item, work_root)
    books: dict[str, _Book] = {}
    for item in items:
        if item.book not in books:
            books[item.book] = _Book(item.book, cache_root / item.book[:2] / item.book / SIGNATURE)
        books[item.book].items.append(item)
    for book in books.values():
        _prepare_book(book)
    if _inside(backup_root, cache_root):
        raise _fail("backup root is inside the cache root")
    backup_dir = backup_root / f"mig13b2_{utc_date}"
    for book in books.values():
        if not book.writes_pointer:
            continue
        folder = backup_dir / book.book
        backed = folder / "ocr_pages.json"
        if folder.is_symlink() or backed.is_symlink():
            raise _fail(f"{book.book}: backup path is a symlink")
        leftovers = _leftover_tmp([folder])
        if leftovers:
            raise _fail(f"{book.book}: leftover temp files in the backup directory, remove them first: {', '.join(leftovers)}")
        if backed.exists():
            try:
                same = backed.read_bytes() == book.raw
            except OSError as exc:
                raise _fail(f"{book.book}: existing backup unreadable ({type(exc).__name__})") from exc
            if not same:
                raise _fail(
                    f"{book.book}: a backup exists at {backed} whose bytes differ from the current ocr_pages.json; "
                    "it is never overwritten. Inspect it, move that directory aside by hand, then rerun "
                    "(or use another --utc-date)"
                )
            book.backup_present = True
    inventory_path = backup_dir / "inventory.json"
    if inventory and (inventory_path.exists() or inventory_path.is_symlink()):
        if inventory_path.is_symlink() or _read_inventory(inventory_path) is None:
            raise _fail("backup inventory.json is unreadable or a symlink; move it aside by hand and rerun")
    return list(books.values()), backup_dir


def _read_inventory(path: Path) -> dict[str, Any] | None:
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return doc if isinstance(doc, dict) and isinstance(doc.get("books"), dict) else None


def _recheck(book: _Book, *, pointer_only: bool = False) -> None:
    """Refuse if ocr_pages.json or a source vendor file changed since planning."""
    try:
        if _sha256(book.target.read_bytes()) != book.raw_sha:
            raise _fail(f"{book.book}: ocr_pages.json changed since planning")
    except OSError as exc:
        raise _fail(f"{book.book}: ocr_pages.json unreadable at write time ({type(exc).__name__})") from exc
    if pointer_only:
        return
    for item in book.items:
        try:
            if _sha256(item.source_path.read_bytes()) != item.sha256:
                raise _fail(f"{book.book} p{item.page_index}: source changed since planning")
        except OSError as exc:
            raise _fail(f"{book.book} p{item.page_index}: source unreadable at write time ({type(exc).__name__})") from exc


def _apply(books: list[_Book], backup_dir: Path, state: dict[str, Any], inventory: bool = False) -> None:
    for book in books:
        _recheck(book)
    entries: dict[str, Any] = {}
    for book in books:
        if not book.writes_pointer:
            continue
        backed = backup_dir / book.book / "ocr_pages.json"
        if not book.backup_present:
            _atomic_write(backed, book.raw)
            state["backup_dir"] = str(backup_dir)
        if _sha256(backed.read_bytes()) != book.raw_sha:
            raise OSError(f"{book.book}: backup read-back sha256 mismatch")
        entries[book.book] = {
            "source": str(book.target),
            "backup": str(backed),
            "bytes": len(book.raw),
            "sha256": book.raw_sha,
            "utc": _utc_now(),
        }
    if entries and inventory:
        inventory_path = backup_dir / "inventory.json"
        merged = _read_inventory(inventory_path) or {"schema": "mig13b2_backup_inventory", "version": 1, "books": {}}
        merged["books"].update(entries)
        _atomic_write(inventory_path, json.dumps(merged, ensure_ascii=False, indent=1).encode("utf-8"))
        _fsync_dir(backup_dir.parent)
        state["backup_dir"] = str(backup_dir)
    for book in books:
        for item in book.items:
            if item.need_archive:
                _atomic_write(book.entry / item.rel, item.source_data)
            if not item.need_pointer:
                item.done = True
    for book in books:
        for directory in {(book.entry / item.rel).parent for item in book.items if item.need_archive}:
            _fsync_dir(directory)
            _fsync_dir(directory.parent)
            _fsync_dir(book.entry)
    for book in books:
        if book.writes_pointer:
            _recheck(book, pointer_only=True)
            _atomic_write(book.target, book.new_bytes)
            for item in book.items:
                item.done = True


def run(args: Any) -> int:
    import sys

    mode = "apply" if args.apply else "dry-run"
    utc_date = args.utc_date or datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%d")
    report: dict[str, Any] = {"mode": mode, "signature": SIGNATURE, "refused": None, "backup_dir": None, "items": []}
    try:
        books, backup_dir = plan(args.manifest, args.cache_root, args.work_root, args.backup_root, utc_date, args.inventory)
    except Refused as exc:
        report["refused"] = str(exc)
        if args.json:
            print(json.dumps(report, ensure_ascii=False, indent=1))
        else:
            print(f"refused: {exc}", file=sys.stderr)
        return 2
    dirty = any(item.need_archive or item.need_pointer for book in books for item in book.items)
    state: dict[str, Any] = {"backup_dir": None}
    error: str | None = None
    if args.apply and dirty:
        try:
            _apply(books, backup_dir, state, args.inventory)
        except (OSError, Refused) as exc:
            error = f"write failed ({'refused' if isinstance(exc, Refused) else type(exc).__name__}): {exc}"
        report["backup_dir"] = state["backup_dir"]
    for item in sorted((i for b in books for i in b.items), key=lambda i: i.seq):
        book = next(b for b in books if b.book == item.book)
        changed = item.need_archive or item.need_pointer
        if not changed:
            status = "noop"
        elif args.apply and item.done:
            status = "written"
        else:
            status = "would-write"
        report["items"].append(
            {
                "book": item.book,
                "page_index": item.page_index,
                "engine": item.engine,
                "vendor_raw": item.rel,
                "status": status,
                "ocr_pages": str(book.target),
            }
        )
    if error is not None:
        report["error"] = error
        if args.json:
            print(json.dumps(report, ensure_ascii=False, indent=1))
        else:
            print(error, file=sys.stderr)
        return 2
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=1))
    else:
        for row in report["items"]:
            print(f"{row['status']:11} {row['book']} p{row['page_index']} {row['vendor_raw']}")
        print(f"{mode}: backup_dir={report['backup_dir']}")
    return 0


__all__ = ["Refused", "SIGNATURE", "VENDOR_RAW_RE", "plan", "run"]
