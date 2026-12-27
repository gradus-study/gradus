"""Version-bound SQ8 artifacts; publication is a manifest-last atomic operation."""

import asyncio
from collections.abc import Callable
import fcntl
from functools import lru_cache
import hashlib
import json
import logging
import os
from pathlib import Path
import sqlite3
import threading
import time
from typing import Any
import uuid

import numpy as np

from deeptutor.services.file_io import atomic_write_json
from deeptutor.services.rag.pipelines.library_search.fulltext_index import storage

from .client import HybridUnavailable, normalized
from .config import HybridConfig
from .numpy_dense import MANIFEST as NUMPY_MANIFEST
from .numpy_dense import NumpySQ8, encode_sq8, train_sq8

logger = logging.getLogger(__name__)

# Format-1 (FAISS-era) manifest. It is never read for search any more, but its index and id
# files stay on disk: exported format-2 versions read their ids from it, and the previous
# image tag uses it for rollback.
MANIFEST = "bge_m3.manifest.json"
DIMENSIONS = 1024
_ARRAY_KEYS = ("codes", "ids", "parameters", "centroid", "list_order")
#: The fingerprint of the database, kept beside it so that a new process need not read every
#: passage again. It holds only while both database files are exactly as when it was written.
FINGERPRINT_FILE = "bge_m3.fingerprint.json"
#: File times advance in clock ticks, so a file written this shortly before its fingerprint was
#: read could change again without a new time; such a fingerprint is not kept.
SETTLED_NS = 2_000_000_000
#: Loaded indexes kept in this process. Each holds only its open files, not its vectors.
LOADED_INDEXES = 16
_loading = threading.Lock()
_load_locks: dict[Path, threading.Lock] = {}
_legacy_backend_warning_emitted = False


def _array_files(manifest: dict[str, Any]) -> set[str]:
    return {
        name
        for key in _ARRAY_KEYS
        if isinstance(name := manifest.get(key), str) and Path(name).name == name
    }


def _cleanup_previous_generation(
    directory: Path,
    previous: dict[str, Any],
    current: dict[str, Any],
    *,
    protected: set[str] = frozenset(),
) -> None:
    protected = protected | {MANIFEST, NUMPY_MANIFEST}
    for name in _array_files(previous) - _array_files(current) - protected:
        if name.endswith(".faiss"):
            continue
        try:
            (directory / name).unlink(missing_ok=True)
        except OSError as exc:
            # The new manifest is already published; a leftover old file must not turn a
            # successful build or export into a reported failure.
            logger.warning("dense_cleanup_failed file=%s error=%s", name, type(exc).__name__)


def fingerprint(connection: sqlite3.Connection) -> str:
    digest = hashlib.sha256()
    for row in connection.execute(
        "SELECT id, document_key, source_digest, page_index, section, locator_kind, content "
        "FROM chunks ORDER BY id"
    ):
        digest.update(json.dumps(list(row)).encode())
        digest.update(b"\n")
    return digest.hexdigest()


def database_stamp(directory: Path) -> tuple[Any, ...]:
    stamps = []
    for path in (
        storage.database_path(directory),
        Path(str(storage.database_path(directory)) + "-wal"),
    ):
        stat = path.stat() if path.exists() else None
        stamps.append((stat.st_ino, stat.st_size, stat.st_mtime_ns) if stat else None)
    return tuple(stamps)


def _read_fingerprint(directory: Path) -> str:
    connection = storage.connect_database(storage.database_path(directory), read_only=True)
    try:
        return fingerprint(connection)
    finally:
        connection.close()


@lru_cache(maxsize=8)
def _fingerprint(directory: Path, stamp: tuple[Any, ...]) -> str:
    return _read_fingerprint(directory)


def _file_state(directory: Path) -> list[list[int] | None]:
    """Device, inode, size, modification and change time of the database and its log."""
    database = storage.database_path(directory)
    states: list[list[int] | None] = []
    for path in (database, Path(str(database) + "-wal")):
        try:
            stat = path.stat()
        except FileNotFoundError:
            states.append(None)
        else:
            states.append(
                [stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns]
            )
    return states


