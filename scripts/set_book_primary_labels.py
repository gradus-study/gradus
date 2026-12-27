#!/usr/bin/env python3
# MIT-licensed project file (not derived from DeepTutor sources).
"""Set reviewed primary discipline pairs in one KB's doc_meta.json.

Usage: set_book_primary_labels.py --kb DIR --mapping FILE.json [--apply]
Default: dry run. Mapping is keyed by exact document key; each value contains
main, fine and optional also_labels (a list of main/fine pairs).
Reads and writes share the KB-base lock. Only changed metadata is atomically
replaced, with a timestamped backup beside the original.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
from typing import Any

if __package__ in {None, ""}:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from deeptutor.services.rag.book_meta_publish import doc_meta_lock
from deeptutor.services.rag.pipelines.library_search.discipline_scope import (
    MAIN_DISCIPLINES,
    BookLabels,
)
from scripts.add_book_labels import _pairs, _write


def plan(meta: Any, mapping: Any) -> dict[str, dict[str, Any]]:
    """Validate the complete mapping and return changed entries without mutating inputs."""
    if not isinstance(meta, dict) or not isinstance(mapping, dict):
        raise ValueError("metadata and mapping must be JSON objects")
    planned = {}
    for key, raw in mapping.items():
        if key not in meta:
            raise ValueError(f"{key}: missing document key")
        entry = meta[key]
        if not isinstance(entry, dict):
            raise ValueError(f"{key}: metadata entry must be an object")
        if (
            not isinstance(raw, dict)
            or not {"main", "fine"} <= raw.keys()
            or raw.keys() - {"main", "fine", "also_labels"}
        ):
            raise ValueError(f"{key}: mapping must contain main, fine and optional also_labels")
        main, fine = raw["main"], raw["fine"]
        if not isinstance(main, str) or main not in MAIN_DISCIPLINES:
            raise ValueError(f"{key}: unknown main {main!r}")
        if not isinstance(fine, str):
            raise ValueError(f"{key}: fine must be text")
        fine = fine.strip()
        old = BookLabels.of(key, entry)
        # Validate existing pairs before dropping the one promoted to primary.
        pairs = _pairs(entry.get("also_labels", []), "", key)
        pairs = [pair for pair in pairs if pair != {"main": main, "fine": fine}]
        if any(pair["main"] == main for pair in pairs):
            raise ValueError(f"{key}: additional main equals new primary main {main!r}")
        for pair in _pairs(raw.get("also_labels", []), main, key):
            if pair not in pairs:
                pairs.append(pair)
        if old.main and old.main != main and not any(p["main"] == old.main for p in pairs):
            raise ValueError(f"{key}: also_labels must retain old main {old.main!r}")
        updated = {**entry, "discipline": main, "fine_discipline": fine}
        if pairs or "also_labels" in entry:
            updated["also_labels"] = pairs
        if updated != entry:
            planned[key] = updated
    return planned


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
            for key, updated in planned.items():
                old, new = BookLabels.of(key, meta[key]), BookLabels.of(key, updated)
                print(
                    json.dumps(
                        {
                            "key": key,
                            "title": old.title,
                            "before": {"main": old.main, "fine": old.fine},
                            "primary": {"main": new.main, "fine": new.fine},
                            "also_labels": updated.get("also_labels", []),
                        },
                        ensure_ascii=False,
                    )
                )
            print(f"changed: {len(planned)} / {len(mapping)}")
            if args.apply and planned:
                meta.update(planned)
                print(f"applied; backup: {_write(path, meta)}")
            else:
                print("unchanged" if args.apply else "dry run (nothing written)")
    except (OSError, ValueError) as exc:
        print(f"set_book_primary_labels: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
