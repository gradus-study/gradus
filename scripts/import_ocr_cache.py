#!/usr/bin/env python3
# MIT-licensed project file (not derived from DeepTutor sources).
"""Import a structured-OCR ``ocr_pages`` result into DeepTutor's parse cache.

The source PDF determines the cache key (``sha256[:16]`` directory plus the
cache-only engine's parser signature, see ``engines/ocr_cache.py``). The entry
holds ``ocr_pages.json`` (the file's bytes, unchanged) and ``manifest.json``
(``import_kind = "ocr_pages"``). The source PDF is not copied and no knowledge base
is built. The import converts once (``adapter.convert``), so tm_blocks
and the WebP crops (``<entry>/tm_crops/<adapter>@<version>/``) exist right after import;
the manifest and result record ``tm_blocks_count`` and ``tm_crop_count``.

Single import:   import_ocr_cache.py SOURCE_PDF OCR_PAGES CACHE_ROOT [--engine E]
                 [--signature S] [--force]
Batch import:    import_ocr_cache.py --manifest MANIFEST.json [--force]

The batch manifest is a list, ``{"books": [...]}`` or a name-keyed object of
``{"source_pdf": ..., "ocr_pages": ...}`` entries; ``cache_root``, ``signature``
and ``engine`` may sit at the top level or per entry. Relative paths resolve
against the manifest's directory.

Exit code: 0 on success (including ``already_exists``), non-zero on any failure.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import logging
from pathlib import Path
import re
import shutil
import sys
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

if __package__ in {None, ""}:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from deeptutor.services.parsing import cache
from deeptutor.services.parsing.engines.factory import get_parser
from deeptutor.services.path_service import get_path_service
from deeptutor.services.rag.pipelines.library_search.document_parsing import (
    OCR_PAGES_STAMP,
    LibraryDocumentParser,
)
from deeptutor.services.rag.tm_blocks import AdapterSource, OcrAdapterRegistry, TmBlocksCache
from deeptutor.services.rag.tm_blocks.consistency import ERROR as GATE_ERROR
from deeptutor.services.rag.tm_blocks.consistency import ConsistencyGate
from deeptutor.services.rag.tm_blocks.models import DerivationRule
from deeptutor.services.rag.tm_blocks.ocr_adapters import (
    WEBP_RULE,
    ocr_pages_digest,
    validate_ocr_pages,
)
from deeptutor.utils import pdf_backend

logger = logging.getLogger(__name__)

IMPORT_KIND = "ocr_pages"
OCR_PAGES_FILENAME = "ocr_pages.json"
ENGINES = ("ovisocr", "paddlevl")
_SIGNATURE_RE = re.compile(r"^[A-Za-z0-9._-]{1,128}$")
_ENTRY_KEYS = {"source_pdf", "ocr_pages"}
_SHARED_KEYS = {"cache_root", "signature", "engine"}


class ImportError(ValueError):  # noqa: A001 - mirrors import_mineru_cache
    """A user-facing OCR cache import failure."""

    def __init__(self, message: str, *, reason: str | None = None) -> None:
        super().__init__(message)
        self.reason = reason


def _engine_signature(engine: str) -> tuple[str, str]:
    """``(signature hash, engine_version)`` of the cache-only engine's current config."""
    try:
        parser = get_parser(engine)
        signature = parser.signature(parser.resolve_config())
    except Exception as exc:
        raise ImportError(
            f"Cannot compute the {engine} signature: {exc}", reason="empty_engine_version"
        ) from exc
    version = str(getattr(signature, "engine_version", "") or "").strip()
    if not version:
        raise ImportError(
            f"{engine} engine version is empty. Fix the engine settings or pass "
            "--signature explicitly.",
            reason="empty_engine_version",
        )
    return signature.hash(), version


def _validate_signature(signature: str) -> str:
    value = str(signature).strip()
    if not _SIGNATURE_RE.fullmatch(value) or value in {".", ".."}:
        raise ImportError(f"Invalid cache signature: {signature!r}")
    return value


def _pdf_page_count(source_pdf: Path) -> int:
    try:
        count = pdf_backend.page_count(source_pdf)
    except pdf_backend.EncryptedPDFError as exc:
        raise ImportError(f"Source PDF is password protected: {source_pdf}") from exc
    except (ValueError, RuntimeError, OSError) as exc:
        raise ImportError(f"Cannot read source PDF {source_pdf}: {exc}") from exc
    if count < 1:
        raise ImportError(f"Source PDF has no pages: {source_pdf}")
    return count