def _kept_fingerprint(directory: Path) -> str:
    """The database's fingerprint, read from ``FINGERPRINT_FILE`` while the files are unchanged.

    Otherwise it is read from every passage and kept, unless a file changed shortly before or
    while it was read. A damaged or unreadable file counts as none.

    A change is seen by the files' change time, which nobody can set back, and by looking at the
    files again after the kept fingerprint was read. What this cannot see: a file system whose
    times are coarser than ``SETTLED_NS``, and a clock set back by more than that.
    """
    path = directory / FINGERPRINT_FILE
    state = _file_state(directory)
    try:
        kept = json.loads(path.read_bytes())
        if (
            kept["files"] == state
            and isinstance(kept["fingerprint"], str)
            # A write between the first look and the read of the file must not pass.
            and _file_state(directory) == state
        ):
            return kept["fingerprint"]
    except FileNotFoundError:
        pass
    except (OSError, ValueError, TypeError, KeyError):
        logger.warning("dense_fingerprint_file_unreadable")
    started = time.time_ns()
    value = _read_fingerprint(directory)
    settled = all(item is None or max(item[3], item[4]) < started - SETTLED_NS for item in state)
    if settled and _file_state(directory) == state:
        try:
            atomic_write_json(path, {"files": state, "fingerprint": value})
        except OSError as exc:
            logger.warning("dense_fingerprint_unsaved error=%s", type(exc).__name__)
    return value


def _scope_sql(row_scope: Any) -> tuple[list[str], list[Any]]:
    """Translate row-level rules for stored chunks (which are never windows) to SQL."""
    if row_scope is None:
        return [], []
    clauses = []
    params: list[Any] = []
    if row_scope.exclude_documents:
        clauses.append("document_key NOT IN (SELECT value FROM json_each(?))")
        params.append(json.dumps(sorted(row_scope.exclude_documents)))
    excluded_ranges = [
        [document_key, start, end]
        for document_key, ranges in sorted(row_scope.exclude_pages.items())
        for start, end in ranges
    ]
    if excluded_ranges:
        clauses.append(
            "NOT EXISTS (SELECT 1 FROM json_each(?) AS excluded_page "
            "WHERE json_extract(excluded_page.value, '$[0]') = document_key "
            "AND (page_index IS NULL OR page_index BETWEEN "
            "json_extract(excluded_page.value, '$[1]') "
            "AND json_extract(excluded_page.value, '$[2]')))"
        )
        params.append(json.dumps(excluded_ranges, separators=(",", ":")))
    if row_scope.documents is not None:
        clauses.append("document_key IN (SELECT value FROM json_each(?))")
        params.append(json.dumps(sorted(row_scope.documents)))
    if row_scope.page_bounds is not None:
        bounds = row_scope.page_bounds
        clauses.append("document_key = ? AND page_index IS NOT NULL")
        params.append(bounds.document_key)
        if bounds.start is not None:
            clauses.append("page_index >= ?")
            params.append(bounds.start)
        if bounds.end is not None:
            clauses.append("page_index <= ?")
            params.append(bounds.end)
    return clauses, params


def hydrate(
    directory: Path,
    ids: list[int],
    *,
    document_keys: list[str] | None = None,
    excluded_ids: set[int] | None = None,
    row_scope: Any = None,
) -> list[dict[str, Any]]:
    if not ids:
        return []
    connection = storage.connect_database(storage.database_path(directory), read_only=True)
    try:
        by_id = {}
        scope_clauses, scope_params = _scope_sql(row_scope)
        query_clauses = ["id IN (SELECT value FROM json_each(?))"]
        query_params: list[Any] = [json.dumps(ids)]
        if excluded_ids:
            query_clauses.append("id NOT IN (SELECT value FROM json_each(?))")
            query_params.append(json.dumps(sorted(excluded_ids)))
        if document_keys is not None:
            query_clauses.append("document_key IN (SELECT value FROM json_each(?))")
            query_params.append(json.dumps(document_keys))
        query_clauses.extend(scope_clauses)
        query_params.extend(scope_params)
        rows = connection.execute(
            "SELECT id, file_name, document_key, source_digest, page, page_label, page_index, "
            "section, locator_kind, content, block_ids, page_source, alignment_score, "
            "alignment_method, reference_text FROM chunks WHERE " + " AND ".join(query_clauses),
            query_params,
        )
        by_id.update({int(row[0]): storage.AdjacentChunkReader._row(row, 0, "") for row in rows})
        return [by_id[chunk_id] for chunk_id in ids if chunk_id in by_id]
    finally:
        connection.close()


