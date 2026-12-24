#!/usr/bin/env python3
"""Import a read-only local MinerU artifact directory into DeepTutor's parse cache.

The source PDF determines the cache key. MinerU's optional ``*_origin.pdf`` is
never used for that purpose. The cache-only engine supplies the default
signature; ``--signature`` overrides it. This importer never starts a parser.
"""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

import argparse
import json
from pathlib import Path
import re
import shutil
import sys
from typing import Any, Iterable

if __package__ in {None, ""}:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from deeptutor.services.parsing import cache
from deeptutor.services.parsing.engines.factory import get_parser
from deeptutor.services.path_service import get_path_service
from deeptutor.utils import pdf_backend

IMPORT_KIND = "local_mineru_artifact"
_SIGNATURE_RE = re.compile(r"^[A-Za-z0-9._-]{1,128}$")


class ImportError(ValueError):
    """A user-facing MinerU cache import failure."""

    def __init__(self, message: str, *, reason: str | None = None) -> None:
        super().__init__(message)
        self.reason = reason


def mineru_signature() -> str:
    """Return the stable cache-only signature without reading parser settings."""
    parser = get_parser("mineru")
    return parser.signature(parser.resolve_config()).hash()


def _validate_signature(signature: str) -> str:
    value = str(signature).strip()
    if not _SIGNATURE_RE.fullmatch(value) or value in {".", ".."}:
        raise ImportError(f"Invalid cache signature: {signature!r}")
    return value


def _single_artifact(artifact_dir: Path, pattern: str) -> Path:
    matches = sorted(artifact_dir.glob(pattern))
    for match in matches:
        if match.is_symlink():
            raise ImportError(
                f"MinerU artifact contains a symbolic link: {match}",
                reason="symlink_in_artifact",
            )
    if len(matches) != 1:
        raise ImportError(
            f"Expected exactly one {pattern!r} in {artifact_dir}, found {len(matches)}"
        )
    return matches[0]


def _validate_artifact_links(
    markdown_path: Path, content_list_path: Path, images_dir: Path
) -> None:
    for path in (markdown_path, content_list_path, images_dir):
        if path.is_symlink():
            raise ImportError(
                f"MinerU artifact contains a symbolic link: {path}",
                reason="symlink_in_artifact",
            )
    for path in sorted(images_dir.rglob("*")):
        if path.is_symlink():
            raise ImportError(
                f"MinerU artifact contains a symbolic link: {path}",
                reason="symlink_in_artifact",
            )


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


def _load_content_list(path: Path) -> list[dict[str, Any]]:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise ImportError(f"Cannot read MinerU content_list {path}: {exc}") from exc
    if not isinstance(payload, list) or any(not isinstance(item, dict) for item in payload):
        raise ImportError(f"MinerU content_list must be a JSON object array: {path}")
    return payload


def _validate_page_range(
    blocks: list[dict[str, Any]], page_count: int, content_list_path: Path
) -> int | None:
    malformed = [
        item.get("page_idx")
        for item in blocks
        if "page_idx" in item and type(item.get("page_idx")) is not int
    ]
    if malformed:
        raise ImportError(f"Non-integer page_idx in {content_list_path}: {malformed[:3]}")
    page_indexes = [item["page_idx"] for item in blocks if type(item.get("page_idx")) is int]
    if any(index < 0 for index in page_indexes):
        raise ImportError(f"Negative page_idx in {content_list_path}")
    maximum = max(page_indexes) if page_indexes else None
    if maximum is not None and maximum >= page_count:
        raise ImportError(
            f"content_list page_idx {maximum} exceeds PDF page range 0..{page_count - 1}"
        )
    return maximum


def _entry_complete(target: Path, source_hash: str, signature: str) -> bool:
    if not cache.is_ready(target):
        return False
    try:
        manifest = json.loads((target / cache.MANIFEST_FILENAME).read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError):
        return False
    if manifest.get("source_hash") not in {None, source_hash}:
        return False
    if manifest.get("signature") not in {None, signature}:
        return False
    try:
        content_dir = cache.find_content_dir(target)
    except OSError:
        return False
    return (
        bool(list(content_dir.glob("*.md")))
        and bool(list(content_dir.glob("*_content_list.json")))
        and (content_dir / "images").is_dir()
    )


def _remove_tree(path: Path) -> None:
    if path.is_symlink() or path.is_file():
        path.unlink()
    elif path.is_dir():
        shutil.rmtree(path)


