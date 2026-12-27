# MIT-licensed project file (not derived from DeepTutor sources).
"""The workers that build tables of contents: one per book, a few at once, none for ever.

``document_sections`` is replaced where a build has to be slow,
hang or fail at a chosen moment: a book on the disk cannot do that on request.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
import threading
import time
from types import SimpleNamespace

import httpx
import pytest

from deeptutor.services.kb_visibility import KbRecordView
from deeptutor.services.rag import book_catalog_builds
from deeptutor.services.rag.book_catalog_builds import BookCatalogBuilds
from deeptutor.services.rag.pipelines.cheap_first.book_catalog import TreeCatalogBuilder
from tests._support.parsed_pages import toc_pages
from tests._support.recognized_books import CatalogRoute, add_book
from tests._support.timing import HANG_GUARD_S, ManualClock, eventually

KB = "books"
PDF_KEY = "synthetic.pdf"


@pytest.fixture
def books(libraries):
    """A library with one indexed book."""
    library = libraries.site(KB)
    add_book(library, PDF_KEY, toc_pages())
    library.index()
    return library


@pytest.fixture
def route() -> CatalogRoute:
    return CatalogRoute()


# What a reader gets meanwhile


def test_a_slow_catalog_build_is_a_retryable_503(
    books, route, explicit_account, monkeypatch
) -> None:
    calls: list[str] = []
    release = threading.Event()

    def slow(cls, _resource, document_key):
        calls.append(document_key)
        release.wait(HANG_GUARD_S)
        return None

    monkeypatch.setattr(TreeCatalogBuilder, "document_sections", classmethod(slow))
    monkeypatch.setattr(TreeCatalogBuilder, "BUILD_TIMEOUT_SECONDS", 0.01)

    async def get_and_settle() -> httpx.Response:
        async with route.client(explicit_account) as client:
            try:
                response = await route.ask(client, KB, PDF_KEY)
            finally:
                release.set()
            # The timed-out build was shielded and is still running; let it
            # finish inside this loop so its registry entry is dropped.
            await eventually(lambda: route.app.state.book_catalog_builds._running == {})
            return response

    response = asyncio.run(get_and_settle())

    assert response.status_code == 503
    assert response.headers["retry-after"] == "10"
    assert response.json()["detail"] == KbRecordView.GENERIC_CATALOG_ERROR
    assert calls == [PDF_KEY]


def test_concurrent_requests_share_one_catalog_build(
    books, route, explicit_account, monkeypatch
) -> None:
    calls: list[int] = []
    real = TreeCatalogBuilder.document_sections

    def slow(cls, resource, document_key):
        calls.append(1)
        # Long enough that the second request arrives mid-build.
        time.sleep(0.2)
        return real(resource, document_key)

    monkeypatch.setattr(TreeCatalogBuilder, "document_sections", classmethod(slow))

    async def get_twice() -> list[httpx.Response]:
        async with route.client(explicit_account) as client:
            return await asyncio.gather(
                route.ask(client, KB, PDF_KEY), route.ask(client, KB, PDF_KEY)
            )

    first, second = asyncio.run(get_twice())

    assert [first.status_code, second.status_code] == [200, 200]
    assert first.json()["source"] == "tree_catalog"
    assert second.json() == first.json()
    assert len(calls) == 1


def test_a_retry_after_a_timeout_joins_the_running_build(
    books, route, explicit_account, monkeypatch
) -> None:
    calls: list[int] = []
    real = TreeCatalogBuilder.document_sections

    def slow(cls, resource, document_key):
        calls.append(1)
        time.sleep(0.3)
        return real(resource, document_key)

    monkeypatch.setattr(TreeCatalogBuilder, "document_sections", classmethod(slow))
    monkeypatch.setattr(TreeCatalogBuilder, "BUILD_TIMEOUT_SECONDS", 0.05)

    async def get_timeout_then_retry() -> tuple[httpx.Response, httpx.Response]:
        async with route.client(explicit_account) as client:
            first = await route.ask(client, KB, PDF_KEY)
            # The first request gave up, but its build did not stop; the retry
            # waits on that same build instead of starting another.
            monkeypatch.setattr(TreeCatalogBuilder, "BUILD_TIMEOUT_SECONDS", HANG_GUARD_S)
            return first, await route.ask(client, KB, PDF_KEY)

    first, second = asyncio.run(get_timeout_then_retry())

    assert first.status_code == 503
    assert first.headers["retry-after"] == "10"
    assert second.status_code == 200, second.text
    assert second.json()["source"] == "tree_catalog"
    assert len(calls) == 1


def test_the_route_answers_503_with_retry_after_when_slots_are_full(
    books, route, explicit_account, monkeypatch
) -> None:
    started = threading.Event()
    release = threading.Event()

    def blocking(cls, _resource, _document_key):
        started.set()
        release.wait(HANG_GUARD_S)
        return None

    monkeypatch.setattr(TreeCatalogBuilder, "document_sections", classmethod(blocking))
    monkeypatch.setattr(BookCatalogBuilds, "MAX_CONCURRENT_BUILDS", 1)

    async def run() -> None:
        async with route.client(explicit_account) as client:
            first = asyncio.ensure_future(route.ask(client, KB, "first.pdf"))
            await eventually(started.is_set)
            second = await route.ask(client, KB, "second.pdf")
            assert second.status_code == 503
            assert second.headers["retry-after"] == "10"
            assert second.json()["detail"] == KbRecordView.GENERIC_CATALOG_ERROR
            release.set()
            # The first build returns ``None``, which the route reports as a
            # missing document; the point here is that its slot was released.
            assert (await first).status_code == 404

    try:
        asyncio.run(run())
    finally:
        release.set()


# How builds share workers


def test_a_timed_out_build_keeps_its_slot_and_a_retry_joins_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The thread keeps its slot after the waiter gives up; retries join it."""
    calls: list[str] = []
    started = threading.Event()
    release = threading.Event()

    def slow(cls, resource, _document_key):
        calls.append(resource.name)
        started.set()
        release.wait(HANG_GUARD_S)
        return resource.name

    monkeypatch.setattr(TreeCatalogBuilder, "document_sections", classmethod(slow))
    monkeypatch.setattr(BookCatalogBuilds, "MAX_CONCURRENT_BUILDS", 1)
    first = SimpleNamespace(name="first-library", base_dir=tmp_path / "first")
    second = SimpleNamespace(name="second-library", base_dir=tmp_path / "second")

    async def run() -> None:
        builds = BookCatalogBuilds()
        with pytest.raises(TimeoutError):
            await builds.build(first, PDF_KEY, timeout=0.05)
        await eventually(started.is_set)
        assert started.is_set()
        # The waiter timed out, but the worker still owns the only slot.
        assert builds._running != {}

        # A retry for the same book joins that worker instead of adding one.
        with pytest.raises(TimeoutError):
            await builds.build(first, PDF_KEY, timeout=0.05)
        assert calls == ["first-library"]

        # Another library cannot start while the slow worker holds the slot.
        with pytest.raises(TimeoutError):
            await builds.build(second, PDF_KEY, timeout=HANG_GUARD_S)
        assert calls == ["first-library"]

        # The same-key retry joins the shared worker; its delayed freshness
        # read must finish before the worker is released.
        joined = asyncio.ensure_future(builds.build(first, PDF_KEY, timeout=HANG_GUARD_S))
        await asyncio.sleep(0.05)
        release.set()
        assert await joined == "first-library"
        assert calls == ["first-library"]
        # Once the thread returned, its slot is free for another library.
        assert await builds.build(second, PDF_KEY, timeout=HANG_GUARD_S) == "second-library"
        assert calls == ["first-library", "second-library"]

    try:
        asyncio.run(run())
    finally:
        release.set()