class DenseIndex:
    def __init__(self, index: Any, ids: np.ndarray, directory: Path) -> None:
        self.index = index
        self.ids = ids
        self.directory = directory

    def search(
        self,
        query: np.ndarray,
        *,
        keep: Callable[[dict[str, Any]], bool],
        top_k: int = 100,
        document_keys: list[str] | None = None,
        row_scope: Any = None,
    ) -> list[dict[str, Any]]:
        """Expand candidate depth until hard filters leave top_k eligible rows."""
        query = normalized(query, DIMENSIONS)
        if isinstance(self.index, NumpySQ8):
            seen: set[int] = set()
            accepted: dict[int, dict[str, Any]] = {}
            results = []
            for positions in self.index.candidates(query, max(100, top_k)):
                ids = [int(self.ids[position]) for position in positions]
                rows = hydrate(
                    self.directory,
                    ids,
                    document_keys=document_keys,
                    excluded_ids=seen,
                    row_scope=row_scope,
                )
                seen.update(ids)
                accepted.update({int(row["chunk_id"]): row for row in rows if keep(row)})
                results = [accepted[chunk_id] for chunk_id in ids if chunk_id in accepted]
                if len(results) >= top_k:
                    return results[:top_k]
            return results
        count = min(self.index.ntotal, max(100, top_k))
        seen: set[int] = set()
        accepted: dict[int, dict[str, Any]] = {}
        while count:
            _, positions = self.index.search(query, count)
            ids = [int(self.ids[position]) for position in positions[0] if position >= 0]
            previously_seen = seen.copy()
            new_ids = [chunk_id for chunk_id in ids if chunk_id not in seen]
            seen.update(new_ids)
            rows = hydrate(
                self.directory,
                ids,
                document_keys=document_keys,
                excluded_ids=previously_seen,
                row_scope=row_scope,
            )
            accepted.update({int(row["chunk_id"]): row for row in rows if keep(row)})
            results = [accepted[chunk_id] for chunk_id in ids if chunk_id in accepted]
            if len(results) >= top_k or count == self.index.ntotal:
                return results[:top_k]
            count = min(self.index.ntotal, count * 2)
        return []


@lru_cache(maxsize=LOADED_INDEXES)
def _load_numpy(
    directory: Path,
    manifest_bytes: bytes,
    stamp: tuple[Any, ...],
    model: str,
    source_manifest_bytes: bytes = b"",
) -> DenseIndex:
    """``stamp`` only keys this cache: a changed database is loaded and checked again."""
    manifest = json.loads(manifest_bytes)
    if manifest.get("source") == "native":
        # Native generations own their arrays and do not depend on rollback files.
        if "source_index" in manifest or "source_ids" in manifest:
            raise HybridUnavailable("dense_index_invalid")
    else:
        # An exported generation reads its ids from the retained format-1 id map.
        if not source_manifest_bytes:
            raise HybridUnavailable("dense_index_missing")
        source = json.loads(source_manifest_bytes)
        if (
            manifest.get("source_index") != source["index"]
            or manifest.get("source_ids") != source["ids"]
        ):
            raise HybridUnavailable("dense_index_stale")
    if (
        manifest.get("format") != 2
        or manifest.get("model") != model
        or manifest.get("dimensions") != DIMENSIONS
        or manifest.get("version") != directory.name
        or manifest.get("fingerprint") != _kept_fingerprint(directory)
    ):
        raise HybridUnavailable("dense_index_stale")
    if type(manifest.get("by_residual")) is not bool or manifest.get("quantizer") != "QT_8bit":
        raise HybridUnavailable("dense_index_invalid")
    names = [manifest["codes"], manifest["ids"], manifest["parameters"], manifest["list_order"]]
    if manifest["by_residual"]:
        names.append(manifest["centroid"])
    if any(not isinstance(name, str) or Path(name).name != name for name in names):
        raise HybridUnavailable("dense_index_invalid")
    try:
        arrays = [np.load(directory / name, mmap_mode="r", allow_pickle=False) for name in names]
    except FileNotFoundError:
        raise HybridUnavailable("dense_index_missing") from None
    codes, ids, parameters, list_order = arrays[:4]
    centroid = arrays[4] if manifest["by_residual"] else None
    if (
        type(manifest["count"]) is not int
        or manifest["count"] < 0
        or codes.shape != (manifest["count"], DIMENSIONS)
        or codes.dtype != np.dtype("uint8")
        or ids.shape != (manifest["count"],)
        or ids.dtype != np.dtype("int64")
        or np.any(ids[1:] <= ids[:-1])
        or parameters.shape != (2, DIMENSIONS)
        or parameters.dtype != np.dtype("float32")
        or not np.isfinite(parameters).all()
        or np.any(parameters[1] < 0)
        or list_order.shape != (manifest["count"],)
        or list_order.dtype != np.dtype("int64")
        or not np.array_equal(np.sort(list_order), np.arange(manifest["count"]))
        or (
            centroid is not None
            and (
                centroid.shape != (DIMENSIONS,)
                or centroid.dtype != np.dtype("float32")
                or not np.isfinite(centroid).all()
            )
        )
    ):
        raise HybridUnavailable("dense_index_invalid")
    return DenseIndex(NumpySQ8(codes, parameters, centroid, list_order), ids, directory)


