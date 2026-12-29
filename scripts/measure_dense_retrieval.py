#!/usr/bin/env python3
"""Measure dense and hybrid retrieval; run inside the app container.

    docker exec -w /app <app container> python scripts/measure_dense_retrieval.py \
        embed --kb <name> --out /tmp/dense-vectors
    docker exec -w /app <app container> python scripts/measure_dense_retrieval.py \
        measure --kb <name> --questions /tmp/kb-vs-tree/questions.json \
        --baseline /tmp/kb-vs-tree/results.json --vectors /tmp/dense-vectors --out /tmp/dense

DEEPTUTOR_KB_EMBED_URL (legacy alias INFINITY_URL) accepts an OpenAI-compatible
root, /v1 root, or full /embeddings URL. DEEPTUTOR_KB_RERANK_URL is a full endpoint.
Models and key env names use DEEPTUTOR_KB_* settings; URLs have no provider defaults.
JEV uses the production LibrarySearchConfig environment and unchanged scoring prompts.
All outputs must be outside the checkout. No source text or questions are exported.
Embedding resumes from the last durable batch, in ascending SQLite chunk-id order.
Use one process per output directory. No index, parse cache, or catalog is built.
"""

from __future__ import annotations

import argparse
import asyncio
from collections.abc import Mapping, Sequence
from contextlib import contextmanager
import hashlib
import json
import logging
import math
import os
from pathlib import Path
import sys
import time
from typing import Any
from urllib.parse import urlsplit

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

EMBED_MODEL = "BAAI/bge-m3"
RERANK_MODEL = "BAAI/bge-reranker-v2-m3"
DIMENSIONS = 1024
ARMS = ("A", "B", "C", "D", "E")
LOCATOR_FIELDS = ("chunk_id", "source_digest", "page_index")
TIMING_FIELDS = ("query_embedding", "retrieval", "rerank")


class MeasurementError(ValueError):
    """A fixed operator-facing message without request or provider contents."""


def external_path(path: Path) -> Path:
    path = path.expanduser().resolve()
    if path.is_relative_to(ROOT):
        raise MeasurementError("output must be outside the repository")
    return path


def write_json(path: Path, value: Any) -> None:
    path = external_path(path)
    temporary = external_path(path.with_suffix(path.suffix + ".tmp"))
    with temporary.open("w", encoding="utf-8") as stream:
        json.dump(value, stream, ensure_ascii=False, indent=2, allow_nan=False)
        stream.write("\n")
        stream.flush()
        os.fsync(stream.fileno())
    temporary.replace(path)


def read_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def locator(row: Mapping[str, Any]) -> dict[str, Any]:
    return {key: row.get(key) for key in LOCATOR_FIELDS}


def gold_locator(gold: Mapping[str, Any]) -> dict[str, Any]:
    return {key: gold[key] for key in ("source_digest", "start_page", "end_page")}


def gold_match(source: Mapping[str, Any], gold: Mapping[str, Any]) -> bool:
    """Require a digest and an explicit inclusive, zero-based physical page."""
    page = source.get("page_index")
    return (
        type(page) is int
        and page >= 0
        and bool(gold.get("source_digest"))
        and source.get("source_digest") == gold["source_digest"]
        and source.get("origin") != "web"
        and source.get("source_type") != "web"
        and gold["start_page"] <= page <= gold["end_page"]
    )


def metrics(sources: Sequence[Mapping[str, Any]], gold: Mapping[str, Any]) -> dict[str, float]:
    rank = next((i for i, row in enumerate(sources, 1) if gold_match(row, gold)), None)
    return {
        "recall@5": float(rank is not None and rank <= 5),
        "recall@10": float(rank is not None and rank <= 10),
        "mrr": 1 / rank if rank else 0.0,
    }


def rrf(rankings: Sequence[Sequence[int]], *, k: int = 60, limit: int = 50) -> list[int]:
    """One vote per id per list; equal scores break by ascending chunk id."""
    scores: dict[int, float] = {}
    for ranking in rankings:
        for rank, chunk_id in enumerate(dict.fromkeys(ranking), 1):
            scores[chunk_id] = scores.get(chunk_id, 0.0) + 1 / (k + rank)
    return sorted(scores, key=lambda chunk_id: (-scores[chunk_id], chunk_id))[:limit]


