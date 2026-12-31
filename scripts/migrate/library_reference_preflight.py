"""Delete when: the approved attachment and reference migration is complete and its rollback period has ended."""

from __future__ import annotations

import argparse
from dataclasses import dataclass
import json
import math
from pathlib import Path
import stat
import sys

from deeptutor.knowledge.document_registry import document_registry, ensure_library_label
from deeptutor.knowledge.metadata import MetadataReadError


class PreflightError(ValueError):
    """An explicit reference inventory or backend registration is unsafe to use."""


@dataclass(frozen=True)
class Source:
    source_id: str
    library_label: str
    metadata_file: Path
    document_keys: tuple[str, ...]


@dataclass(frozen=True)
class PreflightResult:
    sources: int
    references: int


def _unique_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise PreflightError("JSON objects must not contain duplicate keys")
        result[key] = value
    return result


def _reject_constant(_value: str) -> None:
    raise PreflightError("JSON must not contain non-finite constants")


def _finite_float(raw: str) -> float:
    value = float(raw)
    if not math.isfinite(value):
        raise PreflightError("JSON must not contain non-finite numbers")
    return value


def _check_file(path: Path, description: str) -> None:
    try:
        for ancestor in (path, *path.parents):
            if ancestor.is_symlink():
                raise PreflightError("inventory and metadata paths must not use symbolic links")
        info = path.stat()
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise PreflightError(f"{description} must be an unaliased regular file")
    except PreflightError:
        raise
    except (OSError, ValueError):
        raise PreflightError(f"{description} must contain readable, unique-key JSON") from None


def _read_json(path: Path, description: str) -> tuple[object, bytes]:
    try:
        _check_file(path, description)
        content = path.read_bytes()
        value = json.loads(
            content,
            object_pairs_hook=_unique_object,
            parse_constant=_reject_constant,
            parse_float=_finite_float,
        )
    except PreflightError:
        raise
    except (OSError, UnicodeError, ValueError):
        raise PreflightError(f"{description} must contain readable, unique-key JSON") from None
    return value, content


def _sources(value: object) -> tuple[Source, ...]:
    if not isinstance(value, dict) or set(value) != {"sources"}:
        raise PreflightError("inventory must contain only a sources list")
    rows = value["sources"]
    if not isinstance(rows, list):
        raise PreflightError("inventory sources must be a list")

    sources: list[Source] = []
    source_ids: set[str] = set()
    labels: set[str] = set()
    metadata_files: set[Path] = set()
    for row in rows:
        expected = {"source_id", "kind", "library_label", "metadata_file", "document_keys"}
        if not isinstance(row, dict) or set(row) != expected:
            raise PreflightError("each source must provide exactly the declared fields")
        for key in expected - {"document_keys"}:
            if not isinstance(row[key], str) or not row[key]:
                raise PreflightError("source identity fields must be non-empty strings")
        source_id = row["source_id"]
        label = row["library_label"]
        if source_id in source_ids:
            raise PreflightError("inventory source_id values must be unique")
        if label in labels:
            raise PreflightError("inventory library_label values must be unique")
        source_ids.add(source_id)
        labels.add(label)

        metadata_file = Path(row["metadata_file"])
        if (
            not metadata_file.is_absolute()
            or ".." in metadata_file.parts
            or metadata_file.as_posix() != row["metadata_file"]
        ):
            raise PreflightError("metadata_file must be a canonical absolute path")
        if metadata_file in metadata_files:
            raise PreflightError("inventory metadata_file paths must be unique")
        metadata_files.add(metadata_file)

        keys = row["document_keys"]
        if (
            not isinstance(keys, list)
            or any(not isinstance(key, str) or not key for key in keys)
            or len(keys) != len(set(keys))
        ):
            raise PreflightError("document_keys must be unique non-empty strings")
        sources.append(Source(source_id, label, metadata_file, tuple(keys)))
    return tuple(sources)