def _load_lock(directory: Path) -> threading.Lock:
    """One load of an index at a time, so a search and the preload never both read it."""
    with _loading:
        return _load_locks.setdefault(directory, threading.Lock())


def load_index(directory: Path) -> DenseIndex:
    global _legacy_backend_warning_emitted
    directory = directory.resolve()
    backend = os.environ.get("HYBRID_DENSE_BACKEND", "numpy")
    if backend == "faiss":
        if not _legacy_backend_warning_emitted:
            logger.warning(
                "HYBRID_DENSE_BACKEND=faiss is retired; using the NumPy format-2 backend"
            )
            _legacy_backend_warning_emitted = True
        backend = "numpy"
    if backend != "numpy":
        raise HybridUnavailable("dense_index_invalid")
    manifest_path = directory / NUMPY_MANIFEST
    if not manifest_path.is_file():
        logger.warning(
            "dense_index_missing format-2 export path=%s; using FTS-only retrieval",
            manifest_path,
        )
        raise HybridUnavailable("dense_index_missing")
    try:
        try:
            manifest_bytes = manifest_path.read_bytes()
            source_manifest_bytes = b""
            if json.loads(manifest_bytes).get("source") != "native":
                source_manifest_bytes = (directory / MANIFEST).read_bytes()
        except FileNotFoundError:
            raise HybridUnavailable("dense_index_missing") from None
        with _load_lock(directory):
            # Taken after the wait: whoever waited finds the index the other loaded.
            stamp = database_stamp(directory)
            model = HybridConfig.from_env().embed_model
            return _load_numpy(directory, manifest_bytes, stamp, model, source_manifest_bytes)
    except HybridUnavailable:
        raise
    except FileNotFoundError:
        raise HybridUnavailable("dense_index_invalid") from None
    except (OSError, ValueError, KeyError, TypeError, RuntimeError, AttributeError):
        raise HybridUnavailable("dense_index_invalid") from None