def normalize(vectors: Any, *, dimensions: int) -> np.ndarray:
    matrix = np.asarray(vectors, dtype=np.float32)
    if matrix.ndim != 2 or matrix.shape[1] != dimensions or not np.isfinite(matrix).all():
        raise MeasurementError("invalid embedding shape or nonfinite values")
    norms = np.linalg.norm(matrix, axis=1, keepdims=True)
    if not np.isfinite(norms).all() or np.any(norms <= 0):
        raise MeasurementError("zero or invalid embedding norm")
    return matrix / norms


def dense_top_k(vectors: np.ndarray, query: np.ndarray, eligible: np.ndarray, k: int) -> list[int]:
    """Blockwise float32 dot products avoid a full float32 copy of the f16 corpus."""
    query = normalize([query], dimensions=vectors.shape[1])[0]
    scores = np.empty(len(vectors), dtype=np.float32)
    for start in range(0, len(vectors), 8192):
        block = vectors[start : start + 8192].astype(np.float32)
        scores[start : start + len(block)] = block @ query
    indices = np.flatnonzero(eligible)
    if len(indices) > k:
        # Include every boundary tie before deterministic offset ordering.
        threshold = np.partition(scores[indices], -k)[-k]
        indices = indices[scores[indices] >= threshold]
    return indices[np.lexsort((indices, -scores[indices]))][:k].tolist()


def resume_offset(state: Mapping[str, Any], total: int) -> int:
    offset = state.get("offset")
    if type(offset) is not int or not 0 <= offset <= total:
        raise MeasurementError("invalid resumable chunk offset")
    if state.get("complete") != (offset == total):
        raise MeasurementError("inconsistent completion marker")
    return offset


class VectorStore:
    """The manifest offset commits flushed vector rows; uncommitted rows are overwritten."""

    def __init__(self, out: Path, identity: Mapping[str, Any], chunks: list[dict[str, Any]]):
        self.out = external_path(out)
        self.out.mkdir(parents=True, exist_ok=True)
        self.path = external_path(self.out / "vectors.f16.npy")
        self.manifest = external_path(self.out / "manifest.json")
        ids_path = external_path(self.out / "chunk_ids.json")
        self.identity = dict(identity)
        if self.manifest.exists():
            self.state = read_json(self.manifest)
            if self.state.get("identity") != self.identity or read_json(ids_path) != chunks:
                raise MeasurementError("vector identity/chunk order changed; use a new directory")
        else:
            if self.path.exists() or ids_path.exists():
                raise MeasurementError("unrecognised vector directory; use a new directory")
            write_json(ids_path, chunks)
            self.state = {"identity": self.identity, "offset": 0, "complete": False}
            write_json(self.manifest, self.state)
        self.offset = resume_offset(self.state, len(chunks))
        shape = (len(chunks), identity["dimensions"])
        if self.path.exists():
            self.vectors = np.load(self.path, mmap_mode="r+", allow_pickle=False)
            if self.vectors.shape != shape or self.vectors.dtype != np.float16:
                raise MeasurementError("invalid vector file shape or dtype")
        else:
            if self.offset:
                raise MeasurementError("committed vectors are missing")
            self.vectors = np.lib.format.open_memmap(
                self.path, mode="w+", dtype=np.float16, shape=shape
            )

    def append(self, offset: int, embeddings: Any) -> None:
        matrix = normalize(embeddings, dimensions=self.identity["dimensions"])
        end = offset + len(matrix)
        if offset != self.offset or not len(matrix) or end > len(self.vectors):
            raise MeasurementError("embedding batch does not continue the committed offset")
        self.vectors[offset:end] = matrix.astype(np.float16)
        self.vectors.flush()
        with self.path.open("rb") as stream:
            os.fsync(stream.fileno())
        self.state.update(offset=end, complete=end == len(self.vectors))
        write_json(self.manifest, self.state)
        self.offset = end


def load_vectors(out: Path, identity: Mapping[str, Any], chunks: list[dict[str, Any]]):
    state = read_json(out / "manifest.json")
    if state.get("identity") != identity or read_json(out / "chunk_ids.json") != chunks:
        raise MeasurementError("vectors do not match the published KB snapshot")
    if resume_offset(state, len(chunks)) != len(chunks):
        raise MeasurementError("embedding is incomplete; resume embed first")
    vectors = np.load(out / "vectors.f16.npy", mmap_mode="r", allow_pickle=False)
    if vectors.shape != (len(chunks), identity["dimensions"]) or vectors.dtype != np.float16:
        raise MeasurementError("invalid vector file shape or dtype")
    for start in range(0, len(vectors), 8192):
        block = vectors[start : start + 8192].astype(np.float32)
        norms = np.linalg.norm(block, axis=1)
        if not np.isfinite(block).all() or not np.allclose(norms, 1, atol=0.002):
            raise MeasurementError("vectors contain invalid or unnormalised rows")
    return vectors


