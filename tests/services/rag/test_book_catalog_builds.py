# MIT-licensed project file (not derived from DeepTutor sources).
"""The workers that build tables of contents: one per book, a few at once, none for ever.

A build is slow or hangs because the disk does not give the parsed file of its book: only a
build reads that file, and a second build of the same book would read it a second time.
"""

from __future__ import annotations

import asyncio
import threading
import time
from typing import Any

import httpx
import pytest

pytestmark = pytest.mark.usefixtures("library_search")

from deeptutor.access.account import account_context
from deeptutor.services.kb_visibility import KbRecordView
from deeptutor.services.rag import book_catalog_builds
from deeptutor.services.rag.book_catalog_builds import BookCatalogBuilds
from deeptutor.services.rag.pipelines.library_search.book_catalog import TreeCatalogBuilder
from tests._support.parsed_pages import block, page
from tests._support.recognized_books import CatalogRoute, add_book, resource
from tests._support.slow_disk import only_one_catalog_worker
from tests._support.timing import HANG_GUARD_S, ManualClock, eventually
from tests.services.rag._catalog_service_support import catalogs, document_id

pytestmark = pytest.mark.usefixtures("explicit_account")

KB = "books"
PDF_KEY = "synthetic.pdf"


def _pages(title: str) -> list[dict[str, Any]]:
    return [page(0, [block("heading", title), block("text", "合成正文。")])]


@pytest.fixture
def shelf(libraries, disk):
    """Make a library with one indexed book, whose parsed file the disk holds back."""

    def make(name: str, title: str, *, held: bool = True):
        library = libraries.site(name)
        parsed = add_book(library, PDF_KEY, _pages(title), edition=name)
        library.index()
        if held:
            disk.hold(parsed)
        return library

    return make


@pytest.fixture
def route() -> CatalogRoute:
    return CatalogRoute()


def _build(builds: BookCatalogBuilds, library, *, timeout: float = HANG_GUARD_S):
    return builds.build(resource(library), document_id(library, PDF_KEY), timeout=timeout)


async def _ask(route: CatalogRoute, client, library, key: str = PDF_KEY):
    return await route.ask(client, library.name, document_id(library, key))


def _titles(answer) -> list[str]:
    """The sections of a catalog, or of the response that carries it."""
    if isinstance(answer, httpx.Response):
        assert answer.status_code == 200, answer.text
        return [section["title"] for section in answer.json()["sections"]]
    return [section["title"] for section in answer.sections]


# What a reader gets meanwhile


def test_a_slow_catalog_build_is_a_retryable_503(
    shelf, disk, route, explicit_account, monkeypatch
) -> None:
    library = shelf(KB, "第一章")
    monkeypatch.setattr(TreeCatalogBuilder, "BUILD_TIMEOUT_SECONDS", 0.01)

    async def run() -> None:
        async with route.client(explicit_account) as client:
            response = await _ask(route, client, library)

            assert response.status_code == 503
            assert response.headers["retry-after"] == "10"
            assert response.json()["detail"] == KbRecordView.GENERIC_CATALOG_ERROR

            # The build itself did not stop: it finishes, and the next request has its result.
            disk.answer_all()
            await eventually(lambda: route.app.state.book_catalog_builds._running == {})
            monkeypatch.setattr(TreeCatalogBuilder, "BUILD_TIMEOUT_SECONDS", HANG_GUARD_S)
            assert _titles(await _ask(route, client, library)) == ["第一章"]

    asyncio.run(run())

    assert len(disk.begun) == 1


def test_concurrent_requests_share_one_catalog_build(
    shelf, disk, route, explicit_account, monkeypatch
) -> None:
    library = shelf(KB, "第一章")
    second_build_started = asyncio.Event()
    original_build = BookCatalogBuilds.build
    calls = 0

    async def counted_build(self, *args, **kwargs):
        nonlocal calls
        calls += 1
        if calls == 2:
            second_build_started.set()
        return await original_build(self, *args, **kwargs)

    monkeypatch.setattr(BookCatalogBuilds, "build", counted_build)

    async def get_twice() -> list[httpx.Response]:
        async with route.client(explicit_account) as client:
            both = asyncio.gather(_ask(route, client, library), _ask(route, client, library))
            await eventually(lambda: bool(disk.begun))
            await asyncio.wait_for(second_build_started.wait(), timeout=HANG_GUARD_S)
            disk.answer_all()
            return await both

    first, second = asyncio.run(get_twice())

    assert _titles(first) == ["第一章"]
    assert first.json()["source"] == "tree_catalog"
    assert second.status_code == 200
    assert second.json() == first.json()
    assert len(disk.begun) == 1


