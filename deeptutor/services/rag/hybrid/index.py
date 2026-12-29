"""Version-bound SQ8 artifacts; publication is a manifest-last atomic operation."""

import asyncio
import fcntl
from functools import lru_cache
import hashlib
import json
import logging
import os
from pathlib import Path
import sqlite3
from typing import Any
import uuid

import numpy as np

from deeptutor.services.file_io import atomic_write_json
from deeptutor.services.rag.pipelines.library_search.fulltext_index import storage

from .client import HybridUnavailable, normalized
from .config import HybridConfig
from .numpy_dense import MANIFEST as NUMPY_MANIFEST
from .numpy_dense import encode_sq8, train_sq8

logger = logging.getLogger(__name__)

# Format-1 (FAISS-era) manifest. It is never read for search any more, but its index and id
# files stay on disk: exported format-2 versions read their ids from it, and the previous
# image tag uses it for rollback.
MANIFEST = "bge_m3.manifest.json"
DIMENSIONS = 1024
_ARRAY_KEYS = ("codes", "ids", "parameters", "centroid", "list_order")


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
    connection = storage.connect_database(storage.database_path(directory))
    try:
        return fingerprint(connection)
    finally:
        connection.close()


@lru_cache(maxsize=8)
def _fingerprint(directory: Path, stamp: tuple[Any, ...]) -> str:
    return _read_fingerprint(directory)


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
    connection = storage.connect_database(database)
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