@contextmanager
def published_snapshot(kb: str):
    """Pin a read transaction; never initialize, migrate, parse, or rebuild the KB."""
    from deeptutor.access.knowledge import resolve_for_rag
    from deeptutor.services.rag.kb_paths import resolve_kb_dir
    from deeptutor.services.rag.library_search_readers import read_library_statuses
    from deeptutor.services.rag.pipelines.library_search.fulltext_index import storage

    resource = resolve_for_rag(kb)
    if resource is None:
        raise MeasurementError("KB could not be resolved")
    kb_dir = resolve_kb_dir(resource.base_dir, resource.name)
    status = read_library_statuses([kb_dir])[kb_dir]
    version = {"ready": status["usable"], "storage_path": str(kb_dir)}
    if not version or not version.get("ready"):
        raise MeasurementError("KB has no ready published fulltext_index version")
    database = storage.database_path(Path(version["storage_path"]))
    connection = storage.connect_database(database, read_only=True)
    monitor = storage.connect_database(database, read_only=True)
    try:
        data_version = monitor.execute("PRAGMA data_version").fetchone()[0]
        connection.execute("BEGIN")
        storage.assert_current_schema(connection)
        yield resource, version, database, connection, monitor, data_version
    finally:
        monitor.close()
        connection.close()


def snapshot_rows(connection: Any) -> tuple[list[dict[str, Any]], list[dict[str, Any]], str]:
    """Hash content without exporting it; id-only hashing would miss in-place reindexing."""
    chunks, scope_rows = [], []
    digest = hashlib.sha256()
    for chunk_id, document, source, page, content in connection.execute(
        "SELECT id, document_key, source_digest, page_index, content FROM chunks ORDER BY id"
    ):
        row = {"chunk_id": chunk_id, "source_digest": source, "page_index": page}
        chunks.append(row)
        scope_rows.append({"document_key": document, "page_index": page})
        digest.update(json.dumps([chunk_id, document, source, page, content]).encode())
        digest.update(b"\n")
    if not chunks:
        raise MeasurementError("published index contains no chunks")
    return chunks, scope_rows, digest.hexdigest()


def vector_identity(kb: str, version: Mapping[str, Any], fingerprint: str) -> dict[str, Any]:
    return {
        "format": 1,
        "kb": kb,
        "version": version["version"],
        "fingerprint": fingerprint,
        "model": os.environ.get("DEEPTUTOR_KB_EMBED_MODEL", "").strip() or EMBED_MODEL,
        "dimensions": DIMENSIONS,
    }


def endpoint_url(raw: str) -> str:
    parsed = urlsplit(raw)
    if (
        parsed.scheme not in ("http", "https")
        or not parsed.hostname
        or parsed.username
        or parsed.password
        or parsed.query
        or parsed.fragment
    ):
        raise MeasurementError("URL must be HTTP(S), without credentials/query/fragment")
    return raw


def embedding_url(raw: str) -> str:
    endpoint_url(raw)
    root = raw.rstrip("/")
    if urlsplit(root).path not in ("", "/v1"):
        return root
    return root + ("/embeddings" if root.endswith("/v1") else "/v1/embeddings")


def request_headers(key_env: str | None = None) -> dict[str, str]:
    if key_env is None:
        key_env = os.environ.get("DEEPTUTOR_KB_API_KEY_ENV", "SILICONFLOW_API_KEY").strip()
    key = os.environ.get(key_env, "").strip() if key_env else ""
    if key_env and not key:
        raise MeasurementError("configured API key is absent")
    return {"Authorization": f"Bearer {key}"} if key else {}


async def embed_texts(
    client: Any, url: str, texts: list[str], *, model: str | None = None
) -> np.ndarray:
    response = await client.post(
        url,
        headers=request_headers(os.environ.get("DEEPTUTOR_KB_EMBED_API_KEY_ENV")),
        json={
            "model": model or os.environ.get("DEEPTUTOR_KB_EMBED_MODEL", "").strip() or EMBED_MODEL,
            "input": texts,
            "encoding_format": "float",
        },
    )
    response.raise_for_status()
    data = response.json()["data"]
    if (
        len(data) != len(texts)
        or any(type(row.get("index")) is not int for row in data)
        or sorted(row["index"] for row in data) != list(range(len(texts)))
    ):
        raise MeasurementError("embedding response indices do not match the batch")
    return normalize(
        [row["embedding"] for row in sorted(data, key=lambda row: row["index"])],
        dimensions=DIMENSIONS,
    )


