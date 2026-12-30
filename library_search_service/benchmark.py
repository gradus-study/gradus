"""Synthetic concurrency and scale benchmark for the library search service."""

from __future__ import annotations

import argparse
import asyncio
from collections.abc import Callable, Sequence
from contextvars import ContextVar
from dataclasses import dataclass, field
import math
from pathlib import Path
import random
import tempfile
import threading
import time
from typing import TypeVar

import httpx
import numpy as np

from library_search_service.contracts import KeywordQuery, SearchPlan, SearchRequest
from library_search_service.model_client import ModelClient, ModelSettings
from library_search_service.runner import BlockingWorkRunner
from library_search_service.search import SearchExecutor
from library_search_service.storage import recall
from library_search_service.storage.index_manager import VectorIndexManager
from library_search_service.storage.library import LibraryRegistry, add_document
from library_search_service.storage.vectors import persist_backfill

T = TypeVar("T")

BENCH_LIBRARY_ID = "bench-lib"
BENCH_MODEL_ID = "bench-embed-model"
BENCH_RERANK_MODEL_ID = "bench-rerank-model"
EMBED_DIMENSIONS = 1024
DEFAULT_PASSAGES_PER_DOC = 500
DEFAULT_BACKFILL_BATCH = 5000
DEFAULT_SCALE_THRESHOLD_SECONDS = 0.5

CONCISE_QUERIES: tuple[str, ...] = (
    "derivative function calculus",
    "eigenvalue matrix determinant",
    "integral convergence series",
    "thermodynamics entropy equilibrium",
    "probability distribution variance",
    "momentum conservation collision",
    "vector space subspace basis",
    "differential equation solution",
)

STOPWORD_LONG_QUERIES: tuple[str, ...] = (
    "what is the definition of the derivative of a function in calculus",
    "how do you find the eigenvalue and eigenvector of a square matrix in linear algebra",
    "why does the integral of a continuous function give the area under the curve",
    "what is the difference between the entropy and the enthalpy of a system",
    "how can we prove that a series is convergent using the comparison test",
    "what is the meaning of the conservation of momentum in an elastic collision",
    "when is a set of vectors a basis for a finite dimensional vector space",
    "how to solve a second order linear differential equation with constant coefficients",
)

_VOCAB_HIGH_FREQ: tuple[str, ...] = (
    "the",
    "of",
    "is",
    "in",
    "a",
    "to",
    "and",
    "for",
    "that",
    "with",
    "on",
    "as",
    "by",
    "from",
    "be",
    "this",
    "which",
    "what",
    "how",
    "can",
    "we",
    "an",
    "are",
    "it",
)

_VOCAB_DOMAIN: tuple[str, ...] = (
    "derivative",
    "function",
    "calculus",
    "integral",
    "limit",
    "continuous",
    "curve",
    "slope",
    "tangent",
    "matrix",
    "eigenvalue",
    "eigenvector",
    "determinant",
    "linear",
    "algebra",
    "vector",
    "space",
    "subspace",
    "basis",
    "dimension",
    "series",
    "convergence",
    "divergence",
    "sequence",
    "theorem",
    "proof",
    "definition",
    "equation",
    "differential",
    "solution",
    "constant",
    "coefficient",
    "probability",
    "distribution",
    "variance",
    "mean",
    "random",
    "variable",
    "thermodynamics",
    "entropy",
    "enthalpy",
    "equilibrium",
    "energy",
    "system",
    "momentum",
    "conservation",
    "collision",
    "elastic",
    "velocity",
    "force",
    "acceleration",
    "polynomial",
    "gradient",
    "partial",
    "boundary",
    "condition",
    "norm",
    "inner",
    "product",
    "orthogonal",
    "projection",
    "rank",
    "kernel",
    "graph",
    "node",
    "edge",
    "optimization",
    "convex",
    "approximation",
    "error",
)


@dataclass
class StageTimings:
    """Per-request wall-clock timings split by recall and model stages."""

    total_seconds: float = 0.0
    fts_seconds: float = 0.0
    faiss_seconds: float = 0.0
    model_seconds: float = 0.0


@dataclass(frozen=True)
class LatencySummary:
    """Summary percentiles and stage averages for a benchmark run."""

    label: str
    queries: int
    concurrency: int
    worker_threads: int
    omp_threads: int
    total_p50_ms: float
    total_p95_ms: float
    fts_p50_ms: float
    fts_p95_ms: float
    faiss_p50_ms: float
    faiss_p95_ms: float
    model_p50_ms: float
    model_p95_ms: float
    wall_seconds: float
    qps: float
    samples: list[StageTimings] = field(default_factory=list, repr=False)


