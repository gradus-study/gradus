"""Unit tests for the library search service benchmark harness."""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from library_search_service import benchmark
from library_search_service.storage.index_manager import VectorIndexManager

pytestmark = pytest.mark.no_account


def test_percentile_and_summary_formatting() -> None:
    assert benchmark.percentile([], 0.95) == 0.0
    assert benchmark.percentile([10.0, 30.0, 20.0, 40.0], 0.50) == 20.0
    assert benchmark.percentile([10.0, 30.0, 20.0, 40.0], 0.95) == 40.0

    samples = [
        benchmark.StageTimings(
            total_seconds=0.02, fts_seconds=0.005, faiss_seconds=0.003, model_seconds=0.01
        ),
        benchmark.StageTimings(
            total_seconds=0.04, fts_seconds=0.008, faiss_seconds=0.004, model_seconds=0.02
        ),
    ]
    summary = benchmark.summarize_timings(
        label="unit",
        samples=samples,
        concurrency=2,
        worker_threads=4,
        omp_threads=1,
        wall_seconds=0.05,
    )
    assert summary.queries == 2
    assert summary.total_p50_ms == pytest.approx(20.0)
    assert summary.total_p95_ms == pytest.approx(40.0)
    assert summary.fts_p95_ms == pytest.approx(8.0)
    assert summary.faiss_p95_ms == pytest.approx(4.0)
    assert summary.model_p95_ms == pytest.approx(20.0)
    assert summary.qps == pytest.approx(40.0)
    rendered = benchmark.format_summary(summary)
    assert "[unit]" in rendered
    assert "workers=4 omp=1" in rendered


def test_parse_thread_pairs_validation() -> None:
    assert benchmark.parse_thread_pairs("4:1, 4:2, 8:1,") == [(4, 1), (4, 2), (8, 1)]
    for bad in ("", "4", "0:1", "4:-1", "a:b"):
        with pytest.raises(ValueError):
            benchmark.parse_thread_pairs(bad)


def test_generate_corpus_rejects_non_positive_count(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="positive"):
        benchmark.generate_corpus(tmp_path / "empty", passage_count=0)


def test_workload_with_vectors_and_stage_timings(tmp_path: Path) -> None:
    registry = benchmark.generate_corpus(
        tmp_path / "with-vec",
        passage_count=20,
        with_vectors=True,
        passages_per_doc=10,
        backfill_batch_size=12,
        dimensions=benchmark.EMBED_DIMENSIONS,
    )
    manager = VectorIndexManager(registry, expected_model_id=benchmark.BENCH_MODEL_ID)
    manager.load_all()

    summary = asyncio.run(
        benchmark.run_workload(
            registry,
            manager,
            label="vec-conc2",
            queries=benchmark.CONCISE_QUERIES[:2],
            concurrency=2,
            worker_threads=2,
            omp_threads=1,
            model_latency_ms=0.0,
            vector_enabled=True,
            warmup=1,
            repeats=1,
        )
    )
    assert summary.queries == 2
    assert summary.total_p95_ms >= 0.0
    assert summary.fts_p95_ms >= 0.0
    assert summary.faiss_p95_ms >= 0.0
    assert summary.model_p95_ms >= 0.0