def _full_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _remove_tree(path: Path) -> None:
    if path.is_symlink() or path.is_file():
        path.unlink()
    elif path.is_dir():
        shutil.rmtree(path)


def _existing_matches(target: Path, digest: str, sha256: str, signature: str) -> bool:
    """A ready entry whose canonical ocr_pages, source and signature equal this import."""
    if not cache.is_ready(target):
        return False
    try:
        manifest = json.loads((target / cache.MANIFEST_FILENAME).read_text(encoding="utf-8"))
        existing = json.loads((target / OCR_PAGES_FILENAME).read_text(encoding="utf-8"))
    except (OSError, UnicodeError, ValueError):
        return False
    return (
        ocr_pages_digest(existing) == digest
        and manifest.get("import_kind") == IMPORT_KIND
        and manifest.get("source_sha256") == sha256
        and manifest.get("signature") == signature
    )


def _convert(
    source: Path,
    payload: dict[str, Any],
    digest: str,
    engine: str,
    sha256: str,
    signature: str,
    crops_parent: Path,
):
    """Convert ``payload`` once; crops land in ``crops_parent/tm_crops/<adapter>@<version>``.

    Returns ``(document, crop_count)``. Mirrors ``LibraryDocumentParser._load_mineru_pages``."""
    adapter = OcrAdapterRegistry.for_engine(engine)
    crops_dir = crops_parent / "tm_crops" / f"{adapter.name}@{adapter.version}"
    parsed = SimpleNamespace(
        ocr_pages=payload,
        asset_dir=crops_dir,
        parser_signature=signature,
        engine=adapter.name,
        markdown="",
        blocks=[],
        artifact_dir=None,
    )
    document = adapter.convert(
        AdapterSource(
            path=source,
            kb_dir=source.parent,
            document_key=source.name,
            source_digest=sha256,
            parsed=parsed,
        )
    )
    document.derivations[OCR_PAGES_STAMP] = DerivationRule(name=OCR_PAGES_STAMP, version=digest)
    return document, _crop_count(document)


def import_ocr_cache(
    source_pdf: str | Path,
    ocr_pages: str | Path,
    cache_root: str | Path,
    *,
    engine: str | None = None,
    signature: str | None = None,
    force: bool = False,
) -> dict[str, Any]:
    """Import one ``ocr_pages`` file and return a machine-readable result."""
    return _import_one(
        source_pdf, ocr_pages, cache_root, engine=engine, signature=signature, force=force
    )


def _adapter_identity(engine: str) -> tuple[str, str]:
    adapter = OcrAdapterRegistry.for_engine(engine)
    return adapter.name, adapter.version


def _read_manifest_counts(entry: Path) -> dict[str, Any]:
    try:
        data = json.loads((entry / cache.MANIFEST_FILENAME).read_text("utf-8"))
    except (OSError, ValueError):
        return {}
    return {k: data[k] for k in ("tm_blocks_count", "tm_crop_count") if k in data}


