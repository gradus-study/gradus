#!/usr/bin/env python3
"""Compare the inferred book catalog with the PDF's embedded outline.

The document catalog prefers a plausible PDF outline. This probe measures the
heuristic inference path on its own -- exactly as if no outline existed -- by
calling ``TreeCatalogBuilder._pdf_sections`` directly. It reports chapter
(outline level 1) and section (outline level 2) title recall and precision,
plus page agreement, against the embedded outline. Deeper outline rows are
counted but excluded from the two-level comparison.

The script only prints counts and percentages. Document keys and file names
are written to the JSON report because they identify which book regressed; no
heading, title or page text is ever printed or stored.

Example:

    python scripts/catalog_outline_eval.py \
        --kb-raw /path/to/data/knowledge_bases/<name>/raw \
        --out-dir /tmp/outline-eval
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass
import json
import os
from pathlib import Path
import re
import sqlite3
import sys
import time
from typing import Any
import unicodedata

from deeptutor.services.rag.index_probe import latest_published_fulltext_index_version
from deeptutor.services.rag.pipelines.library_search import tree_fallback
from deeptutor.services.rag.pipelines.library_search.tree_fallback import TreeCatalogBuilder
from deeptutor.utils import pdf_backend


@dataclass(frozen=True, slots=True)
class OutlineEntry:
    """One embedded-outline row with its original depth."""

    level: int
    title: str
    page: int


@dataclass(frozen=True, slots=True)
class DocumentRecord:
    """Index identity of one PDF, enough to run the inference path."""

    document_key: str
    source_digest: str
    file_name: str
    min_page: int
    max_page: int
    engine: str | None
    parser_signature: str | None


class TitleNormalizer:
    """Case/space folding and printed-number stripping for title comparison."""

    _LEADING_NUMBER = re.compile(
        r"^(?:"
        r"(?:chapter|chap\.?|section|part|appendix|unit)\s+[\dIVXLCDM]+"
        r"|\d+(?:\.\d+)*"
        r"|[IVXLCDM]+\."
        r"|[一二三四五六七八九十百零〇两]+[、.)）]"
        r"|[（(][一二三四五六七八九十百零〇两\d]+[)）]"
        r")[\s.:：、\-–—]*",
        re.IGNORECASE,
    )
    _TRAILING_FOLIO = re.compile(r"\s+\d{1,4}$")

    @classmethod
    def key(cls, title: str) -> str:
        text = unicodedata.normalize("NFKC", str(title or ""))
        text = TreeCatalogBuilder._title_without_chapter_number(text)
        text = cls._LEADING_NUMBER.sub("", text, count=1)
        text = cls._TRAILING_FOLIO.sub("", text)
        text = " ".join(text.casefold().split())
        return cls._LEADING_NUMBER.sub("", text, count=1).strip()


class OutlineReader:
    """Plausibility check and level mapping for embedded outline rows."""

    MIN_ENTRIES = 3
    MAX_INVERSION_RATIO = 0.10

    @staticmethod
    def _load(path: Path) -> tuple[int, list[tuple[int, str, int]]] | None:
        try:
            return pdf_backend.page_count(path), pdf_backend.outline(path)
        except Exception:  # noqa: BLE001 - an unreadable PDF is not a measurement
            return None

    @classmethod
    def read(cls, path: Path) -> tuple[int, list[OutlineEntry], bool]:
        loaded = cls._load(path)
        if loaded is None:
            return 0, [], False
        page_count, raw = loaded
        entries: list[OutlineEntry] = []
        for row in raw:
            if not isinstance(row, (list, tuple)) or len(row) < 3:
                continue
            try:
                level = int(row[0])
                page = int(row[2])
            except (TypeError, ValueError):
                continue
            title = str(row[1] or "").strip()
            if not title or level < 1:
                continue
            entries.append(OutlineEntry(level, title, page))
        return page_count, entries, cls.plausible(entries, page_count)

    @classmethod
    def plausible(cls, entries: list[OutlineEntry], page_count: int) -> bool:
        if page_count <= 0 or len(entries) < cls.MIN_ENTRIES:
            return False
        if any(entry.page < 1 or entry.page > page_count for entry in entries):
            return False
        inversions = sum(
            1
            for previous, current in zip(entries, entries[1:])
            if previous.page > current.page
        )
        if inversions > max(1, int(len(entries) * cls.MAX_INVERSION_RATIO)):
            return False
        # A lone title entry with two children is not a catalog; the outline
        # must name at least two distinct rows.
        return len({TitleNormalizer.key(entry.title) for entry in entries}) >= 2


class LevelScore:
    """Title-recall/precision counts plus page agreement for one level."""

    def __init__(self) -> None:
        self.expected = 0
        self.actual = 0
        self.matched = 0
        self.page_agreed = 0

    @classmethod
    def compare(
        cls,
        expected: list[tuple[str, int]],
        actual: list[tuple[str, int]],
    ) -> "LevelScore":
        score = cls()
        score.expected = len(expected)
        score.actual = len(actual)
        unused = list(range(len(actual)))
        for title_key, page in expected:
            chosen: int | None = None
            fallback: int | None = None
            for position in unused:
                if actual[position][0] != title_key:
                    continue
                if fallback is None:
                    fallback = position
                if abs(actual[position][1] - page) <= 1:
                    chosen = position
                    break
            if chosen is None:
                chosen = fallback
            if chosen is None:
                continue
            unused.remove(chosen)
            score.matched += 1
            if abs(actual[chosen][1] - page) <= 1:
                score.page_agreed += 1
        return score

    def recall(self) -> float:
        return self.matched / self.expected if self.expected else 0.0

    def precision(self) -> float:
        return self.matched / self.actual if self.actual else 0.0

    def page_rate(self) -> float:
        return self.page_agreed / self.matched if self.matched else 0.0

    def payload(self) -> dict[str, Any]:
        return {
            "expected": self.expected,
            "actual": self.actual,
            "matched": self.matched,
            "page_agreed": self.page_agreed,
            "recall": round(self.recall(), 4),
            "precision": round(self.precision(), 4),
            "page_rate": round(self.page_rate(), 4),
        }


class DocumentScore:
    """One document's outline-vs-inference comparison."""

    def __init__(self, document_key: str, page_count: int) -> None:
        self.document_key = document_key
        self.page_count = page_count
        self.deep_entries = 0
        self.levels: dict[int, LevelScore] = {1: LevelScore(), 2: LevelScore()}

    def payload(self) -> dict[str, Any]:
        return {
            "document_key": self.document_key,
            "page_count": self.page_count,
            # Outline rows below level 2: the catalog has no third level, so
            # they stay out of the two-level comparison.
            "outline_deep_entries": self.deep_entries,
            "levels": {
                str(level): score.payload() for level, score in self.levels.items()
            },
        }


