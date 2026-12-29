"""Operator configuration for the library search service."""

from __future__ import annotations

from dataclasses import dataclass
import os
from pathlib import Path


@dataclass(frozen=True)
class Settings:
    """Validated values supplied by the service operator."""

    token: str
    worker_threads: int
    omp_threads: int
    data_directory: Path
    bm25_cache_indexes: int
    bm25_cache_terms: int
    bm25_cache_bytes: int

    @classmethod
    def from_environment(cls) -> Settings:
        """Read required auth and positive worker limits from the process environment."""
        token = os.environ.get("LIBRARY_SEARCH_TOKEN", "")
        if not token:
            raise ValueError("LIBRARY_SEARCH_TOKEN must be configured")
        return cls(
            token=token,
            data_directory=Path(
                os.environ.get("LIBRARY_SEARCH_DATA_DIR", "/var/lib/library-search")
            ).resolve(),
            # Operator configuration; defaults remain provisional until the first load test.
            worker_threads=_positive_int("LIBRARY_SEARCH_WORKER_THREADS", "4"),
            omp_threads=_positive_int("LIBRARY_SEARCH_OMP_THREADS", "1"),
            bm25_cache_indexes=_positive_int("LIBRARY_SEARCH_BM25_CACHE_INDEXES", "16"),
            bm25_cache_terms=_positive_int("LIBRARY_SEARCH_BM25_CACHE_TERMS", "512"),
            bm25_cache_bytes=_positive_int(
                "LIBRARY_SEARCH_BM25_CACHE_BYTES", str(64 * 1024 * 1024)
            ),
        )


def _positive_int(name: str, default: str) -> int:
    """Parse an operator-configured positive integer."""
    raw = os.environ.get(name, default)
    try:
        value = int(raw)
    except ValueError as exc:
        raise ValueError(f"{name} must be a positive integer") from exc
    if value < 1:
        raise ValueError(f"{name} must be a positive integer")
    return value
