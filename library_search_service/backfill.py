"""Asynchronous vector backfill triggered by committed document writes."""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
import logging
from typing import AsyncIterator, Literal
import uuid

import numpy as np

from library_search_service.model_client import ModelClient, ModelUnavailable
from library_search_service.runner import BlockingWorkRunner
from library_search_service.storage.index_manager import VectorIndexManager
from library_search_service.storage.library import PendingPassage
from library_search_service.storage.vectors import persist_backfill, persist_rebuild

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
        self._rebuild_tasks: dict[str, asyncio.Task[None]] = {}
        self._active_operations: dict[str, str] = {}
        self._condition = asyncio.Condition()
        self._dirty: set[str] = set()
        self._writers: dict[str, int] = {}

    def active_operations(self) -> dict[str, str]:
        """Return currently running rebuild operation ids by library label."""
        return dict(self._active_operations)

    async def rebuild(self, label: str) -> tuple[str, Literal["queued", "running"]]:
        """Schedule a full vector rebuild for one existing library label."""
        await self.runner.run_blocking(self._ensure_exists, label)
        async with self._condition:
            existing_id = self._active_operations.get(label)
            existing_task = self._rebuild_tasks.get(label)
            if existing_id is not None and existing_task is not None and not existing_task.done():
                return existing_id, "running"
            operation_id = uuid.uuid4().hex
            self._active_operations[label] = operation_id
            self._rebuild_tasks[label] = asyncio.create_task(self._run_rebuild(label))
            return operation_id, "queued"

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
        while True:
            tasks = [
                task
                for task in (*self._tasks.values(), *self._rebuild_tasks.values())
                if not task.done()
            ]
            if not tasks:
                return
            await asyncio.gather(*tasks, return_exceptions=True)

    async def _run_rebuild(self, label: str) -> None:
        try:
            async with self._condition:
                await self._condition.wait_for(lambda: not self._writers.get(label))
            passages, file_id = await self.runner.run_blocking(self._all_vector_enabled, label)
            if passages:
                embeddings = await self.client.embed([row.content for row in passages])
            else:
                embeddings = np.empty((0, 0), dtype=np.float32)
            await self.runner.run_blocking(
                self.manager.write,
                [label],
                persist_rebuild,
                self.registry,
                label,
                passages,
                embeddings,
                self.client.config.embed_model,
                file_id,
            )
        except (ModelUnavailable, OSError, RuntimeError, ValueError) as exc:
            logger.warning("Vector rebuild failed for library %s: %s", label, type(exc).__name__)
        finally:
            async with self._condition:
                self._active_operations.pop(label, None)
                self._rebuild_tasks.pop(label, None)
            try:
                has_pending = await self.runner.run_blocking(self._pending, label)
            except (FileNotFoundError, OSError):
                has_pending = False
            if has_pending:
                await self.schedule(label, only_if_idle=True)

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

    def _all_vector_enabled(self, label: str) -> tuple[list[PendingPassage], tuple[int, int]]:
        store = self.registry.open(label, create=False, read_only=True)
        try:
            stat = store.path.stat()
            return store.list_vector_enabled_passages(), (stat.st_dev, stat.st_ino)
        finally:
            store.close()

    def _ensure_exists(self, label: str) -> None:
        store = self.registry.open(label, create=False, read_only=True)
        store.close()