def test_a_retry_after_a_timeout_joins_the_running_build(
    shelf, disk, route, explicit_account, monkeypatch
) -> None:
    library = shelf(KB, "第一章")
    monkeypatch.setattr(TreeCatalogBuilder, "BUILD_TIMEOUT_SECONDS", 0.05)

    async def run() -> None:
        async with route.client(explicit_account) as client:
            # Each gives up, but the build of the first does not stop, and the others wait on it.
            for _ in range(3):
                response = await _ask(route, client, library)
                assert response.status_code == 503
                assert response.headers["retry-after"] == "10"
            monkeypatch.setattr(TreeCatalogBuilder, "BUILD_TIMEOUT_SECONDS", HANG_GUARD_S)
            last = asyncio.ensure_future(_ask(route, client, library))
            disk.answer_all()
            answer = await last
            assert _titles(answer) == ["第一章"]
            assert answer.json()["source"] == "tree_catalog"

    asyncio.run(run())

    assert len(disk.begun) == 1


def test_the_route_answers_503_with_retry_after_when_slots_are_full(
    libraries, disk, route, explicit_account, monkeypatch
) -> None:
    library = libraries.site(KB)
    parsed = [add_book(library, f"{name}.pdf", _pages(name)) for name in ("first", "second")]
    library.index()
    disk.hold(parsed[0])
    monkeypatch.setattr(BookCatalogBuilds, "MAX_CONCURRENT_BUILDS", 1)

    async def run() -> None:
        async with route.client(explicit_account) as client:
            first = asyncio.ensure_future(_ask(route, client, library, "first.pdf"))
            await eventually(lambda: disk.begun == parsed[:1])
            second = await _ask(route, client, library, "second.pdf")
            assert second.status_code == 503
            assert second.headers["retry-after"] == "10"
            assert second.json()["detail"] == KbRecordView.GENERIC_CATALOG_ERROR
            disk.answer_all()
            assert _titles(await first) == ["first"]
            # Its slot was released.
            assert _titles(await _ask(route, client, library, "second.pdf")) == ["second"]

    asyncio.run(run())


# How builds share workers


def test_a_timed_out_build_keeps_its_slot_and_a_retry_joins_it(shelf, disk, monkeypatch) -> None:
    """The thread keeps its slot after the waiter gives up; retries join it."""
    monkeypatch.setattr(BookCatalogBuilds, "MAX_CONCURRENT_BUILDS", 1)
    first = shelf("first-library", "第一本")
    second = shelf("second-library", "第二本")

    async def run() -> None:
        builds = BookCatalogBuilds()
        with pytest.raises(TimeoutError):
            await _build(builds, first, timeout=0.05)
        await eventually(lambda: bool(disk.begun))
        # A retry for the same book joins that worker instead of adding one.
        with pytest.raises(TimeoutError):
            await _build(builds, first, timeout=0.05)
        # Another library cannot start while the slow worker holds the slot.
        with pytest.raises(TimeoutError):
            await _build(builds, second)
        assert len(disk.begun) == 1

        joined = asyncio.ensure_future(_build(builds, first))
        disk.answer_all()
        assert _titles(await joined) == ["第一本"]
        assert len(disk.begun) == 1
        # Once the thread returned, its slot is free for another library.
        assert _titles(await _build(builds, second)) == ["第二本"]
        assert len(disk.begun) == 2

    asyncio.run(run())


def test_a_missing_shared_build_is_evicted_and_not_reused(libraries) -> None:
    library = libraries.site(KB, {"unrelated.md": "# 合成小节\n\n合成正文。\n"})
    library.index()
    add_book(library, PDF_KEY, _pages("第一章"))
    builds = BookCatalogBuilds()

    # Not indexed yet, so there is nothing to build from.
    for _ in range(2):
        assert (
            asyncio.run(builds.build(resource(library), "not-yet-indexed", timeout=HANG_GUARD_S))
            is None
        )
    library.index()

    # The failed answer is not cached as a shared result.
    assert _titles(asyncio.run(_build(builds, library))) == ["第一章"]


def test_concurrent_builds_are_capped(shelf, disk, monkeypatch) -> None:
    monkeypatch.setattr(BookCatalogBuilds, "MAX_CONCURRENT_BUILDS", 2)
    held = [shelf(f"held-{index}", f"第{index}本") for index in range(2)]
    other = shelf("other-library", "另一本")

    async def run() -> None:
        builds = BookCatalogBuilds()
        running = [asyncio.ensure_future(_build(builds, library)) for library in held]
        await eventually(lambda: len(disk.begun) == 2)

        # A third library cannot start another worker while the cap is full.
        with pytest.raises(TimeoutError):
            await _build(builds, other)
        assert len(disk.begun) == 2

        disk.answer_all()
        assert [_titles(catalog) for catalog in await asyncio.gather(*running)] == [
            ["第0本"],
            ["第1本"],
        ]
        assert _titles(await _build(builds, other)) == ["另一本"]

    asyncio.run(run())


