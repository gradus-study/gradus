"""Experimental chunk-type index (switch ``DEEPTUTOR_LIBRARY_SEARCH_TYPE_INDEX=1``).

An offline script (``scripts/build_type_index.py``) labels every chunk of a KB
version once with the JEV type questions. At search time, when the switch is on
and the intent names required types, each query's FTS top 100 is reordered by
type fit before the unified pool is selected. A missing or incomplete index
leaves retrieval exactly as with the switch off.
"""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

from collections.abc import Mapping, Sequence
import hashlib
import json
from pathlib import Path
import threading
from typing import Any

from .chunk_types import ChunkIdentity
from .intent import type_fit

SCHEMA = "type_index.v1"
VERSION_PREFIX = "ti1-"
DIRECTORY = "type_index"
FTS_LIMIT = 100
# Synthetic per-row score used to keep the type-fit order in the unified pool.
RANK_SCORE_FIELD = "_type_rank_score"


def select_type_fit_pool(
    rows: Sequence[dict[str, Any]],
    *,
    labels_of: Mapping[str, Sequence[str]],
    required_types: Sequence[str],
    limit: int,
) -> list[dict[str, Any]]:
    """Order rows by type fit (stable on FTS order) and keep the first ``limit``.

    Without required types the input order is returned unchanged.
    """
    cap = max(0, int(limit))
    required = tuple(required_types or ())
    if not required:
        # The in-discipline layer first, then marked back-fill rows.
        return sorted(rows, key=lambda row: 1 if row.get("backfill") else 0)[:cap]

    def chunk_id(row: Mapping[str, Any]) -> str:
        value = row.get("chunk_id")
        if isinstance(value, str) and value:
            return value
        return ChunkIdentity.of(row)[0]

    ranked = sorted(
        enumerate(rows),
        key=lambda item: (
            1 if item[1].get("backfill") else 0,
            -type_fit(list(labels_of.get(chunk_id(item[1])) or []), required),
            item[0],
        ),
    )
    return [row for _position, row in ranked[:cap]]


def identity_lines(rows: Sequence[Mapping[str, Any]]) -> list[str]:
    """Sorted ``document_key|source_digest|chunk_id`` lines of a KB version."""
    lines = []
    for row in rows:
        chunk_id, digest = ChunkIdentity.of(row)
        lines.append(f"{row.get('document_key') or ''}|{digest}|{chunk_id}")
    return sorted(lines)


def index_version(judge_model: str, rows: Sequence[Mapping[str, Any]]) -> str:
    """``ti1-`` + first 16 hex of sha256(judge model, newline, sorted identity lines)."""
    payload = str(judge_model) + "\n" + "\n".join(identity_lines(rows))
    return VERSION_PREFIX + hashlib.sha256(payload.encode("utf-8", "replace")).hexdigest()[:16]


def read_chunk_rows(db_path: Path) -> list[dict[str, Any]]:
    """All chunk rows (identity fields and content) of one fulltext_index database."""
    from deeptutor.services.rag.pipelines.library_search.fulltext_index import storage

    connection = storage.connect_database(Path(db_path), read_only=True)
    try:
        storage.assert_current_schema(connection)
        fetched = connection.execute(
            "SELECT id, document_key, source_digest, locator_kind, page_index, "
            "section, content FROM chunks ORDER BY id"
        ).fetchall()
    finally:
        connection.close()
    return [
        {
            "row_id": int(row[0]),
            "document_key": row[1],
            "source_digest": row[2],
            "locator_kind": row[3],
            "page_index": row[4],
            "section": row[5],
            "content": row[6],
        }
        for row in fetched
    ]


def index_path(storage_dir: Path, version: str, *, partial: bool = False) -> Path:
    suffix = ".partial.json" if partial else ".json"
    return Path(storage_dir) / DIRECTORY / f"{version}{suffix}"


class TypeIndexLoader:
    """Load the complete index matching the current storage version, with caching."""

    _lock = threading.Lock()
    _versions: dict[tuple[str, int, int, str], str] = {}
    _labels: dict[tuple[str, int, int], tuple[str, dict[str, list[str]]]] = {}

    @classmethod
    def _db_stamp(cls, db_path: Path) -> tuple[str, int, int]:
        stat = Path(db_path).stat()
        return str(Path(db_path).resolve()), int(stat.st_mtime_ns), int(stat.st_size)

    @classmethod
    def current_version(cls, storage_dir: Path, judge_model: str) -> str:
        from deeptutor.services.rag.pipelines.library_search.fulltext_index import storage

        db_path = storage.database_path(Path(storage_dir))
        key = (*cls._db_stamp(db_path), str(judge_model))
        with cls._lock:
            cached = cls._versions.get(key)
        if cached is not None:
            return cached
        version = index_version(judge_model, read_chunk_rows(db_path))
        with cls._lock:
            cls._versions[key] = version
        return version

    @classmethod
    def load(
        cls, storage_dir: Path, judge_model: str
    ) -> tuple[str | None, dict[str, list[str]] | None]:
        """Return ``(version, labels)``; labels are ``None`` when missing or incomplete."""
        try:
            version = cls.current_version(storage_dir, judge_model)
        except Exception:  # noqa: BLE001 - a missing index never breaks search
            return None, None
        path = index_path(storage_dir, version)
        try:
            stat = path.stat()
        except OSError:
            return version, None
        stamp = (str(path), int(stat.st_mtime_ns), int(stat.st_size))
        with cls._lock:
            cached = cls._labels.get(stamp)
        if cached is not None:
            return version, cached[1]
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return version, None
        if (
            not isinstance(payload, dict)
            or payload.get("schema") != SCHEMA
            or payload.get("version") != version
            or payload.get("complete") is not True
            or not isinstance(payload.get("labels"), dict)
        ):
            return version, None
        labels = {
            str(key): [str(label) for label in value]
            for key, value in payload["labels"].items()
            if isinstance(value, list)
        }
        with cls._lock:
            cls._labels[stamp] = (version, labels)
        return version, labels


class TypeFitRowFilter:
    """Per-query reorder for ``FtsQueryExecutor.row_filter`` when the index is used."""

    def __init__(
        self,
        labels_of: Mapping[str, Sequence[str]],
        required_types: Sequence[str],
        *,
        limit: int,
    ) -> None:
        self.labels_of = labels_of
        self.required_types = tuple(required_types)
        self.limit = max(1, int(limit))

    def __call__(self, rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
        ordered = select_type_fit_pool(
            rows,
            labels_of=self.labels_of,
            required_types=self.required_types,
            limit=self.limit,
        )
        count = len(ordered)
        picked: list[dict[str, Any]] = []
        for position, row in enumerate(ordered):
            copied = dict(row)
            # Top of the type-fit order scores 1.0, so per-query normalization
            # in the unified pool keeps this order instead of raw BM25.
            copied[RANK_SCORE_FIELD] = float(count - position) / float(count)
            picked.append(copied)
        return picked


__all__ = [
    "DIRECTORY",
    "FTS_LIMIT",
    "RANK_SCORE_FIELD",
    "SCHEMA",
    "TypeFitRowFilter",
    "TypeIndexLoader",
    "VERSION_PREFIX",
    "identity_lines",
    "index_path",
    "index_version",
    "read_chunk_rows",
    "select_type_fit_pool",
]
