"""Delete when: the parse-artefact migration rollback period has ended."""

from __future__ import annotations

import argparse
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
import hashlib
import json
import os
from pathlib import Path
import sys
import tempfile
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from deeptutor.knowledge.document_registry import document_registry  # noqa: E402
from deeptutor.services.rag import source_pages  # noqa: E402
from deeptutor.services.rag.pipelines.library_search.parse_signatures import (  # noqa: E402
    PARSE_SIGNATURES_FILENAME,
    read_parse_signatures,
    write_parse_signatures,
)

FILES = (PARSE_SIGNATURES_FILENAME, source_pages.CATALOG_FILENAME)


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def _version_checksums(version_dir: Path) -> dict[str, str]:
    return {
        path.relative_to(version_dir).as_posix(): _sha256(path)
        for path in sorted(version_dir.rglob("*"))
        if path.is_file()
    }


def _validate_version_dir(version_dir: Path) -> Path:
    version_dir = version_dir.resolve()
    library_dir = version_dir.parent
    if not version_dir.name.startswith("version-"):
        raise ValueError("--version-dir must be a version-* directory directly under the library.")
    if not version_dir.is_dir():
        raise ValueError("--version-dir must be a directory.")
    return library_dir


def _registry_paths(metadata_file: Path) -> dict[str, str]:
    entries = document_registry(metadata_file)
    result: dict[str, str] = {}
    for document_id, entry in entries.items():
        path = entry.get("path")
        if isinstance(path, str):
            result[path] = document_id
    return result


def _load_sources(version_dir: Path) -> tuple[dict[str, dict[str, str]], list[dict[str, Any]]]:
    signatures = read_parse_signatures(version_dir)
    if not signatures and not (version_dir / PARSE_SIGNATURES_FILENAME).is_file():
        raise ValueError(f"Missing {PARSE_SIGNATURES_FILENAME}.")
    pages = source_pages.page_catalog(version_dir)
    if not pages and not (version_dir / source_pages.CATALOG_FILENAME).is_file():
        raise ValueError(f"Missing {source_pages.CATALOG_FILENAME}.")
    if not isinstance(pages, list) or any(not isinstance(page, dict) for page in pages):
        raise ValueError(f"{source_pages.CATALOG_FILENAME} must contain page records.")
    return signatures, pages


def _map_records(
    signatures: Mapping[str, Mapping[str, str]],
    pages: list[dict[str, Any]],
    path_to_id: Mapping[str, str],
) -> tuple[dict[str, dict[str, str]], list[dict[str, Any]], list[str]]:
    paths = set(signatures)
    for page in pages:
        key = page.get("document_key")
        if not isinstance(key, str):
            raise ValueError("A source page has no string document_key.")
        paths.add(key)
    missing = sorted(path for path in paths if path not in path_to_id)
    if missing:
        return {}, [], missing
    mapped_signatures = {path_to_id[path]: dict(record) for path, record in signatures.items()}
    mapped_pages = [
        {**page, "document_key": path_to_id[str(page["document_key"])]} for page in pages
    ]
    return mapped_signatures, mapped_pages, []


def _writer_bytes(
    parse_signatures: Mapping[str, Mapping[str, str]], pages: list[dict[str, Any]]
) -> dict[str, bytes]:
    with tempfile.TemporaryDirectory(prefix="copy-parse-artifacts-") as temporary:
        directory = Path(temporary)
        write_parse_signatures(directory, parse_signatures)

        class Page:
            def __init__(self, metadata: dict[str, Any]) -> None:
                self.metadata = metadata

        source_pages.persist_page_catalog([Page(page) for page in pages], directory)
        return {name: (directory / name).read_bytes() for name in FILES}


def _entry_counts(files: Mapping[str, bytes]) -> dict[str, int]:
    signatures = json.loads(files[PARSE_SIGNATURES_FILENAME])
    pages = json.loads(files[source_pages.CATALOG_FILENAME])
    return {
        PARSE_SIGNATURES_FILENAME: len(signatures["documents"]),
        source_pages.CATALOG_FILENAME: len(pages["pages"]),
    }


def _target_counts(target_dir: Path) -> dict[str, int]:
    counts: dict[str, int] = {}
    for name in FILES:
        path = target_dir / name
        if not path.is_file():
            counts[name] = 0
            continue
        payload = json.loads(path.read_bytes())
        key = "documents" if name == PARSE_SIGNATURES_FILENAME else "pages"
        records = payload.get(key)
        if not isinstance(records, (dict, list)):
            raise ValueError(f"{name} has no valid {key} collection.")
        counts[name] = len(records)
    return counts


def _dropped_pages(pages: list[dict[str, Any]]) -> list[str]:
    return [
        f"{page.get('document_key', '<missing document_key>')} "
        f"page_index={page.get('page_index', '<missing>')}"
        for page in pages
        if page.get("source_schema_version") != source_pages.SOURCE_SCHEMA_VERSION
        or "page_index" not in page
    ]


