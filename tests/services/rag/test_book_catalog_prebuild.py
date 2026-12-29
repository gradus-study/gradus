"""Pre-building each book's persisted reader catalog.

The sweep and ingest hook share ``BookCatalogBuilds``' worker cap; a fresh
per-document file is never rebuilt. Every fixture here is synthetic.
"""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

import asyncio
from collections.abc import Awaitable
import json
from pathlib import Path
import threading
import time
from types import SimpleNamespace
from typing import Any

import pytest

pytestmark = pytest.mark.usefixtures("library_search")

from deeptutor.services.rag.book_catalog_builds import BookCatalogBuilds
from deeptutor.services.rag.book_catalog_prebuild import BookCatalogPrebuild
from deeptutor.services.rag.pipelines.library_search import book_catalog
from deeptutor.services.rag.pipelines.library_search.book_catalog import TreeCatalogBuilder
from tests._support.parsed_pages import block, page
from tests._support.recognized_books import add_book, resource
from tests._support.timing import HANG_GUARD_S, eventually
from tests.services.rag._catalog_service_support import (
    catalogs,
    document_id,
    rename_catalog_section,
)

pytestmark = pytest.mark.usefixtures("explicit_account", "no_catalog_scheduler")


def _guide(title: str) -> str:
    return f"# {title}\n\n合成正文。\n"


@pytest.fixture
def books(libraries):
    """A library with one indexed book that nobody opened yet."""
    library = libraries.site("books", {"book.md": _guide("第一章")})
    library.index()
    return library


def _sections(library, key: str) -> list[str]:
    kept = json.loads(catalogs(library)[key].read_text(encoding="utf-8"))
    return [section["title"] for section in kept["sections"]]


def _open_book(library, key: str) -> None:
    assert TreeCatalogBuilder.document_sections(resource(library), document_id(library, key))


def _held_library(libraries, disk, name: str):
    """A library with one indexed book, whose build hangs until the disk answers."""
    library = libraries.site(name)
    parsed = add_book(library, "held.pdf", [page(0, [block("heading", name)])], edition=name)
    library.index()
    disk.hold(parsed)
    return library


async def _reading(builds: BookCatalogBuilds, disk, busy: list[Any]) -> asyncio.Future[Any]:
    """Have a reader open the book of each held library, and return once all builds hang."""
    readers = asyncio.gather(
        *(
            builds.build(resource(library), document_id(library, "held.pdf"), timeout=HANG_GUARD_S)
            for library in busy
        )
    )
    await eventually(lambda: len(disk.begun) == len(busy))
    return readers