def preflight(inventory_path: Path) -> PreflightResult:
    """Check explicit document references against existing metadata without writing.

    The inventory and each metadata file must be explicit local paths. A reference
    must match exactly one registered relative path or opaque document id. All JSON
    object keys, source identities, labels, metadata paths, reference keys, and
    registered document ids must be unique. Any malformed, missing, ambiguous, or
    changing registration aborts the complete preview. This does not inspect or
    mutate service stores, conversations, attachments, passages, or permissions.
    """
    if not inventory_path.is_absolute() or ".." in inventory_path.parts:
        raise PreflightError("inventory path must be absolute without parent traversal")
    manifest_value, manifest_bytes = _read_json(inventory_path, "inventory")
    sources = _sources(manifest_value)
    return _preflight_sources(inventory_path, sources, manifest_bytes)


def _preflight_sources(
    inventory_path: Path, sources: tuple[Source, ...], manifest_bytes: bytes
) -> PreflightResult:
    """Verify the already parsed inventory snapshot, not a fresh set of paths."""
    for source in sources:
        _check_file(source.metadata_file, "metadata")
    snapshots: dict[Path, bytes] = {inventory_path: manifest_bytes}
    global_ids: set[str] = set()
    references = 0

    for source in sources:
        metadata_value, snapshot = _read_json(source.metadata_file, "metadata")
        if source.metadata_file in snapshots:
            raise PreflightError("metadata_file paths must be unique")
        snapshots[source.metadata_file] = snapshot
        if (
            not isinstance(metadata_value, dict)
            or metadata_value.get("library_search_label") != source.library_label
        ):
            raise PreflightError("registered library label does not match inventory")

        entries = metadata_value.get("library_search_documents")
        if not isinstance(entries, dict):
            raise PreflightError("document registry is missing or invalid")
        ids: set[str] = set()
        by_path: dict[str, str] = {}
        for path, entry in entries.items():
            if (
                not isinstance(path, str)
                or not path
                or not Path(path).parts
                or Path(path).is_absolute()
                or ".." in Path(path).parts
                or Path(path).as_posix() != path
                or not isinstance(entry, dict)
                or entry.get("path") != path
                or not isinstance(entry.get("document_id"), str)
                or not entry["document_id"]
            ):
                raise PreflightError("document registry contains an invalid entry")
            document_id = entry["document_id"]
            if document_id in ids:
                raise PreflightError("document registry document_id values must be unique")
            if document_id in global_ids:
                raise PreflightError("document_id is registered more than once")
            ids.add(document_id)
            global_ids.add(document_id)
            by_path[path] = document_id

        try:
            registered = document_registry(source.metadata_file)
            current_label = ensure_library_label(source.metadata_file)
        except (OSError, ValueError, KeyError, MetadataReadError):
            raise PreflightError("backend registration could not be read safely") from None
        if current_label != source.library_label or registered != {
            entry["document_id"]: entry for entry in entries.values()
        }:
            raise PreflightError("backend registration changed during preflight")

        resolved: set[str] = set()
        for key in source.document_keys:
            candidates = {by_path[key]} if key in by_path else set()
            if key in ids:
                candidates.add(key)
            if len(candidates) != 1:
                raise PreflightError("reference is missing or ambiguous in registered metadata")
            document_id = candidates.pop()
            if document_id in resolved:
                raise PreflightError("document_keys resolve to a repeated document_id")
            resolved.add(document_id)
            references += 1

    for path, content in snapshots.items():
        if _read_json(path, "input")[1] != content:
            raise PreflightError("inventory or registration changed during preflight")
    return PreflightResult(len(sources), references)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--inventory", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        result = preflight(args.inventory)
    except PreflightError as error:
        print(f"preflight refused: {error}", file=sys.stderr)
        return 1
    print(
        json.dumps(
            {
                "mode": "read-only-reference-preflight",
                "read_only": True,
                "full_migration_ready": False,
                "sources": result.sources,
                "references": result.references,
            },
            sort_keys=True,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
