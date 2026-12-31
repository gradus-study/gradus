"""Delete when: approved reference migration and its rollback period have ended."""

from __future__ import annotations

import argparse
import json
import logging
from pathlib import Path
import sys

from deeptutor.knowledge.document_registry import document_registry, ensure_library_label
from deeptutor.knowledge.metadata import MetadataReadError


def _canonical(path: Path) -> Path:
    if not path.is_absolute() or ".." in path.parts:
        raise ValueError("paths must be canonical and absolute")
    if any(parent.is_symlink() for parent in (path, *path.parents)):
        raise ValueError("symbolic links are not supported")
    return path


def generate(data_root: Path, account_ids: list[str], output_dir: Path) -> list[dict[str, int]]:
    """Write one new inventory per explicit account, returning counts in input order.

    Both directories must exist, with output outside the backend data tree.
    Only account-owned library metadata is read; registrations are never repaired.
    Invalid inputs and existing outputs raise ValueError or OSError.
    """
    _canonical(data_root)
    _canonical(output_dir)
    if not data_root.is_dir() or not output_dir.is_dir() or output_dir.is_relative_to(data_root):
        raise ValueError("existing, separate data and output directories are required")
    if not account_ids or len(account_ids) != len(set(account_ids)):
        raise ValueError("supply unique account IDs")

    accounts = []
    for account_id in account_ids:
        if (
            not account_id
            or account_id in {".", ".."}
            or any(char in account_id for char in "/\\:\0")
        ):
            raise ValueError("invalid account ID")
        account = data_root if account_id == "local-admin" else data_root / "users" / account_id
        if not _canonical(account).is_dir():
            raise ValueError("account directory is absent")
        target = output_dir / f"{account_id}-inventory.json"
        if target.exists() or target.is_symlink():
            raise FileExistsError("inventory already exists")
        accounts.append((account_id, account, target))

    plans = []
    for account_id, account, target in accounts:
        libraries = _canonical(account / "knowledge_bases")
        sources = []
        skipped = 0
        paths = 0
        for metadata in sorted(libraries.glob("*/metadata.json")):
            _canonical(metadata)
            registered = document_registry(metadata)
            if not registered:
                skipped += 1
                continue
            keys = sorted(entry["path"] for entry in registered.values())
            sources.append(
                {
                    "source_id": f"{account_id}/{metadata.parent.name}",
                    "kind": "library",
                    "library_label": ensure_library_label(metadata),
                    "metadata_file": metadata.as_posix(),
                    "document_keys": keys,
                }
            )
            paths += len(keys)
        plans.append(
            (
                target,
                {"sources": sources},
                {"libraries": len(sources), "paths": paths, "skipped_libraries": skipped},
            )
        )

    for target, inventory, _counts in plans:
        with target.open("x", encoding="utf-8") as stream:
            json.dump(inventory, stream, ensure_ascii=False, indent=2)
            stream.write("\n")
    return [counts for _target, _inventory, counts in plans]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-root", type=Path, required=True)
    parser.add_argument("--account-id", action="append", required=True)
    parser.add_argument("--output-dir", type=Path, required=True)
    args = parser.parse_args(argv)

    def redact_metadata_error(_record: logging.LogRecord) -> bool:
        # The shared reader logs filenames, which this command must not disclose.
        return False

    metadata_logger = logging.getLogger("deeptutor.knowledge.metadata")
    metadata_logger.addFilter(redact_metadata_error)
    try:
        counts = generate(args.data_root, args.account_id, args.output_dir)
    except (OSError, ValueError, KeyError, TypeError, MetadataReadError):
        print("inventory refused: unsafe or unreadable offline inputs", file=sys.stderr)
        return 1
    finally:
        metadata_logger.removeFilter(redact_metadata_error)
    for row in counts:
        print(json.dumps(row, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