def _patch_manifest(entry: Path, result: dict[str, Any]) -> None:
    path = entry / cache.MANIFEST_FILENAME
    data = json.loads(path.read_text("utf-8"))
    data["tm_blocks_count"] = result["tm_blocks_count"]
    data["tm_crop_count"] = result["tm_crop_count"]
    data["webp_encoder"] = _encoder_info()
    tmp = path.with_name(f".{path.name}.{uuid4().hex}.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)


def _crop_count(document: Any) -> int:
    """Distinct crop files the document references (never a glob: temp files must not count)."""
    return len({b.image_path for page in document.pages for b in page.blocks if b.image_path})


def _encoder_info() -> dict[str, Any]:
    import PIL
    from PIL import features

    return {"pillow": PIL.__version__, "libwebp": features.version("webp"), "rule": WEBP_RULE}


def _entry_is_converted(root: Path, target: Path, engine: str, sha256: str, sig: str, digest: str):
    """The stored tm_blocks document when it is current (stamp equals digest, crops present)."""
    name, version = _adapter_identity(engine)
    document = TmBlocksCache(root).lookup(sha256, sig, name, version)
    if document is None:
        return None
    stamp = document.derivations.get(OCR_PAGES_STAMP)
    if stamp is None or stamp.version != digest:
        return None
    if not LibraryDocumentParser._crops_present(
        document, target / "tm_crops" / f"{name}@{version}"
    ):
        return None
    return document


def _block_count(document: Any) -> int:
    return sum(len(page.blocks) for page in document.pages)


VENDOR_DIR = Path("raw") / "vendor"


def _v2_vendor_files(payload: dict[str, Any], pages_path: Path, page_count: int) -> list[Path]:
    """A v2 document must pass ``ConsistencyGate(strict=True)`` against the vendor
    archive next to it (``<dir>/raw/vendor/``); the gate only validates.  Returns the archive
    files to copy into the cache entry (missing referenced files are a gate error)."""
    report = ConsistencyGate(strict=True).check(
        payload, page_count=page_count, entry_dir=pages_path.parent
    )
    errors = [i for i in report.issues if i.severity == GATE_ERROR]
    if errors:
        detail = "; ".join(f"{i.code}@{i.page_index}: {i.detail}" for i in errors[:5])
        raise ImportError(
            f"ConsistencyGate failed ({len(errors)} error(s)): {detail}", reason="consistency_gate"
        )
    vendor = pages_path.parent / VENDOR_DIR
    return sorted(p for p in vendor.glob("*.json") if p.is_file()) if vendor.is_dir() else []


def _copy_vendor(files: list[Path], entry: Path, *, only_missing: bool) -> int:
    """Copy archive files into ``entry/raw/vendor/`` (temp file + rename per file)."""
    if not files:
        return 0
    target_dir = entry / VENDOR_DIR
    target_dir.mkdir(parents=True, exist_ok=True)
    copied = 0
    for source in files:
        target = target_dir / source.name
        if only_missing and target.exists():
            continue
        tmp = target_dir / f".{source.name}.{uuid4().hex}.tmp"
        try:
            shutil.copyfile(source, tmp)
            tmp.replace(target)
        finally:
            tmp.unlink(missing_ok=True)
        copied += 1
    return copied


def _import_one(
    source_pdf: str | Path,
    ocr_pages: str | Path,
    cache_root: str | Path,
    *,
    engine: str | None = None,
    signature: str | None = None,
    force: bool = False,
) -> dict[str, Any]:
    """Import one ``ocr_pages`` file and return a machine-readable result."""
    source = Path(source_pdf).expanduser().resolve()
    pages_path = Path(ocr_pages).expanduser().resolve()
    root = Path(cache_root).expanduser().resolve()
    result: dict[str, Any] = {
        "source_pdf": str(source),
        "ocr_pages": str(pages_path),
        "cache_root": str(root),
    }
    temp: Path | None = None
    try:
        if source.suffix.lower() != ".pdf" or not source.is_file():
            raise ImportError(f"Source PDF is missing or not a PDF: {source}")
        if not pages_path.is_file():
            raise ImportError(f"ocr_pages file is missing: {pages_path}")
        page_count = _pdf_page_count(source)
        try:
            raw = pages_path.read_bytes()
            payload = json.loads(raw.decode("utf-8"))
        except (OSError, UnicodeError, ValueError) as exc:
            raise ImportError(f"Cannot read ocr_pages {pages_path}: {exc}") from exc
        if not isinstance(payload, dict):
            raise ImportError(f"ocr_pages must be a JSON object: {pages_path}")
        declared = str(payload.get("engine") or "")
        chosen = (engine or declared).strip().lower()
        if chosen not in ENGINES:
            raise ImportError(f"Unsupported OCR engine {chosen!r}; expected one of {ENGINES}")
        if not isinstance(payload.get("pages"), list) or not payload["pages"]:
            raise ImportError("ocr_pages has no pages", reason="no_pages")
        if declared != chosen:
            raise ImportError(
                f"Engine mismatch: ocr_pages declares {declared!r}, import requested {chosen!r}",
                reason="engine_mismatch",
            )
        try:
            validate_ocr_pages(payload, engine=chosen, page_count=page_count)
        except ValueError as exc:
            raise ImportError(f"Invalid ocr_pages: {exc}", reason="invalid_ocr_pages") from exc
        vendor_files: list[Path] = []
        if payload.get("version") == 2:
            vendor_files = _v2_vendor_files(payload, pages_path, page_count)

        if signature:
            active_signature = _validate_signature(signature)
            engine_version = str(payload.get("engine_version") or "")
        else:
            active_signature, engine_version = _engine_signature(chosen)
            active_signature = _validate_signature(active_signature)
        payload_version = str(payload.get("engine_version") or "")
        if payload_version and payload_version != engine_version:
            message = (
                f"ocr_pages engine_version {payload_version!r} differs from the "
                f"signature's engine_version {engine_version!r}"
            )
            logger.warning(message)
            result["warnings"] = [message]
        digest = ocr_pages_digest(payload)
        sha256 = _full_sha256(source)
        target = cache.signature_dir(root, sha256[:16], active_signature)
        records = [item for item in payload["pages"] if isinstance(item, dict)]
        ocr_count = sum((item.get("source") or "ocr") == "ocr" for item in records)
        layer_count = sum(item.get("source") == "text_layer" for item in records)
        policy = "formula_pages" if layer_count else "none"
        result.update(
            {
                "engine": chosen,
                "text_layer_policy": policy,
                "signature": active_signature,
                "source_sha256": sha256,
                "pdf_pages": page_count,
                "ocr_page_count": ocr_count,
                "text_layer_page_count": layer_count,
                "cache_dir": str(target),
            }
        )
        if _existing_matches(target, digest, sha256, active_signature):
            if vendor_files:  # an older entry may lack the archive: add, never rewrite
                _copy_vendor(vendor_files, target, only_missing=True)
            document = _entry_is_converted(root, target, chosen, sha256, active_signature, digest)
            if document is None:  # no / stale tm_blocks or missing crops: convert in place
                document, crop_count = _convert(
                    source, payload, digest, chosen, sha256, active_signature, target
                )
                document.validate_integrity()
                TmBlocksCache(root).store(document)
                result["tm_blocks_count"] = _block_count(document)
                result["tm_crop_count"] = crop_count
                _patch_manifest(target, result)
            else:
                result["tm_blocks_count"] = _block_count(document)
                result["tm_crop_count"] = _crop_count(document)
            result["status"] = "already_exists"
            result["message"] = "Cache entry already exists with identical content; skipped."
            return result
        if cache.is_ready(target) and not force:
            raise ImportError(
                f"A different cache entry already exists: {target}. Use --force to replace it.",
                reason="existing_different",
            )
        if target.exists() and not target.is_dir():
            raise ImportError(f"Cache target is not a directory: {target}")

        target.parent.mkdir(parents=True, exist_ok=True)
        temp = target.parent / f".{target.name}.import-{uuid4().hex}"
        temp.mkdir()
        (temp / OCR_PAGES_FILENAME).write_bytes(raw)
        if vendor_files:
            result["vendor_files"] = _copy_vendor(vendor_files, temp, only_missing=False)
        document, crop_count = _convert(
            source, payload, digest, chosen, sha256, active_signature, temp
        )
        document.validate_integrity()  # before anything replaces an existing entry
        tm_blocks_count = _block_count(document)
        result["tm_blocks_count"] = tm_blocks_count
        result["tm_crop_count"] = crop_count
        cache.write_manifest(
            temp,
            {
                "engine": chosen,
                "engine_version": engine_version,
                "signature": active_signature,
                "source_hash": sha256[:16],
                "source_sha256": sha256,
                "source_name": source.name,
                "import_source": str(pages_path),
                "import_kind": IMPORT_KIND,
                "page_count": page_count,
                "ocr_page_count": ocr_count,
                "text_layer_page_count": layer_count,
                "text_layer_policy": policy,
                "payload_engine_version": payload_version,
                "ocr_pages_sha256": digest,
                "tm_blocks_count": tm_blocks_count,
                "tm_crop_count": crop_count,
                "webp_encoder": _encoder_info(),
            },
        )
        backup: Path | None = None
        if target.exists():
            backup = target.parent / f".{target.name}.replaced-{uuid4().hex}"
            target.rename(backup)
        try:
            temp.rename(target)
        except OSError:
            if backup is not None and not target.exists():
                backup.rename(target)
            raise
        temp = None
        if backup is not None:
            _remove_tree(backup)
        # tm_blocks converted from the replaced entry are stale (re-parse
        # only on explicit action); the knowledge base must be re-indexed.
        tm_blocks_dir = root / "tm_blocks" / sha256 / active_signature
        removed = tm_blocks_dir.exists()
        if removed:
            _remove_tree(tm_blocks_dir)
        result["tm_blocks_removed"] = removed
        TmBlocksCache(root).store(document)  # entry is in place; tm_blocks follow it
        result["status"] = "imported"
        result["message"] = "ocr_pages imported."
        if backup is not None or removed:
            result["message"] += " An existing entry was replaced: re-index the knowledge base."
        return result
    except Exception as exc:
        result["status"] = "failed"
        result["error"] = f"{type(exc).__name__}: {exc}"
        if isinstance(exc, ImportError) and exc.reason:
            result["reason"] = exc.reason
        return result
    finally:
        if temp is not None and temp.exists():
            _remove_tree(temp)


def _resolve(value: Any, base: Path) -> Path:
    path = Path(str(value)).expanduser()
    return path if path.is_absolute() else base / path


def _normalize_entry(name: str | None, raw: Any, base: Path) -> dict[str, Any]:
    if not isinstance(raw, dict):
        return {"name": name or "", "error": "Batch entry must be an object."}
    entry: dict[str, Any] = {"name": name or raw.get("name") or ""}
    for key in ("source_pdf", "ocr_pages", "cache_root"):
        if raw.get(key) not in (None, ""):
            entry[key] = _resolve(raw[key], base)
    for key in ("signature", "engine"):
        if raw.get(key) not in (None, ""):
            entry[key] = str(raw[key])
    return entry


def load_batch_manifest(path: str | Path) -> list[dict[str, Any]]:
    """Read list, ``{"books": [...]}`` or name-keyed batch manifest shapes."""
    manifest_path = Path(path).expanduser().resolve()
    try:
        payload = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, ValueError) as exc:
        raise ImportError(f"Cannot read batch manifest {manifest_path}: {exc}") from exc
    base = manifest_path.parent
    if isinstance(payload, list):
        return [_normalize_entry(None, item, base) for item in payload]
    if not isinstance(payload, dict):
        raise ImportError("Batch manifest must be a JSON object or array.")
    container = payload.get("books", payload.get("documents", payload.get("entries")))
    if container is None:
        container = (
            [payload]
            if _ENTRY_KEYS.intersection(payload)
            else {k: v for k, v in payload.items() if k not in _SHARED_KEYS}
        )
    if isinstance(container, list):
        entries = [_normalize_entry(None, item, base) for item in container]
    elif isinstance(container, dict):
        entries = [_normalize_entry(str(k), v, base) for k, v in container.items()]
    else:
        raise ImportError("Batch manifest 'books' must be an array or object.")
    for key in _SHARED_KEYS:
        shared = payload.get(key)
        if shared in (None, ""):
            continue
        value = _resolve(shared, base) if key == "cache_root" else str(shared)
        for entry in entries:
            entry.setdefault(key, value)
    return entries