def _atomic_bytes(path: Path, value: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(
        prefix=f".{path.name}.", suffix=".tmp", dir=path.parent
    )
    try:
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(value)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def _plan(version_dir: Path, path_to_id: Mapping[str, str] | None = None) -> dict[str, Any]:
    library_dir = _validate_version_dir(version_dir)
    if path_to_id is None:
        path_to_id = _registry_paths(library_dir / "metadata.json")
    signatures, pages = _load_sources(version_dir)
    mapped_signatures, mapped_pages, missing = _map_records(signatures, pages, path_to_id)
    if missing:
        return {
            "library_dir": library_dir,
            "target_dir": source_pages.parse_artifacts_dir(library_dir),
            "missing": missing,
            "files": {},
            "source_counts": {
                PARSE_SIGNATURES_FILENAME: len(signatures),
                source_pages.CATALOG_FILENAME: len(pages),
            },
        }
    return {
        "library_dir": library_dir,
        "target_dir": source_pages.parse_artifacts_dir(library_dir),
        "missing": [],
        "files": _writer_bytes(mapped_signatures, mapped_pages),
        "dropped_pages": _dropped_pages(pages),
        "source_counts": {
            PARSE_SIGNATURES_FILENAME: len(signatures),
            source_pages.CATALOG_FILENAME: len(pages),
        },
    }


def _file_action(path: Path, expected: bytes) -> str:
    if not path.exists():
        return "write"
    if path.read_bytes() == expected:
        return "skip"
    return "conflict"


@dataclass
class Outcome:
    """One run's exit code, its printed report, and a summary without document paths."""

    code: int = 0
    out: list[str] = field(default_factory=list)
    err: list[str] = field(default_factory=list)
    summary: dict[str, Any] = field(default_factory=dict)

    def fail(self, reason: str) -> Outcome:
        self.code = 1
        self.summary["reason"] = reason
        return self


def run(
    version_dir: Path,
    *,
    dry_run: bool = False,
    verify: bool = False,
    path_to_id: Mapping[str, str] | None = None,
) -> Outcome:
    """Copy, preview or verify one library's parse artefacts without printing.

    ``path_to_id`` previews against a registry that is not written yet; only a dry run takes it.
    """
    if path_to_id is not None and not dry_run:
        raise ValueError("Only a dry run may use a registry that is not written.")
    outcome = Outcome()
    plan = _plan(version_dir, path_to_id)
    target_dir: Path = plan["target_dir"]
    before = _version_checksums(version_dir.resolve())
    outcome.summary["source_entries"] = plan["source_counts"]
    if plan["missing"]:
        outcome.err.append(f"unregistered paths: {', '.join(plan['missing'])}")
        outcome.out.append(f"version checksums before/after: {before} / {before}")
        return outcome.fail(f"{len(plan['missing'])} document paths are not in the registry")
    rendered_counts = _entry_counts(plan["files"])
    if plan["dropped_pages"] or rendered_counts != plan["source_counts"]:
        for name in FILES:
            outcome.out.append(
                f"{name}: source entries={plan['source_counts'][name]} "
                f"target entries={rendered_counts[name]}"
            )
        if plan["dropped_pages"]:
            outcome.err.append("dropped page records: " + ", ".join(plan["dropped_pages"]))
            reason = f"{len(plan['dropped_pages'])} page records would be dropped"
        else:
            outcome.err.append("rendered entry counts do not match source counts.")
            reason = "rendered entry counts do not match source counts"
        outcome.out.append(f"version checksums before/after: {before} / {before}")
        return outcome.fail(reason)
    actions = {
        name: _file_action(target_dir / name, value) for name, value in plan["files"].items()
    }
    outcome.out.append(f"library: {plan['library_dir']}")
    target_counts = _target_counts(target_dir) if verify else rendered_counts
    for name, action in actions.items():
        outcome.out.append(
            f"{name}: source entries={plan['source_counts'][name]} "
            f"target entries={target_counts[name]} "
            f"target={target_dir / name} action={action}"
        )
    outcome.summary.update(target_entries=target_counts, actions=actions)
    if verify:
        if any(action != "skip" for action in actions.values()) or (
            target_counts != plan["source_counts"]
        ):
            outcome.err.append("verification failed: target does not match the migrated artefacts.")
            outcome.out.append(f"version checksums before/after: {before} / {before}")
            return outcome.fail("target does not match the migrated artefacts")
        outcome.out.append("verification passed")
        outcome.out.append(f"version checksums before/after: {before} / {before}")
        return outcome
    if any(action == "conflict" for action in actions.values()):
        outcome.err.append("refusing to overwrite a differing parse artefact.")
        outcome.out.append(f"version checksums before/after: {before} / {before}")
        return outcome.fail("a differing parse artefact is already in place")
    if not dry_run and any(action == "write" for action in actions.values()):
        with source_pages.parse_artifacts_lock(target_dir):
            actions = {
                name: _file_action(target_dir / name, value)
                for name, value in plan["files"].items()
            }
            if any(action == "conflict" for action in actions.values()):
                outcome.err.append("refusing to overwrite a differing parse artefact.")
                return outcome.fail("a differing parse artefact is already in place")
            for name, value in plan["files"].items():
                if actions[name] == "write":
                    _atomic_bytes(target_dir / name, value)
    after = _version_checksums(version_dir.resolve())
    if before != after:
        outcome.err.append("version directory changed during migration.")
        return outcome.fail("version directory changed during migration")
    outcome.out.append(f"version checksums before/after: {before} / {after}")
    return outcome


def targets_exist(library_dir: Path) -> bool:
    """Whether both migrated files are already in the library's parse-artefact directory."""
    target_dir = source_pages.parse_artifacts_dir(library_dir)
    return all((target_dir / name).is_file() for name in FILES)


def migrate(version_dir: Path, *, dry_run: bool = False, verify: bool = False) -> int:
    outcome = run(version_dir, dry_run=dry_run, verify=verify)
    for line in outcome.out:
        print(line)
    for line in outcome.err:
        print(line, file=sys.stderr)
    return outcome.code


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--version-dir", required=True, type=Path)
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--verify", action="store_true")
    args = parser.parse_args(argv)
    if args.dry_run and args.verify:
        parser.error("--dry-run and --verify cannot be combined")
    try:
        return migrate(args.version_dir, dry_run=args.dry_run, verify=args.verify)
    except (OSError, KeyError, ValueError) as exc:
        print(f"migration failed: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
