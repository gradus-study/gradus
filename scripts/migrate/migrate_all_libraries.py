"""Delete when: every library on production is in the library search service and the rollback period of that migration has ended.

Migrate every library under a backend data directory into the library search service.

The public libraries are ``knowledge_bases/*`` and each account's own are
``users/*/knowledge_bases/*``. A library takes part when it has a ``version-*`` directory.
For each library, in this order:

``vectors``   copy the newest published full-text database into the service data directory
              and import its vectors and ids (``import_library_vectors.py``); with
              ``--refresh-search-terms`` also re-tokenize its full-text terms;
``registry``  write the service label and document ids into ``metadata.json``
              (``backfill_library_registry.py``);
``parse``     copy the parse artefacts under the new document ids (``copy_parse_artifacts.py``).

The steps need two different programs: ``vectors`` runs where the search service's
dependencies are installed, ``parse`` where the backend's are. ``--steps`` selects the ones to
run, so the migration can run as two passes in the two images.

A library whose ``metadata.json`` already has its label and document registry finished an
earlier run; its steps are skipped. One library failing does not stop the others. Every
library gets one JSON line (label, scope, counts, the failed step) and the run ends with a
summary line; neither carries file names, passage text or queries. The exit code is 1 when any
library failed.
"""

from __future__ import annotations

import argparse
from collections import Counter
from collections.abc import Callable, Sequence
from dataclasses import dataclass
import json
from pathlib import Path
import re
import sqlite3
import sys
from typing import Any
from uuid import UUID, uuid5

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.migrate.backfill_library_registry import (  # noqa: E402
    backfill_registry,
    planned_document_ids,
)

STEPS = ("vectors", "registry", "parse")
VERSION = re.compile(r"version-(\d+)")
FULLTEXT_FILE = "fulltext_index.sqlite3"
LABEL_KEY = "library_search_label"
DOCUMENTS_KEY = "library_search_documents"
# A library without a stored label gets one derived from where it lives, so a dry run, the
# service pass and the backend pass all agree on it.
LABEL_NAMESPACE = UUID("0d6f1c62-5a3e-4c55-9a8e-3f0b6c2d7e41")


class StepFailed(Exception):
    """A step reported a failure; the message names no document."""


@dataclass(frozen=True)
class Library:
    directory: Path
    scope: str
    label: str
    migrated: bool
    problem: str = ""


def _library_roots(data_dir: Path) -> list[tuple[str, Path]]:
    roots = [("public", data_dir / "knowledge_bases")]
    users = data_dir / "users"
    if users.is_dir():
        roots += [("user", user / "knowledge_bases") for user in sorted(users.iterdir())]
    return [(scope, root) for scope, root in roots if root.is_dir()]


def _read_metadata(directory: Path) -> tuple[dict[str, Any], str]:
    path = directory / "metadata.json"
    if not path.is_file():
        return {}, "metadata.json is missing"
    try:
        metadata = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}, "metadata.json cannot be read"
    if not isinstance(metadata, dict):
        return {}, "metadata.json is not an object"
    return metadata, ""


def discover(data_dir: Path) -> list[Library]:
    """Every library with a legacy index version, public ones first."""
    data_dir = data_dir.resolve()
    libraries = []
    for scope, root in _library_roots(data_dir):
        for directory in sorted(root.iterdir()):
            if not directory.is_dir() or not any(
                VERSION.fullmatch(child.name) and child.is_dir() for child in directory.iterdir()
            ):
                continue
            metadata, problem = _read_metadata(directory)
            label = metadata.get(LABEL_KEY)
            if not isinstance(label, str) or not label:
                identity = f"gradus-library-label-v1\0{directory.relative_to(data_dir).as_posix()}"
                label = str(uuid5(LABEL_NAMESPACE, identity))
            migrated = isinstance(metadata.get(LABEL_KEY), str) and isinstance(
                metadata.get(DOCUMENTS_KEY), dict
            )
            libraries.append(Library(directory, scope, label, migrated, problem))
    return libraries