async def build_index(
    directory: Path,
    client: Any,
    *,
    batch_size: int = 64,
    embed_url: str,
    key_env: str,
    embed_model: str | None = None,
    restart: bool = False,
) -> dict[str, Any]:
    """One writer per version; durable batch offsets never advance before fsync."""
    if batch_size <= 0:
        raise ValueError("batch_size must be positive")
    directory = directory.resolve()
    meta = json.loads((directory / "meta.json").read_text())
    if meta.get("state") != "published":
        raise HybridUnavailable("kb_version_not_published")
    # This derived-artifact lock never locks or writes the published SQLite database.
    with (directory / "bge_m3.build.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise HybridUnavailable("dense_build_busy") from None
        return await _build(
            directory,
            client,
            batch_size,
            embed_url,
            key_env,
            embed_model or HybridConfig.from_env().embed_model,
            restart,
        )


async def _build(
    directory: Path,
    client: Any,
    batch_size: int,
    embed_url: str,
    key_env: str,
    embed_model: str,
    restart: bool,
) -> dict[str, Any]:
    database = storage.database_path(directory)
    connection = storage.connect_database(database, read_only=True)
    try:
        connection.execute("BEGIN")
        storage.assert_current_schema(connection)
        identity = {
            # Keep checkpoint identity compatible with interrupted format-1 builds;
            # the published artifact format is assigned separately below.
            "format": 1,
            "model": embed_model,
            "dimensions": DIMENSIONS,
            "version": directory.name,
            "fingerprint": fingerprint(connection),
            "count": connection.execute("SELECT count(*) FROM chunks").fetchone()[0],
        }
        if not identity["count"]:
            raise HybridUnavailable("dense_empty_corpus")
        state_path = directory / "bge_m3.build.json"
        vector_path = directory / "bge_m3.build.f32"
        if restart:
            # Preserve an interrupted checkpoint for recovery; never touch source/index data.
            generation = uuid.uuid4().hex
            for path in (state_path, vector_path):
                if path.exists():
                    path.rename(path.with_name(path.name + "." + generation + ".bak"))
        state = json.loads(state_path.read_text()) if state_path.exists() else None
        if state is not None and any(state.get(key) != value for key, value in identity.items()):
            raise HybridUnavailable("dense_build_stale")
        offset = state["offset"] if state else 0
        if type(offset) is not int or offset < 0 or offset > identity["count"]:
            raise HybridUnavailable("dense_build_invalid")
        previous_path = directory / NUMPY_MANIFEST
        try:
            previous = json.loads(previous_path.read_bytes()) if previous_path.exists() else {}
        except (OSError, ValueError):
            # A damaged previous manifest must not block a fresh build; without it
            # we cannot tell which old files are safe to remove.
            previous = {}
        if not isinstance(previous, dict):
            previous = {}
        format1_protected: set[str] = set()
        try:
            source = json.loads((directory / MANIFEST).read_bytes())
        except (OSError, ValueError):
            source = {}
        if isinstance(source, dict):
            format1_protected.update(
                name
                for key in ("index", "ids")
                if isinstance(name := source.get(key), str) and Path(name).name == name
            )
        shape = (identity["count"], DIMENSIONS)
        vectors = np.memmap(vector_path, dtype="float32", mode="r+" if state else "w+", shape=shape)
        if state is None:
            atomic_write_json(state_path, {**identity, "offset": 0})
        ids = np.array(
            [row[0] for row in connection.execute("SELECT id FROM chunks ORDER BY id")],
            dtype="int64",
        )
        while offset < len(ids):
            rows = connection.execute(
                "SELECT content FROM chunks WHERE id>=? ORDER BY id LIMIT ?",
                (int(ids[offset]), batch_size),
            ).fetchall()
            embeddings = await client.embed(
                [row[0] for row in rows], url=embed_url, key_env=key_env, model=embed_model
            )
            embeddings = normalized(embeddings, DIMENSIONS)
            if len(embeddings) != len(rows):
                raise HybridUnavailable("embedding_invalid")
            vectors[offset : offset + len(rows)] = embeddings
            vectors.flush()
            with vector_path.open("rb") as handle:
                os.fsync(handle.fileno())
            offset += len(rows)
            atomic_write_json(state_path, {**identity, "offset": offset})
        sample = np.ascontiguousarray(vectors[:: max(1, len(vectors) // 100_000)])
        centroid, parameters = await asyncio.to_thread(train_sq8, sample)
        generation = uuid.uuid4().hex
        manifest = {
            **identity,
            "format": 2,
            "source": "native",
            "quantizer": "QT_8bit",
            "by_residual": True,
            "codes": f"bge_m3.{generation}.codes.npy",
            "ids": f"bge_m3.{generation}.ids.npy",
            "parameters": f"bge_m3.{generation}.sq8.npy",
            "centroid": f"bge_m3.{generation}.centroid.npy",
            "list_order": f"bge_m3.{generation}.list_order.npy",
        }
        files = _array_files(manifest)
        published = False
        try:
            codes = np.lib.format.open_memmap(
                directory / manifest["codes"], mode="w+", dtype=np.uint8, shape=shape
            )
            for start in range(0, len(vectors), 8192):
                codes[start : start + 8192] = await asyncio.to_thread(
                    encode_sq8, vectors[start : start + 8192], centroid, parameters
                )
            codes.flush()
            del codes
            np.save(directory / manifest["ids"], ids, allow_pickle=False)
            np.save(directory / manifest["parameters"], parameters, allow_pickle=False)
            np.save(directory / manifest["centroid"], centroid, allow_pickle=False)
            np.save(
                directory / manifest["list_order"],
                np.arange(len(ids), dtype=np.int64),
                allow_pickle=False,
            )
            for name in files:
                with (directory / name).open("rb") as handle:
                    os.fsync(handle.fileno())
            # A separate connection catches in-place writes committed during embedding.
            if _fingerprint(directory, database_stamp(directory)) != identity["fingerprint"]:
                raise HybridUnavailable("dense_build_stale")
            atomic_write_json(directory / NUMPY_MANIFEST, manifest)
            published = True
            _cleanup_previous_generation(
                directory,
                previous,
                manifest,
                protected=format1_protected,
            )
            descriptor = os.open(directory, os.O_RDONLY | os.O_DIRECTORY)
            try:
                os.fsync(descriptor)
            finally:
                os.close(descriptor)
            return manifest
        finally:
            if not published:
                for name in files:
                    (directory / name).unlink(missing_ok=True)
    finally:
        connection.close()
