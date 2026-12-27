#!/usr/bin/env python3
"""Audit tm_blocks visual publication counts and immutable bytes."""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

import argparse
from hashlib import sha256
import json
from pathlib import Path
import sqlite3
import sys
from typing import Any

_ROOT = Path(__file__).resolve().parents[1]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from deeptutor.services.rag.kb_paths import resolve_kb_dir
from deeptutor.services.rag.pipelines.library_search.fulltext_index import storage
from deeptutor.services.rag.pipelines.library_search.fulltext_index.pipeline import FulltextIndex
from deeptutor.services.rag.tm_blocks.visuals import TmVisualAssetCandidateFactory
from deeptutor.services.rag.visual_assets import VisualAssetStore


class FigureAssetProbe:
    """Compare publishable tm_blocks with manifest and SQLite rows."""

    def __init__(self) -> None:
        self.args = self._parse_args()

    @staticmethod
    def _parse_args() -> argparse.Namespace:
        parser = argparse.ArgumentParser(description=__doc__)
        parser.add_argument("--kb-home", required=True)
        parser.add_argument("--kb-name", required=True)
        parser.add_argument("--cache-root", default="")
        parser.add_argument("--expected-min", default="")
        parser.add_argument("--out", default="")
        return parser.parse_args()

    @staticmethod
    def _cache_root(kb_home: Path, explicit: str) -> Path:
        if explicit:
            return Path(explicit)
        if kb_home.name == "knowledge_bases":
            return kb_home.parent / "parse_cache"
        return kb_home / "parse_cache"

    @staticmethod
    def _kb_base(kb_home: Path) -> Path:
        candidate = kb_home / "knowledge_bases"
        return candidate if candidate.is_dir() else kb_home

    @staticmethod
    def _minimums(path: str) -> dict[str, int]:
        if not path:
            return {}
        payload = json.loads(Path(path).read_text(encoding="utf-8"))
        values = (
            payload.get("minimums")
            if isinstance(payload, dict) and "minimums" in payload
            else payload
        )
        if not isinstance(values, dict):
            raise ValueError("expected-min must be a JSON object")
        minimums: dict[str, int] = {}
        for document_key, raw_value in values.items():
            if isinstance(raw_value, bool):
                raise ValueError("expected-min values must be integers")
            value = int(raw_value)
            if value < 0:
                raise ValueError("expected-min values must be non-negative")
            minimums[str(document_key)] = value
        return minimums

    @staticmethod
    def _book_ok(
        publishable: int,
        visual_blocks: int,
        manifest_assets: int,
        minimum: int | None,
    ) -> bool:
        return (
            publishable == visual_blocks == manifest_assets
            and (minimum is None or manifest_assets >= minimum)
        )

    def _source_counts(
        self,
        *,
        kb_dir: Path,
        cache_root: Path,
    ) -> dict[str, int]:
        raw = kb_dir / "raw"
        paths = [str(path) for path in sorted(raw.rglob("*")) if path.is_file()]
        _catalog, _chunks, _accepted, visual_blocks = FulltextIndex(
            str(kb_dir.parent),
            cache_root=cache_root,
        )._load_chunks(paths, kb_dir)
        factory = TmVisualAssetCandidateFactory()
        counts: dict[str, int] = {}
        for block in visual_blocks:
            if factory.candidate(block, kb_dir=kb_dir) is None:
                continue
            counts[block.document_key] = counts.get(block.document_key, 0) + 1
        return counts

    def _index_counts(self, kb_dir: Path) -> dict[str, int]:
        counts: dict[str, int] = {}
        for version in sorted(kb_dir.glob("version-*")):
            database = storage.database_path(version)
            if not database.is_file():
                continue
            try:
                connection = storage.connect_database(database, read_only=True)
                rows = connection.execute(
                    "SELECT document_key, count(*) FROM visual_blocks GROUP BY document_key"
                ).fetchall()
            except (sqlite3.Error, storage.FtsStorageError):
                continue
            finally:
                try:
                    connection.close()
                except UnboundLocalError:
                    pass
            if rows:
                counts = {str(row[0]): int(row[1]) for row in rows}
        return counts

    def _audit(self) -> dict[str, Any]:
        kb_home = Path(self.args.kb_home)
        kb_dir = resolve_kb_dir(
            self._kb_base(kb_home),
            str(self.args.kb_name),
        )
        raw = kb_dir / "raw"
        counts = self._source_counts(
            kb_dir=kb_dir,
            cache_root=self._cache_root(kb_home, self.args.cache_root),
        )
        indexed = self._index_counts(kb_dir)
        minimums = self._minimums(self.args.expected_min)
        store = VisualAssetStore(kb_dir)
        manifest = store.records()
        manifest_counts: dict[str, int] = {}
        bad_assets: list[str] = []
        for asset_id, record in manifest.items():
            if not str(record.get("source_locator") or "").startswith("tm_blocks:"):
                continue
            document_key = str(record.get("source_path") or "")
            manifest_counts[document_key] = manifest_counts.get(document_key, 0) + 1
            loaded = store.read(asset_id)
            if loaded is None or sha256(loaded[1]).hexdigest() != record.get(
                "image_sha256"
            ):
                bad_assets.append(asset_id)
        books = []
        for document_key in sorted(
            set(counts) | set(indexed) | set(manifest_counts) | set(minimums)
        ):
            expected = int(counts.get(document_key, 0))
            sqlite_count = int(indexed.get(document_key, 0))
            manifest_count = int(manifest_counts.get(document_key, 0))
            minimum = minimums.get(document_key)
            books.append(
                {
                    "document_key": document_key,
                    "publishable_blocks": expected,
                    "visual_blocks": sqlite_count,
                    "manifest_assets": manifest_count,
                    **(
                        {"expected_min": minimum}
                        if minimum is not None
                        else {}
                    ),
                    "ok": self._book_ok(
                        expected,
                        sqlite_count,
                        manifest_count,
                        minimum,
                    ),
                }
            )
        return {
            "kb_name": str(self.args.kb_name),
            "books": books,
            "manifest_assets": sum(manifest_counts.values()),
            "bad_assets": bad_assets,
            "expected_min_applied": bool(minimums),
            "ok": all(item["ok"] for item in books) and not bad_assets,
        }

    def run(self) -> int:
        try:
            report = self._audit()
        except Exception as exc:
            print(f"visual asset probe failed: {type(exc).__name__}")
            return 1
        encoded = json.dumps(report, ensure_ascii=False, indent=2) + "\n"
        if self.args.out:
            target = Path(self.args.out)
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(encoded, encoding="utf-8")
        print(encoded, end="")
        return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(FigureAssetProbe().run())