def published_version(directory: Path) -> Path:
    """The newest version with a published full-text database, as earlier releases chose it."""
    candidates = []
    for version in directory.iterdir():
        match = VERSION.fullmatch(version.name)
        if (
            match is None
            or not (version / FULLTEXT_FILE).is_file()
            or (version / ".building.json").exists()
        ):
            continue
        try:
            meta = json.loads((version / "meta.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            meta = {}
        meta = meta if isinstance(meta, dict) else {}
        if meta.get("state") not in (None, "published"):
            continue
        candidates.append((str(meta.get("created_at") or ""), int(match.group(1)), version))
    if not candidates:
        raise StepFailed("the library has no published full-text version")
    return max(candidates)[2]


def describe(error: BaseException) -> str:
    """The error's kind and a message that cannot hold a path or document name."""
    name = type(error).__name__
    if isinstance(error, OSError):
        if error.errno is None:
            # Raised by the migration scripts with a fixed message, not by the system.
            return f"{name}: {error}"[:300]
        return f"{name}: {error.strerror}"
    if isinstance(error, StepFailed | ValueError | sqlite3.Error):
        return f"{name}: {error}"[:300]
    return name


def _vectors(
    library: Library, store_root: Path, *, dry_run: bool, search_terms: bool
) -> dict[str, Any]:
    from scripts.migrate import import_library_vectors as vectors

    if library.migrated:
        result: dict[str, Any] = {"action": "done_before"}
        if search_terms:
            registry = vectors.LibraryRegistry(store_root)
            result["search_terms"] = vectors.refresh_search_terms(
                registry, library.label, dry_run=dry_run
            )
        return result
    result, _document_ids = vectors.import_library(
        published_version(library.directory),
        store_root,
        library.label,
        dry_run=dry_run,
        search_terms=search_terms,
    )
    return result


def _registry(
    library: Library, store_root: Path, *, dry_run: bool
) -> tuple[dict[str, Any], dict[str, str] | None]:
    if library.migrated:
        return {"action": "done_before"}, None
    metadata = library.directory / "metadata.json"
    result = dict(backfill_registry(store_root, library.label, metadata, dry_run=dry_run))
    # A dry run leaves metadata.json as it was; the parse preview needs the planned registry.
    return result, planned_document_ids(store_root, library.label, metadata) if dry_run else None


def _parse(library: Library, *, dry_run: bool, planned: dict[str, str] | None) -> dict[str, Any]:
    from scripts.migrate import copy_parse_artifacts as parse

    if library.migrated and parse.targets_exist(library.directory):
        return {"action": "done_before"}
    outcome = parse.run(published_version(library.directory), dry_run=dry_run, path_to_id=planned)
    if outcome.code:
        raise StepFailed(outcome.summary["reason"])
    return outcome.summary


def migrate_library(
    library: Library,
    store_root: Path,
    steps: Sequence[str],
    *,
    dry_run: bool,
    search_terms: bool,
) -> dict[str, Any]:
    """Run the selected steps for one library and report what they did or would do."""
    record: dict[str, Any] = {"library": library.label, "scope": library.scope, "steps": {}}
    waiting = False
    planned: dict[str, str] | None = None

    def registry() -> dict[str, Any]:
        nonlocal planned
        result, planned = _registry(library, store_root, dry_run=dry_run)
        return result

    runners: dict[str, Callable[[], dict[str, Any]]] = {
        "vectors": lambda: _vectors(
            library, store_root, dry_run=dry_run, search_terms=search_terms
        ),
        "registry": registry,
        "parse": lambda: _parse(library, dry_run=dry_run, planned=planned),
    }
    step = "discover"
    try:
        if library.problem:
            raise StepFailed(library.problem)
        for step in STEPS:
            if step not in steps:
                continue
            if waiting:
                # A dry run writes no copy, so later steps cannot be previewed until it exists.
                record["steps"][step] = {"action": "waits_for_vectors"}
                continue
            result = runners[step]()
            record["steps"][step] = result
            waiting = dry_run and step == "vectors" and bool(result.get("copied_bytes"))
    except Exception as error:  # noqa: BLE001 -- One library's failure must not stop the others.
        record.update(status="failed", failed_step=step, error=describe(error))
        return record
    record["status"] = "unchanged" if _unchanged(record["steps"]) else "ok"
    return record


def _unchanged(steps: dict[str, dict[str, Any]]) -> bool:
    return bool(steps) and all(
        result.get("action") == "done_before" and not result.get("search_terms", {}).get("changed")
        for result in steps.values()
    )


def run(
    data_dir: Path,
    store_root: Path,
    steps: Sequence[str],
    *,
    dry_run: bool,
    search_terms: bool,
) -> int:
    """Migrate every library; return 1 when any of them failed."""
    statuses: Counter[str] = Counter()
    for library in discover(data_dir):
        record = migrate_library(
            library, store_root, steps, dry_run=dry_run, search_terms=search_terms
        )
        statuses[record["status"]] += 1
        print(json.dumps(record, sort_keys=True))
    summary = {
        "dry_run": dry_run,
        "libraries": sum(statuses.values()),
        "steps": list(steps),
        **{status: statuses[status] for status in ("ok", "unchanged", "failed")},
    }
    print(json.dumps({"summary": summary}, sort_keys=True))
    return 1 if statuses["failed"] else 0


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--data-dir", required=True, type=Path, help="the backend data directory")
    parser.add_argument(
        "--store-root", required=True, type=Path, help="the search service data directory"
    )
    parser.add_argument(
        "--steps",
        default=",".join(STEPS),
        help="comma-separated steps to run, in their fixed order (default: all)",
    )
    parser.add_argument("--dry-run", action="store_true", help="report only; write nothing")
    parser.add_argument(
        "--refresh-search-terms",
        action="store_true",
        help="in the vectors step, re-tokenize full-text terms so BM25 counts repeated terms",
    )
    args = parser.parse_args(argv)
    steps = [step for step in args.steps.split(",") if step]
    if not steps or any(step not in STEPS for step in steps):
        parser.error(f"--steps takes a comma-separated subset of {','.join(STEPS)}")
    if not args.data_dir.is_dir():
        parser.error("--data-dir is not a directory")
    return run(
        args.data_dir,
        args.store_root.resolve(),
        steps,
        dry_run=args.dry_run,
        search_terms=args.refresh_search_terms,
    )


if __name__ == "__main__":
    raise SystemExit(main())
