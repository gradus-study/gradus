# MIT-licensed project file (not derived from DeepTutor sources).
"""Page counts read beside a table of contents: few at once, and none that holds a slot for ever.

A read hangs because the disk does not give the page list of the index.
"""

from __future__ import annotations

import asyncio
from hashlib import sha256

import pytest

from deeptutor.services.rag import book_catalog_builds
from deeptutor.services.rag.book_catalog_builds import BookCatalogBuilds
from tests._support.parsed_pages import block, page
from tests._support.recognized_books import add_book, index_folder, resource
from tests._support.slow_disk import only_one_catalog_worker
from tests._support.timing import HANG_GUARD_S, ManualClock, eventually

pytestmark = pytest.mark.usefixtures("explicit_account", "library_search")

#: The books, and how many pages each has.
PAGES = {"first.pdf": 2, "second.pdf": 3, "third.pdf": 4}


@pytest.fixture
def count(libraries, disk):
    """Ask for the page count of a book in an index whose page list the disk holds back."""
    library = libraries.site("books")
    for key, pages in PAGES.items():
        add_book(library, key, [page(0, [block("text", "合成正文。")])], page_count=pages)
    library.index()
    disk.hold(index_folder(library) / "source_pages.json")

    def ask(builds: BookCatalogBuilds, key: str, *, timeout: float = HANG_GUARD_S):
        digest = sha256((library.raw / key).read_bytes()).hexdigest()
        return builds.page_count(resource(library), key, digest, timeout=timeout)

    return ask


def test_page_count_reads_share_a_small_bound(count, disk, monkeypatch) -> None:
    """A page-count burst must not spawn one thread per request."""
    monkeypatch.setattr(BookCatalogBuilds, "MAX_CONCURRENT_PAGE_COUNTS", 2)

    async def run() -> None:
        builds = BookCatalogBuilds()
        for key in ("first.pdf", "second.pdf"):
            with pytest.raises(TimeoutError):
                await count(builds, key, timeout=0.01)
        await eventually(lambda: len(disk.begun) == 2)
        # Both slots are held by threads that have not returned, although nobody
        # waits for them; a third request is refused without another thread.
        with pytest.raises(TimeoutError, match="limit is reached"):
            await count(builds, "third.pdf")
        assert len(disk.begun) == 2

        disk.answer_all()
        await eventually(lambda: builds._page_counts == 0)
        assert await count(builds, "third.pdf") == PAGES["third.pdf"]

    asyncio.run(run())


def test_a_wedged_page_count_is_abandoned_and_its_slot_is_reclaimed(
    count, disk, monkeypatch, caplog
) -> None:
    """A page-count read past the hard deadline must not hold its slot forever."""
    monkeypatch.setattr(BookCatalogBuilds, "MAX_CONCURRENT_PAGE_COUNTS", 1)
    clock = ManualClock()
    clock.install(monkeypatch, book_catalog_builds)

    async def run() -> None:
        builds = BookCatalogBuilds()
        with pytest.raises(TimeoutError):
            await count(builds, "first.pdf", timeout=0.01)
        await eventually(lambda: len(disk.begun) == 1)
        # The thread may still be merely slow, so its slot is held.
        clock.advance(builds.PAGE_COUNT_HARD_DEADLINE_SECONDS - 1)
        with pytest.raises(TimeoutError, match="limit is reached"):
            await count(builds, "second.pdf")
        clock.advance(1)
        # Past the hard deadline the next reader has the slot, even though the
        # thread has not returned.
        fresh = asyncio.ensure_future(count(builds, "second.pdf"))
        await eventually(lambda: len(disk.begun) == 2)
        disk.answer(1)
        assert await fresh == PAGES["second.pdf"]
        builds._expire_stale()
        assert builds._page_counts == 0
        assert builds._page_count_runs == {}

    with caplog.at_level("WARNING"):
        asyncio.run(run())

    [abandoned] = [record for record in caplog.records if "Abandoning" in record.message]
    assert "page count" in abandoned.message
    assert "first.pdf" in abandoned.message


def test_a_late_page_count_result_is_discarded(count, disk, monkeypatch) -> None:
    """An abandoned read's late result must not touch the replacement slot."""
    monkeypatch.setattr(BookCatalogBuilds, "MAX_CONCURRENT_PAGE_COUNTS", 1)
    clock = ManualClock()
    clock.install(monkeypatch, book_catalog_builds)

    async def run() -> None:
        builds = BookCatalogBuilds()
        with pytest.raises(TimeoutError):
            await count(builds, "first.pdf", timeout=0.01)
        await eventually(lambda: len(disk.begun) == 1)
        [wedged] = builds._page_count_runs.values()
        clock.advance(builds.PAGE_COUNT_HARD_DEADLINE_SECONDS)

        replacement = asyncio.ensure_future(count(builds, "second.pdf"))
        await eventually(lambda: len(disk.begun) == 2)
        # The abandoned coroutine is cancelled, so the thread's late delivery
        # reaches a done future and is dropped.
        assert wedged.abandoned is True
        assert wedged.task.cancelled() is True

        # The abandoned thread returns late; its completion must not free the
        # replacement's slot or drop its registry entry.
        disk.answer(0)
        await only_one_catalog_worker()
        assert not replacement.done()
        assert builds._page_counts == 1
        assert len(builds._page_count_runs) == 1
        with pytest.raises(TimeoutError, match="limit is reached"):
            await count(builds, "third.pdf")

        disk.answer(1)
        assert await replacement == PAGES["second.pdf"]
        await asyncio.sleep(0)
        assert builds._page_counts == 0
        assert builds._page_count_runs == {}

    asyncio.run(run())