async def embed_corpus(
    connection: Any, store: VectorStore, client: Any, url: str, batch_size: int
) -> None:
    started, initial = time.monotonic(), store.offset
    cursor = connection.execute(
        "SELECT content FROM chunks ORDER BY id LIMIT -1 OFFSET ?", (initial,)
    )
    print(f"embed committed offset: {initial}/{len(store.vectors)}", file=sys.stderr)
    while rows := cursor.fetchmany(batch_size):
        embeddings = await embed_texts(
            client, url, [row[0] for row in rows], model=store.identity["model"]
        )
        store.append(store.offset, embeddings)
        elapsed = time.monotonic() - started
        print(
            f"embedded: {store.offset}/{len(store.vectors)}; "
            f"{(store.offset - initial) / max(elapsed, 1e-9):.2f} chunks/s; {elapsed:.2f} s",
            file=sys.stderr,
        )


def load_dataset(questions_path: Path, baseline_path: Path, kb: str):
    """The cache format of ``measure_kb_vs_tree.py``, repeated here so the two scripts stay independent."""
    cache, baseline = read_json(questions_path), read_json(baseline_path)
    if (
        cache.get("version") != 1
        or cache.get("settings", {}).get("kb") != kb
        or baseline.get("settings", {}).get("kb") != kb
    ):
        raise MeasurementError("question cache/baseline version, KB, or completion mismatch")
    entries = cache["questions"]
    if any(baseline["settings"].get(key) != value for key, value in cache["settings"].items()):
        raise MeasurementError("baseline settings do not match the question cache")
    questions = [
        entries[key]
        for key in cache["settings"]["section_ids"]
        if entries[key]["status"] == "ready"
    ]
    records = baseline["records"]
    # A baseline cut short by its timeout covers a prefix: measure only those questions.
    measured = {row["id"] for row in records}
    questions = [row for row in questions if row["id"] in measured]
    by_id = {row["id"]: row for row in records}
    if (
        not questions
        or len(by_id) != len(records)
        or len({row["id"] for row in questions}) != len(questions)
        or set(by_id) != {row["id"] for row in questions}
    ):
        raise MeasurementError("baseline and ready questions must have the same unique ids")
    for question in questions:
        gold = question["gold"]
        if (
            gold != by_id[question["id"]]["gold"]
            or not gold.get("source_digest")
            or type(gold["start_page"]) is not int
            or type(gold["end_page"]) is not int
            or not 0 <= gold["start_page"] <= gold["end_page"]
            or not isinstance(question.get("question"), str)
            or not question["question"].strip()
        ):
            raise MeasurementError("question or baseline gold is invalid/mismatched")
    return questions, by_id


def baseline_observation(record: Mapping[str, Any]) -> dict[str, Any]:
    run = record["runs"]["kb"]
    if not valid_number(run.get("seconds")):
        raise MeasurementError("cached baseline latency is invalid")
    sources = []
    for row in run["sources"]:
        item = locator(row)
        if row.get("origin") == "web" or row.get("source_type") == "web":
            # Preserve cached ranks without treating a web locator as book evidence.
            item["source_digest"] = None
        sources.append(item)
    return {
        "sources": sources,
        "seconds": run["seconds"],
        "timing_seconds": dict.fromkeys(TIMING_FIELDS),
        "error": "cached_baseline_error" if run.get("error") else None,
    }


def observation(
    sources: Sequence[Mapping[str, Any]], embedding: float, retrieval: float, rerank: float = 0.0
) -> dict[str, Any]:
    return {
        "sources": [locator(row) for row in sources],
        "seconds": embedding + retrieval + rerank,
        "timing_seconds": {
            "query_embedding": embedding,
            "retrieval": retrieval,
            "rerank": rerank,
        },
        "error": None,
    }


async def measure_production(
    pipeline: Any, question: Mapping[str, Any], kb: str, scope: Any
) -> dict[str, Any]:
    started = time.monotonic()
    try:
        result = await pipeline.search(question["question"], kb, top_k=10, row_scope=scope)
        if result.get("error_type"):
            raise MeasurementError("production_search_failed")
        run = {
            "sources": [
                {**locator(row), "score": row.get("score")} for row in result.get("sources", [])
            ],
            "seconds": time.monotonic() - started,
            "timing_seconds": dict.fromkeys(TIMING_FIELDS),
            "error": None,
            "degraded": bool(result.get("retrieval", {}).get("degraded")),
            "calibration": result.get("retrieval", {}).get("calibration"),
        }
    except Exception as exc:
        run = {
            "sources": [],
            "seconds": None,
            "timing_seconds": dict.fromkeys(TIMING_FIELDS),
            "failed_stage_seconds": time.monotonic() - started,
            "error": type(exc).__name__,
        }
    run["metrics"] = metrics(run["sources"], question["gold"])
    return run


