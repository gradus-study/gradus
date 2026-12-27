"""Re-read blueprint ref chunks from the ``chunks`` table by public id.

A public chunk id is the ``ChunkIdentity`` digest returned as ``sources[].chunk_id``
by the retrieval endpoint. The table has no digest column, so a digest -> rowid map
is built once per index file (keyed by path, size and mtime) and kept in memory.
"""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

from concurrent.futures import Future
from contextvars import copy_context
import json
import logging
import os
from pathlib import Path
import threading
from typing import Any, Sequence

from deeptutor.services.rag.pipelines.library_search.fulltext_index import storage

from .chunk_types import ChunkIdentity

_COLUMNS = (
    "id, file_name, document_key, source_digest, page, page_label, page_index, "
    "section, locator_kind, content, block_ids, reference_text"
)
_INDEX_CACHE_SIZE = 4
logger = logging.getLogger(__name__)


class ChunkRefReader:
    """Resolve public chunk ids to figure-builder source rows (None when unknown).

    The digest map is built once per key (single-flight: concurrent
    callers wait on the same future) and can be prewarmed in a background thread.
    """

    _lock = threading.Lock()
    _indexes: dict[str, tuple[tuple[int, int], dict[str, int]]] = {}
    _building: dict[str, tuple[tuple[int, int], Future]] = {}

    @staticmethod
    def _key(db_path: Path) -> tuple[str, tuple[int, int]]:
        stat = os.stat(db_path)
        return str(Path(db_path).resolve()), (int(stat.st_size), int(stat.st_mtime_ns))

    @classmethod
    def _scan(cls, connection: Any) -> dict[str, int]:
        """One full pass over ``chunks`` (the expensive part; counted by tests)."""
        index: dict[str, int] = {}
        for rowid, document_key, locator_kind, page_index, section, content in connection.execute(
            "SELECT id, document_key, locator_kind, page_index, section, content FROM chunks"
        ):
            digest, _source = ChunkIdentity.of(
                {
                    "document_key": document_key,
                    "locator_kind": locator_kind,
                    "page_index": page_index,
                    "section": section,
                    "content": content,
                }
            )
            index.setdefault(digest, int(rowid))  # duplicate digest: first row kept
        return index

    @classmethod
    def _digest_index(cls, db_path: Path, connection: Any | None = None) -> dict[str, int]:
        key, stamp = cls._key(db_path)
        with cls._lock:
            cached = cls._indexes.get(key)
            if cached is not None and cached[0] == stamp:
                return cached[1]
            building = cls._building.get(key)
            if building is not None and building[0] == stamp:
                future = building[1]
                owner = False
            else:
                future = Future()
                cls._building[key] = (stamp, future)
                owner = True
        if not owner:
            return future.result()
        try:
            if connection is None:
                own = storage.connect_database(db_path, read_only=True)
                try:
                    index = cls._scan(own)
                finally:
                    own.close()
            else:
                index = cls._scan(connection)
        except BaseException as exc:
            with cls._lock:
                if cls._building.get(key, (None, None))[1] is future:
                    cls._building.pop(key, None)
            future.set_exception(exc)
            raise
        with cls._lock:
            if len(cls._indexes) >= _INDEX_CACHE_SIZE and key not in cls._indexes:
                cls._indexes.pop(next(iter(cls._indexes)))
            cls._indexes[key] = (stamp, index)
            if cls._building.get(key, (None, None))[1] is future:
                cls._building.pop(key, None)
        future.set_result(index)
        return index

    @classmethod
    def prewarm(cls, storage_dir: Path) -> bool:
        """Start a background digest build unless one is cached or running; never raises."""
        try:
            db_path = storage.database_path(Path(storage_dir))
            key, stamp = cls._key(db_path)
            with cls._lock:
                cached = cls._indexes.get(key)
                building = cls._building.get(key)
                if (cached is not None and cached[0] == stamp) or (
                    building is not None and building[0] == stamp
                ):
                    return False
        except Exception as exc:  # noqa: BLE001 - prewarm is best effort
            logger.info("chunk ref prewarm skipped: %s", type(exc).__name__)
            return False

        def run() -> None:
            try:
                cls._digest_index(db_path)
            except Exception as exc:  # noqa: BLE001 - logged only
                logger.warning("chunk ref prewarm failed: %s", type(exc).__name__)

        threading.Thread(
            target=copy_context().run, args=(run,), name="chunk-ref-prewarm", daemon=True
        ).start()
        return True

    @staticmethod
    def _source(row: Sequence[Any], public_id: str) -> dict[str, Any]:
        try:
            block_ids = json.loads(row[10])
        except (TypeError, ValueError):
            block_ids = []
        content = str(row[9] or "")
        return {
            "chunk_id": public_id,
            "row_id": int(row[0]),
            "file_name": row[1],
            "title": row[1],
            "document_key": str(row[2] or ""),
            "source_digest": str(row[3] or ""),
            "page": row[4],
            "page_label": row[5],
            "page_index": row[6],
            "section": row[7],
            "locator_kind": row[8],
            "text": content,
            "content": content,
            "block_ids": [str(value) for value in block_ids] if isinstance(block_ids, list) else [],
            "reference_text": str(row[11] or ""),
            "neighbor_of": None,
        }

    @classmethod
    def read(
        cls, storage_dir: Path, public_ids: Sequence[str], *, remember: bool = True
    ) -> list[dict[str, Any] | None]:
        """``remember=False`` leaves the few cached indexes to the large shared libraries."""
        db_path = storage.database_path(Path(storage_dir))
        connection = storage.connect_database(db_path, read_only=True)
        try:
            storage.assert_current_schema(connection)
            index = (
                cls._digest_index(db_path, connection) if remember else cls._scan(connection)
            )
            values: list[dict[str, Any] | None] = []
            for public_id in public_ids:
                rowid = index.get(str(public_id))
                row = (
                    connection.execute(
                        f"SELECT {_COLUMNS} FROM chunks WHERE id=?", (rowid,)
                    ).fetchone()
                    if rowid is not None
                    else None
                )
                values.append(cls._source(row, str(public_id)) if row is not None else None)
            return values
        finally:
            connection.close()


__all__ = ["ChunkRefReader"]
