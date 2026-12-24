"""Pre-building each book's persisted reader catalog.

The sweep and ingest hook share ``BookCatalogBuilds``' worker cap; a fresh
per-document file is never rebuilt. Every fixture here is synthetic.
"""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

import asyncio
import json
from pathlib import Path
import threading
import time
from types import SimpleNamespace
from typing import Any

import pytest

from deeptutor.access.account import get_current_user

pytestmark = pytest.mark.usefixtures("explicit_account")
from deeptutor.services.ocr_incremental.ingest import IngestJob
from deeptutor.services.ocr_incremental.steps import KbOps, ProductionSteps
from deeptutor.services.rag.book_catalog_builds import BookCatalogBuilds, BookCatalogForget
from deeptutor.services.rag.book_catalog_prebuild import BookCatalogPrebuild
from deeptutor.services.rag.pipelines.cheap_first.book_catalog import (
    TreeCatalogBuilder,
)
from deeptutor.services.rag.pipelines.tm_fts import storage
from tests._support.timing import HANG_GUARD_S, eventually


@pytest.fixture(autouse=True)
def _reset_prebuild() -> Any:
    previous = BookCatalogBuilds._process_default
    BookCatalogPrebuild.reset()
    BookCatalogBuilds._process_default = None
    yield
    BookCatalogPrebuild.reset()
    BookCatalogBuilds._process_default = previous


@pytest.fixture(autouse=True)
def _keep_thread_results_observable(monkeypatch: pytest.MonkeyPatch) -> Any:
    """Keep the test loop ticking while a catalog thread is awaited.

    ``BookCatalogBuilds._run_in_thread`` resolves its future with
    ``loop.call_soon_threadsafe``. A sandbox that denies the loop's self-pipe
    write (EPERM) would only observe completion at the next timer; the ticker
    is test-only scaffolding for such an environment.
    """
    original = BookCatalogBuilds._run_in_thread.__func__

    @classmethod
    async def ticked(cls, call, *args):
        async def tick() -> None:
            while True:
                await asyncio.sleep(0.005)

        ticker = asyncio.ensure_future(tick())
        try:
            return await original(cls, call, *args)
        finally:
            ticker.cancel()

    monkeypatch.setattr(BookCatalogBuilds, "_run_in_thread", ticked)


def _resource(tmp_path: Path) -> SimpleNamespace:
    root = tmp_path / "knowledge_bases"
    root.mkdir(parents=True, exist_ok=True)
    (root / "kb_config.json").write_text(
        json.dumps({"knowledge_bases": {"books": {"rag_provider": "tm_fts"}}}),
        encoding="utf-8",
    )
    return SimpleNamespace(name="books", base_dir=root)


def _seed_markdown_book(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    *,
    key: str = "book.pdf",
) -> list[dict[str, Any]]:
    """A synthetic indexed book whose catalog is built from its chunks."""
    chunks = [
        {
            "document_key": key,
            "source_digest": "d" * 64,
            "file_name": key,
            "page_index": 0,
            "locator_kind": "section",
            "section": "第一章",
            "content": "合成正文。",
        }
    ]
    raw = {
        "document_key": key,
        "source_digest": "d" * 64,
        "file_name": key,
        "min_page": 0,
        "max_page": 0,
    }

    def paths(cls, _resource):
        return tmp_path, tmp_path, tmp_path

    def chunk_catalog(cls, _database):
        return [dict(raw)], [dict(chunk) for chunk in chunks]

    monkeypatch.setattr(TreeCatalogBuilder, "_paths", classmethod(paths))
    monkeypatch.setattr(TreeCatalogBuilder, "_chunk_catalog", classmethod(chunk_catalog))
    database = storage.database_path(tmp_path)
    connection = (
        storage.connect_database(database)
        if database.is_file()
        else storage.create_database(database)
    )
    try:
        storage.replace_document(connection, document_key=key, chunks=chunks)
        connection.commit()
    finally:
        connection.close()
    return chunks