def test_cli_sweep_and_scale_check(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    exit_sweep = benchmark.main(
        [
            "--passages",
            "16",
            "--passages-per-doc",
            "8",
            "--concurrency",
            "2",
            "--thread-sweep",
            "2:1",
            "--model-latency-ms",
            "0",
            "--repeats",
            "1",
            "--skip-vectors",
        ]
    )
    assert exit_sweep == 0
    sweep_out = capsys.readouterr().out
    assert "corpus ready:" in sweep_out
    assert "[single-2x1]" in sweep_out
    assert "[conc2-2x1]" in sweep_out

    exit_scale = benchmark.main(
        [
            "--passages",
            "16",
            "--passages-per-doc",
            "8",
            "--repeats",
            "1",
            "--scale-check",
            "--compare-unfiltered",
            "--scale-threshold-s",
            "5.0",
            "--data-dir",
            str(tmp_path / "scale"),
        ]
    )
    assert exit_scale == 0
    scale_out = capsys.readouterr().out
    assert "[scale-concise]" in scale_out
    assert "[scale-stopword-long]" in scale_out
    assert "[scale-stopword-long-unfiltered]" in scale_out
    assert "workers=4 omp=1" in scale_out
    # Both filtered and unfiltered runs go through the shared TimingRunner path.
    unfiltered_line = next(
        line for line in scale_out.splitlines() if "[scale-stopword-long-unfiltered]" in line
    )
    assert "workers=4 omp=1" in unfiltered_line
    assert "fts p50=" in unfiltered_line
    assert "scale-check PASS:" in scale_out


@pytest.mark.parametrize(
    ("threshold", "expected_exit", "expected_status"),
    [(10000.0, 0, "PASS"), (0.0001, 1, "FAIL")],
)
def test_cli_concurrency_check_enforces_aggregate_threshold(
    threshold: float,
    expected_exit: int,
    expected_status: str,
    capsys: pytest.CaptureFixture[str],
) -> None:
    exit_code = benchmark.main(
        [
            "--passages",
            "16",
            "--passages-per-doc",
            "8",
            "--concurrency",
            "4",
            "--thread-sweep",
            "4:1",
            "--repeats",
            "1",
            "--check-rounds",
            "2",
            "--concurrency-check",
            "--concurrency-threshold-ms",
            str(threshold),
            "--inline-faiss",
        ]
    )
    output = capsys.readouterr().out
    assert exit_code == expected_exit
    assert f"concurrency-check inline-faiss {expected_status}:" in output
    assert "samples=16" in output


@pytest.mark.parametrize("disabled_vector_option", ["--skip-vectors", "--scale-check"])
def test_cli_concurrency_check_rejects_disabled_vectors(
    disabled_vector_option: str, tmp_path: Path
) -> None:
    with pytest.raises(ValueError, match="--concurrency-check requires vectors"):
        benchmark.main(
            [
                "--passages",
                "16",
                "--concurrency",
                "4",
                "--thread-sweep",
                "4:1",
                "--concurrency-check",
                disabled_vector_option,
                "--data-dir",
                str(tmp_path / "rejected"),
            ]
        )


@pytest.mark.parametrize(
    ("options", "message"),
    [
        (["--repeats", "0"], "--repeats must be positive"),
        (
            ["--concurrency-check", "--concurrency", "1"],
            "--concurrency-check requires --concurrency >= 2",
        ),
        (
            ["--concurrency-check", "--thread-sweep", "2:1"],
            "--concurrency-check uses the fixed --thread-sweep 4:1",
        ),
        (
            ["--concurrency-check", "--thread-sweep", "4:1", "--check-rounds", "0"],
            "--check-rounds must be positive",
        ),
        (
            [
                "--concurrency-check",
                "--thread-sweep",
                "4:1",
                "--concurrency-threshold-ms",
                "0",
            ],
            "--concurrency-threshold-ms must be positive",
        ),
        (["--inline-faiss"], "--inline-faiss requires --concurrency-check"),
    ],
)
def test_cli_rejects_invalid_concurrency_check_parameters(
    options: list[str], message: str
) -> None:
    with pytest.raises(ValueError, match=message):
        benchmark.main(["--passages", "16", *options])


def test_timing_runner_applies_strip_stopwords_during_warmup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    registry = benchmark.generate_corpus(
        tmp_path / "warmup", passage_count=8, with_vectors=False, passages_per_doc=8
    )
    manager = VectorIndexManager(registry, expected_model_id=benchmark.BENCH_MODEL_ID)
    manager.load_all()
    seen: list[bool] = []
    original = benchmark.recall.keyword

    def spy(*args: object, strip_stopwords: bool = True, **kwargs: object):
        seen.append(strip_stopwords)
        return original(*args, strip_stopwords=strip_stopwords, **kwargs)

    monkeypatch.setattr(benchmark.recall, "keyword", spy)
    asyncio.run(
        benchmark.run_workload(
            registry,
            manager,
            label="warmup-check",
            queries=benchmark.STOPWORD_LONG_QUERIES[:1],
            concurrency=1,
            worker_threads=2,
            omp_threads=1,
            model_latency_ms=0.0,
            vector_enabled=False,
            strip_stopwords=False,
            warmup=1,
            repeats=1,
        )
    )
    # Both warmup (timings is None) and timed call must pass strip_stopwords=False.
    assert seen == [False, False]