def hydrate(connection: Any, ids: Sequence[int]) -> list[dict[str, Any]]:
    if not ids:
        return []
    rows = {
        row[0]: {
            "chunk_id": row[0],
            "source_digest": row[1],
            "page_index": row[2],
            "content": row[3],
        }
        for row in connection.execute(
            "SELECT id, source_digest, page_index, content FROM chunks WHERE id IN ("
            + ",".join("?" for _ in ids)
            + ")",
            list(ids),
        )
    }
    if len(rows) != len(ids):
        raise MeasurementError("candidate ids are missing from the pinned snapshot")
    return [rows[chunk_id] for chunk_id in ids]


async def provider_rerank(client: Any, query: str, rows: list[dict[str, Any]]):
    if not rows:
        return []
    response = await client.post(
        endpoint_url(os.environ.get("DEEPTUTOR_KB_RERANK_URL", "").strip()),
        headers=request_headers(),
        json={
            "model": os.environ.get("DEEPTUTOR_KB_RERANK_MODEL", "").strip() or RERANK_MODEL,
            "query": query,
            "documents": [row["content"][:1500] for row in rows],
            "top_n": len(rows),
            "return_documents": False,
        },
    )
    response.raise_for_status()
    results = response.json()["results"]
    indices = [row["index"] for row in results]
    if (
        any(type(index) is not int for index in indices)
        or sorted(indices) != list(range(len(rows)))
        or any(not valid_number(row.get("relevance_score")) for row in results)
    ):
        raise MeasurementError("reranker returned incomplete/invalid candidate scores")
    results.sort(key=lambda row: (-row["relevance_score"], row["index"]))
    return [rows[row["index"]] for row in results]


def valid_number(value: Any) -> bool:
    return type(value) in (int, float) and math.isfinite(value) and value >= 0


async def jev_rerank(judge: Any, query: str, rows: list[dict[str, Any]]):
    # Production does its own fitting/batching; do not introduce a scoring prompt or cap.
    result = await judge.score(query, [row["content"] for row in rows])
    usage = {
        "requests": result.requests_used,
        "input_tokens": result.input_tokens,
        "output_tokens": None,
        "cost": result.cost,
    }
    complete = (
        not result.budget_exhausted
        and len(result.scores) == len(rows)
        and all(valid_number(score) for score in result.scores)
    )
    ranked = (
        sorted(
            range(len(rows)),
            key=lambda i: (-(result.scores[i] or 0), i),
        )
        if complete
        else []
    )
    return [rows[i] for i in ranked], usage, complete


