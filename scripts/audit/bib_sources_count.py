#!/usr/bin/env python
# MIT-licensed project file (not derived from DeepTutor sources).
"""Read-only counts of bib source markers in ``doc_meta.json`` files.

Given one or more KB directories (or ``doc_meta.json`` paths), walk them and
print only aggregate counts: entries, entries with a bib, bibs without a
``sources`` map, and bibs with at least one ``sources[key] == "user"``. No
document title, filename or other field value is printed.
"""

from __future__ import annotations

import argparse
import json
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class BibSourceCounts:
    """The four counts this audit reports."""

    entries: int = 0
    with_bib: int = 0
    without_sources: int = 0
    user_sources: int = 0

    def __add__(self, other: "BibSourceCounts") -> "BibSourceCounts":
        return BibSourceCounts(
            entries=self.entries + other.entries,
            with_bib=self.with_bib + other.with_bib,
            without_sources=self.without_sources + other.without_sources,
            user_sources=self.user_sources + other.user_sources,
        )

    def lines(self) -> list[str]:
        return [
            f"entries: {self.entries}",
            f"entries_with_bib: {self.with_bib}",
            f"entries_with_bib_without_sources: {self.without_sources}",
            f"entries_with_user_source: {self.user_sources}",
        ]


class BibSourcesAudit:
    """Count bib source markers without writing anything."""

    def __init__(self, targets: list[Path]) -> None:
        self.targets = [Path(target) for target in targets]

    def files(self) -> list[Path]:
        """Every ``doc_meta.json`` named by the targets, each once."""
        found: dict[str, Path] = {}
        for target in self.targets:
            if target.is_file() and target.name == "doc_meta.json":
                candidates = [target]
            elif target.is_dir():
                candidates = list(target.rglob("doc_meta.json"))
            else:
                candidates = []
            for candidate in candidates:
                found[str(candidate.resolve())] = candidate
        return [found[key] for key in sorted(found)]

    def count_file(self, path: Path) -> BibSourceCounts:
        """Count one file; an unreadable or non-object file contributes nothing."""
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return BibSourceCounts()
        if not isinstance(data, dict):
            return BibSourceCounts()
        entries = len(data)
        with_bib = without_sources = user_sources = 0
        for entry in data.values():
            if not isinstance(entry, dict) or not isinstance(entry.get("bib"), dict):
                continue
            with_bib += 1
            sources = entry["bib"].get("sources")
            if not isinstance(sources, dict):
                without_sources += 1
                continue
            if any(value == "user" for value in sources.values()):
                user_sources += 1
        return BibSourceCounts(
            entries=entries,
            with_bib=with_bib,
            without_sources=without_sources,
            user_sources=user_sources,
        )

    def run(self) -> BibSourceCounts:
        total = BibSourceCounts()
        for path in self.files():
            total = total + self.count_file(path)
        return total

    def render(self, counts: BibSourceCounts) -> str:
        return "\n".join(counts.lines())

    def main(self, argv: list[str] | None = None) -> int:
        parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
        parser.add_argument(
            "paths", nargs="+", type=Path, help="KB directories or doc_meta.json files"
        )
        args = parser.parse_args(argv)
        self.targets = [Path(target) for target in args.paths]
        print(self.render(self.run()))
        return 0


if __name__ == "__main__":
    raise SystemExit(BibSourcesAudit([]).main())
