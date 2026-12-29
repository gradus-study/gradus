"""Bounded execution for blocking native library operations."""

from __future__ import annotations

import asyncio
from concurrent.futures import ThreadPoolExecutor
from functools import partial
from typing import Callable, TypeVar

T = TypeVar("T")


class BlockingWorkRunner:
    """Own the bounded worker pool used by blocking FAISS and storage calls."""

    def __init__(self, workers: int, omp_threads: int) -> None:
        import faiss

        # OpenMP limits are thread-local, so each worker must apply the operator's limit.
        self._executor = ThreadPoolExecutor(
            max_workers=workers,
            thread_name_prefix="library-search",
            initializer=faiss.omp_set_num_threads,
            initargs=(omp_threads,),
        )

    async def run_blocking(self, function: Callable[..., T], *args: object) -> T:
        """Run blocking work outside the event loop and return its result."""
        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(self._executor, partial(function, *args))

    def close(self) -> None:
        """Wait for submitted work and release worker threads."""
        self._executor.shutdown(wait=True, cancel_futures=True)