def _run_entry(
    task: tuple[dict[str, Any], str | None, str | None, str | None, bool],
) -> dict[str, Any]:
    """Import one batch entry (top level so a process pool can run it)."""
    entry, default_root, signature, engine, force = task
    label = entry.get("name") or Path(str(entry.get("source_pdf", ""))).name
    if entry.get("error"):
        return {"name": label, "status": "failed", "error": entry["error"]}
    if not entry.get("source_pdf") or not entry.get("ocr_pages"):
        return {
            "name": label,
            "status": "failed",
            "error": "Batch entry requires source_pdf and ocr_pages.",
        }
    root = entry.get("cache_root") or default_root
    if root is None:
        root = get_path_service().get_parse_cache_root()
    try:
        result = import_ocr_cache(
            entry["source_pdf"],
            entry["ocr_pages"],
            root,
            engine=engine or entry.get("engine"),
            signature=signature or entry.get("signature"),
            force=force,
        )
    finally:
        # In a batch worker process the PDF backend starts its own process pool;
        # close it here, or the worker cannot exit and the batch pool waits forever.
        from deeptutor.utils import pdf_backend

        pdf_backend.shutdown()
    return {"name": label, **result}


def _progress(done: int, total: int, item: dict[str, Any]) -> None:
    print(
        f"[{done}/{total}] {item.get('status')} {item.get('name')} "
        f"blocks={item.get('tm_blocks_count', '-')} crops={item.get('tm_crop_count', '-')}",
        file=sys.stderr,
        flush=True,
    )


