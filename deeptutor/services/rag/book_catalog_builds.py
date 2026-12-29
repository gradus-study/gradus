"""Shared, bounded per-document book catalog builds.

The reader route and the pre-build scheduler both go through this registry,
so a background build never bypasses the reader's concurrency cap.
"""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

import asyncio
import contextvars
import logging
import threading
import time
from typing import Any, Callable

logger = logging.getLogger(__name__)


class BookCatalogBusyError(TimeoutError):
    """Every build slot is taken; the caller may wait and retry unchanged.

    Distinct from a build-deadline timeout: waiting for a slot is not a failed
    attempt, so schedulers retry the same document without spending one of
    their bounded attempts.
    """


class BookCatalogBuilds:
    """One in-flight catalog build per (KB location, name, document), per process.

    A reader retry can arrive while the first build is still running (the
    first request timed out but the server did not stop working). Callers
    share that one worker through a registry keyed by the resolved library
    root, the library name and the document key. Another document of the same
    library starts its own build, because ``document_sections`` reads only the
    requested book. The entry is dropped as soon as the build finishes, so a
    later request starts a fresh build rather than caching a result.

    A fresh per-document TOC file answers before any worker is started, so a
    reader whose book was pre-built never occupies a slot.

    The registry caps concurrent workers at ``MAX_CONCURRENT_BUILDS``. A slot
    stays taken until the worker thread really returns, not until a waiter's
    timeout expires: ``asyncio.to_thread`` cannot cancel a thread that has
    already started, so releasing the slot at the deadline would let retries
    stack extra threads on top of a slow build. A timed-out waiter leaves the
    shared task registered, and a retry for the same key joins that task.

    The registry is process-local: a multi-worker server can still run one
    build per worker for the same book.

    A thread cannot be killed from the loop, so a build that never returns
    would hold its slot forever. After ``BUILD_HARD_DEADLINE_SECONDS`` the
    registry abandons the worker instead: the slot and the key are released
    and a warning is logged once, while the orphaned thread's eventual result
    is discarded because no waiter is attached to it any more.

    The best-effort page count runs through the same registry on its own
    smaller bound, so a burst of reader requests cannot spawn an unbounded
    number of short-lived threads. It is abandoned by the same hard-deadline
    machinery, so a read wedged on a stuck disk handle cannot hold all eight
    page-count slots and degrade every book to ``max_page``.
    """

    RETRY_AFTER_SECONDS = 10
    # Catalog builds are CPU/disk heavy. Each one runs on its own worker
    # thread, and this cap keeps a burst of readers from spawning unbounded
    # threads. The startup sweep shares this limit.
    MAX_CONCURRENT_BUILDS = 4
    # Page counts only read one small JSON file; a few more may run at once,
    # but the count stays bounded so a page-count burst cannot stack threads.
    MAX_CONCURRENT_PAGE_COUNTS = 8
    # Freshness hits are one small SQLite row plus one JSON file, but a burst
    # of readers must not spawn an unbounded number of default-executor
    # threads. The reads run through ``asyncio.to_thread`` under this bound.
    MAX_CONCURRENT_CACHE_READS = 8
    # Background prebuilds never take the last build slot: a reader always
    # has one free when it asks. With a single slot the background work can
    # still run, because reserving it would mean never building anything.
    BACKGROUND_RESERVED_SLOTS = 1
    # Generous relative to ``BUILD_TIMEOUT_SECONDS`` (60s): a build that runs
    # this long is wedged, not slow, and must not poison the registry forever.
    BUILD_HARD_DEADLINE_SECONDS = 600.0
    # A page count reads one small JSON file; the route only waits
    # ``PAGE_COUNT_TIMEOUT_SECONDS`` (5s). A read still running after this
    # bound is wedged on a stuck handle, not slow, and must give its slot back.
    PAGE_COUNT_HARD_DEADLINE_SECONDS = 60.0

    _process_default: "BookCatalogBuilds | None" = None

    class _Entry:
        """One in-flight worker plus the state needed to reclaim its slot."""

        __slots__ = ("task", "started_at", "kb_name", "document_key", "abandoned", "owner")

        def __init__(
            self,
            task: asyncio.Task[Any],
            kb_name: str,
            document_key: str,
            *,
            owner: str = "build",
        ) -> None:
            self.task = task
            self.started_at = time.monotonic()
            self.kb_name = kb_name
            self.document_key = document_key
            self.abandoned = False
            self.owner = owner

    def __init__(self) -> None:
        self._running: dict[tuple[str, str, str], BookCatalogBuilds._Entry] = {}
        self._active = 0
        self._page_counts = 0
        self._page_count_runs: dict[int, BookCatalogBuilds._Entry] = {}
        self._next_page_count_key = 0
        self._cache_gate: asyncio.Semaphore | None = None
        self._cache_gate_loop: asyncio.AbstractEventLoop | None = None

    @classmethod
    def of(cls, app: Any) -> "BookCatalogBuilds":
        """The registry bound to one FastAPI app (one per server process)."""
        builds = getattr(app.state, "book_catalog_builds", None)
        if not isinstance(builds, cls):
            builds = cls()
            app.state.book_catalog_builds = builds
        return builds

    @classmethod
    def bind_process(cls, builds: "BookCatalogBuilds") -> None:
        """Make one app registry the background scheduler's registry."""
        cls._process_default = builds

    @classmethod
    def process(cls) -> "BookCatalogBuilds":
        """The process registry background work submits to."""
        if cls._process_default is None:
            cls._process_default = cls()
        return cls._process_default

    def idle_slots(self) -> int:
        """Free worker slots, read by the low-priority sweep before it starts."""
        return max(0, self.MAX_CONCURRENT_BUILDS - self._active)

    def background_idle_slots(self) -> int:
        """Free slots background work may use without taking the reader's last."""
        reserved = min(
            self.BACKGROUND_RESERVED_SLOTS,
            max(0, self.MAX_CONCURRENT_BUILDS - 1),
        )
        return max(0, self.idle_slots() - reserved)

    async def build(
        self,
        resource: Any,
        document_key: str,
        *,
        timeout: float,
        background: bool = False,
    ) -> Any:
        """The catalog for one document, joining a build already in flight."""
        cached = await self.read_cached(resource, document_key)
        if cached is not None:
            return cached

        # Library names repeat across users, so the persisted location has to
        # be part of the key; otherwise a second user opening its same-named
        # KB joins this build and reads another account's chapter tree.
        key = (str(resource.base_dir), str(resource.name), document_key)
        self._expire_stale()
        entry = self._running.get(key)
        if entry is not None and entry.task.done():
            # The done callback may not have run yet. A request that arrives
            # after completion starts a fresh build instead of reusing a
            # result the registry deliberately does not cache.
            self._forget(key, entry)
            entry = None
        if entry is None:
            self._prune_finished()
            if self._active >= self.MAX_CONCURRENT_BUILDS or (
                background and self.background_idle_slots() < 1
            ):
                raise BookCatalogBusyError(
                    "The catalog build limit is reached; retry after an in-flight build finishes."
                )
            task = asyncio.ensure_future(self._run_build(resource, document_key))
            entry = self._Entry(task, str(resource.name), document_key)
            self._running[key] = entry
            self._active += 1
            task.add_done_callback(lambda _done, key=key, entry=entry: self._forget(key, entry))
        # ``asyncio.wait`` never cancels the shared task. The worker thread
        # keeps running and owns its slot until it returns, and a retry for
        # the same key joins this task instead of stacking another thread.
        # The wait is also bounded by the hard deadline, so a waiter that
        # asked for longer still gives up when the build is abandoned.
        hard_remaining = entry.started_at + self.BUILD_HARD_DEADLINE_SECONDS - time.monotonic()
        done, _pending = await asyncio.wait(
            {entry.task},
            timeout=max(0.0, min(timeout, hard_remaining)),
        )
        if not done or entry.abandoned:
            self._expire_stale()
            raise TimeoutError("The catalog build did not finish before the request deadline.")
        return entry.task.result()

    async def read_cached(self, resource: Any, document_key: str) -> Any:
        """Read the persisted TOC on a worker thread, bounded.

        A freshness hit is disk work (SQLite open + ``GROUP BY``, parse
        signature and catalog JSON reads). Running it on the loop would stall
        every other coroutine while the startup sweep walks many books, so it
        uses the registry's private daemon-thread helper (the same one the
        build and listing paths use). The bound keeps a reader burst from
        spawning an unbounded number of threads.
        """
        gate = self._cache_read_gate()
        async with gate:
            return await self._run_in_thread(self._cached, resource, document_key)

    def _cache_read_gate(self) -> asyncio.Semaphore:
        """The per-loop gate for bounded persisted-catalog reads."""
        loop = asyncio.get_running_loop()
        if self._cache_gate is None or self._cache_gate_loop is not loop:
            self._cache_gate = asyncio.Semaphore(self.MAX_CONCURRENT_CACHE_READS)
            self._cache_gate_loop = loop
        return self._cache_gate

    @classmethod
    def _cached(cls, resource: Any, document_key: str) -> Any:
        """A fresh persisted TOC, read before any worker slot is taken."""
        from deeptutor.services.rag.pipelines.library_search.book_catalog import (
            TreeCatalogBuilder,
        )

        return TreeCatalogBuilder.cached_document_sections(resource, document_key)

    async def _run_build(self, resource: Any, document_key: str) -> Any:
        """Build one document's catalog in a worker thread."""
        from deeptutor.services.rag.pipelines.library_search.book_catalog import (
            TreeCatalogBuilder,
        )

        return await self._run_in_thread(
            TreeCatalogBuilder.document_sections,
            resource,
            document_key,
        )

    @classmethod
    async def _run_in_thread(cls, call: Callable[..., Any], *args: Any) -> Any:
        """Await one synchronous catalog read on a private daemon thread.

        ``asyncio.to_thread`` runs on the loop's shared default executor,
        whose threads cannot be cancelled either. A private thread keeps
        catalog work out of that pool and lets the registry treat thread
        completion as the build's real lifetime. The worker resolves an
        ``asyncio.Future`` through ``loop.call_soon_threadsafe`` instead of
        being polled: the loop sleeps until the thread really finishes, and a
        worker that outlives a closed loop drops its result instead of
        touching a dead loop.
        """
        loop = asyncio.get_running_loop()
        future: asyncio.Future[Any] = loop.create_future()
        # ``to_thread`` copies the caller's context into the worker; keep that
        # behaviour so helpers that read context variables still see them.
        context = contextvars.copy_context()

        def settle(kind: str, value: Any) -> None:
            """Run on the loop thread: hand the worker result to the waiter."""
            if future.done():
                return
            if kind == "error":
                future.set_exception(value)
            else:
                future.set_result(value)

        def deliver(kind: str, value: Any) -> None:
            """Run on the worker thread: schedule delivery onto the loop."""
            try:
                loop.call_soon_threadsafe(settle, kind, value)
            except RuntimeError:
                # The loop closed while the worker was still running; the
                # result is simply dropped.
                pass

        def work() -> None:
            try:
                value = context.run(call, *args)
            except BaseException as exc:
                deliver("error", exc)
            else:
                deliver("value", value)

        threading.Thread(
            target=work,
            name="book-catalog-worker",
            daemon=True,
        ).start()
        return await future

    async def page_count(
        self,
        resource: Any,
        document_key: str,
        source_digest: str,
        *,
        timeout: float,
    ) -> Any:
        """The physical page count, on the same bounded registry.

        Best effort: when the small page-count bound is reached the caller
        gets ``TimeoutError`` and falls back to the last searchable page. The
        slot is held until the worker really returns, so a burst cannot stack
        threads behind a slow disk; a worker past its hard deadline is
        abandoned with the build machinery, and its late result is dropped.
        """
        from deeptutor.services.rag.library_search_readers import read_document_page_count
        from deeptutor.services.rag.pipelines.library_search.book_catalog import TreeCatalogBuilder

        directory = TreeCatalogBuilder._kb_dir(resource)
        if directory is None:
            return None
        self._expire_stale()
        if self._page_counts >= self.MAX_CONCURRENT_PAGE_COUNTS:
            raise TimeoutError(
                "The page-count limit is reached; retry after an in-flight read finishes."
            )
        task = asyncio.ensure_future(
            self._run_in_thread(
                read_document_page_count,
                directory,
                document_key,
                source_digest,
            )
        )
        key = self._next_page_count_key
        self._next_page_count_key += 1
        entry = self._Entry(task, str(resource.name), document_key, owner="page_count")
        self._page_count_runs[key] = entry
        self._page_counts += 1
        task.add_done_callback(lambda _done, key=key, entry=entry: self._forget(key, entry))
        # The wait is also bounded by the hard deadline, so a waiter cannot
        # outlive a worker the registry is about to abandon.
        hard_remaining = (
            entry.started_at + self.PAGE_COUNT_HARD_DEADLINE_SECONDS - time.monotonic()
        )
        done, _pending = await asyncio.wait(
            {entry.task},
            timeout=max(0.0, min(timeout, hard_remaining)),
        )
        if not done or entry.abandoned:
            self._expire_stale()
            raise TimeoutError("The page count did not finish before the request deadline.")
        return entry.task.result()

    def _prune_finished(self) -> None:
        """Reclaim slots from tasks whose done callback has not run yet."""
        for key, entry in list(self._running.items()):
            if entry.task.done():
                self._forget(key, entry)

    def _expire_stale(self) -> None:
        """Abandon workers older than their hard deadline and free their slots."""
        self._expire_registry(self._running, self.BUILD_HARD_DEADLINE_SECONDS)
        self._expire_registry(self._page_count_runs, self.PAGE_COUNT_HARD_DEADLINE_SECONDS)

    def _expire_registry(
        self,
        running: dict[Any, "BookCatalogBuilds._Entry"],
        hard_deadline: float,
    ) -> None:
        """Expire one registry's workers that outlived ``hard_deadline``."""
        cutoff = time.monotonic() - hard_deadline
        for key, entry in list(running.items()):
            if entry.started_at > cutoff:
                continue
            if entry.task.done():
                # It finished just before its done callback ran; this is a
                # normal completion, not a wedged worker.
                self._forget(key, entry)
                continue
            self._abandon(key, entry)

    def _registry_of(
        self, entry: "BookCatalogBuilds._Entry"
    ) -> dict[Any, "BookCatalogBuilds._Entry"]:
        """The registry an entry belongs to (catalog build or page count)."""
        return self._page_count_runs if entry.owner == "page_count" else self._running

    def _release_slot(self, entry: "BookCatalogBuilds._Entry") -> None:
        """Return the slot an entry holds to the pool it came from."""
        if entry.owner == "page_count":
            self._page_counts -= 1
        else:
            self._active -= 1

    def _abandon(self, key: Any, entry: "BookCatalogBuilds._Entry") -> None:
        """Forget one wedged worker; its eventual result will be dropped."""
        running = self._registry_of(entry)
        if running.get(key) is not entry:
            return
        del running[key]
        entry.abandoned = True
        self._release_slot(entry)
        logger.warning(
            "Abandoning a stuck book %s for KB '%s' document '%s' "
            "after %.0fs; its worker slot is reclaimed.",
            "page count" if entry.owner == "page_count" else "catalog build",
            entry.kb_name,
            entry.document_key,
            time.monotonic() - entry.started_at,
        )
        # The thread cannot be cancelled, but its coroutine can: the worker's
        # late result is then delivered to a cancelled future and dropped.
        entry.task.cancel()
        self._consume(entry.task)

    def _forget(self, key: Any, entry: "BookCatalogBuilds._Entry") -> None:
        """Drop a finished worker and release its slot exactly once."""
        running = self._registry_of(entry)
        if running.get(key) is entry:
            del running[key]
            if not entry.abandoned:
                self._release_slot(entry)
        self._consume(entry.task)

    @staticmethod
    def _consume(task: asyncio.Task[Any]) -> None:
        """Consume a finished task's exception so asyncio does not warn."""
        if task.done() and not task.cancelled():
            task.exception()


class BookCatalogForget:
    """Best-effort removal of a deleted document's persisted reader catalog."""

    @staticmethod
    def forget(kb_name: str, base_dir: Any, document_key: str) -> None:
        """Drop one document's catalog file; deletion never fails on cleanup."""
        from pathlib import Path
        from types import SimpleNamespace

        from deeptutor.services.rag.pipelines.library_search.book_catalog import (
            TreeCatalogBuilder,
        )

        try:
            TreeCatalogBuilder.forget_document_catalog(
                SimpleNamespace(name=str(kb_name), base_dir=Path(base_dir)),
                str(document_key),
            )
        except Exception:  # noqa: BLE001 - a residue file is not worth failing a delete
            logger.debug(
                "could not forget the reader catalog of %r",
                document_key,
                exc_info=True,
            )


__all__ = ["BookCatalogBuilds", "BookCatalogBusyError", "BookCatalogForget"]