def test_a_raising_shared_build_is_evicted_and_not_reused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[int] = []

    def explode(cls, _resource, _document_key):
        calls.append(1)
        raise OSError("lost the catalog database")

    monkeypatch.setattr(TreeCatalogBuilder, "document_sections", classmethod(explode))
    resource = SimpleNamespace(name=KB, base_dir=tmp_path / "library")

    async def run() -> None:
        builds = BookCatalogBuilds()
        with pytest.raises(OSError):
            await builds.build(resource, PDF_KEY, timeout=HANG_GUARD_S)
        assert builds._running == {}

        # The failed answer is not cached as a shared result.
        with pytest.raises(OSError):
            await builds.build(resource, PDF_KEY, timeout=HANG_GUARD_S)
        assert len(calls) == 2

    asyncio.run(run())


def test_concurrent_builds_are_capped(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[str] = []
    started = threading.Event()
    release = threading.Event()

    def slow(cls, resource, _document_key):
        calls.append(resource.name)
        started.set()
        release.wait(HANG_GUARD_S)
        return resource.name

    monkeypatch.setattr(TreeCatalogBuilder, "document_sections", classmethod(slow))
    monkeypatch.setattr(BookCatalogBuilds, "MAX_CONCURRENT_BUILDS", 1)
    first = SimpleNamespace(name="first-library", base_dir=tmp_path / "first")
    second = SimpleNamespace(name="second-library", base_dir=tmp_path / "second")

    async def run() -> None:
        builds = BookCatalogBuilds()
        running = asyncio.ensure_future(builds.build(first, PDF_KEY, timeout=HANG_GUARD_S))
        await eventually(started.is_set)
        assert started.is_set()

        # A third library cannot start another worker while the cap is full.
        with pytest.raises(TimeoutError):
            await builds.build(second, PDF_KEY, timeout=HANG_GUARD_S)
        assert calls == ["first-library"]

        release.set()
        assert await running == "first-library"
        assert await builds.build(second, PDF_KEY, timeout=HANG_GUARD_S) == "second-library"

    try:
        asyncio.run(run())
    finally:
        release.set()


def test_a_same_named_library_in_another_root_does_not_share_a_build(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """KB names repeat per user, so the library root has to key the build."""
    calls: list[str] = []

    def slow(cls, resource, _document_key):
        calls.append(str(resource.base_dir))
        time.sleep(0.2)
        return str(resource.base_dir)

    monkeypatch.setattr(TreeCatalogBuilder, "document_sections", classmethod(slow))
    mine = SimpleNamespace(name=KB, base_dir=tmp_path / "user-a")
    theirs = SimpleNamespace(name=KB, base_dir=tmp_path / "user-b")

    async def build_both() -> list[str]:
        builds = BookCatalogBuilds()
        return list(
            await asyncio.gather(
                builds.build(mine, PDF_KEY, timeout=HANG_GUARD_S),
                builds.build(theirs, PDF_KEY, timeout=HANG_GUARD_S),
            )
        )

    catalogs = asyncio.run(build_both())

    # Each account parsed its own book instead of joining the other's build.
    assert catalogs == [str(mine.base_dir), str(theirs.base_dir)]
    assert sorted(calls) == [str(mine.base_dir), str(theirs.base_dir)]


def test_one_resource_still_shares_its_own_build(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[int] = []

    def slow(cls, _resource, _document_key):
        calls.append(1)
        time.sleep(0.2)
        return "catalog"

    monkeypatch.setattr(TreeCatalogBuilder, "document_sections", classmethod(slow))
    resource = SimpleNamespace(name=KB, base_dir=tmp_path / "user-a")

    async def build_twice() -> list[str]:
        builds = BookCatalogBuilds()
        return list(
            await asyncio.gather(
                builds.build(resource, PDF_KEY, timeout=HANG_GUARD_S),
                builds.build(resource, PDF_KEY, timeout=HANG_GUARD_S),
            )
        )

    assert asyncio.run(build_twice()) == ["catalog", "catalog"]
    assert len(calls) == 1


# Workers that hang


def test_a_wedged_build_is_abandoned_and_its_slot_is_reclaimed(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A build past the hard deadline must not hold the only slot forever."""
    started = threading.Event()
    release = threading.Event()

    def blocking(cls, resource, _document_key):
        if resource.name == "stuck-library":
            started.set()
            release.wait(HANG_GUARD_S)
            return "late"
        return "fresh"

    monkeypatch.setattr(TreeCatalogBuilder, "document_sections", classmethod(blocking))
    monkeypatch.setattr(BookCatalogBuilds, "MAX_CONCURRENT_BUILDS", 1)
    clock = ManualClock()
    clock.install(monkeypatch, book_catalog_builds)
    stuck = SimpleNamespace(name="stuck-library", base_dir=tmp_path / "stuck")
    fresh = SimpleNamespace(name="fresh-library", base_dir=tmp_path / "fresh")

    async def run() -> None:
        builds = BookCatalogBuilds()
        with caplog.at_level("WARNING"):
            with pytest.raises(TimeoutError):
                await builds.build(stuck, PDF_KEY, timeout=0.01)
            await eventually(started.is_set)
            assert started.is_set()
            clock.advance(builds.BUILD_HARD_DEADLINE_SECONDS)
            # The stuck build is older than the hard deadline: its slot is
            # free again even though its thread has not returned.
            builds._expire_stale()
            builds._expire_stale()
            assert await builds.build(fresh, PDF_KEY, timeout=HANG_GUARD_S) == "fresh"
            await asyncio.sleep(0)
            assert builds._running == {}
            assert builds._active == 0

    try:
        asyncio.run(run())
    finally:
        release.set()

    abandoned = [record for record in caplog.records if "Abandoning" in record.message]
    assert len(abandoned) == 1
    assert "stuck-library" in abandoned[0].message
    assert PDF_KEY in abandoned[0].message


def test_a_late_result_from_an_abandoned_build_does_not_corrupt_the_registry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    first_started = threading.Event()
    first_release = threading.Event()
    second_started = threading.Event()
    second_release = threading.Event()
    calls = {"count": 0}

    def blocking(cls, _resource, _document_key):
        calls["count"] += 1
        if calls["count"] == 1:
            first_started.set()
            first_release.wait(HANG_GUARD_S)
            return "late"
        second_started.set()
        second_release.wait(HANG_GUARD_S)
        return "replacement"

    monkeypatch.setattr(TreeCatalogBuilder, "document_sections", classmethod(blocking))
    monkeypatch.setattr(BookCatalogBuilds, "MAX_CONCURRENT_BUILDS", 1)
    clock = ManualClock()
    clock.install(monkeypatch, book_catalog_builds)
    resource = SimpleNamespace(name=KB, base_dir=tmp_path / "library")

    async def run() -> None:
        builds = BookCatalogBuilds()
        with pytest.raises(TimeoutError):
            await builds.build(resource, PDF_KEY, timeout=0.01)
        await eventually(first_started.is_set)
        assert first_started.is_set()
        clock.advance(builds.BUILD_HARD_DEADLINE_SECONDS)

        builds._expire_stale()
        assert builds._active == 0
        replacement = asyncio.ensure_future(builds.build(resource, PDF_KEY, timeout=HANG_GUARD_S))
        await eventually(second_started.is_set)
        assert second_started.is_set()
        assert builds._active == 1

        # The abandoned thread returns late; its completion must not free the
        # replacement's slot or drop its registry entry.
        first_release.set()
        await asyncio.sleep(0.1)
        assert builds._active == 1
        assert list(builds._running) == [(str(resource.base_dir), KB, PDF_KEY)]

        second_release.set()
        assert await replacement == "replacement"
        await asyncio.sleep(0)
        assert builds._running == {}
        assert builds._active == 0

    try:
        asyncio.run(run())
    finally:
        first_release.set()
        second_release.set()


# Handing a result back to the loop


def test_run_in_thread_resolves_and_propagates_without_polling() -> None:
    async def run() -> None:
        assert await BookCatalogBuilds._run_in_thread(lambda: {"value": 7}) == {"value": 7}

        def explode() -> None:
            raise OSError("worker failed")

        with pytest.raises(OSError, match="worker failed"):
            await BookCatalogBuilds._run_in_thread(explode)

    asyncio.run(run())


def test_a_finished_thread_wakes_a_page_when_nothing_else_happens() -> None:
    """A server without other work must not leave the reader waiting for its next timer."""
    timer: list[str] = []

    async def run() -> str:
        # Ends a page that nothing wakes. It must never fire.
        asyncio.get_running_loop().call_later(3.0, timer.append, "woken by the timer")
        # The thread ends when the loop is long asleep.
        return await BookCatalogBuilds._run_in_thread(lambda: time.sleep(0.05) or "catalog")

    assert asyncio.run(run()) == "catalog"
    assert timer == []


def test_run_in_thread_drops_a_worker_that_finishes_after_cancellation() -> None:
    release = threading.Event()

    def slow() -> str:
        release.wait(HANG_GUARD_S)
        return "late"

    async def run() -> None:
        task = asyncio.ensure_future(BookCatalogBuilds._run_in_thread(slow))
        await asyncio.sleep(0.02)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        # The worker finishes with no waiter; dropping the result must not
        # raise on the loop thread.
        release.set()
        await asyncio.sleep(0.1)

    try:
        asyncio.run(run())
    finally:
        release.set()
