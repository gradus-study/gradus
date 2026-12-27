#!/usr/bin/env python3
# MIT-licensed project file (not derived from DeepTutor sources).
"""Merge reviewed additional discipline pairs into one KB's doc_meta.json.

Usage: add_book_labels.py --kb DIR --mapping FILE.json [--apply]
Default: dry run. Metadata is read and updated under the shared KB-base lock;
only changed metadata is replaced, atomically, with a timestamped backup beside the original.
"""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import shutil
import stat
import sys
import tempfile
from typing import Any

if __package__ in {None, ""}:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from deeptutor.services.rag.book_meta_publish import doc_meta_lock
from deeptutor.services.rag.pipelines.library_search.discipline_scope import (
    MAIN_DISCIPLINES,
    BookLabels,
)


def _pairs(raw: Any, primary: str, key: str) -> list[dict[str, str]]:
    if not isinstance(raw, list):
        raise ValueError(f"{key}: labels must be a list of main/fine pairs")
    result: list[dict[str, str]] = []
    for pair in raw:
        if not isinstance(pair, dict) or set(pair) != {"main", "fine"}:
            raise ValueError(f"{key}: each pair must contain main and fine")
        main, fine = pair["main"], pair["fine"]
        if not isinstance(main, str) or main not in MAIN_DISCIPLINES:
            raise ValueError(f"{key}: unknown main {main!r}")
        if not isinstance(fine, str):
            raise ValueError(f"{key}: fine must be text")
        if main == primary:
            raise ValueError(f"{key}: additional main equals primary main {primary!r}")
        normalized = {"main": main, "fine": fine.strip()}
        if normalized not in result:
            result.append(normalized)
    return result


def plan(meta: Any, mapping: Any) -> dict[str, list[dict[str, str]]]:
    """Validate all requested entries before any file is written."""
    if not isinstance(meta, dict) or not isinstance(mapping, dict):
        raise ValueError("metadata and mapping must be JSON objects")
    planned = {}
    for key, raw in mapping.items():
        if key not in meta:
            raise ValueError(f"{key}: missing document key")
        entry = meta[key]
        if not isinstance(entry, dict):
            raise ValueError(f"{key}: metadata entry must be an object")
        primary = BookLabels.of(key, entry).main
        pairs = _pairs(entry.get("also_labels", []), primary, key)
        for pair in _pairs(raw, primary, key):
            if pair not in pairs:
                pairs.append(pair)
        planned[key] = pairs
    return planned


def _write(path: Path, meta: dict[str, Any]) -> Path:
    backup = path.with_name(
        f"{path.name}.bak-{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S%fZ')}"
    )
    temporary: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=path.parent,
            prefix=".doc_meta-",
            suffix=".tmp",
            delete=False,
        ) as stream:
            temporary = Path(stream.name)
            json.dump(meta, stream, ensure_ascii=False, indent=2)
            stream.flush()
            os.fsync(stream.fileno())
        temporary.chmod(stat.S_IMODE(path.stat().st_mode))
        shutil.copy2(path, backup)
        os.replace(temporary, path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
    return backup


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--kb", required=True, type=Path)
    parser.add_argument("--mapping", required=True, type=Path)
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args(argv)
    path = args.kb / "doc_meta.json"
    try:
        mapping = json.loads(args.mapping.read_text(encoding="utf-8"))
        with doc_meta_lock(args.kb.parent):
            meta = json.loads(path.read_text(encoding="utf-8"))
            planned = plan(meta, mapping)
            changed = False
            for key, pairs in planned.items():
                label = BookLabels.of(key, meta[key])
                print(
                    json.dumps(
                        {
                            "key": key,
                            "title": label.title,
                            "primary": {"main": label.main, "fine": label.fine},
                            "also_labels": pairs,
                        },
                        ensure_ascii=False,
                    )
                )
                if meta[key].get("also_labels", []) != pairs:
                    meta[key]["also_labels"] = pairs
                    changed = True
            if args.apply and changed:
                print(f"applied; backup: {_write(path, meta)}")
            else:
                print("unchanged" if args.apply else "dry run (nothing written)")
    except (OSError, ValueError) as exc:
        print(f"add_book_labels: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