class CatalogOutlineEval:
    """Run the inference path on every PDF with a plausible outline."""

    def __init__(self, kb_raw: Path, out_dir: Path, label: str) -> None:
        self.kb_raw = Path(kb_raw)
        self.kb_dir = self.kb_raw.parent
        self.out_dir = Path(out_dir)
        self.label = label
        # ``TreeCatalogBuilder._paths`` puts the shared parse cache beside the
        # knowledge-bases root, not inside one book library.
        self.cache_root = self.kb_dir.parent.parent / "parse_cache"
        self.documents = self._index_documents()
        self._parse_records = self._parse_signatures()

    def _index_documents(self) -> dict[str, DocumentRecord]:
        version = latest_published_fulltext_index_version(self.kb_dir)
        storage_dir = Path(str((version or {}).get("storage_path") or ""))
        database = storage_dir / "fulltext_index.sqlite3"
        if not database.is_file():
            return {}
        try:
            connection = sqlite3.connect(f"file:{database}?mode=ro", uri=True)
            try:
                rows = connection.execute(
                    """
                    SELECT document_key, source_digest, file_name,
                           MIN(page_index), MAX(page_index)
                    FROM chunks
                    GROUP BY document_key, source_digest, file_name
                    ORDER BY document_key
                    """
                ).fetchall()
            finally:
                connection.close()
        except sqlite3.Error:
            return {}
        records: dict[str, DocumentRecord] = {}
        for row in rows:
            if type(row[3]) is not int or type(row[4]) is not int:
                continue
            records[str(row[0])] = DocumentRecord(
                document_key=str(row[0]),
                source_digest=str(row[1]),
                file_name=str(row[2]),
                min_page=int(row[3]),
                max_page=int(row[4]),
                engine=None,
                parser_signature=None,
            )
        return records

    def _parse_signatures(self) -> dict[str, dict[str, Any]]:
        version = latest_published_fulltext_index_version(self.kb_dir)
        storage_dir = Path(str((version or {}).get("storage_path") or ""))
        try:
            payload = json.loads(
                (storage_dir / "parse_signatures.json").read_text(encoding="utf-8")
            )
        except (OSError, ValueError):
            return {}
        documents = payload.get("documents") if isinstance(payload, dict) else None
        return documents if isinstance(documents, dict) else {}

    def _pdf_files(self) -> list[tuple[str, Path]]:
        found: list[tuple[str, Path]] = []
        for root, directories, files in os.walk(self.kb_raw, followlinks=False):
            directories[:] = [
                name
                for name in sorted(directories)
                if not Path(root, name).is_symlink()
            ]
            for name in sorted(files):
                path = Path(root, name)
                if path.is_symlink() or path.suffix.casefold() != ".pdf":
                    continue
                found.append((path.relative_to(self.kb_raw).as_posix(), path))
        return found

    def _record(self, document_key: str, page_count: int) -> DocumentRecord:
        record = self.documents.get(document_key)
        parse = self._parse_records.get(document_key) or {}
        if record is None:
            return DocumentRecord(
                document_key=document_key,
                source_digest=str(parse.get("source_digest") or ""),
                file_name=Path(document_key).name,
                min_page=0,
                max_page=max(0, page_count - 1),
                engine=str(parse.get("engine") or "") or None,
                parser_signature=str(parse.get("parser_signature") or "") or None,
            )
        if parse.get("source_digest") == record.source_digest:
            record = DocumentRecord(
                document_key=record.document_key,
                source_digest=record.source_digest,
                file_name=record.file_name,
                min_page=record.min_page,
                max_page=record.max_page,
                engine=str(parse.get("engine") or "") or None,
                parser_signature=str(parse.get("parser_signature") or "") or None,
            )
        return record

    def _inference(self, record: DocumentRecord) -> list[dict[str, Any]]:
        document = {
            "document_key": record.document_key,
            "source_digest": record.source_digest,
            "file_name": record.file_name,
            "min_page": record.min_page,
            "max_page": record.max_page,
            "engine": record.engine,
            "parser_signature": record.parser_signature,
        }
        try:
            return TreeCatalogBuilder._pdf_sections(
                document,
                self.cache_root,
                limit=None,
            )
        except (OSError, ValueError, TypeError, KeyError):
            return []
        finally:
            TreeCatalogBuilder._heading_cache.clear()

    @staticmethod
    def _level_rows(
        entries: list[dict[str, Any]],
        level: int,
        *,
        outline: bool,
    ) -> list[tuple[str, int]]:
        rows: list[tuple[str, int]] = []
        for entry in entries:
            if int(entry.get("level") or 2) != level:
                continue
            title = str(entry.get("title") or "")
            page = int(entry["page"]) - 1 if outline else int(entry["start_page"])
            rows.append((TitleNormalizer.key(title), page))
        return rows

    def _score_document(
        self,
        document_key: str,
        page_count: int,
        outline: list[OutlineEntry],
    ) -> DocumentScore:
        record = self._record(document_key, page_count)
        inferred = self._inference(record)
        score = DocumentScore(document_key, page_count)
        score.deep_entries = sum(1 for entry in outline if entry.level >= 3)
        outline_rows = [
            {"level": entry.level, "title": entry.title, "page": entry.page}
            for entry in outline
        ]
        for level in (1, 2):
            score.levels[level] = LevelScore.compare(
                self._level_rows(outline_rows, level, outline=True),
                self._level_rows(inferred, level, outline=False),
            )
        return score

    @staticmethod
    def _aggregate(scores: list[DocumentScore]) -> dict[str, Any]:
        aggregate: dict[str, Any] = {}
        for level in (1, 2):
            combined = LevelScore()
            for score in scores:
                part = score.levels[level]
                combined.expected += part.expected
                combined.actual += part.actual
                combined.matched += part.matched
                combined.page_agreed += part.page_agreed
            aggregate[str(level)] = combined.payload()
        return aggregate

    @staticmethod
    def _percent(value: float) -> str:
        return f"{value * 100:5.1f}%"

    def run(self) -> int:
        started = time.monotonic()
        scores: list[DocumentScore] = []
        scanned = 0
        for document_key, path in self._pdf_files():
            page_count, outline, plausible = OutlineReader.read(path)
            scanned += 1
            if not plausible:
                continue
            scores.append(self._score_document(document_key, page_count, outline))
        aggregate = self._aggregate(scores)
        payload = {
            "label": self.label,
            "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
            "kb_raw": str(self.kb_raw),
            "rule_version": tree_fallback._CATALOG_RULE_VERSION,
            "pdfs_scanned": scanned,
            "documents_with_plausible_outline": len(scores),
            "seconds": round(time.monotonic() - started, 2),
            "aggregate": aggregate,
            "documents": [score.payload() for score in scores],
        }
        self.out_dir.mkdir(parents=True, exist_ok=True)
        output = self.out_dir / f"catalog_outline_{self.label}.json"
        output.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        self._print(payload)
        print(f"report: {output}")
        return 0

    def _print(self, payload: dict[str, Any]) -> None:
        print(
            f"{payload['label']}: {payload['documents_with_plausible_outline']}"
            f"/{payload['pdfs_scanned']} PDFs with a plausible outline"
            f" ({payload['seconds']}s)"
        )
        for level, name in ((1, "chapter"), (2, "section")):
            row = payload["aggregate"][str(level)]
            print(
                f"{name:8s} recall {self._percent(row['recall'])}"
                f"  precision {self._percent(row['precision'])}"
                f"  page±1 {self._percent(row['page_rate'])}"
                f"  (matched {row['matched']}/{row['expected']},"
                f" emitted {row['actual']})"
            )
        print("document key\tch_r\tch_p\tsec_r\tsec_p\tsec_page")
        for document in payload["documents"]:
            levels = document["levels"]
            print(
                f"{document['document_key']}\t"
                f"{self._percent(levels['1']['recall'])}\t"
                f"{self._percent(levels['1']['precision'])}\t"
                f"{self._percent(levels['2']['recall'])}\t"
                f"{self._percent(levels['2']['precision'])}\t"
                f"{self._percent(levels['2']['page_rate'])}"
            )