_CURRENT_TIMINGS: ContextVar[StageTimings | None] = ContextVar(
    "benchmark_stage_timings", default=None
)


def percentile(values: Sequence[float], ratio: float) -> float:
    """Compute a nearest-rank percentile from a non-empty sequence of numbers."""
    if not values:
        return 0.0
    ordered = sorted(values)
    index = max(0, min(len(ordered) - 1, math.ceil(ratio * len(ordered)) - 1))
    return float(ordered[index])


def summarize_timings(
    *,
    label: str,
    samples: list[StageTimings],
    concurrency: int,
    worker_threads: int,
    omp_threads: int,
    wall_seconds: float,
) -> LatencySummary:
    """Aggregate raw stage timings into millisecond p50/p95 metrics."""
    totals = [row.total_seconds * 1000.0 for row in samples]
    fts = [row.fts_seconds * 1000.0 for row in samples]
    faiss = [row.faiss_seconds * 1000.0 for row in samples]
    model = [row.model_seconds * 1000.0 for row in samples]
    qps = (len(samples) / wall_seconds) if wall_seconds > 0 else 0.0
    return LatencySummary(
        label=label,
        queries=len(samples),
        concurrency=concurrency,
        worker_threads=worker_threads,
        omp_threads=omp_threads,
        total_p50_ms=percentile(totals, 0.50),
        total_p95_ms=percentile(totals, 0.95),
        fts_p50_ms=percentile(fts, 0.50),
        fts_p95_ms=percentile(fts, 0.95),
        faiss_p50_ms=percentile(faiss, 0.50),
        faiss_p95_ms=percentile(faiss, 0.95),
        model_p50_ms=percentile(model, 0.50),
        model_p95_ms=percentile(model, 0.95),
        wall_seconds=wall_seconds,
        qps=qps,
        samples=samples,
    )


def format_summary(summary: LatencySummary) -> str:
    """Render one benchmark summary line for CLI output."""
    return (
        f"[{summary.label}] n={summary.queries} c={summary.concurrency} "
        f"workers={summary.worker_threads} omp={summary.omp_threads} | "
        f"total p50={summary.total_p50_ms:.2f}ms p95={summary.total_p95_ms:.2f}ms | "
        f"fts p50={summary.fts_p50_ms:.2f}ms p95={summary.fts_p95_ms:.2f}ms | "
        f"faiss p50={summary.faiss_p50_ms:.2f}ms p95={summary.faiss_p95_ms:.2f}ms | "
        f"model p50={summary.model_p50_ms:.2f}ms p95={summary.model_p95_ms:.2f}ms | "
        f"qps={summary.qps:.2f}"
    )