def test_a_same_named_library_in_another_root_does_not_share_a_build(
    shelf, libraries, disk, make_user
) -> None:
    """KB names repeat per user, so the library root has to key the build."""
    student = make_user("student")
    site = shelf(KB, "站点的章节")
    own = libraries.own(student.id, KB)
    with account_context(student.id):
        parsed = add_book(own, PDF_KEY, _pages("自己的章节"), edition="own")
        own.index()
    disk.hold(parsed)

    async def build_both() -> list[Any]:
        builds = BookCatalogBuilds()
        both = asyncio.gather(_build(builds, site), _build(builds, own))
        # Both are at work at the same time, each on its own book.
        await eventually(lambda: len(set(disk.begun)) == 2)
        disk.answer_all()
        return await both

    # Each account parsed its own book instead of joining the other's build.
    assert [_titles(catalog) for catalog in asyncio.run(build_both())] == [
        ["站点的章节"],
        ["自己的章节"],
    ]
    assert len(disk.begun) == 2


def test_one_resource_still_shares_its_own_build(shelf, disk) -> None:
    library = shelf(KB, "第一章")

    async def build_twice() -> list[Any]:
        builds = BookCatalogBuilds()
        both = asyncio.gather(_build(builds, library), _build(builds, library))
        await eventually(lambda: bool(disk.begun))
        # Long enough that the second one arrives mid-build.
        await asyncio.sleep(0)
        disk.answer_all()
        return await both

    assert [_titles(catalog) for catalog in asyncio.run(build_twice())] == [["第一章"]] * 2
    assert len(disk.begun) == 1


# Workers that hang


def test_a_wedged_build_is_abandoned_and_its_slot_is_reclaimed(
    shelf, disk, monkeypatch, caplog
) -> None:
    """A build past the hard deadline must not hold the only slot forever."""
    monkeypatch.setattr(BookCatalogBuilds, "MAX_CONCURRENT_BUILDS", 1)
    clock = ManualClock()
    clock.install(monkeypatch, book_catalog_builds)
    stuck = shelf("stuck-library", "卡住的")
    fresh = shelf("fresh-library", "新的", held=False)

    async def run() -> None:
        builds = BookCatalogBuilds()
        with pytest.raises(TimeoutError):
            await _build(builds, stuck, timeout=0.01)
        await eventually(lambda: bool(disk.begun))
        # Just short of the deadline it is merely slow, and keeps its slot.
        clock.advance(builds.BUILD_HARD_DEADLINE_SECONDS - 1)
        with pytest.raises(TimeoutError):
            await _build(builds, fresh)
        clock.advance(1)
        # Now the slot is free again even though the thread has not returned.
        assert _titles(await _build(builds, fresh)) == ["新的"]
        builds._expire_stale()
        assert builds._running == {}
        assert builds._active == 0

    with caplog.at_level("WARNING"):
        asyncio.run(run())

    [abandoned] = [record for record in caplog.records if "Abandoning" in record.message]
    assert "stuck-library" in abandoned.message
    assert document_id(stuck, PDF_KEY) in abandoned.message


def test_a_late_result_from_an_abandoned_build_does_not_corrupt_the_registry(
    shelf, disk, monkeypatch
) -> None:
    monkeypatch.setattr(BookCatalogBuilds, "MAX_CONCURRENT_BUILDS", 1)
    clock = ManualClock()
    clock.install(monkeypatch, book_catalog_builds)
    library = shelf(KB, "第一章")
    other = shelf("other-library", "另一本", held=False)

    async def run() -> None:
        builds = BookCatalogBuilds()
        with pytest.raises(TimeoutError):
            await _build(builds, library, timeout=0.01)
        await eventually(lambda: len(disk.begun) == 1)
        clock.advance(builds.BUILD_HARD_DEADLINE_SECONDS)
        replacement = asyncio.ensure_future(_build(builds, library))
        await eventually(lambda: len(disk.begun) == 2)

        # The abandoned thread returns late; its completion must not free the
        # replacement's slot or drop its registry entry.
        disk.answer(0)
        await only_one_catalog_worker()
        assert list(catalogs(library)) == [PDF_KEY]
        assert not replacement.done()
        assert builds._active == 1
        assert list(builds._running) == [(str(library.base), KB, document_id(library, PDF_KEY))]
        with pytest.raises(TimeoutError):
            await _build(builds, other)

        disk.answer(1)
        assert _titles(await replacement) == ["第一章"]
        assert _titles(await _build(builds, other)) == ["另一本"]
        await asyncio.sleep(0)
        assert builds._running == {}
        assert builds._active == 0

    asyncio.run(run())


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
        return await BookCatalogBuilds._run_in_thread(lambda: "catalog")

    assert asyncio.run(run()) == "catalog"
    assert timer == []


def test_run_in_thread_drops_a_worker_that_finishes_after_cancellation() -> None:
    release = threading.Event()

    def slow() -> str:
        release.wait(HANG_GUARD_S)
        return "late"

    raised: list[dict[str, Any]] = []

    async def run() -> None:
        loop = asyncio.get_running_loop()
        loop.set_exception_handler(lambda _loop, context: raised.append(context))
        task = asyncio.ensure_future(BookCatalogBuilds._run_in_thread(slow))
        await asyncio.sleep(0)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        # The worker finishes with no waiter; dropping the result must not
        # raise on the loop thread.
        release.set()
        await asyncio.sleep(0)

    try:
        asyncio.run(run())
    finally:
        release.set()

    assert raised == []
