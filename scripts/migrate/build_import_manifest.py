# MIT-licensed project file (not derived from DeepTutor sources).
"""Build a batch-import manifest for ``scripts/import_ocr_cache.py``.

Reads the rescan manifest (``{"schema": "rescan_manifest", "version": 1, "entries": [{sha256, source_path, kind}]}``)
and the re-scan work directory (``<work>/<sha256[:16]>/ocr_pages.json``) and lists, for every
book that has an assembled ``ocr_pages.json`` and a ``.pdf`` source, one entry with absolute
``source_pdf`` and ``ocr_pages`` paths. The work directory and the source files are only read.

    python -m scripts.migrate.build_import_manifest --work DIR --manifest rescan_manifest.json \
        --source-root DIR --out import_manifest.json [--cache-root DIR]
"""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import sys
from typing import Any

if __package__ in {None, ""}:
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))


MANIFEST_SCHEMA = "rescan_manifest"
MANIFEST_VERSION = 1
PDF_KINDS = frozenset({"pdf_full_ocr", "pdf_text_layer_first"})
NON_PDF_KINDS = frozenset({"markdown", "text", "skip"})


def _sha16(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()[:16]


def build_report(
    work_dir: str | Path,
    manifest_path: str | Path,
    source_root: str | Path | None = None,
) -> tuple[list[dict[str, Any]], list[dict[str, str]]]:
    """``(entries, skipped)``: import entries plus one ``{name, reason}`` per skipped book.

    The manifest must be a gradus-ocr ``rescan_manifest`` version 1 document and every entry needs a
    known ``kind``; otherwise ``ValueError`` (nothing is guessed from the file name).
    Skip reasons by ``kind``: ``markdown``, ``text`` and ``skip`` (not PDF sources; the manifest's own
    ``reason`` text is not used), then, for ``pdf_full_ocr`` / ``pdf_text_layer_first`` entries,
    ``not_pdf`` (``source_path`` is not a ``.pdf``), ``no_ocr_pages``, ``missing_pdf`` and
    ``sha_mismatch`` (the PDF's sha256[:16] differs from the work directory key).
    A relative ``source_path`` needs ``source_root``; it is never resolved against the manifest."""
    work = Path(work_dir).expanduser().resolve()
    manifest_file = Path(manifest_path).expanduser().resolve()
    root = Path(source_root).expanduser().resolve() if source_root is not None else None
    payload = json.loads(manifest_file.read_text(encoding="utf-8"))
    if (
        not isinstance(payload, dict)
        or payload.get("schema") != MANIFEST_SCHEMA
        or payload.get("version") != MANIFEST_VERSION
        or isinstance(payload.get("version"), bool)
    ):
        raise ValueError(
            f"Not a {MANIFEST_SCHEMA} version {MANIFEST_VERSION} document: {manifest_file}"
        )
    entries = payload.get("entries")
    if not isinstance(entries, list):
        raise ValueError(f"Rescan manifest has no entries list: {manifest_file}")
    result: list[dict[str, Any]] = []
    skipped: list[dict[str, str]] = []
    for entry in entries:
        if not isinstance(entry, dict):
            raise ValueError(f"Rescan manifest entry is not an object: {manifest_file}")
        kind = entry.get("kind")
        if kind not in PDF_KINDS and kind not in NON_PDF_KINDS:
            raise ValueError(
                f"Unknown rescan manifest kind {kind!r} (sha256 {str(entry.get('sha256'))[:16]})"
            )
        sha256 = str(entry.get("sha256") or "")
        source_path = str(entry.get("source_path") or "")
        name = f"{sha256[:16]} {Path(source_path).stem}"
        if kind in NON_PDF_KINDS:
            skipped.append({"name": name, "reason": kind})
            continue
        if not source_path.lower().endswith(".pdf"):
            skipped.append({"name": name, "reason": "not_pdf"})
            continue
        pages = work / sha256[:16] / "ocr_pages.json"
        if len(sha256) < 16 or not pages.is_file():
            skipped.append({"name": name, "reason": "no_ocr_pages"})
            continue
        pdf = Path(source_path)
        if not pdf.is_absolute():
            if root is None:
                raise ValueError("source_root is required for relative source_path entries")
            pdf = root / pdf
        if not pdf.is_file():
            skipped.append({"name": name, "reason": "missing_pdf"})
            continue
        if _sha16(pdf) != sha256[:16]:
            skipped.append({"name": name, "reason": "sha_mismatch"})
            continue
        result.append(
            {"name": name, "source_pdf": str(pdf.resolve()), "ocr_pages": str(pages.resolve())}
        )
    return result, skipped


def build_manifest(
    work_dir: str | Path,
    manifest_path: str | Path,
    source_root: str | Path | None = None,
) -> list[dict[str, Any]]:
    """Import entries (``name``, ``source_pdf``, ``ocr_pages``) for every assembled PDF book."""
    return build_report(work_dir, manifest_path, source_root)[0]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--work", required=True, type=Path)
    parser.add_argument("--manifest", required=True, type=Path, help="rescan manifest")
    parser.add_argument("--source-root", required=True, type=Path)
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument("--cache-root", type=Path, help="stored at the top level of the output")
    args = parser.parse_args(argv)
    books, skipped = build_report(args.work, args.manifest, args.source_root)
    out: dict[str, Any] = {"books": books, "skipped": skipped}
    if args.cache_root:
        out["cache_root"] = str(args.cache_root.expanduser().resolve())
    args.out.write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    reasons: dict[str, int] = {}
    for item in skipped:
        reasons[item["reason"]] = reasons.get(item["reason"], 0) + 1
    print(json.dumps({"books": len(books), "skipped": reasons, "out": str(args.out)}))
    return 0 if books else 1


if __name__ == "__main__":
    raise SystemExit(main())