async def measure_question(
    question: Mapping[str, Any],
    baseline: Mapping[str, Any],
    vectors: np.ndarray,
    chunks: list[dict[str, Any]],
    eligible: np.ndarray,
    connection: Any,
    fts_search: Any,
    client: Any,
    url: str,
    judge: Any,
    top_k: int,
) -> dict[str, Any]:
    runs = {"A": baseline_observation(baseline)}
    record = {"id": question["id"], "gold": gold_locator(question["gold"]), "runs": runs}
    # Each stage is shared; downstream timing includes the shared prerequisite time.
    embedding_seconds = retrieval_seconds = hybrid_seconds = 0.0
    candidates: list[dict[str, Any]] = []
    jev_started = False
    by_id = {row["chunk_id"]: i for i, row in enumerate(chunks)}
    for arm in ARMS[1:]:
        started = time.monotonic()
        try:
            if arm == "B":
                query = (await embed_texts(client, url, [question["question"]]))[0]
                embedding_seconds = time.monotonic() - started
                retrieval_started = time.monotonic()
                dense = dense_top_k(vectors, query, eligible, top_k)
                retrieval_seconds = time.monotonic() - retrieval_started
                dense_ids = [chunks[i]["chunk_id"] for i in dense]
                runs[arm] = observation(
                    [chunks[i] for i in dense], embedding_seconds, retrieval_seconds
                )
            elif arm == "C":
                if runs["B"]["error"]:
                    raise MeasurementError("dense prerequisite failed")
                # Same production BM25/AND-then-OR search, on the original question only.
                fts = fts_search(question["question"], top_k)
                fts_ids = [row["chunk_id"] for row in fts if eligible[by_id[row["chunk_id"]]]]
                ids = rrf([fts_ids, dense_ids])
                candidates = hydrate(connection, ids)
                hybrid_seconds = retrieval_seconds + time.monotonic() - started
                runs[arm] = observation(candidates, embedding_seconds, hybrid_seconds)
            else:
                if runs["C"]["error"]:
                    raise MeasurementError("hybrid prerequisite failed")
                if arm == "D":
                    ranked = await provider_rerank(client, question["question"], candidates)
                    usage, complete = None, True
                else:
                    jev_started = True
                    ranked, usage, complete = await jev_rerank(
                        judge, question["question"], candidates
                    )
                runs[arm] = observation(
                    ranked, embedding_seconds, hybrid_seconds, time.monotonic() - started
                )
                if usage is not None:
                    runs[arm]["jev_usage"] = usage
                if not complete:
                    runs[arm]["error"] = "incomplete_jev_scores"
        except Exception as exc:
            # Never export exception messages: they may contain keys or book text.
            runs[arm] = {
                "sources": [],
                "seconds": None,
                "failed_stage_seconds": time.monotonic() - started,
                "timing_seconds": dict.fromkeys(TIMING_FIELDS),
                "error": type(exc).__name__,
            }
            if arm == "E":
                runs[arm]["jev_usage"] = {
                    "requests": getattr(judge, "requests_issued", None) if jev_started else 0,
                    "input_tokens": None,
                    "output_tokens": None,
                    "cost": None,
                }
    for run in runs.values():
        run["metrics"] = metrics([] if run["error"] else run["sources"], record["gold"])
    return record


