"""Stable chunk identities and the per-version inferred chunk-type cache."""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
import hashlib
import json
import logging
from pathlib import Path
import sqlite3
import time
from typing import Any

from .config import DEFAULT_TYPE_SCHEME, DEFAULT_TYPE_THRESHOLD
from .intent import ChunkType

logger = logging.getLogger(__name__)

_CACHE_FILENAME = "chunk_types.sqlite3"
TYPE_INFERENCE_VERSION = "single_choice_v1"
TYPE_LABEL_INFERENCE_VERSION = "multi_label_v3"


class ChunkIdentity:
    """Derive the public content identity used by candidates and the cache."""

    @staticmethod
    def of(candidate: Mapping[str, Any]) -> tuple[str, str]:
        text = str(candidate.get("content") or "")
        page_index = candidate.get("page_index")
        if candidate.get("locator_kind") == "section":
            page_index = None
        chunk_id = hashlib.sha256(
            f"{candidate.get('document_key')}|{candidate.get('locator_kind')}|"
            f"{page_index}|{candidate.get('section')}|{text}".encode(
                "utf-8",
                "replace",
            )
        ).hexdigest()[:32]
        return chunk_id, str(candidate.get("source_digest") or "")


class ChunkTypeCache:
    """Persist validated chunk types in a KB-version-local SQLite database."""

    def __init__(
        self,
        storage_dir: Path,
        *,
        judge_model: str,
        inference_version: str | None = None,
        type_scheme: str = DEFAULT_TYPE_SCHEME,
        type_threshold: float = DEFAULT_TYPE_THRESHOLD,
        label_inference_version: str | None = None,
        clock=time.time,
    ) -> None:
        self.storage_dir = Path(storage_dir)
        self.path = self.storage_dir / _CACHE_FILENAME
        self.judge_model = str(judge_model or "")
        self.inference_version = str(
            inference_version or TYPE_INFERENCE_VERSION
        )
        self.type_scheme = str(type_scheme)
        self.type_threshold = float(type_threshold)
        self.label_inference_version = str(
            label_inference_version or TYPE_LABEL_INFERENCE_VERSION
        )
        self.clock = clock
        self.unavailable = False

    def _connection(self) -> sqlite3.Connection:
        self.storage_dir.mkdir(parents=True, exist_ok=True)
        connection = sqlite3.connect(self.path, timeout=2.0)
        connection.execute(
            f"""
            CREATE TABLE IF NOT EXISTS chunk_types (
                chunk_id TEXT NOT NULL,
                source_digest TEXT NOT NULL,
                chunk_type TEXT NOT NULL,
                judge_model TEXT NOT NULL,
                created_at REAL NOT NULL,
                inference_version TEXT NOT NULL DEFAULT '{TYPE_INFERENCE_VERSION}',
                PRIMARY KEY(
                    chunk_id,
                    source_digest,
                    judge_model,
                    inference_version
                )
            )
            """
        )
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS chunk_type_labels (
                chunk_id TEXT NOT NULL,
                source_digest TEXT NOT NULL,
                judge_model TEXT NOT NULL,
                type_scheme TEXT NOT NULL,
                type_threshold TEXT NOT NULL,
                labels_json TEXT NOT NULL,
                created_at REAL NOT NULL,
                inference_version TEXT NOT NULL,
                PRIMARY KEY(
                    chunk_id,
                    source_digest,
                    judge_model,
                    type_scheme,
                    type_threshold,
                    inference_version
                )
            )
            """
        )
        return connection

    @staticmethod
    def _supports_keyed_schema(connection: sqlite3.Connection) -> bool:
        columns = connection.execute("PRAGMA table_info(chunk_types)").fetchall()
        names = {str(row[1]) for row in columns}
        primary_key_columns = sum(int(row[5]) > 0 for row in columns)
        return {
            "judge_model",
            "inference_version",
        }.issubset(names) and primary_key_columns >= 4

    @staticmethod
    def _supports_label_schema(connection: sqlite3.Connection) -> bool:
        columns = connection.execute(
            "PRAGMA table_info(chunk_type_labels)"
        ).fetchall()
        names = {str(row[1]) for row in columns}
        primary_key_columns = sum(int(row[5]) > 0 for row in columns)
        return {
            "chunk_id",
            "source_digest",
            "judge_model",
            "type_scheme",
            "type_threshold",
            "labels_json",
            "inference_version",
        }.issubset(names) and primary_key_columns >= 6

    def _disable(self, exc: BaseException) -> None:
        self.unavailable = True
        logger.warning(
            "chunk type cache unavailable (%s)",
            type(exc).__name__,
        )

    @staticmethod
    def _valid_key(key: object) -> tuple[str, str] | None:
        if (
            not isinstance(key, tuple)
            or len(key) != 2
            or not all(isinstance(value, str) and value for value in key)
        ):
            return None
        return str(key[0]), str(key[1])

    def _threshold_key(self) -> str:
        return repr(float(self.type_threshold))

    @classmethod
    def _valid_labels(cls, values: object) -> list[str]:
        if isinstance(values, (str, bytes)) or not isinstance(values, Sequence):
            return []
        labels: list[str] = []
        for value in values:
            if ChunkType.is_valid(value) and value not in labels:
                labels.append(str(value))
        if ChunkType.OTHER in labels and len(labels) > 1:
            labels = [label for label in labels if label != ChunkType.OTHER]
        return labels

    def get_many(self, keys: Iterable[tuple[str, str]]) -> dict[tuple[str, str], str]:
        """Return valid cached types for the requested identities."""
        if self.unavailable:
            return {}
        normalized = [
            key
            for value in keys
            if (key := self._valid_key(value)) is not None
        ]
        if not normalized:
            return {}
        try:
            connection = self._connection()
            try:
                if not self._supports_keyed_schema(connection):
                    return {}
                found: dict[tuple[str, str], str] = {}
                for chunk_id, source_digest in normalized:
                    row = connection.execute(
                        """
                        SELECT chunk_type
                        FROM chunk_types
                        WHERE chunk_id = ?
                          AND source_digest = ?
                          AND judge_model = ?
                          AND inference_version = ?
                        """,
                        (
                            chunk_id,
                            source_digest,
                            self.judge_model,
                            self.inference_version,
                        ),
                    ).fetchone()
                    if row is not None and ChunkType.is_valid(row[0]):
                        found[(chunk_id, source_digest)] = str(row[0])
                return found
            finally:
                connection.close()
        except (OSError, sqlite3.Error) as exc:
            self._disable(exc)
            return {}

    def put_many(self, entries: Mapping[tuple[str, str], str]) -> None:
        """Insert only valid inferred types; cache failures never escape."""
        if self.unavailable:
            return
        rows = [
            (
                key[0],
                key[1],
                chunk_type,
                self.judge_model,
                float(self.clock()),
                self.inference_version,
            )
            for key, chunk_type in entries.items()
            if self._valid_key(key) is not None and ChunkType.is_valid(chunk_type)
        ]
        if not rows:
            return
        try:
            connection = self._connection()
            try:
                if not self._supports_keyed_schema(connection):
                    return
                connection.executemany(
                    """
                    INSERT OR REPLACE INTO chunk_types (
                        chunk_id,
                        source_digest,
                        chunk_type,
                        judge_model,
                        created_at,
                        inference_version
                    ) VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    rows,
                )
                connection.commit()
            finally:
                connection.close()
        except (OSError, sqlite3.Error) as exc:
            self._disable(exc)

    def get_labels_many(
        self,
        keys: Iterable[tuple[str, str]],
    ) -> dict[tuple[str, str], list[str]]:
        """Return cached confidence-ordered label lists for the current config."""
        if self.unavailable:
            return {}
        normalized = [
            key
            for value in keys
            if (key := self._valid_key(value)) is not None
        ]
        if not normalized:
            return {}
        try:
            connection = self._connection()
            try:
                if not self._supports_label_schema(connection):
                    return {}
                found: dict[tuple[str, str], list[str]] = {}
                for chunk_id, source_digest in normalized:
                    row = connection.execute(
                        """
                        SELECT labels_json
                        FROM chunk_type_labels
                        WHERE chunk_id = ?
                          AND source_digest = ?
                          AND judge_model = ?
                          AND type_scheme = ?
                          AND type_threshold = ?
                          AND inference_version = ?
                        """,
                        (
                            chunk_id,
                            source_digest,
                            self.judge_model,
                            self.type_scheme,
                            self._threshold_key(),
                            self.label_inference_version,
                        ),
                    ).fetchone()
                    if row is None:
                        continue
                    try:
                        labels = self._valid_labels(json.loads(str(row[0])))
                    except (
                        TypeError,
                        ValueError,
                        json.JSONDecodeError,
                        RecursionError,
                    ):
                        continue
                    if labels:
                        found[(chunk_id, source_digest)] = labels
                return found
            finally:
                connection.close()
        except (OSError, sqlite3.Error) as exc:
            self._disable(exc)
            return {}

    def put_labels_many(
        self,
        entries: Mapping[tuple[str, str], Sequence[str]],
    ) -> None:
        """Persist only non-empty, valid, confidence-ordered label lists."""
        if self.unavailable:
            return
        rows = []
        for key, values in entries.items():
            normalized_key = self._valid_key(key)
            labels = self._valid_labels(values)
            if normalized_key is None or not labels:
                continue
            rows.append(
                (
                    normalized_key[0],
                    normalized_key[1],
                    self.judge_model,
                    self.type_scheme,
                    self._threshold_key(),
                    json.dumps(labels, ensure_ascii=False, separators=(",", ":")),
                    float(self.clock()),
                    self.label_inference_version,
                )
            )
        if not rows:
            return
        try:
            connection = self._connection()
            try:
                if not self._supports_label_schema(connection):
                    return
                connection.executemany(
                    """
                    INSERT OR REPLACE INTO chunk_type_labels (
                        chunk_id,
                        source_digest,
                        judge_model,
                        type_scheme,
                        type_threshold,
                        labels_json,
                        created_at,
                        inference_version
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    rows,
                )
                connection.commit()
            finally:
                connection.close()
        except (OSError, sqlite3.Error) as exc:
            self._disable(exc)


class NullChunkTypeCache:
    """No-op cache used when retrieval is not intent-aware."""

    unavailable = False

    def get_many(self, keys: Iterable[tuple[str, str]]) -> dict[tuple[str, str], str]:
        del keys
        return {}

    def put_many(self, entries: Mapping[tuple[str, str], str]) -> None:
        del entries

    def get_labels_many(
        self,
        keys: Iterable[tuple[str, str]],
    ) -> dict[tuple[str, str], list[str]]:
        del keys
        return {}

    def put_labels_many(
        self,
        entries: Mapping[tuple[str, str], Sequence[str]],
    ) -> None:
        del entries


__all__ = [
    "ChunkIdentity",
    "ChunkTypeCache",
    "NullChunkTypeCache",
    "TYPE_LABEL_INFERENCE_VERSION",
    "TYPE_INFERENCE_VERSION",
]
