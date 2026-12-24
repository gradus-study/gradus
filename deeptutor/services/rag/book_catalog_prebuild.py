"""Background pre-building of each book's complete reader table of contents.

An ingest schedules the book it just indexed, and startup schedules one
low-priority sweep over the libraries. Both submit through
``BookCatalogBuilds``, so reader requests and the sweep share one worker cap.
``DEEPTUTOR_BOOK_CATALOG_PREBUILD=0`` turns both off.
"""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

import asyncio
import logging
import os
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Sequence

from .book_catalog_builds import BookCatalogBuilds, BookCatalogBusyError

logger = logging.getLogger(__name__)


class BookCatalogPrebuild:
    """Process-wide pre-build scheduler: ingest hooks plus a startup sweep."""

    ENV_VAR = "DEEPTUTOR_BOOK_CATALOG_PREBUILD"
    SWEEP_DELAY_SECONDS = 5.0
    RETRY_SECONDS = 1.0
    MAX_ATTEMPTS = 3
    # One background build waits this long for a free slot before yielding to
    # the next queued book. Waiting is not a build attempt: the queued job is
    # retried later in the same sweep (and stays queued for ingest work).
    SLOT_WAIT_SECONDS = 300.0

    _instance: "BookCatalogPrebuild | None" = None

    class _Job:
        """One queued background build plus the sweep waiters joined to it."""

        __slots__ = ("key", "resource", "document_key", "waiters")

        def __init__(
            self,
            key: tuple[str, str, str],
            resource: Any,
            document_key: str,
        ) -> None:
            self.key = key
            self.resource = resource
            self.document_key = document_key
            self.waiters: list[asyncio.Future[str]] = []

    def __init__(
        self,
        builds: BookCatalogBuilds,
        *,
        loop: asyncio.AbstractEventLoop | None = None,
    ) -> None:
        self.builds = builds
        self._loop = loop
        self._sweep_task: asyncio.Task[Any] | None = None
        self._queue: asyncio.Queue[BookCatalogPrebuild._Job] | None = None
        self._queue_loop: asyncio.AbstractEventLoop | None = None
        self._worker_task: asyncio.Task[Any] | None = None
        self._jobs: dict[tuple[str, str, str], BookCatalogPrebuild._Job] = {}
        self._pending: set[tuple[str, str, str]] = set()
        self._stopped = False

    @classmethod
    def enabled(cls) -> bool:
        """Whether pre-building is on; it defaults to on."""
        value = str(os.environ.get(cls.ENV_VAR, "1")).strip().lower()
        return value not in {"0", "false", "no", "off"}

    @classmethod
    def get(cls) -> "BookCatalogPrebuild":
        """The installed scheduler; a no-sweep default before startup."""
        if cls._instance is None:
            cls._instance = cls(BookCatalogBuilds.process())
        return cls._instance

    @classmethod
    def install(cls, instance: "BookCatalogPrebuild") -> None:
        """Install a scheduler (tests, or a replacement during startup)."""
        cls._instance = instance
        BookCatalogBuilds.bind_process(instance.builds)

    @classmethod
    def reset(cls) -> None:
        """Forget the installed scheduler (tests)."""
        cls._instance = None

    @classmethod
    def start(cls, app: Any) -> "BookCatalogPrebuild":
        """Bind the app registry; the leader schedules the startup sweep.

        Every process installs a scheduler so an ingest in that process still
        pre-builds the book it just indexed. Only the process holding the
        background leader lease calls :meth:`start_leader_sweep`.
        """
        builds = BookCatalogBuilds.of(app)
        instance = cls(builds, loop=asyncio.get_running_loop())
        cls.install(instance)
        return instance

    async def start_leader_sweep(self) -> None:
        """Leader-only hook: schedule the one delayed sweep of this process."""
        try:
            if self.enabled():
                self.start_sweep()
        except Exception:  # noqa: BLE001 - startup must never fail on this
            logger.exception("book catalog prebuild sweep could not be scheduled")

    async def stop_leader_sweep(self) -> None:
        """Cancel only the sweep when leadership moves; ingest builds stay."""
        await self._cancel_sweep()

    async def _cancel_sweep(self) -> None:
        """Cancel the startup sweep without disabling ingest scheduling."""
        task, self._sweep_task = self._sweep_task, None
        if task is not None and not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    def start_sweep(self) -> None:
        """Schedule the one delayed sweep of this process."""
        if self._stopped:
            return
        if self._sweep_task is not None and not self._sweep_task.done():
            return
        loop = self._loop
        if loop is None or not loop.is_running():
            return
        self._sweep_task = loop.create_task(self._delayed_sweep())

    async def stop(self) -> None:
        """Cancel the sweep and the queue at shutdown; a running build finishes."""
        self._stopped = True
        sweep, self._sweep_task = self._sweep_task, None
        worker, self._worker_task = self._worker_task, None
        tasks = [task for task in (sweep, worker) if task is not None]
        for task in tasks:
            if not task.done():
                task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        if self._queue is not None:
            while True:
                try:
                    self._queue.get_nowait()
                except asyncio.QueueEmpty:
                    break
        for job in list(self._jobs.values()):
            self._finish(job, "stopped")
        self._jobs.clear()
        self._pending.clear()

    def schedule(self, resource: Any, document_key: str) -> None:
        """Queue one document's pre-build; safe from ingest worker threads."""
        if self._stopped or not self.enabled() or not str(document_key):
            return
        if not self.builds_catalogs(resource):
            return
        loop = self._loop
        if loop is None:
            try:
                loop = asyncio.get_running_loop()
            except RuntimeError:
                return
            self._loop = loop
        if not loop.is_running():
            return
        key = (str(resource.base_dir), str(resource.name), str(document_key))
        if key in self._pending:
            return
        self._pending.add(key)
        try:
            loop.call_soon_threadsafe(self._enqueue, resource, str(document_key))
        except RuntimeError:
            self._pending.discard(key)

    def _enqueue(self, resource: Any, document_key: str) -> "BookCatalogPrebuild._Job | None":
        """Queue one document on the owning loop, joining an existing job."""
        key = (str(resource.base_dir), str(resource.name), str(document_key))
        if self._stopped:
            self._pending.discard(key)
            return None
        loop = asyncio.get_running_loop()
        self._loop = loop
        job = self._jobs.get(key)
        if job is None:
            job = self._Job(key, resource, document_key)
            self._jobs[key] = job
            self._pending.add(key)
            self._background_queue(loop).put_nowait(job)
            self._ensure_worker(loop)
        return job

    def _background_queue(
        self,
        loop: asyncio.AbstractEventLoop,
    ) -> asyncio.Queue["BookCatalogPrebuild._Job"]:
        """The serialized background queue for this event loop."""
        if self._queue is None or self._queue_loop is not loop:
            self._queue = asyncio.Queue()
            self._queue_loop = loop
        return self._queue

    def _ensure_worker(self, loop: asyncio.AbstractEventLoop) -> None:
        """Start the one queue worker if it is not running."""
        if self._stopped:
            return
        if self._worker_task is None or self._worker_task.done():
            self._worker_task = loop.create_task(self._drain_queue())

    async def _drain_queue(self) -> None:
        """Build queued documents one at a time, waiting for a free slot."""
        assert self._queue is not None
        while True:
            job = await self._queue.get()
            try:
                if self._stopped:
                    self._finish(job, "stopped")
                    continue
                outcome = await self._build_job(job)
                if outcome == "deferred" and not self._stopped:
                    # No slot freed inside the bounded wait. Keep the job
                    # pending and try it again behind the other queued books;
                    # this sweep pass learns that it should retry later.
                    self._release_waiters(job, outcome)
                    self._queue.put_nowait(job)
                    continue
                self._finish(job, outcome)
            except asyncio.CancelledError:
                self._finish(job, "stopped")
                raise
            except Exception:  # noqa: BLE001 - a pre-build never breaks the queue
                logger.debug(
                    "book catalog prebuild failed for %r",
                    job.document_key,
                    exc_info=True,
                )
                self._finish(job, "failed")
            finally:
                self._queue.task_done()

    async def _build_job(self, job: "BookCatalogPrebuild._Job") -> str:
        """Build one queued document, waiting out reader activity between tries."""
        loop = asyncio.get_running_loop()
        busy_deadline = loop.time() + max(0.0, float(self.SLOT_WAIT_SECONDS))
        attempts = 0
        while not self._stopped:
            if not await self._wait_for_background_slot():
                return "deferred"
            try:
                await self.builds.build(
                    job.resource,
                    job.document_key,
                    timeout=self._build_timeout(),
                    background=True,
                )
                return "built"
            except BookCatalogBusyError:
                # A reader took the slot between the check and the build.
                # Waiting for a slot is never one of the bounded attempts.
                if loop.time() >= busy_deadline:
                    return "deferred"
                await asyncio.sleep(self.RETRY_SECONDS)
            except TimeoutError:
                attempts += 1
                if attempts >= self.MAX_ATTEMPTS:
                    return "timed_out"
                await asyncio.sleep(self.RETRY_SECONDS)
            except FileNotFoundError:
                return "skipped"
            except Exception:  # noqa: BLE001 - a pre-build never breaks its caller
                logger.debug(
                    "book catalog prebuild failed for %r",
                    job.document_key,
                    exc_info=True,
                )
                return "failed"
        return "stopped"

    async def _wait_for_background_slot(self) -> bool:
        """Wait, bounded, until background work may start without stranding readers."""
        loop = asyncio.get_running_loop()
        deadline = loop.time() + max(0.0, float(self.SLOT_WAIT_SECONDS))
        while not self._stopped:
            if self.builds.background_idle_slots() >= 1:
                return True
            remaining = deadline - loop.time()
            if remaining <= 0:
                return False
            await asyncio.sleep(min(max(self.RETRY_SECONDS, 0.0), remaining))
        return False

    def _finish(self, job: "BookCatalogPrebuild._Job", outcome: str) -> None:
        """Drop a finished job and hand its outcome to every joined sweep."""
        if self._jobs.get(job.key) is job:
            del self._jobs[job.key]
        self._pending.discard(job.key)
        self._release_waiters(job, outcome)

    @staticmethod
    def _release_waiters(job: "BookCatalogPrebuild._Job", outcome: str) -> None:
        """Resolve the sweep futures joined to one queue pass."""
        for waiter in job.waiters:
            if not waiter.done():
                waiter.set_result(outcome)
        job.waiters.clear()

    async def _submit(self, resource: Any, document_key: str) -> str:
        """Queue one sweep document and wait for this pass's outcome."""
        job = self._enqueue(resource, document_key)
        if job is None:
            return "stopped"
        waiter: asyncio.Future[str] = asyncio.get_running_loop().create_future()
        job.waiters.append(waiter)
        return await waiter

    async def _delayed_sweep(self) -> None:
        await asyncio.sleep(self.SWEEP_DELAY_SECONDS)
        await self.sweep()

    async def sweep(self, resources: Sequence[Any] | None = None) -> None:
        """Build missing/stale per-document TOCs one at a time.

        The sweep and ingest hooks share one serialized background queue, so
        one build runs at a time and background work never takes the reader's
        last slot. A book whose slot wait ran out is retried once more at the
        end of the same sweep instead of being abandoned until a restart.
        """
        if not self.enabled() or self._stopped:
            return
        # The library walk is a directory scan over every account
        # workspace; keep it off the event loop like the per-library listing.
        values = (
            list(resources)
            if resources is not None
            else await self.builds._run_in_thread(self.library_resources)
        )
        from deeptutor.services.rag.pipelines.cheap_first.book_catalog import (
            TreeCatalogBuilder,
        )

        deferred: list[tuple[Any, str]] = []
        for resource in values:
            if not self.builds_catalogs(resource):
                continue
            try:
                # One small index listing per library; the expensive part is
                # the build, which always runs on the bounded worker registry.
                keys = await self.builds._run_in_thread(
                    TreeCatalogBuilder.document_keys,
                    resource,
                )
            except Exception:  # noqa: BLE001 - skip one unreadable library
                logger.debug("book catalog sweep listing failed", exc_info=True)
                continue
            for document_key in keys:
                if self._stopped:
                    return
                if await self._submit(resource, document_key) == "deferred":
                    deferred.append((resource, document_key))
        for resource, document_key in deferred:
            if self._stopped:
                return
            await self._submit(resource, document_key)

    @staticmethod
    def _build_timeout() -> float:
        from deeptutor.services.rag.pipelines.cheap_first.book_catalog import (
            TreeCatalogBuilder,
        )

        return TreeCatalogBuilder.BUILD_TIMEOUT_SECONDS

    @classmethod
    def builds_catalogs(cls, resource: Any) -> bool:
        """Whether the library's bound provider can materialize a catalog.

        Only the tm_fts-backed providers keep the per-document chunks the
        builder reads. ``kb_config.json`` is authoritative, so a library
        rebound to another provider is skipped even when a stale legacy
        cheap_first version directory is still present on disk.
        """
        from deeptutor.services.rag.factory import (
            CHEAP_FIRST_PROVIDER,
            TM_FTS_PROVIDER,
            normalize_provider_name,
        )
        from deeptutor.services.rag.provider_binding import resolve_bound_provider

        try:
            base_dir = Path(str(resource.base_dir))
            name = str(resource.name)
        except (AttributeError, TypeError):
            return False
        if not name:
            return False
        try:
            provider = resolve_bound_provider(base_dir, name)
        except Exception:  # noqa: BLE001 - an unreadable config builds nothing
            return False
        return normalize_provider_name(provider) in {
            CHEAP_FIRST_PROVIDER,
            TM_FTS_PROVIDER,
        }

    @classmethod
    def _account_contexts(cls) -> list[tuple[Path, Any]]:
        """Default workspace roots paired with the identity that owns them."""
        from deeptutor.access.account import registered_users

        return [(user.scope.root, user) for user in registered_users()]

    @classmethod
    def _content_workspace_kb_roots(cls, user: Any) -> list[Path]:
        """Knowledge-base roots of explicit content workspaces for one account.

        Workspace data is private to its content root
        (``<content_root>/.deeptutor/data``), which may live under a managed
        root from catalog metadata or a deployment content root. Resolve every
        binding through the workspace service instead of reconstructing that
        layout here.
        """
        from deeptutor.multi_user.paths import get_account_path_service, user_context
        from deeptutor.services.workspace import (
            WorkspaceError,
            get_content_workspace_service,
        )
        from deeptutor.services.workspace.context import (
            WorkspacePathService,
            WorkspaceScope,
        )

        roots: list[Path] = []
        with user_context(user):
            try:
                account = get_account_path_service()
                service = get_content_workspace_service()
                rows = service._catalog()
            except Exception:  # noqa: BLE001 - one unreadable account is skipped
                logger.debug("content workspace catalog unavailable", exc_info=True)
                return roots
            for row in rows:
                if row.get("kind") != "workspace":
                    continue
                try:
                    binding = service._registered_binding(row)
                    scope = WorkspaceScope(
                        workspace_id=binding.workspace_id,
                        account_root=account.workspace_root,
                        content_root=binding.root,
                    )
                    roots.append(
                        WorkspacePathService(account, scope).get_knowledge_bases_root()
                    )
                except WorkspaceError:
                    logger.warning(
                        "workspace %s skipped while listing libraries",
                        row.get("workspace_id"),
                    )
                except Exception:  # noqa: BLE001 - keep the rest of the account
                    logger.debug(
                        "workspace library root unavailable for %r",
                        row.get("workspace_id"),
                        exc_info=True,
                    )
        return roots

    @classmethod
    def library_resources(cls) -> list[Any]:
        """Libraries under every account and content workspace root."""
        from deeptutor.services.path_service import PathService

        resources: list[Any] = []
        for workspace_root, user in cls._account_contexts():
            paths = PathService(workspace_root=workspace_root)
            roots = [paths.get_knowledge_bases_root()]
            roots.extend(cls._content_workspace_kb_roots(user))
            for root in roots:
                try:
                    children = sorted(root.iterdir())
                except OSError:
                    continue
                for kb_dir in children:
                    if not kb_dir.is_dir() or kb_dir.name.startswith((".", "__")):
                        continue
                    resources.append(SimpleNamespace(name=kb_dir.name, base_dir=root))
        return resources


__all__ = ["BookCatalogPrebuild"]
