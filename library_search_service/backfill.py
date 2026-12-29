"""Asynchronous vector backfill triggered by committed document writes."""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
import logging
from typing import AsyncIterator

from library_search_service.model_client import ModelClient, ModelUnavailable
from library_search_service.runner import BlockingWorkRunner
from library_search_service.storage.index_manager import VectorIndexManager
from library_search_service.storage.library import PendingPassage
from library_search_service.storage.vectors import persist_backfill

logger = logging.getLogger(__name__)


class BackfillCoordinator:
    """Coalesce one label's pending passages into one background run."""

    def __init__(
        self, manager: VectorIndexManager, runner: BlockingWorkRunner, client: ModelClient
    ) -> None:
        self.manager = manager
        self.registry = manager.registry
        self.runner = runner
        self.client = client
        self._tasks: dict[str, asyncio.Task[None]] = {}
        self._condition = asyncio.Condition()
        self._dirty: set[str] = set()
        self._writers: dict[str, int] = {}

    @asynccontextmanager
    async def writing(self, label: str) -> AsyncIterator[None]:
        """Let writes already in flight join the next pending snapshot without a timer."""
        async with self._condition:
            self._writers[label] = self._writers.get(label, 0) + 1
        try:
            yield
        finally:
            async with self._condition:
                self._writers[label] -= 1
                self._condition.notify_all()

    async def schedule(self, label: str, *, only_if_idle: bool = False) -> None:
        async with self._condition:
            task = self._tasks.get(label)
            if only_if_idle and task is not None and not task.done():
                return
            self._dirty.add(label)
            if task is None or task.done():
                self._tasks[label] = asyncio.create_task(self._run(label))

    async def schedule_pending(self) -> None:
        for label in await self.runner.run_blocking(self.registry.labels):
            if await self.runner.run_blocking(self._pending, label):
                await self.schedule(label, only_if_idle=True)

    async def close(self) -> None:
        tasks = list(self._tasks.values())
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)

    async def _run(self, label: str) -> None:
        while True:
            async with self._condition:
                await self._condition.wait_for(lambda: not self._writers.get(label))
                self._dirty.discard(label)
            try:
                pending = await self.runner.run_blocking(self._pending, label)
                if pending:
                    embeddings = await self.client.embed([row.content for row in pending])
                    await self.runner.run_blocking(
                        self.manager.write,
                        [label],
                        persist_backfill,
                        self.registry,
                        label,
                        pending,
                        embeddings,
                        self.client.config.embed_model,
                    )
            except (ModelUnavailable, OSError, RuntimeError, ValueError) as exc:
                logger.warning(
                    "Vector backfill failed for library %s: %s", label, type(exc).__name__
                )
            async with self._condition:
                if label not in self._dirty:
                    return

    def _pending(self, label: str) -> list[PendingPassage]:
        store = self.registry.open(label, create=False, read_only=True)
        try:
            return store.list_pending_passages()
        finally:
            store.close()