def test_startup_sweep_builds_only_missing_documents_in_one_slot(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    builds = BookCatalogBuilds()
    prebuild = BookCatalogPrebuild(builds)
    resource = _resource(tmp_path)
    calls: list[str] = []
    active = 0
    peak = 0
    lock = threading.Lock()

    def keys(cls, _resource):
        return ["fresh.pdf", "stale.pdf"]

    def cached(cls, _resource, document_key):
        return object() if document_key == "fresh.pdf" else None

    def sections(cls, _resource, document_key):
        nonlocal active, peak
        with lock:
            calls.append(document_key)
            active += 1
            peak = max(peak, active)
        time.sleep(0.05)
        with lock:
            active -= 1
        return SimpleNamespace(
            document=SimpleNamespace(document_key=document_key),
            sections=(),
            truncated=False,
        )

    monkeypatch.setattr(TreeCatalogBuilder, "document_keys", classmethod(keys))
    monkeypatch.setattr(TreeCatalogBuilder, "cached_document_sections", classmethod(cached))
    monkeypatch.setattr(TreeCatalogBuilder, "document_sections", classmethod(sections))

    asyncio.run(prebuild.sweep(resources=[resource]))

    assert calls == ["stale.pdf"]
    assert peak == 1


def test_the_sweep_keeps_the_loop_responsive_with_many_fresh_books(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Freshness hits must not pile SQLite/JSON reads onto the event loop."""
    builds = BookCatalogBuilds()
    prebuild = BookCatalogPrebuild(builds)
    resource = _resource(tmp_path)
    main_thread = threading.get_ident()
    seen_threads: set[int] = set()

    def keys(cls, _resource):
        return [f"book-{index}.pdf" for index in range(30)]

    def cached(cls, _resource, _document_key):
        seen_threads.add(threading.get_ident())
        time.sleep(0.02)
        return SimpleNamespace(sections=(), truncated=False)

    monkeypatch.setattr(TreeCatalogBuilder, "document_keys", classmethod(keys))
    monkeypatch.setattr(TreeCatalogBuilder, "cached_document_sections", classmethod(cached))

    async def run() -> int:
        ticks = 0

        async def ticker() -> None:
            nonlocal ticks
            while True:
                ticks += 1
                await asyncio.sleep(0.005)

        tick_task = asyncio.ensure_future(ticker())
        try:
            await prebuild.sweep(resources=[resource])
        finally:
            tick_task.cancel()
        return ticks

    ticks = asyncio.run(run())

    # Every freshness read ran on a worker thread, and the loop kept ticking.
    assert seen_threads
    assert main_thread not in seen_threads
    assert ticks >= 5


def test_a_fresh_catalog_hit_reads_off_the_event_loop(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The reader's persisted-catalog hit path is disk work, not loop work."""
    builds = BookCatalogBuilds()
    resource = _resource(tmp_path)
    main_thread = threading.get_ident()
    seen: list[int] = []

    def cached(cls, _resource, _document_key):
        seen.append(threading.get_ident())
        time.sleep(0.02)
        return "cached-catalog"

    monkeypatch.setattr(TreeCatalogBuilder, "cached_document_sections", classmethod(cached))

    async def run() -> Any:
        return await builds.build(resource, "book.pdf", timeout=1.0)

    assert asyncio.run(run()) == "cached-catalog"
    assert seen
    assert main_thread not in seen


def test_startup_sweep_rebuilds_a_catalog_made_stale_by_a_rule_bump(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from deeptutor.services.rag.pipelines.cheap_first import book_catalog

    _seed_markdown_book(monkeypatch, tmp_path)
    resource = _resource(tmp_path)
    builds = BookCatalogBuilds()
    prebuild = BookCatalogPrebuild(builds)
    assert TreeCatalogBuilder.document_sections(resource, "book.pdf") is not None
    path = next(tmp_path.glob("p1b11d_document_catalog_*.json"))
    assert json.loads(path.read_text(encoding="utf-8"))["rule_version"] == (
        book_catalog._CATALOG_RULE_VERSION
    )

    bumped = book_catalog._CATALOG_RULE_VERSION + 1
    monkeypatch.setattr(book_catalog, "_CATALOG_RULE_VERSION", bumped)
    assert TreeCatalogBuilder.cached_document_sections(resource, "book.pdf") is None

    asyncio.run(prebuild.sweep(resources=[resource]))

    assert TreeCatalogBuilder.cached_document_sections(resource, "book.pdf") is not None
    assert json.loads(path.read_text(encoding="utf-8"))["rule_version"] == bumped


def test_sweep_yields_while_every_slot_is_busy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    builds = BookCatalogBuilds()
    builds._active = BookCatalogBuilds.MAX_CONCURRENT_BUILDS
    prebuild = BookCatalogPrebuild(builds)
    prebuild.RETRY_SECONDS = 0.0
    prebuild.SLOT_WAIT_SECONDS = 0.02
    calls: list[str] = []

    monkeypatch.setattr(
        TreeCatalogBuilder,
        "document_keys",
        classmethod(lambda cls, _resource: ["book.pdf"]),
    )
    monkeypatch.setattr(
        TreeCatalogBuilder,
        "cached_document_sections",
        classmethod(lambda cls, _resource, _key: None),
    )
    monkeypatch.setattr(
        TreeCatalogBuilder,
        "document_sections",
        classmethod(lambda cls, _resource, key: calls.append(key)),
    )

    asyncio.run(prebuild.sweep(resources=[_resource(tmp_path)]))

    assert calls == []


def test_sweep_slot_waits_do_not_spend_build_attempts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A busy reader period must not make the sweep give up on a book."""
    builds = BookCatalogBuilds()
    builds._active = BookCatalogBuilds.MAX_CONCURRENT_BUILDS
    prebuild = BookCatalogPrebuild(builds)
    prebuild.RETRY_SECONDS = 0.01
    prebuild.SLOT_WAIT_SECONDS = 2.0
    calls: list[str] = []

    monkeypatch.setattr(
        TreeCatalogBuilder,
        "document_keys",
        classmethod(lambda cls, _resource: ["book.pdf"]),
    )
    monkeypatch.setattr(
        TreeCatalogBuilder,
        "cached_document_sections",
        classmethod(lambda cls, _resource, _key: None),
    )
    monkeypatch.setattr(
        TreeCatalogBuilder,
        "document_sections",
        classmethod(lambda cls, _resource, key: calls.append(key) or object()),
    )

    async def run() -> list[str]:
        sweep = asyncio.ensure_future(prebuild.sweep(resources=[_resource(tmp_path)]))
        # Longer than MAX_ATTEMPTS * RETRY_SECONDS: the old code gave up here.
        await asyncio.sleep(0.15)
        assert calls == []
        builds._active = 0
        await asyncio.wait_for(sweep, HANG_GUARD_S)
        return calls

    assert asyncio.run(run()) == ["book.pdf"]


def test_the_flag_off_disables_the_sweep_and_ingest_hook(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(BookCatalogPrebuild.ENV_VAR, "0")
    builds = BookCatalogBuilds()
    prebuild = BookCatalogPrebuild(builds)
    calls: list[int] = []

    monkeypatch.setattr(
        TreeCatalogBuilder,
        "document_keys",
        classmethod(lambda cls, _resource: calls.append(1) or ["book.pdf"]),
    )

    prebuild.schedule(_resource(tmp_path), "book.pdf")
    asyncio.run(prebuild.sweep(resources=[_resource(tmp_path)]))

    assert calls == []
    assert prebuild._pending == set()

    async def boot() -> None:
        app = SimpleNamespace(state=SimpleNamespace())
        installed = BookCatalogPrebuild.start(app)
        assert installed._sweep_task is None
        assert app.state.book_catalog_builds is installed.builds

    asyncio.run(boot())


def test_ingest_completion_schedules_that_document(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    base = tmp_path / "kbs"
    (base / "kb1" / "raw").mkdir(parents=True)
    (base / "kb_config.json").write_text(
        json.dumps(
            {"knowledge_bases": {"kb1": {"rag_provider": "tm_fts", "parse_policy": "cache_only"}}}
        ),
        encoding="utf-8",
    )
    source = tmp_path / "a.pdf"
    source.write_bytes(b"%PDF-1.4 synthetic")
    job = IngestJob(
        "kb1",
        base,
        "a.pdf",
        "1" * 64,
        source,
        tmp_path / "ocr_pages.json",
        [],
        "",
        "upload",
        [],
        owner="test-admin",
    )
    scheduled: list[tuple[str, str, str]] = []

    class Recorder(BookCatalogPrebuild):
        def __init__(self) -> None:  # noqa: D401 - test double
            super().__init__(BookCatalogBuilds())

        def schedule(self, resource, document_key: str) -> None:
            scheduled.append((str(resource.base_dir), str(resource.name), str(document_key)))

    class Ops:
        def hashes(self) -> dict[str, str]:
            return {}

        def index(self, path: Path, *, allow_duplicates: bool) -> None:
            return None

    BookCatalogPrebuild.install(Recorder())
    steps = ProductionSteps(ops_factory=lambda _job, _provider: Ops())

    steps.add_documents(job)

    assert scheduled == [(str(base), "kb1", "a.pdf")]


def test_the_ingest_hook_builds_and_persists_the_catalog(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    base = tmp_path / "kbs"
    (base / "kb1" / "raw").mkdir(parents=True)
    (base / "kb_config.json").write_text(
        json.dumps(
            {"knowledge_bases": {"kb1": {"rag_provider": "tm_fts", "parse_policy": "cache_only"}}}
        ),
        encoding="utf-8",
    )
    source = tmp_path / "a.pdf"
    source.write_bytes(b"%PDF-1.4 synthetic")
    job = IngestJob(
        "kb1",
        base,
        "a.pdf",
        "1" * 64,
        source,
        tmp_path / "ocr_pages.json",
        [],
        "",
        "upload",
        [],
        owner="test-admin",
    )
    _seed_markdown_book(monkeypatch, tmp_path, key="a.pdf")

    class Ops:
        def hashes(self) -> dict[str, str]:
            return {}

        def index(self, path: Path, *, allow_duplicates: bool) -> None:
            return None

    async def run() -> None:
        scheduler = BookCatalogPrebuild(
            BookCatalogBuilds(),
            loop=asyncio.get_running_loop(),
        )
        BookCatalogPrebuild.install(scheduler)
        steps = ProductionSteps(ops_factory=lambda _job, _provider: Ops())
        steps.add_documents(job)
        for _ in range(300):
            if not scheduler._pending and list(tmp_path.glob("p1b11d_document_catalog_*.json")):
                break
            await asyncio.sleep(0.01)
        assert scheduler._pending == set()

    asyncio.run(run())

    path = next(tmp_path.glob("p1b11d_document_catalog_*.json"))
    payload = json.loads(path.read_text(encoding="utf-8"))
    assert payload["document_key"] == "a.pdf"


def test_an_ingest_hook_failure_does_not_fail_the_ingest(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    base = tmp_path / "kbs"
    (base / "kb1" / "raw").mkdir(parents=True)
    (base / "kb_config.json").write_text(
        json.dumps(
            {"knowledge_bases": {"kb1": {"rag_provider": "tm_fts", "parse_policy": "cache_only"}}}
        ),
        encoding="utf-8",
    )
    source = tmp_path / "a.pdf"
    source.write_bytes(b"%PDF-1.4 synthetic")
    job = IngestJob(
        "kb1",
        base,
        "a.pdf",
        "1" * 64,
        source,
        tmp_path / "ocr_pages.json",
        [],
        "",
        "upload",
        [],
        owner="test-admin",
    )

    class Broken(BookCatalogPrebuild):
        def schedule(self, resource, document_key: str) -> None:
            raise RuntimeError("the catalog hook is closed")

    BookCatalogPrebuild.install(Broken(BookCatalogBuilds()))

    class Ops:
        def hashes(self) -> dict[str, str]:
            return {}

        def index(self, path: Path, *, allow_duplicates: bool) -> None:
            return None

    steps = ProductionSteps(ops_factory=lambda _job, _provider: Ops())

    # The indexed document is still complete; only the optional pre-build failed.
    steps.add_documents(job)


def test_an_ingest_build_waits_for_a_slot_and_then_persists(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A full cap delays a bulk-upload prebuild instead of dropping it."""
    _seed_markdown_book(monkeypatch, tmp_path)
    builds = BookCatalogBuilds()
    builds._active = BookCatalogBuilds.MAX_CONCURRENT_BUILDS
    prebuild = BookCatalogPrebuild(builds)
    prebuild.RETRY_SECONDS = 0.01
    prebuild.SLOT_WAIT_SECONDS = 5.0
    resource = _resource(tmp_path)

    async def run() -> None:
        prebuild._loop = asyncio.get_running_loop()
        prebuild.schedule(resource, "book.pdf")
        await asyncio.sleep(0.05)
        assert not list(tmp_path.glob("p1b11d_document_catalog_*.json"))
        # A reader build finishes and frees a slot.
        builds._active = 0
        for _ in range(300):
            if list(tmp_path.glob("p1b11d_document_catalog_*.json")):
                break
            await asyncio.sleep(0.01)
        await prebuild.stop()

    asyncio.run(run())

    assert list(tmp_path.glob("p1b11d_document_catalog_*.json"))


def test_a_reader_build_starts_while_a_background_build_holds_a_slot(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Background prebuilds must leave one build slot for reader requests."""
    monkeypatch.setattr(BookCatalogBuilds, "MAX_CONCURRENT_BUILDS", 2)
    builds = BookCatalogBuilds()
    prebuild = BookCatalogPrebuild(builds)
    prebuild.RETRY_SECONDS = 0.01
    resource = _resource(tmp_path)
    started = threading.Event()
    release = threading.Event()
    calls: list[str] = []

    def cached(cls, _resource, _document_key):
        return None

    def sections(cls, _resource, document_key):
        calls.append(document_key)
        if document_key == "background.pdf":
            started.set()
            release.wait(2.0)
        return SimpleNamespace(
            document=SimpleNamespace(document_key=document_key),
            sections=(),
            truncated=False,
        )

    monkeypatch.setattr(TreeCatalogBuilder, "cached_document_sections", classmethod(cached))
    monkeypatch.setattr(TreeCatalogBuilder, "document_sections", classmethod(sections))

    async def run() -> Any:
        prebuild._loop = asyncio.get_running_loop()
        prebuild.schedule(resource, "background.pdf")
        for _ in range(200):
            if started.is_set():
                break
            await asyncio.sleep(0.01)
        assert started.is_set()
        try:
            return await builds.build(resource, "reader.pdf", timeout=2.0)
        finally:
            release.set()
            await prebuild.stop()

    try:
        catalog = asyncio.run(run())
    finally:
        release.set()

    assert catalog.document.document_key == "reader.pdf"
    assert "reader.pdf" in calls


def test_start_schedules_the_sweep_without_blocking_the_loop(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    started = asyncio.Event()
    release = asyncio.Event()

    async def slow_sweep(self, resources=None) -> None:
        started.set()
        await release.wait()

    monkeypatch.setattr(BookCatalogPrebuild, "sweep", slow_sweep)
    monkeypatch.setattr(BookCatalogPrebuild, "SWEEP_DELAY_SECONDS", 0.0)

    async def run() -> None:
        app = SimpleNamespace(state=SimpleNamespace())
        prebuild = BookCatalogPrebuild.start(app)
        # Startup only installs the scheduler; the leader starts the sweep.
        assert prebuild._sweep_task is None
        await prebuild.start_leader_sweep()
        assert not started.is_set()
        await asyncio.wait_for(started.wait(), HANG_GUARD_S)
        release.set()
        await prebuild.stop()

    asyncio.run(run())


def _make_workspace_kb(user: Any, display_name: str, kb_name: str) -> tuple[Path, Path]:
    """Create a real content workspace and its private knowledge-base folder."""
    from deeptutor.multi_user.paths import get_current_path_service, user_context
    from deeptutor.services.workspace import ContentWorkspaceService
    from deeptutor.services.workspace.context import workspace_context

    with user_context(user):
        row = ContentWorkspaceService().create_workspace(display_name)
        with workspace_context(row["workspace_id"]):
            kb_root = get_current_path_service().get_knowledge_bases_root()
    (kb_root / kb_name).mkdir(parents=True)
    return Path(row["path"]), kb_root


def _redirect_account_roots(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, Path]:
    from deeptutor.multi_user import paths as mu_paths

    admin_root = tmp_path / "data"
    users_root = admin_root / "users"
    monkeypatch.setattr(mu_paths, "ADMIN_WORKSPACE_ROOT", admin_root)
    monkeypatch.setattr(mu_paths, "USERS_ROOT", users_root)
    monkeypatch.delenv("DEEPTUTOR_WORKSPACE_ROOT", raising=False)
    monkeypatch.delenv("DEEPTUTOR_WORKSPACE_ALLOWED_ROOTS", raising=False)
    return admin_root, users_root


def test_library_resources_follow_a_catalog_managed_root(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A catalog root override is resolved through the workspace service."""
    from deeptutor.multi_user.paths import get_current_path_service, local_admin_user, user_context
    from deeptutor.services.workspace import ContentWorkspaceService
    from deeptutor.services.workspace.context import workspace_context

    _redirect_account_roots(tmp_path, monkeypatch)
    managed_root = tmp_path / "managed-workspaces"

    with user_context(get_current_user()):
        service = ContentWorkspaceService()
        with service._catalog_connection() as conn:
            conn.execute(
                "INSERT OR REPLACE INTO metadata VALUES ('root', ?)",
                (json.dumps(str(managed_root)),),
            )
        row = service.create_workspace("Catalog root books")
        assert Path(row["path"]).parent == managed_root
        with workspace_context(row["workspace_id"]):
            kb_root = get_current_path_service().get_knowledge_bases_root()
    (kb_root / "managed-root-kb").mkdir(parents=True)

    found = {
        (resource.name, Path(resource.base_dir))
        for resource in BookCatalogPrebuild.library_resources()
    }
    assert ("managed-root-kb", kb_root) in found


def test_the_sweep_schedules_only_libraries_whose_provider_builds_catalogs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "knowledge_bases"
    root.mkdir()
    config = {
        "knowledge_bases": {
            "cheap": {"rag_provider": "cheap_first"},
            "tm": {"rag_provider": "tm_fts"},
            "graph": {"rag_provider": "graphrag"},
            # A library rebound to another provider can still own a stale
            # legacy cheap_first version directory. The config wins.
            "legacy-cheap": {"rag_provider": "graphrag"},
        }
    }
    (root / "kb_config.json").write_text(json.dumps(config), encoding="utf-8")
    for name in config["knowledge_bases"]:
        (root / name / "raw").mkdir(parents=True)
    legacy_meta = root / "legacy-cheap" / "version-1" / "meta.json"
    legacy_meta.parent.mkdir(parents=True)
    legacy_meta.write_text(json.dumps({"provider": "cheap_first"}), encoding="utf-8")

    listed: list[str] = []

    def keys(cls, resource):
        listed.append(resource.name)
        return []

    monkeypatch.setattr(TreeCatalogBuilder, "document_keys", classmethod(keys))

    resources = [SimpleNamespace(name=name, base_dir=root) for name in config["knowledge_bases"]]
    asyncio.run(BookCatalogPrebuild(BookCatalogBuilds()).sweep(resources=resources))

    assert listed == ["cheap", "tm"]


def test_the_ingest_enqueue_path_skips_a_library_without_a_catalog_provider(
    tmp_path: Path,
) -> None:
    root = tmp_path / "knowledge_bases"
    root.mkdir()
    (root / "kb_config.json").write_text(
        json.dumps(
            {
                "knowledge_bases": {
                    "graph": {"rag_provider": "graphrag"},
                    "cheap": {"rag_provider": "cheap_first"},
                }
            }
        ),
        encoding="utf-8",
    )

    async def run() -> None:
        prebuild = BookCatalogPrebuild(
            BookCatalogBuilds(),
            loop=asyncio.get_running_loop(),
        )
        BookCatalogPrebuild.install(prebuild)
        try:
            prebuild.schedule(SimpleNamespace(name="graph", base_dir=root), "a.pdf")
            assert prebuild._pending == set()
            prebuild.schedule(SimpleNamespace(name="cheap", base_dir=root), "a.pdf")
            assert (str(root), "cheap", "a.pdf") in prebuild._pending
        finally:
            await prebuild.stop()

    asyncio.run(run())


def test_only_the_leader_process_starts_the_startup_sweep(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from deeptutor.runtime.background_leader import BackgroundLeaderSupervisor
    from deeptutor.runtime.coordination import MemoryCoordinator

    monkeypatch.setattr(BookCatalogPrebuild, "SWEEP_DELAY_SECONDS", 0.0)
    sweeps: list[str] = []

    class First(BookCatalogPrebuild):
        async def sweep(self, resources=None) -> None:
            sweeps.append("first")

    class Second(BookCatalogPrebuild):
        async def sweep(self, resources=None) -> None:
            sweeps.append("second")

    async def run() -> None:
        coordinator = MemoryCoordinator()
        first = First(BookCatalogBuilds(), loop=asyncio.get_running_loop())
        second = Second(BookCatalogBuilds(), loop=asyncio.get_running_loop())
        supervisors = [
            BackgroundLeaderSupervisor(
                coordinator,
                "first",
                start_callbacks=[first.start_leader_sweep],
                stop_callbacks=[first.stop_leader_sweep],
                renew_interval_seconds=0.05,
                election_interval_seconds=0.01,
            ),
            BackgroundLeaderSupervisor(
                coordinator,
                "second",
                start_callbacks=[second.start_leader_sweep],
                stop_callbacks=[second.stop_leader_sweep],
                renew_interval_seconds=0.05,
                election_interval_seconds=0.01,
            ),
        ]
        await asyncio.gather(*(supervisor.start() for supervisor in supervisors))
        try:
            await eventually(lambda: bool(sweeps))
            await asyncio.sleep(0.05)
            assert len(sweeps) == 1
        finally:
            await asyncio.gather(*(supervisor.close() for supervisor in supervisors))

    asyncio.run(run())


def test_the_sweep_walk_runs_on_a_worker_thread(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    prebuild = BookCatalogPrebuild(BookCatalogBuilds())
    main_thread = threading.get_ident()
    walked: list[tuple[int, str]] = []

    def walk(cls) -> list[Any]:
        walked.append((threading.get_ident(), threading.current_thread().name))
        time.sleep(0.02)
        return []

    monkeypatch.setattr(BookCatalogPrebuild, "library_resources", classmethod(walk))

    async def run() -> int:
        ticks = 0

        async def ticker() -> None:
            nonlocal ticks
            while True:
                ticks += 1
                await asyncio.sleep(0.005)

        tick_task = asyncio.ensure_future(ticker())
        try:
            await prebuild.sweep()
        finally:
            tick_task.cancel()
        return ticks

    ticks = asyncio.run(run())

    assert walked
    assert main_thread not in {thread_id for thread_id, _name in walked}
    assert "book-catalog-worker" in walked[0][1]
    assert ticks >= 3


def test_unindex_forgets_the_persisted_reader_catalog(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from deeptutor.services.rag import factory

    forgotten: list[tuple[str, Path, str]] = []

    class Pipeline:
        async def remove_document(self, kb_name: str, document_key: str) -> bool:
            return True

    def get_pipeline(provider: str, kb_base_dir: str | None = None) -> Pipeline:
        return Pipeline()

    def forget(name: str, base_dir: Path, document_key: str) -> None:
        forgotten.append((name, Path(base_dir), document_key))

    monkeypatch.setattr(factory, "get_pipeline", get_pipeline)
    monkeypatch.setattr(BookCatalogForget, "forget", staticmethod(forget))

    job = SimpleNamespace(kb_dir=tmp_path / "kb", kb_base=tmp_path, kb_id="kb")
    KbOps(job, "tm_fts").unindex("book.pdf")

    assert forgotten == [("kb", tmp_path, "book.pdf")]


def test_library_resources_cover_account_user_workspace_libraries(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, make_user
) -> None:
    """The startup sweep must see every KB root the app can serve."""
    from deeptutor.multi_user.models import CurrentUser
    from deeptutor.multi_user.paths import local_admin_user, scope_for_user

    admin_root, users_root = _redirect_account_roots(tmp_path, monkeypatch)

    def make_kb(*parts: str) -> Path:
        path = admin_root.joinpath(*parts)
        path.mkdir(parents=True, exist_ok=True)
        return path

    make_kb("knowledge_bases", "admin-kb")
    make_kb("users", "u1", "knowledge_bases", "user-kb")

    admin_workspace, admin_workspace_kb = _make_workspace_kb(
        get_current_user(), "Admin books", "admin-workspace-kb"
    )
    user_workspace, user_workspace_kb = _make_workspace_kb(
        make_user("u1"),
        "User books",
        "user-workspace-kb",
    )

    # The service stores workspace data under the content root's private tree.
    assert admin_workspace_kb.parent.name == "data"
    assert admin_workspace_kb.parents[1].name == ".deeptutor"
    assert admin_workspace_kb.parents[2] == admin_workspace
    assert user_workspace_kb.parents[2] == user_workspace

    found = {
        (resource.name, Path(resource.base_dir))
        for resource in BookCatalogPrebuild.library_resources()
    }
    assert found == {
        ("admin-kb", admin_root / "knowledge_bases"),
        ("user-kb", users_root / "u1" / "knowledge_bases"),
        ("admin-workspace-kb", admin_workspace_kb),
        ("user-workspace-kb", user_workspace_kb),
    }