def _synthetic_text(rng: random.Random, index: int, words_per_passage: int) -> str:
    """Build deterministic textbook-like English text containing stopwords and terms."""
    stopwords = rng.choices(_VOCAB_HIGH_FREQ, k=max(1, words_per_passage // 2))
    domain = rng.choices(_VOCAB_DOMAIN, k=max(1, words_per_passage - len(stopwords)))
    words = stopwords + domain
    rng.shuffle(words)
    return f"Section {index % 40} " + " ".join(words)


def _unit_vectors(rng: np.random.Generator, count: int, dimensions: int) -> np.ndarray:
    """Generate deterministic L2-normalized float32 embeddings."""
    matrix = rng.standard_normal((count, dimensions), dtype=np.float32)
    norms = np.linalg.norm(matrix, axis=1, keepdims=True)
    norms = np.where(norms == 0, 1.0, norms)
    return np.ascontiguousarray(matrix / norms, dtype=np.float32)


def generate_corpus(
    data_dir: Path,
    *,
    passage_count: int,
    with_vectors: bool = True,
    seed: int = 42,
    passages_per_doc: int = DEFAULT_PASSAGES_PER_DOC,
    words_per_passage: int = 28,
    backfill_batch_size: int = DEFAULT_BACKFILL_BATCH,
    dimensions: int = EMBED_DIMENSIONS,
) -> LibraryRegistry:
    """Populate a deterministic synthetic library using only storage-layer APIs."""
    if passage_count < 1:
        raise ValueError("passage_count must be positive")
    data_dir.mkdir(parents=True, exist_ok=True)
    registry = LibraryRegistry(data_dir)
    py_rng = random.Random(seed)
    remaining = passage_count
    doc_index = 0
    passage_index = 0
    while remaining > 0:
        batch = min(remaining, passages_per_doc)
        doc_key = f"doc-{doc_index:05d}"
        passages: list[dict[str, object]] = []
        for offset in range(batch):
            text = _synthetic_text(py_rng, passage_index + offset, words_per_passage)
            passages.append(
                {
                    "chunk_id": f"chunk-{passage_index + offset:07d}",
                    "source_digest": f"digest-{doc_index:05d}",
                    "file_name": f"{doc_key}.pdf",
                    "page_index": offset // 4,
                    "page": offset // 4 + 1,
                    "page_label": str(offset // 4 + 1),
                    "section": f"Chapter {(doc_index % 12) + 1}",
                    "locator_kind": "page",
                    "text": text,
                    "search_view": text,
                    "block_ids": [f"b-{passage_index + offset}"],
                    "page_source": "synthetic",
                    "alignment_score": 1.0,
                    "alignment_method": "synthetic",
                    "reference_text": "",
                }
            )
        add_document(registry, BENCH_LIBRARY_ID, doc_key, with_vectors, passages, [])
        doc_index += 1
        passage_index += batch
        remaining -= batch

    if with_vectors:
        store = registry.open(BENCH_LIBRARY_ID, create=False)
        try:
            pending = store.list_pending_passages()
        finally:
            store.close()
        np_rng = np.random.default_rng(seed)
        for start in range(0, len(pending), backfill_batch_size):
            chunk = pending[start : start + backfill_batch_size]
            vectors = _unit_vectors(np_rng, len(chunk), dimensions)
            persist_backfill(registry, BENCH_LIBRARY_ID, chunk, vectors, BENCH_MODEL_ID)

    return registry


class TimingRunner(BlockingWorkRunner):
    """BlockingWorkRunner wrapper that records FTS5 and FAISS stage durations."""

    def __init__(
        self,
        workers: int,
        omp_threads: int,
        manager: VectorIndexManager,
        *,
        strip_stopwords: bool = True,
        inline_faiss: bool = False,
    ) -> None:
        super().__init__(workers, omp_threads)
        self._faiss_search = manager.search
        self._strip_stopwords = strip_stopwords
        self._inline_faiss = inline_faiss
        self._timing_lock = threading.Lock()

    async def run_blocking(self, function: Callable[..., T], *args: object) -> T:
        timings = _CURRENT_TIMINGS.get()
        is_fts = function is recall.keyword
        is_faiss = function == self._faiss_search
        override_stopwords = is_fts and not self._strip_stopwords
        if is_faiss and self._inline_faiss:
            start = time.perf_counter()
            try:
                return function(*args)
            finally:
                if timings is not None:
                    timings.faiss_seconds += time.perf_counter() - start
        if timings is None:
            if override_stopwords:
                return await super().run_blocking(lambda: function(*args, strip_stopwords=False))
            return await super().run_blocking(function, *args)
        if not is_fts and not is_faiss:
            return await super().run_blocking(function, *args)

        def _timed() -> T:
            start = time.perf_counter()
            try:
                if override_stopwords:
                    return function(*args, strip_stopwords=False)
                return function(*args)
            finally:
                elapsed = time.perf_counter() - start
                with self._timing_lock:
                    if is_fts:
                        timings.fts_seconds += elapsed
                    else:
                        timings.faiss_seconds += elapsed

        return await super().run_blocking(_timed)


def build_fake_transport(
    *,
    latency_ms: float = 0.0,
    dimensions: int = EMBED_DIMENSIONS,
    seed: int = 7,
) -> httpx.MockTransport:
    """Create an in-process mock embed/rerank transport with configurable latency."""
    delay = max(0.0, latency_ms / 1000.0)
    rng = np.random.default_rng(seed)
    query_vector = _unit_vectors(rng, 1, dimensions)[0].tolist()

    async def handler(request: httpx.Request) -> httpx.Response:
        timings = _CURRENT_TIMINGS.get()
        start = time.perf_counter()
        if delay > 0.0:
            await asyncio.sleep(delay)
        if timings is not None:
            timings.model_seconds += time.perf_counter() - start
        if request.url.path.endswith("/embeddings"):
            return httpx.Response(200, json={"data": [{"index": 0, "embedding": query_vector}]})
        import json

        payload = json.loads(request.content.decode("utf-8"))
        documents = payload.get("documents", [])
        results = [
            {
                "index": idx,
                "relevance_score": max(0.0, min(1.0, 1.0 - idx / max(1, len(documents)))),
            }
            for idx in range(len(documents))
        ]
        return httpx.Response(200, json={"results": results})

    return httpx.MockTransport(handler)


def build_search_request(
    query: str,
    *,
    library_id: str = BENCH_LIBRARY_ID,
    vector_enabled: bool = True,
    recall_count: int = 40,
    limit: int = 10,
) -> SearchRequest:
    """Build a standard SearchRequest for benchmark execution."""
    return SearchRequest(
        schema_version="lib.search.v2",
        library_ids=[library_id],
        limit=limit,
        plan=SearchPlan(
            question=query,
            keyword_queries=[
                KeywordQuery(query=query, lane="en", weight=1.0, recall_count=recall_count)
            ],
            vector_mode="eligible_documents" if vector_enabled else "disabled",
            vector_recall_count=recall_count,
            keyword_candidate_cap=recall_count,
            fusion_candidate_cap=recall_count,
            candidate_cap=recall_count,
        ),
    )


def _model_settings(concurrency: int) -> ModelSettings:
    """Build ModelSettings targeting the in-process fake transport."""
    return ModelSettings(
        embed_url="http://bench.local/v1/embeddings",
        rerank_url="http://bench.local/v1/rerank",
        embed_model=BENCH_MODEL_ID,
        rerank_model=BENCH_RERANK_MODEL_ID,
        key_env="",
        concurrency=max(1, concurrency),
        queue_size=max(64, concurrency * 4),
        attempts=1,
        timeout=30.0,
    )


async def run_workload(
    registry: LibraryRegistry,
    manager: VectorIndexManager,
    *,
    label: str,
    queries: Sequence[str],
    concurrency: int,
    worker_threads: int,
    omp_threads: int,
    model_latency_ms: float = 0.0,
    vector_enabled: bool = True,
    strip_stopwords: bool = True,
    warmup: int = 2,
    repeats: int = 1,
    inline_faiss: bool = False,
) -> LatencySummary:
    """Run a query workload at the given concurrency and return stage timings."""
    runner = TimingRunner(
        worker_threads,
        omp_threads,
        manager,
        strip_stopwords=strip_stopwords,
        inline_faiss=inline_faiss,
    )
    transport = build_fake_transport(latency_ms=model_latency_ms)
    client = ModelClient(_model_settings(max(2, concurrency)), transport=transport)
    executor = SearchExecutor(manager, runner, client)
    try:
        for idx in range(min(warmup, len(queries))):
            req = build_search_request(queries[idx], vector_enabled=vector_enabled)
            await executor.search(req)

        workload_queries = [queries[i % len(queries)] for i in range(len(queries) * repeats)]
        semaphore = asyncio.Semaphore(max(1, concurrency))
        samples: list[StageTimings] = []

        async def execute_one(text: str) -> StageTimings:
            async with semaphore:
                timings = StageTimings()
                token = _CURRENT_TIMINGS.set(timings)
                start = time.perf_counter()
                try:
                    await executor.search(build_search_request(text, vector_enabled=vector_enabled))
                finally:
                    timings.total_seconds = time.perf_counter() - start
                    _CURRENT_TIMINGS.reset(token)
                return timings

        wall_start = time.perf_counter()
        samples = list(await asyncio.gather(*(execute_one(text) for text in workload_queries)))
        wall_seconds = time.perf_counter() - wall_start
        return summarize_timings(
            label=label,
            samples=samples,
            concurrency=concurrency,
            worker_threads=worker_threads,
            omp_threads=omp_threads,
            wall_seconds=wall_seconds,
        )
    finally:
        await client.aclose()
        runner.close()


def parse_thread_pairs(raw: str) -> list[tuple[int, int]]:
    """Parse comma-separated 'workers:omp' pairs such as '4:1,4:2,8:1'."""
    pairs: list[tuple[int, int]] = []
    for item in raw.split(","):
        cleaned = item.strip()
        if not cleaned:
            continue
        parts = cleaned.split(":")
        if len(parts) != 2:
            raise ValueError(f"Invalid thread pair '{cleaned}'; expected 'workers:omp'")
        workers, omp = int(parts[0]), int(parts[1])
        if workers < 1 or omp < 1:
            raise ValueError(f"Thread counts must be positive: '{cleaned}'")
        pairs.append((workers, omp))
    if not pairs:
        raise ValueError("At least one thread pair is required")
    return pairs


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    """Parse command-line arguments for the benchmark script."""
    parser = argparse.ArgumentParser(description="Benchmark library_search_service performance.")
    parser.add_argument("--passages", type=int, default=1000, help="Number of synthetic passages.")
    parser.add_argument(
        "--passages-per-doc",
        type=int,
        default=DEFAULT_PASSAGES_PER_DOC,
        help="Passages grouped into each synthetic document.",
    )
    parser.add_argument(
        "--concurrency",
        type=int,
        default=8,
        help="Concurrent request level for the concurrent benchmark pass.",
    )
    parser.add_argument(
        "--thread-sweep",
        type=str,
        default="4:1,4:2,8:1",
        help="Comma-separated worker_threads:omp_threads pairs to sweep.",
    )
    parser.add_argument(
        "--model-latency-ms",
        type=float,
        default=50.0,
        help="Simulated per-call embed/rerank latency in milliseconds.",
    )
    parser.add_argument(
        "--repeats",
        type=int,
        default=2,
        help="Number of times to repeat the query set per workload.",
    )
    parser.add_argument(
        "--concurrency-check",
        action="store_true",
        help="Run repeated default 4:1 concurrent workloads and fail if aggregate total p95 exceeds the threshold.",
    )
    parser.add_argument(
        "--concurrency-threshold-ms",
        type=float,
        default=680.0,
        help="Maximum aggregate total p95 latency in milliseconds for --concurrency-check.",
    )
    parser.add_argument(
        "--check-rounds",
        type=int,
        default=5,
        help="Independent workload rounds aggregated by --concurrency-check.",
    )
    parser.add_argument(
        "--inline-faiss",
        action="store_true",
        help="Benchmark-only fault injection: run FAISS synchronously on the event loop.",
    )
    parser.add_argument(
        "--skip-vectors",
        action="store_true",
        help="Generate FTS5 text only without SQ8 FAISS vectors.",
    )
    parser.add_argument(
        "--scale-check",
        action="store_true",
        help="Run single-lane FTS5 checks on concise and stopword-heavy long queries.",
    )
    parser.add_argument(
        "--scale-threshold-s",
        type=float,
        default=DEFAULT_SCALE_THRESHOLD_SECONDS,
        help="Maximum allowed single-lane FTS5 p95 latency in seconds for --scale-check.",
    )
    parser.add_argument(
        "--compare-unfiltered",
        action="store_true",
        help="With --scale-check, also time stopword-long queries without stopword filtering.",
    )
    parser.add_argument(
        "--data-dir",
        type=Path,
        default=None,
        help="Optional directory to store the synthetic corpus (defaults to a temp dir).",
    )
    return parser.parse_args(argv)


def _run_suite(args: argparse.Namespace, data_dir: Path) -> int:
    if args.repeats < 1:
        raise ValueError("--repeats must be positive")
    if args.concurrency_check:
        if args.concurrency < 2:
            raise ValueError("--concurrency-check requires --concurrency >= 2")
        if parse_thread_pairs(args.thread_sweep) != [(4, 1)]:
            raise ValueError("--concurrency-check uses the fixed --thread-sweep 4:1")
        if args.check_rounds < 1:
            raise ValueError("--check-rounds must be positive")
        if args.concurrency_threshold_ms <= 0:
            raise ValueError("--concurrency-threshold-ms must be positive")
        if args.skip_vectors or args.scale_check:
            raise ValueError(
                "--concurrency-check requires vectors; remove --skip-vectors and --scale-check"
            )
    elif args.inline_faiss:
        raise ValueError("--inline-faiss requires --concurrency-check")

    with_vectors = not (args.skip_vectors or args.scale_check)
    gen_start = time.perf_counter()
    registry = generate_corpus(
        data_dir,
        passage_count=args.passages,
        with_vectors=with_vectors,
        passages_per_doc=args.passages_per_doc,
    )
    gen_elapsed = time.perf_counter() - gen_start
    print(
        f"corpus ready: passages={args.passages} vectors={with_vectors} elapsed={gen_elapsed:.2f}s"
    )

    manager = VectorIndexManager(registry, expected_model_id=BENCH_MODEL_ID)
    manager.load_all()

    if args.concurrency_check:
        round_summaries: list[LatencySummary] = []
        for round_index in range(1, args.check_rounds + 1):
            summary = asyncio.run(
                run_workload(
                    registry,
                    manager,
                    label=f"concurrency-round-{round_index}",
                    queries=CONCISE_QUERIES,
                    concurrency=args.concurrency,
                    worker_threads=4,
                    omp_threads=1,
                    model_latency_ms=args.model_latency_ms,
                    vector_enabled=with_vectors,
                    repeats=args.repeats,
                    inline_faiss=args.inline_faiss,
                )
            )
            round_summaries.append(summary)
            print(format_summary(summary))
        aggregate_samples = [
            sample for summary in round_summaries for sample in summary.samples
        ]
        aggregate = summarize_timings(
            label="concurrency-aggregate",
            samples=aggregate_samples,
            concurrency=args.concurrency,
            worker_threads=4,
            omp_threads=1,
            wall_seconds=sum(summary.wall_seconds for summary in round_summaries),
        )
        ok = aggregate.total_p95_ms <= args.concurrency_threshold_ms
        status = "PASS" if ok else "FAIL"
        fault_mode = " inline-faiss" if args.inline_faiss else ""
        print(format_summary(aggregate))
        print(
            f"concurrency-check{fault_mode} {status}: "
            f"threshold={args.concurrency_threshold_ms:.2f}ms "
            f"aggregate_total_p95={aggregate.total_p95_ms:.2f}ms "
            f"rounds={args.check_rounds} samples={aggregate.queries}"
        )
        return 0 if ok else 1

    if args.scale_check:
        concise = asyncio.run(
            run_workload(
                registry,
                manager,
                label="scale-concise",
                queries=CONCISE_QUERIES,
                concurrency=1,
                worker_threads=4,
                omp_threads=1,
                model_latency_ms=0.0,
                vector_enabled=False,
                repeats=args.repeats,
            )
        )
        long_sw = asyncio.run(
            run_workload(
                registry,
                manager,
                label="scale-stopword-long",
                queries=STOPWORD_LONG_QUERIES,
                concurrency=1,
                worker_threads=4,
                omp_threads=1,
                model_latency_ms=0.0,
                vector_enabled=False,
                repeats=args.repeats,
            )
        )
        print(format_summary(concise))
        print(format_summary(long_sw))
        if args.compare_unfiltered:
            unfiltered = asyncio.run(
                run_workload(
                    registry,
                    manager,
                    label="scale-stopword-long-unfiltered",
                    queries=STOPWORD_LONG_QUERIES,
                    concurrency=1,
                    worker_threads=4,
                    omp_threads=1,
                    model_latency_ms=0.0,
                    vector_enabled=False,
                    strip_stopwords=False,
                    repeats=args.repeats,
                )
            )
            print(format_summary(unfiltered))
        threshold_ms = args.scale_threshold_s * 1000.0
        ok = concise.fts_p95_ms <= threshold_ms and long_sw.fts_p95_ms <= threshold_ms
        status = "PASS" if ok else "FAIL"
        print(
            f"scale-check {status}: threshold={threshold_ms:.1f}ms "
            f"concise_fts_p95={concise.fts_p95_ms:.2f}ms "
            f"stopword_long_fts_p95={long_sw.fts_p95_ms:.2f}ms"
        )
        return 0 if ok else 1

    pairs = parse_thread_pairs(args.thread_sweep)
    for workers, omp in pairs:
        single = asyncio.run(
            run_workload(
                registry,
                manager,
                label=f"single-{workers}x{omp}",
                queries=CONCISE_QUERIES,
                concurrency=1,
                worker_threads=workers,
                omp_threads=omp,
                model_latency_ms=args.model_latency_ms,
                vector_enabled=with_vectors,
                repeats=args.repeats,
            )
        )
        print(format_summary(single))
        if args.concurrency > 1:
            concurrent = asyncio.run(
                run_workload(
                    registry,
                    manager,
                    label=f"conc{args.concurrency}-{workers}x{omp}",
                    queries=CONCISE_QUERIES,
                    concurrency=args.concurrency,
                    worker_threads=workers,
                    omp_threads=omp,
                    model_latency_ms=args.model_latency_ms,
                    vector_enabled=with_vectors,
                    repeats=args.repeats,
                )
            )
            print(format_summary(concurrent))
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    """CLI entry point."""
    args = parse_args(argv)
    if args.data_dir is not None:
        return _run_suite(args, args.data_dir)
    with tempfile.TemporaryDirectory(prefix="lss-bench-") as tmp:
        return _run_suite(args, Path(tmp))


if __name__ == "__main__":
    raise SystemExit(main())