def import_mineru_cache(
    source_pdf: str | Path,
    artifact_dir: str | Path,
    cache_root: str | Path,
    *,
    signature: str | None = None,
    force: bool = False,
) -> dict[str, Any]:
    """Import one local MinerU artifact and return a machine-readable result."""
    source = Path(source_pdf).expanduser().resolve()
    artifact = Path(artifact_dir).expanduser().resolve()
    root = Path(cache_root).expanduser().resolve()
    result: dict[str, Any] = {
        "source_pdf": str(source),
        "artifact_dir": str(artifact),
        "cache_root": str(root),
    }
    try:
        if source.suffix.lower() != ".pdf" or not source.is_file():
            raise ImportError(f"Source PDF is missing or not a PDF: {source}")
        if not artifact.is_dir():
            raise ImportError(f"MinerU artifact directory is missing: {artifact}")
        markdown_path = _single_artifact(artifact, "*.md")
        content_list_path = _single_artifact(artifact, "*_content_list.json")
        images_dir = artifact / "images"
        if images_dir.is_symlink():
            raise ImportError(
                f"MinerU artifact contains a symbolic link: {images_dir}",
                reason="symlink_in_artifact",
            )
        if not images_dir.is_dir():
            raise ImportError(f"MinerU artifact images directory is missing: {images_dir}")
        _validate_artifact_links(markdown_path, content_list_path, images_dir)

        page_count = _pdf_page_count(source)
        blocks = _load_content_list(content_list_path)
        maximum_page_idx = _validate_page_range(blocks, page_count, content_list_path)
        source_hash = cache.source_hash_from_path(source)
        active_signature = _validate_signature(signature or mineru_signature())
        target = cache.signature_dir(root, source_hash, active_signature)
        result.update(
            {
                "source_hash": source_hash,
                "signature": active_signature,
                "pdf_pages": page_count,
                "content_blocks": len(blocks),
                "page_idx_max": maximum_page_idx,
                "cache_dir": str(target),
            }
        )
        if cache.is_ready(target) and not force:
            if _entry_complete(target, source_hash, active_signature):
                result["status"] = "already_exists"
                result["message"] = "Cache entry already exists and is complete; skipped."
                return result
            raise ImportError(
                f"Ready cache entry is incomplete: {target}. Use --force to replace it.",
                reason="existing_incomplete",
            )
        if target.exists() and not target.is_dir():
            raise ImportError(f"Cache target is not a directory: {target}")
        if target.exists():
            _remove_tree(target)

        retained_before = set(target.parent.glob(f".{target.name}.failed-*"))
        workdir = cache.reserve(root, source_hash, active_signature)
        completed = False
        try:
            shutil.copy2(markdown_path, workdir / "doc.md")
            shutil.copy2(content_list_path, workdir / "doc_content_list.json")
            shutil.copytree(images_dir, workdir / "images")
            cache.write_manifest(
                workdir,
                {
                    "engine": "mineru",
                    "signature": active_signature,
                    "source_hash": source_hash,
                    "source_name": source.name,
                    "import_source": str(artifact),
                    "import_kind": IMPORT_KIND,
                },
            )
            completed = True
        finally:
            if not completed and workdir.exists():
                _remove_tree(workdir)
            for retained in set(target.parent.glob(f".{target.name}.failed-*")) - retained_before:
                _remove_tree(retained)

        result["status"] = "imported"
        result["message"] = "Local MinerU artifact imported."
        return result
    except Exception as exc:
        result["status"] = "failed"
        result["error"] = f"{type(exc).__name__}: {exc}"
        if isinstance(exc, ImportError) and exc.reason:
            result["reason"] = exc.reason
        return result


def _entry_value(entry: dict[str, Any], names: Iterable[str]) -> Any:
    for name in names:
        value = entry.get(name)
        if value not in (None, ""):
            return value
    return None


def _resolve_entry_path(value: Any, base: Path) -> Path:
    path = Path(str(value)).expanduser()
    return path if path.is_absolute() else base / path


def _normalize_batch_entry(name: str | None, raw: Any, base: Path) -> dict[str, Any]:
    if isinstance(raw, (list, tuple)) and len(raw) >= 2:
        raw = {
            "source_pdf": raw[0],
            "artifact_dir": raw[1],
            **({"cache_root": raw[2]} if len(raw) > 2 else {}),
        }
    if not isinstance(raw, dict):
        return {"name": name or "", "error": "Batch entry must be an object or [source, artifact]."}
    source = _entry_value(raw, ("source_pdf", "source", "pdf", "pdf_path", "source_path"))
    artifact = _entry_value(
        raw, ("artifact_dir", "artifact", "mineru_dir", "artifact_path", "output_dir")
    )
    cache_root = _entry_value(raw, ("cache_root", "cache", "parse_cache_root"))
    normalized: dict[str, Any] = {
        "name": name or raw.get("name") or "",
    }
    if source not in (None, ""):
        normalized["source_pdf"] = _resolve_entry_path(source, base)
    if artifact not in (None, ""):
        normalized["artifact_dir"] = _resolve_entry_path(artifact, base)
    if cache_root not in (None, ""):
        normalized["cache_root"] = _resolve_entry_path(cache_root, base)
    per_entry_signature = _entry_value(raw, ("signature", "parser_signature"))
    if per_entry_signature not in (None, ""):
        normalized["signature"] = str(per_entry_signature)
    return normalized