def percentile(values: Sequence[float], quantile: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    position = (len(values) - 1) * quantile
    low, high = math.floor(position), math.ceil(position)
    return ordered[low] + (ordered[high] - ordered[low]) * (position - low)


def summarize(records: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    summary = {}
    arms = (*ARMS, "P") if any("P" in row["runs"] for row in records) else ARMS
    for arm in arms:
        runs = [row["runs"][arm] for row in records if arm in row["runs"]]
        valid = [run for run in runs if not run["error"]]
        times = [run["seconds"] for run in valid]
        usages = [run.get("jev_usage", {}) for run in runs]
        summary[arm] = {
            "n": len(runs),
            "errors": len(runs) - len(valid),
            "metrics": {
                name: sum(run["metrics"][name] for run in runs) / len(runs) if runs else None
                for name in ("recall@5", "recall@10", "mrr")
            },
            "p50_seconds": percentile(times, 0.5),
            "p90_seconds": percentile(times, 0.9),
            "timing_p50_seconds": {
                name: percentile(
                    [
                        run["timing_seconds"][name]
                        for run in valid
                        if run["timing_seconds"][name] is not None
                    ],
                    0.5,
                )
                for name in TIMING_FIELDS
            },
        }
        if arm == "E":
            summary[arm]["jev_usage"] = {}
            for name in ("requests", "input_tokens", "output_tokens", "cost"):
                known = [usage[name] for usage in usages if valid_number(usage.get(name))]
                summary[arm]["jev_usage"][name] = {
                    "total": sum(known) if len(known) == len(usages) else None,
                    "known_sum": sum(known),
                    "known_questions": len(known),
                }
    return summary


LIMITS = [
    "Synthetic questions; gold is document digest plus inclusive zero-based page range.",
    "A replays cached KB sources/totals without calls. Its timing split is unavailable. "
    "Baseline snapshot identity was not captured by the baseline run and cannot be verified retrospectively.",
    "B uses bge-m3 and brute-force cosine. C uses the production FTS search on the original "
    "question, without baseline query rewriting, bilingual lanes, discipline routing or Q-GATE; "
    "RRF k=60, top-50. This compares complete baseline behavior with experimental arms.",
    "B/C/D/E apply the production registered answer-material exclusion; embeddings cover all rows.",
    "B candidates default to 100; C unions FTS top-100 with dense top-100 before fusion. "
    "The configured candidate depth is recorded in settings.",
    "D truncates each candidate to 1500 characters. E uses unchanged JevJudge.score prompts, "
    "fitting, batching, retries and runtime call budget; incomplete scores count as errors.",
    "Embedding and dense retrieval are shared once per question; C/D/E timings include those "
    "prerequisites. D/E each add only their own rerank time. FTS hydration/fusion is timed in C. "
    "Arms run B,C,D,E in that order; one warm observation per question, not a cold-start benchmark.",
    "Recall is a question hit rate; errors count as misses. MRR is truncated at each arm's "
    "returned depth (A typically 10, B configured depth, C/D/E at most 50). "
    "Latency percentiles use successful runs; failed stage durations are recorded separately.",
    "JEV input tokens are as reported by the production client (it uses 0 when absent); "
    "output tokens are unavailable. Unknown costs stay null; no prices are estimated.",
    "Snapshot hashing and vector validation/loading are setup time, "
    "excluded from per-query timings. Vectors are f16 after float32 L2 normalization.",
    "Only identifiers, page locators, configuration and measurements are exported; no "
    "questions, excerpts, book text, provider payloads, endpoint URLs or credentials.",
]


def markdown_report(report: Mapping[str, Any]) -> str:
    def display(value):
        return "unknown" if value is None else f"{value:.4f}"

    lines = [
        "# Dense / hybrid retrieval measurement",
        "",
        f"Complete: {report['complete']}. Questions: {len(report['records'])}.",
        "",
        "| Arm | N | Errors | Recall@5 | Recall@10 | MRR | p50 s | p90 s | "
        "Embed p50 s | Retrieval p50 s | Rerank p50 s |",
        "|---|---|---|---|---|---|---|---|---|---|---|",
    ]
    for arm, summary in report["summary"].items():
        values = [
            arm,
            str(summary["n"]),
            str(summary["errors"]),
            *[display(value) for value in summary["metrics"].values()],
            display(summary["p50_seconds"]),
            display(summary["p90_seconds"]),
            *[display(summary["timing_p50_seconds"][name]) for name in TIMING_FIELDS],
        ]
        lines.append("| " + " | ".join(values) + " |")
    lines += [
        "",
        "A = cached baseline; B = dense; C = hybrid; D = hybrid + bge reranker; "
        "E = hybrid + production JEV; P (optional) = complete production KB path.",
        "",
        "JEV usage (total is unknown if any question is unknown):",
        "",
        "| Field | Total | Known sum | Known questions |",
        "|---|---|---|---|",
    ]
    for name, usage in report["summary"]["E"]["jev_usage"].items():
        lines.append(
            f"| {name} | {display(usage['total'])} | {display(usage['known_sum'])} | "
            f"{usage['known_questions']} |"
        )
    lines += ["", *[f"- {note}" for note in report["limits"]], ""]
    return "\n".join(lines)


def save_report(out: Path, report: dict[str, Any]) -> None:
    report["summary"] = summarize(report["records"])
    write_json(out / "results.json", report)
    external_path(out / "summary.md").write_text(markdown_report(report), encoding="utf-8")


async def run(args: argparse.Namespace) -> int:
    import httpx

    out = external_path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    url = embedding_url(args.embed_url or "")
    if getattr(args, "production_kb", False):
        os.environ["DEEPTUTOR_KB_EMBED_URL"] = url
    with published_snapshot(args.kb) as snapshot:
        resource, version, database, connection, monitor, data_version = snapshot
        chunks, scope_rows, fingerprint = snapshot_rows(connection)
        identity = vector_identity(resource.name, version, fingerprint)
        async with httpx.AsyncClient(timeout=120.0, trust_env=False) as client:
            if args.command == "embed":
                store = VectorStore(out, identity, chunks)
                await embed_corpus(connection, store, client, url, args.batch_size)
                return 0
            from deeptutor.services.rag.pipelines.library_search.config import LibrarySearchConfig
            from deeptutor.services.rag.pipelines.library_search.fulltext_index import storage
            from deeptutor.services.rag.pipelines.library_search.judge import JevJudge
            from deeptutor.services.rag.pipelines.library_search.row_scope import RowScope

            if out == args.vectors.resolve():
                raise MeasurementError("measurement output must differ from the vector directory")
            if any(
                external_path(out / name) in (args.questions.resolve(), args.baseline.resolve())
                for name in ("results.json", "summary.md")
            ):
                raise MeasurementError("measurement output must not overwrite its inputs")
            questions, baseline = load_dataset(args.questions, args.baseline, resource.name)
            vectors = load_vectors(args.vectors, identity, chunks)
            config = LibrarySearchConfig.from_env()
            if not config.is_configured():
                raise MeasurementError("JEV environment is required")
            endpoint_url(os.environ.get("DEEPTUTOR_KB_RERANK_URL", "").strip())
            request_headers()
            judge = JevJudge(config)
            scope = RowScope()
            eligible = np.ones(len(scope_rows), dtype=bool)
            production = None
            if getattr(args, "production_kb", False):
                from dataclasses import replace

                from deeptutor.services.rag.pipelines.library_search.pipeline import (
                    LibrarySearchPipeline,
                )

                production = LibrarySearchPipeline(
                    str(resource.base_dir), config=replace(config, figure_retrieval=False)
                )

            def fts_search(query: str, top_k: int):
                return storage.search_database(database, query, top_k=top_k)

            if monitor.execute("PRAGMA data_version").fetchone()[0] != data_version:
                raise MeasurementError("published index changed during setup; rerun")
            report = {
                "complete": False,
                "settings": {
                    **identity,
                    "candidate_top_k": args.top_k,
                    "fusion_top_k": 50,
                    "rrf_k": 60,
                    "rerank_model": (
                        os.environ.get("DEEPTUTOR_KB_RERANK_MODEL", "").strip() or RERANK_MODEL
                    ),
                    "jev_model": config.jev_model,
                    "jev_max_calls": config.qgate_max_calls,
                    "chunks": len(chunks),
                    "eligible_chunks": int(eligible.sum()),
                    "production_kb_arm": production is not None,
                },
                "limits": LIMITS,
                "records": [],
            }
            save_report(out, report)
            for index, question in enumerate(questions, 1):
                record = await measure_question(
                    question,
                    baseline[question["id"]],
                    vectors,
                    chunks,
                    eligible,
                    connection,
                    fts_search,
                    client,
                    url,
                    judge,
                    args.top_k,
                )
                if production is not None:
                    record["runs"]["P"] = await measure_production(
                        production, question, resource.name, scope
                    )
                # FTS uses its production connection; detect writes to the pinned version.
                # SQLite data_version changes only for commits by other connections.
                if monitor.execute("PRAGMA data_version").fetchone()[0] != data_version:
                    raise MeasurementError("published index changed during measurement; rerun")
                report["records"].append(record)
                save_report(out, report)
                print(f"measured: {index}/{len(questions)}", file=sys.stderr)
            report["complete"] = True
            save_report(out, report)
            print(f"wrote {out / 'results.json'} and {out / 'summary.md'}")
            return int(
                any(run["error"] for row in report["records"] for run in row["runs"].values())
            )


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("embed", "measure"):
        command = commands.add_parser(name)
        command.add_argument("--kb", required=True)
        command.add_argument("--out", "-o", type=Path, required=True)
        command.add_argument(
            "--embed-url",
            default=os.environ.get("DEEPTUTOR_KB_EMBED_URL") or os.environ.get("INFINITY_URL"),
        )
        command.add_argument("--embed-model")
        command.add_argument("--key-env", help="Key env name; empty for no auth")
        command.add_argument("--embed-key-env", help="Override key env name for embeddings only")
        if name == "embed":
            command.add_argument("--batch-size", type=int, default=64)
        else:
            command.add_argument("--questions", type=Path, required=True)
            command.add_argument("--baseline", type=Path, required=True)
            command.add_argument("--vectors", type=Path, required=True)
            command.add_argument("--top-k", type=int, default=100)
            command.add_argument("--rerank-url")
            command.add_argument("--rerank-model")
            command.add_argument(
                "--production-kb",
                action="store_true",
                help="Also measure the complete production KB search as arm P (figures disabled).",
            )
    args = parser.parse_args(argv)
    if args.command == "embed" and args.batch_size <= 0:
        parser.error("--batch-size must be positive")
    if args.command == "measure" and args.top_k < 50:
        parser.error("--top-k must be at least 50")
    # CLI owns this process; arm P also reads these endpoint/model settings.
    for name, env_name in (
        ("embed_url", "DEEPTUTOR_KB_EMBED_URL"),
        ("rerank_url", "DEEPTUTOR_KB_RERANK_URL"),
        ("embed_model", "DEEPTUTOR_KB_EMBED_MODEL"),
        ("rerank_model", "DEEPTUTOR_KB_RERANK_MODEL"),
        ("key_env", "DEEPTUTOR_KB_API_KEY_ENV"),
        ("embed_key_env", "DEEPTUTOR_KB_EMBED_API_KEY_ENV"),
    ):
        value = getattr(args, name, None)
        if value is not None:
            os.environ[env_name] = value
    logging.disable(logging.CRITICAL)
    try:
        return asyncio.run(run(args))
    except MeasurementError as exc:
        print(f"measurement failed: {exc}", file=sys.stderr)
    except Exception as exc:
        print(f"measurement failed ({type(exc).__name__}); details suppressed", file=sys.stderr)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