def run_batch(
    entries: list[dict[str, Any]],
    *,
    cache_root: str | Path | None = None,
    signature: str | None = None,
    engine: str | None = None,
    force: bool = False,
    workers: int = 1,
) -> dict[str, Any]:
    """Import every entry; ``workers`` > 1 uses a process pool across books.

    Results keep the entry order, so the report is identical for any worker count."""
    default_root = str(Path(cache_root).expanduser().resolve()) if cache_root is not None else None
    if default_root is None and any(
        not entry.get("cache_root")
        and not entry.get("error")
        and entry.get("source_pdf")
        and entry.get("ocr_pages")
        for entry in entries
    ):
        # Spawned workers have no request context. Resolve the owner's path
        # before dispatch and pass only the concrete cache destination.
        default_root = str(get_path_service().get_parse_cache_root())
    tasks = [(entry, default_root, signature, engine, force) for entry in entries]
    results: list[dict[str, Any] | None] = [None] * len(tasks)
    total = len(tasks)
    if workers > 1 and total > 1:
        import concurrent.futures as futures
        import multiprocessing

        pool = futures.ProcessPoolExecutor(
            max_workers=min(workers, total), mp_context=multiprocessing.get_context("spawn")
        )
        with pool:
            pending = {pool.submit(_run_entry, task): index for index, task in enumerate(tasks)}
            for done, future in enumerate(futures.as_completed(pending), 1):
                index = pending[future]
                try:
                    results[index] = future.result()
                except Exception as exc:  # worker crash must not lose the batch
                    label = tasks[index][0].get("name") or "?"
                    results[index] = {
                        "name": label,
                        "status": "failed",
                        "error": f"{type(exc).__name__}: {exc}",
                    }
                _progress(done, total, results[index])
    else:
        for index, task in enumerate(tasks):
            results[index] = _run_entry(task)
            _progress(index + 1, total, results[index])
    items: list[dict[str, Any]] = [item for item in results if item is not None]
    failures = sum(item.get("status") == "failed" for item in items)
    return {
        "ok": failures == 0,
        "total": len(items),
        "imported": sum(item.get("status") == "imported" for item in items),
        "already_exists": sum(item.get("status") == "already_exists" for item in items),
        "failed": failures,
        "summary": {
            "books_ok": sum(item.get("status") in ("imported", "already_exists") for item in items),
            "failed": failures,
            "already_exists": sum(item.get("status") == "already_exists" for item in items),
            "tm_blocks_count": sum(int(item.get("tm_blocks_count") or 0) for item in items),
            "tm_crop_count": sum(int(item.get("tm_crop_count") or 0) for item in items),
        },
        "books": items,
    }


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("source_pdf", nargs="?", help="Read-only source PDF.")
    parser.add_argument("ocr_pages", nargs="?", help="ocr_pages JSON file.")
    parser.add_argument(
        "cache_root_arg", nargs="?", metavar="cache_root", help="DeepTutor parse-cache root."
    )
    parser.add_argument("--cache-root", help="Parse-cache root (batch default).")
    parser.add_argument(
        "--engine",
        choices=ENGINES,
        help="Engine of the result; defaults to ocr_pages.engine and must match it.",
    )
    parser.add_argument("--signature", help="Override the engine's current signature.")
    parser.add_argument("--force", action="store_true", help="Replace a different entry.")
    parser.add_argument("--manifest", help="JSON batch manifest.")
    parser.add_argument(
        "--workers", type=int, default=6, help="Batch: processes across books (default 6)."
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.manifest:
        if any((args.source_pdf, args.ocr_pages, args.cache_root_arg)):
            parser.error("--manifest cannot be combined with a single source/ocr_pages")
        try:
            entries = load_batch_manifest(args.manifest)
        except ImportError as exc:
            print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False, indent=2))
            return 2
        report = run_batch(
            entries,
            cache_root=args.cache_root,
            signature=args.signature,
            engine=args.engine,
            force=args.force,
            workers=max(1, args.workers),
        )
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0 if report["ok"] else 1

    if args.source_pdf is None or args.ocr_pages is None:
        parser.error("single import requires source_pdf and ocr_pages")
    result = import_ocr_cache(
        args.source_pdf,
        args.ocr_pages,
        args.cache_root or args.cache_root_arg or get_path_service().get_parse_cache_root(),
        engine=args.engine,
        signature=args.signature,
        force=args.force,
    )
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result["status"] != "failed" else 1


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    finally:
        pdf_backend.shutdown()