def _slow_index(monkeypatch: pytest.MonkeyPatch) -> set[int]:
    """Observe persisted catalog reads and collect the threads that do them."""
    threads: set[int] = set()
    read_text = Path.read_text

    def slow(path: Path, *args: Any, **kwargs: Any) -> str:
        if path.parent.name == ".library_search_service" and path.name.startswith(
            "p1b11d_document_catalog_"
        ):
            threads.add(threading.get_ident())
        return read_text(path, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", slow)
    return threads


async def _ticks_during(work: Awaitable[Any]) -> int:
    """How often the loop came round while ``work`` ran."""
    ticks = 0

    async def ticker() -> None:
        nonlocal ticks
        while True:
            ticks += 1
            await asyncio.sleep(0)

    task = asyncio.ensure_future(ticker())
    try:
        await work
    finally:
        task.cancel()
    return ticks


# The sweep at startup


def test_startup_sweep_builds_only_missing_documents_in_one_slot(libraries, disk) -> None:
    opened = libraries.site("opened", {"fresh.md": _guide("fresh"), "stale.md": _guide("stale")})
    opened.index()
    _open_book(opened, "fresh.md")
    rename_catalog_section(catalogs(opened)["fresh.md"], "只在文件里")
    held = [_held_library(libraries, disk, name) for name in ("stale-1", "stale-2")]

    async def run() -> None:
        sweep = asyncio.ensure_future(
            BookCatalogPrebuild(BookCatalogBuilds()).sweep(
                resources=[resource(library) for library in (opened, *held)]
            )
        )
        await eventually(lambda: len(disk.begun) == 1)
        # Long enough for a second build to start beside the first.
        await asyncio.sleep(0)
        assert len(disk.begun) == 1
        assert [list(catalogs(library)) for library in held] == [[], []]
        disk.answer_all()
        await asyncio.wait_for(sweep, HANG_GUARD_S)

    asyncio.run(run())

    assert len(disk.begun) == 2
    assert _sections(opened, "fresh.md") == ["只在文件里"]
    assert _sections(opened, "stale.md") == ["stale"]
    assert [_sections(library, "held.pdf") for library in held] == [["stale-1"], ["stale-2"]]


def test_the_sweep_keeps_the_loop_responsive_with_many_fresh_books(libraries, monkeypatch) -> None:
    """Freshness hits must not pile catalog-file reads onto the event loop."""
    keys = [f"book-{index}.md" for index in range(30)]
    library = libraries.site("books", {key: _guide(key) for key in keys})
    library.index()
    for key in keys:
        _open_book(library, key)
    written = {key: path.stat().st_mtime_ns for key, path in catalogs(library).items()}
    seen_threads = _slow_index(monkeypatch)
    prebuild = BookCatalogPrebuild(BookCatalogBuilds())

    ticks = asyncio.run(_ticks_during(prebuild.sweep(resources=[resource(library)])))

    # Every freshness read ran on a worker thread, and the loop kept ticking.
    assert seen_threads
    assert threading.get_ident() not in seen_threads
    assert ticks >= 5
    assert {key: path.stat().st_mtime_ns for key, path in catalogs(library).items()} == written


def test_a_fresh_catalog_hit_reads_off_the_event_loop(books, monkeypatch) -> None:
    """The reader's persisted-catalog hit path is disk work, not loop work."""
    _open_book(books, "book.md")
    rename_catalog_section(catalogs(books)["book.md"], "只在文件里")
    seen_threads = _slow_index(monkeypatch)

    catalog = asyncio.run(
        BookCatalogBuilds().build(
            resource(books), document_id(books, "book.md"), timeout=HANG_GUARD_S
        )
    )

    assert [section["title"] for section in catalog.sections] == ["只在文件里"]
    assert seen_threads
    assert threading.get_ident() not in seen_threads


def test_startup_sweep_rebuilds_a_catalog_made_stale_by_a_rule_bump(books, monkeypatch) -> None:
    _open_book(books, "book.md")
    path = catalogs(books)["book.md"]
    version = book_catalog._CATALOG_RULE_VERSION
    assert json.loads(path.read_text(encoding="utf-8"))["rule_version"] == version

    monkeypatch.setattr(book_catalog, "_CATALOG_RULE_VERSION", version + 1)
    key = document_id(books, "book.md")
    assert TreeCatalogBuilder.cached_document_sections(resource(books), key) is None

    asyncio.run(BookCatalogPrebuild(BookCatalogBuilds()).sweep(resources=[resource(books)]))

    assert TreeCatalogBuilder.cached_document_sections(resource(books), key) is not None
    assert json.loads(path.read_text(encoding="utf-8"))["rule_version"] == version + 1


def test_the_sweep_schedules_only_libraries_whose_provider_builds_catalogs(libraries) -> None:
    providers = {
        "cheap": "library_search",
        "server": "lightrag-server",
        # A library rebound to another provider can still own a stale
        # legacy library_search version directory. The config wins.
        "legacy-cheap": "lightrag-server",
    }
    made = {name: libraries.site(name, {"book.md": _guide(name)}) for name in providers}
    for name, library in made.items():
        library.index()
        library.configure(rag_provider=providers[name])
    sweep = BookCatalogPrebuild(BookCatalogBuilds()).sweep(
        resources=[resource(library) for library in made.values()]
    )
    asyncio.run(sweep)

    assert [name for name, library in made.items() if catalogs(library)] == ["cheap"]


def test_the_sweep_walk_runs_on_a_worker_thread(books, monkeypatch) -> None:
    walked: list[tuple[int, str]] = []
    iterdir = Path.iterdir

    def slow(self):
        if self.name == "knowledge_bases":
            walked.append((threading.get_ident(), threading.current_thread().name))
        return iterdir(self)

    monkeypatch.setattr(Path, "iterdir", slow)

    ticks = asyncio.run(_ticks_during(BookCatalogPrebuild(BookCatalogBuilds()).sweep()))

    assert walked
    assert threading.get_ident() not in {thread_id for thread_id, _name in walked}
    assert "book-catalog-worker" in walked[0][1]
    assert ticks >= 3
    assert list(catalogs(books)) == ["book.md"]


# Who starts it


def test_start_schedules_the_sweep_without_blocking_the_loop(books, monkeypatch) -> None:
    monkeypatch.setattr(BookCatalogPrebuild, "SWEEP_DELAY_SECONDS", 0.0)

    async def run() -> None:
        app = SimpleNamespace(state=SimpleNamespace())
        prebuild = BookCatalogPrebuild.start(app)
        # Startup only installs the scheduler; the leader starts the sweep.
        assert prebuild._sweep_task is None
        await prebuild.start_leader_sweep()
        assert not prebuild._sweep_task.done()
        assert catalogs(books) == {}
        await eventually(lambda: list(catalogs(books)) == ["book.md"])
        await prebuild.stop()

    asyncio.run(run())


def test_only_the_leader_process_starts_the_startup_sweep(books, monkeypatch) -> None:
    from deeptutor.runtime.background_leader import BackgroundLeaderSupervisor
    from deeptutor.runtime.coordination import MemoryCoordinator

    monkeypatch.setattr(BookCatalogPrebuild, "SWEEP_DELAY_SECONDS", 0.0)

    async def run() -> None:
        coordinator = MemoryCoordinator()
        prebuilds = {
            name: BookCatalogPrebuild(BookCatalogBuilds(), loop=asyncio.get_running_loop())
            for name in ("first", "second")
        }
        supervisors = [
            BackgroundLeaderSupervisor(
                coordinator,
                name,
                start_callbacks=[prebuild.start_leader_sweep],
                stop_callbacks=[prebuild.stop_leader_sweep],
                renew_interval_seconds=0.05,
                election_interval_seconds=0.01,
            )
            for name, prebuild in prebuilds.items()
        ]
        await asyncio.gather(*(supervisor.start() for supervisor in supervisors))
        try:
            await eventually(lambda: list(catalogs(books)) == ["book.md"])
            # Several more elections: the other process does not start one either.
            await asyncio.sleep(0)
            sweeps = [prebuild._sweep_task is not None for prebuild in prebuilds.values()]
            assert sorted(sweeps) == [False, True]
        finally:
            await asyncio.gather(*(supervisor.close() for supervisor in supervisors))

    asyncio.run(run())


def test_the_flag_off_disables_the_sweep_and_ingest_hook(books, monkeypatch) -> None:
    monkeypatch.setenv(BookCatalogPrebuild.ENV_VAR, "0")
    monkeypatch.setattr(BookCatalogPrebuild, "SWEEP_DELAY_SECONDS", 0.0)

    async def boot() -> None:
        app = SimpleNamespace(state=SimpleNamespace())
        installed = BookCatalogPrebuild.start(app)
        installed.schedule(resource(books), "book.md")
        assert installed._pending == set()
        await installed.sweep(resources=[resource(books)])
        await installed.start_leader_sweep()
        assert installed._sweep_task is None
        assert app.state.book_catalog_builds is installed.builds

    asyncio.run(boot())

    assert catalogs(books) == {}


# Leaving room for readers


@pytest.mark.parametrize("free", [0, 1])
def test_sweep_yields_while_every_slot_is_busy(books, libraries, disk, monkeypatch, free) -> None:
    """The last free slot counts as busy: it is kept for a reader."""
    monkeypatch.setattr(BookCatalogBuilds, "MAX_CONCURRENT_BUILDS", 2)
    busy = [_held_library(libraries, disk, f"busy-{index}") for index in range(2 - free)]
    builds = BookCatalogBuilds()
    prebuild = BookCatalogPrebuild(builds)
    prebuild.RETRY_SECONDS = 0.0
    prebuild.SLOT_WAIT_SECONDS = 0.02

    async def run() -> None:
        readers = await _reading(builds, disk, busy)
        await prebuild.sweep(resources=[resource(books)])
        assert catalogs(books) == {}
        await prebuild.stop()
        disk.answer_all()
        await readers

    asyncio.run(run())

    assert catalogs(books) == {}


def test_sweep_slot_waits_do_not_spend_build_attempts(books, libraries, disk, monkeypatch) -> None:
    """A busy reader period must not make the sweep give up on a book."""
    monkeypatch.setattr(BookCatalogBuilds, "MAX_CONCURRENT_BUILDS", 1)
    busy = [_held_library(libraries, disk, "busy")]
    builds = BookCatalogBuilds()
    prebuild = BookCatalogPrebuild(builds)
    prebuild.RETRY_SECONDS = 0.01
    prebuild.SLOT_WAIT_SECONDS = HANG_GUARD_S

    async def run() -> None:
        readers = await _reading(builds, disk, busy)
        sweep = asyncio.ensure_future(prebuild.sweep(resources=[resource(books)]))
        # Longer than MAX_ATTEMPTS * RETRY_SECONDS: a wait that counted as an
        # attempt would have given the book up by now.
        await asyncio.sleep(0)
        assert not sweep.done()
        assert catalogs(books) == {}
        disk.answer_all()
        await readers
        await asyncio.wait_for(sweep, HANG_GUARD_S)

    asyncio.run(run())

    assert list(catalogs(books)) == ["book.md"]


def test_a_reader_build_starts_while_a_background_build_holds_a_slot(
    books, libraries, disk, monkeypatch
) -> None:
    """Background prebuilds must leave one build slot for reader requests."""
    monkeypatch.setattr(BookCatalogBuilds, "MAX_CONCURRENT_BUILDS", 2)
    background = _held_library(libraries, disk, "background")
    builds = BookCatalogBuilds()

    async def run() -> Any:
        prebuild = BookCatalogPrebuild(builds, loop=asyncio.get_running_loop())
        prebuild.schedule(resource(background), document_id(background, "held.pdf"))
        await eventually(lambda: bool(disk.begun))
        catalog = await builds.build(
            resource(books), document_id(books, "book.md"), timeout=HANG_GUARD_S
        )
        assert list(catalogs(books)) == ["book.md"]
        # The background build is still at work.
        assert catalogs(background) == {}
        disk.answer_all()
        await eventually(lambda: list(catalogs(background)) == ["held.pdf"])
        await prebuild.stop()
        return catalog

    catalog = asyncio.run(run())

    assert catalog.document.document_key == document_id(books, "book.md")
    assert [section["title"] for section in catalog.sections] == ["第一章"]
