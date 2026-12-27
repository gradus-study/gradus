# MIT-licensed project file (not derived from DeepTutor sources).
"""Page counts read beside a table of contents: few at once, and none that holds a slot for ever.

``document_page_count`` is replaced where a read has to hang: a small file on the disk cannot do
that on request.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
import threading
from types import SimpleNamespace

import pytest

from deeptutor.services.rag import book_catalog_builds
from deeptutor.services.rag.book_catalog_builds import BookCatalogBuilds
from deeptutor.services.rag.pipelines.cheap_first.book_catalog import TreeCatalogBuilder
from tests._support.timing import HANG_GUARD_S, ManualClock, eventually

DIGEST = "b" * 64
KB = "books"


def test_page_count_reads_share_a_small_bound(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A page-count burst must not spawn one thread per request."""
    started = threading.Event()
    release = threading.Event()
    calls: list[str] = []

    def blocking(cls, _resource, document_key, _source_digest):
        calls.append(document_key)
        started.set()
        release.wait(HANG_GUARD_S)
        return 12

    monkeypatch.setattr(TreeCatalogBuilder, "document_page_count", classmethod(blocking))
    monkeypatch.setattr(BookCatalogBuilds, "MAX_CONCURRENT_PAGE_COUNTS", 2)
    resource = SimpleNamespace(name=KB, base_dir=tmp_path / "library")

    async def run() -> None:
        builds = BookCatalogBuilds()
        with pytest.raises(TimeoutError):
            await builds.page_count(resource, "first.pdf", DIGEST, timeout=0.01)
        await eventually(started.is_set)
        assert started.is_set()
        with pytest.raises(TimeoutError):
            await builds.page_count(resource, "second.pdf", DIGEST, timeout=0.01)
        # Both slots are held by threads that have not returned; a third
        # request is refused without starting another thread.
        with pytest.raises(TimeoutError):
            await builds.page_count(resource, "third.pdf", DIGEST, timeout=0.01)
        assert sorted(calls) == ["first.pdf", "second.pdf"]
        assert builds._page_counts == 2

        # The slot is held by the real thread, not by the waiter's timeout:
        # it returns only after both workers finish.
        release.set()
        await eventually(lambda: builds._page_counts == 0)
        assert builds._page_counts == 0

    try:
        asyncio.run(run())
    finally:
        release.set()


def test_a_wedged_page_count_is_abandoned_and_its_slot_is_reclaimed(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A page-count read past the hard deadline must not hold its slot forever."""
    started = threading.Event()
    release = threading.Event()

    def blocking(cls, _resource, document_key, _source_digest):
        if document_key == "stuck.pdf":
            started.set()
            release.wait(HANG_GUARD_S)
            return 12
        return 34

    monkeypatch.setattr(TreeCatalogBuilder, "document_page_count", classmethod(blocking))
    monkeypatch.setattr(BookCatalogBuilds, "MAX_CONCURRENT_PAGE_COUNTS", 1)
    clock = ManualClock()
    clock.install(monkeypatch, book_catalog_builds)
    resource = SimpleNamespace(name=KB, base_dir=tmp_path / "library")

    async def run() -> None:
        builds = BookCatalogBuilds()
        with caplog.at_level("WARNING"):
            with pytest.raises(TimeoutError):
                await builds.page_count(resource, "stuck.pdf", DIGEST, timeout=0.01)
            await eventually(started.is_set)
            assert started.is_set()
            # The waiter returned at its own timeout, but the thread may still
            # be merely slow, so its slot is held.
            assert builds._page_counts == 1
            clock.advance(builds.PAGE_COUNT_HARD_DEADLINE_SECONDS)
            # Past the hard deadline the slot is reclaimed even though the
            # thread has not returned.
            builds._expire_stale()
            builds._expire_stale()
            assert builds._page_counts == 0
            assert builds._page_count_runs == {}
            # The reclaimed slot is usable by the next reader immediately.
            assert (
                await builds.page_count(resource, "fresh.pdf", DIGEST, timeout=HANG_GUARD_S) == 34
            )

    try:
        asyncio.run(run())
    finally:
        release.set()

    abandoned = [record for record in caplog.records if "Abandoning" in record.message]
    assert len(abandoned) == 1
    assert "page count" in abandoned[0].message
    assert "stuck.pdf" in abandoned[0].message


def test_a_late_page_count_result_is_discarded(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An abandoned read's late result must not touch the replacement slot."""
    counts = {"first.pdf": 12, "second.pdf": 34}
    started = {key: threading.Event() for key in counts}
    release = {key: threading.Event() for key in counts}

    def blocking(cls, _resource, document_key, _source_digest):
        started[document_key].set()
        release[document_key].wait(HANG_GUARD_S)
        return counts[document_key]

    monkeypatch.setattr(TreeCatalogBuilder, "document_page_count", classmethod(blocking))
    monkeypatch.setattr(BookCatalogBuilds, "MAX_CONCURRENT_PAGE_COUNTS", 1)
    clock = ManualClock()
    clock.install(monkeypatch, book_catalog_builds)
    resource = SimpleNamespace(name=KB, base_dir=tmp_path / "library")

    async def run() -> None:
        builds = BookCatalogBuilds()
        with pytest.raises(TimeoutError):
            await builds.page_count(resource, "first.pdf", DIGEST, timeout=0.01)
        await eventually(started["first.pdf"].is_set)
        clock.advance(builds.PAGE_COUNT_HARD_DEADLINE_SECONDS)

        wedged = next(iter(builds._page_count_runs.values()))
        builds._expire_stale()
        await eventually(lambda: wedged.task.cancelled())
        assert wedged.abandoned is True
        # The abandoned coroutine is cancelled, so the thread's late delivery
        # reaches a done future and is dropped.
        assert wedged.task.cancelled() is True
        assert builds._page_counts == 0

        replacement = asyncio.ensure_future(
            builds.page_count(resource, "second.pdf", DIGEST, timeout=HANG_GUARD_S)
        )
        await eventually(started["second.pdf"].is_set)
        assert builds._page_counts == 1

        # The abandoned thread returns late; its completion must not free the
        # replacement's slot or drop its registry entry.
        release["first.pdf"].set()
        await asyncio.sleep(0.1)
        assert builds._page_counts == 1
        assert len(builds._page_count_runs) == 1

        release["second.pdf"].set()
        assert await replacement == 34
        await asyncio.sleep(0)
        assert builds._page_counts == 0
        assert builds._page_count_runs == {}

    try:
        asyncio.run(run())
    finally:
        release["first.pdf"].set()
        release["second.pdf"].set()