def load_batch_manifest(path: str | Path) -> list[dict[str, Any]]:
    """Read list, ``{"books": [...]}``, or name-keyed batch manifest shapes."""
    manifest_path = Path(path).expanduser().resolve()
    try:
        payload = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise ImportError(f"Cannot read batch manifest {manifest_path}: {exc}") from exc
    base = manifest_path.parent
    if isinstance(payload, list):
        entries = [_normalize_batch_entry(None, entry, base) for entry in payload]
        return entries
    if not isinstance(payload, dict):
        raise ImportError("Batch manifest must be a JSON object or array.")
    container = payload.get("books", payload.get("documents", payload.get("entries")))
    if container is None:
        entry_keys = {
            "source_pdf",
            "source",
            "pdf",
            "pdf_path",
            "source_path",
            "artifact_dir",
            "artifact",
            "mineru_dir",
            "artifact_path",
            "output_dir",
        }
        container = (
            [payload]
            if entry_keys.intersection(payload)
            else {
                key: value
                for key, value in payload.items()
                if key not in {"cache_root", "cache", "parse_cache_root", "signature"}
            }
        )
    if isinstance(container, list):
        entries = [_normalize_batch_entry(None, entry, base) for entry in container]
    elif isinstance(container, dict):
        entries = [
            _normalize_batch_entry(str(name), entry, base) for name, entry in container.items()
        ]
    else:
        raise ImportError("Batch manifest 'books' must be an array or object.")
    shared_cache_root = _entry_value(payload, ("cache_root", "cache", "parse_cache_root"))
    shared_signature = _entry_value(payload, ("signature", "parser_signature"))
    for entry in entries:
        if shared_cache_root not in (None, ""):
            entry.setdefault("cache_root", _resolve_entry_path(shared_cache_root, base))
        if shared_signature not in (None, "") and "signature" not in entry:
            entry["signature"] = str(shared_signature)
    return entries


def run_batch(
    entries: list[dict[str, Any]],
    *,
    cache_root: str | Path | None = None,
    signature: str | None = None,
    force: bool = False,
) -> dict[str, Any]:
    default_root = (
        Path(cache_root).expanduser().resolve()
        if cache_root is not None
        else get_path_service().get_parse_cache_root().resolve()
    )
    results: list[dict[str, Any]] = []
    for entry in entries:
        label = entry.get("name") or Path(str(entry.get("source_pdf", ""))).name
        if entry.get("error"):
            results.append({"name": label, "status": "failed", "error": entry["error"]})
            continue
        if not entry.get("source_pdf") or not entry.get("artifact_dir"):
            results.append(
                {
                    "name": label,
                    "status": "failed",
                    "error": "Batch entry requires source_pdf and artifact_dir.",
                }
            )
            continue
        result = import_mineru_cache(
            entry["source_pdf"],
            entry["artifact_dir"],
            entry.get("cache_root", default_root),
            signature=signature or entry.get("signature"),
            force=force,
        )
        results.append({"name": label, **result})
    failures = sum(result.get("status") == "failed" for result in results)
    return {
        "ok": failures == 0,
        "total": len(results),
        "imported": sum(result.get("status") == "imported" for result in results),
        "already_exists": sum(result.get("status") == "already_exists" for result in results),
        "failed": failures,
        "books": results,
    }


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source_pdf", nargs="?", help="Read-only source PDF.")
    parser.add_argument("artifact_dir", nargs="?", help="MinerU output directory.")
    parser.add_argument(
        "cache_root_arg", nargs="?", metavar="cache_root", help="DeepTutor parse-cache root."
    )
    parser.add_argument("--source-pdf", "--pdf", dest="source_pdf_option")
    parser.add_argument("--artifact-dir", "--artifact", dest="artifact_dir_option")
    parser.add_argument(
        "--cache-root",
        help="Parse-cache root. Defaults to the current DeepTutor data directory.",
    )
    parser.add_argument(
        "--signature",
        help="Override the active MinerU parser signature (intended for tests).",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="Replace existing ready cache entries, including incomplete ones.",
    )
    parser.add_argument(
        "--manifest",
        help="JSON batch manifest. Each entry is reported independently.",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.manifest:
        if any(
            (
                args.source_pdf,
                args.artifact_dir,
                args.cache_root_arg,
                args.source_pdf_option,
                args.artifact_dir_option,
            )
        ):
            build_parser().error("--manifest cannot be combined with a single source/artifact")
        try:
            entries = load_batch_manifest(args.manifest)
        except ImportError as exc:
            print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False, indent=2))
            return 2
        report = run_batch(
            entries,
            cache_root=args.cache_root,
            signature=args.signature,
            force=args.force,
        )
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0 if report["ok"] else 1

    source = args.source_pdf_option or args.source_pdf
    artifact = args.artifact_dir_option or args.artifact_dir
    if source is None or artifact is None:
        build_parser().error("single import requires source_pdf and artifact_dir")
    result = import_mineru_cache(
        source,
        artifact,
        args.cache_root or args.cache_root_arg or get_path_service().get_parse_cache_root(),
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
