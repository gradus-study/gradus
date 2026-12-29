# MIT-licensed project file (not derived from DeepTutor sources).
"""Bounded page-count reads through the catalog worker registry."""

from __future__ import annotations

import asyncio
import threading
from types import SimpleNamespace

import pytest

from deeptutor.services.rag import book_catalog_builds
from deeptutor.services.rag.book_catalog_builds import BookCatalogBuilds
from tests._support.timing import HANG_GUARD_S, ManualClock, eventually

pytestmark = pytest.mark.usefixtures("library_search")

PAGES = {"first.pdf": 2, "second.pdf": 3, "third.pdf": 4}


@pytest.fixture
def count(monkeypatch):
    started: list[str] = []
    gates = {key: threading.Event() for key in PAGES}

    def page_count(_resource, key, _digest):
        started.append(key)
        gates[key].wait(HANG_GUARD_S)
        return PAGES[key]

    from deeptutor.services.rag.pipelines.library_search.book_catalog import TreeCatalogBuilder

    monkeypatch.setattr(TreeCatalogBuilder, "document_page_count", page_count)

    def ask(builds: BookCatalogBuilds, key: str, *, timeout: float = HANG_GUARD_S):
        return builds.page_count(
            SimpleNamespace(name="books", base_dir="/synthetic"), key, "digest", timeout=timeout
        )

    return SimpleNamespace(ask=ask, started=started, gates=gates)


def test_page_count_reads_share_a_small_bound(count, monkeypatch) -> None:
    monkeypatch.setattr(BookCatalogBuilds, "MAX_CONCURRENT_PAGE_COUNTS", 2)

    async def run() -> None:
        builds = BookCatalogBuilds()
        for key in ("first.pdf", "second.pdf"):
            with pytest.raises(TimeoutError):
                await count.ask(builds, key, timeout=0.01)
        await eventually(lambda: len(count.started) == 2)

        with pytest.raises(TimeoutError, match="limit is reached"):
            await count.ask(builds, "third.pdf")
        assert len(count.started) == 2

        count.gates["first.pdf"].set()
        count.gates["second.pdf"].set()
        await eventually(lambda: builds._page_counts == 0)
        assert await count.ask(builds, "third.pdf") == PAGES["third.pdf"]

    asyncio.run(run())


def test_a_wedged_page_count_is_abandoned_and_its_slot_is_reclaimed(
    count, monkeypatch, caplog
) -> None:
    monkeypatch.setattr(BookCatalogBuilds, "MAX_CONCURRENT_PAGE_COUNTS", 1)
    clock = ManualClock()
    clock.install(monkeypatch, book_catalog_builds)

    async def run() -> None:
        builds = BookCatalogBuilds()
        with pytest.raises(TimeoutError):
            await count.ask(builds, "first.pdf", timeout=0.01)
        await eventually(lambda: count.started == ["first.pdf"])

        clock.advance(builds.PAGE_COUNT_HARD_DEADLINE_SECONDS - 1)
        with pytest.raises(TimeoutError, match="limit is reached"):
            await count.ask(builds, "second.pdf")

        clock.advance(1)
        fresh = asyncio.ensure_future(count.ask(builds, "second.pdf"))
        await eventually(lambda: count.started == ["first.pdf", "second.pdf"])
        count.gates["second.pdf"].set()
        assert await fresh == PAGES["second.pdf"]
        builds._expire_stale()
        assert builds._page_counts == 0
        assert builds._page_count_runs == {}

    with caplog.at_level("WARNING"):
        asyncio.run(run())

    [abandoned] = [record for record in caplog.records if "Abandoning" in record.message]
    assert "page count" in abandoned.message
    assert "first.pdf" in abandoned.message


def test_a_late_page_count_result_is_discarded(count, monkeypatch) -> None:
    monkeypatch.setattr(BookCatalogBuilds, "MAX_CONCURRENT_PAGE_COUNTS", 1)
    clock = ManualClock()
    clock.install(monkeypatch, book_catalog_builds)

    async def run() -> None:
        builds = BookCatalogBuilds()
        with pytest.raises(TimeoutError):
            await count.ask(builds, "first.pdf", timeout=0.01)
        await eventually(lambda: count.started == ["first.pdf"])
        clock.advance(builds.PAGE_COUNT_HARD_DEADLINE_SECONDS)

        replacement = asyncio.ensure_future(count.ask(builds, "second.pdf"))
        await eventually(lambda: count.started == ["first.pdf", "second.pdf"])
        count.gates["first.pdf"].set()
        await asyncio.sleep(0)
        assert not replacement.done()
        assert builds._page_counts == 1
        assert len(builds._page_count_runs) == 1

        count.gates["second.pdf"].set()
        assert await replacement == PAGES["second.pdf"]
        await eventually(lambda: builds._page_counts == 0)

    asyncio.run(run())