class CatalogOutlineEvalCli:
    """Command-line front end with no module-level entry function."""

    @staticmethod
    def _repo_root() -> Path:
        return Path(__file__).resolve().parents[1]

    @staticmethod
    def _parser() -> argparse.ArgumentParser:
        parser = argparse.ArgumentParser(description=__doc__)
        parser.add_argument("--kb-raw", required=True, type=Path)
        parser.add_argument("--out-dir", required=True, type=Path)
        parser.add_argument("--label", default="run")
        return parser

    def main(self, argv: list[str] | None = None) -> int:
        args = self._parser().parse_args(argv)
        if not args.kb_raw.is_dir():
            print(f"catalog outline eval: not a directory: {args.kb_raw}", file=sys.stderr)
            return 2
        if args.out_dir.resolve().is_relative_to(CatalogOutlineEvalCli._repo_root()):
            print(
                "catalog outline eval: --out-dir must stay outside the repo",
                file=sys.stderr,
            )
            return 2
        try:
            return CatalogOutlineEval(args.kb_raw, args.out_dir, args.label).run()
        except (OSError, ValueError) as exc:
            print(f"catalog outline eval: {exc}", file=sys.stderr)
            return 1


if __name__ == "__main__":
    try:
        raise SystemExit(CatalogOutlineEvalCli().main())
    finally:
        pdf_backend.shutdown()
