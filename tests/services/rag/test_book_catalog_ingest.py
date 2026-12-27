# MIT-licensed project file (not derived from DeepTutor sources).
"""The table of contents of a book follows its indexing and its deletion."""

from __future__ import annotations

import asyncio
from hashlib import sha256
from pathlib import Path

import pytest

from deeptutor.services.ocr_incremental.ingest import IngestJob
from deeptutor.services.ocr_incremental.steps import KbOps, ProductionSteps
from deeptutor.services.rag.book_catalog_builds import BookCatalogBuilds
from deeptutor.services.rag.book_catalog_prebuild import BookCatalogPrebuild
from deeptutor.services.rag.pipelines.cheap_first.book_catalog import TreeCatalogBuilder
from tests._support.parsed_pages import block, page
from tests._support.recognized_books import (
    add_book,
    blank_pdf,
    kept_catalogs,
    recognize,
    resource,
)
from tests._support.timing import HANG_GUARD_S, eventually

pytestmark = pytest.mark.usefixtures("explicit_account", "no_catalog_scheduler")

PAGES = [page(0, [block("heading", "第一章 合成主题"), block("text", "合成正文。")])]


@pytest.fixture
def library(libraries):
    """A library that takes recognized books, with one that nobody opened."""
    library = libraries.site("kb1", rag_provider="tm_fts", parse_policy="cache_only")
    add_book(library, "earlier.pdf", PAGES)
    library.index()
    return library


def _uploaded(library, tmp_path: Path, name: str = "a.pdf") -> IngestJob:
    """A recognized upload that waits to be put into the library."""
    source = tmp_path / name
    source.write_bytes(blank_pdf(1, title=name))
    recognize(library, name, PAGES, pdf=source)
    return IngestJob(
        kb_id=library.name,
        kb_base=library.base,
        raw_name=name,
        sha256=sha256(source.read_bytes()).hexdigest(),
        source_pdf=source,
        ocr_pages_path=tmp_path / "ocr_pages.json",
        tags=[],
        discipline="",
        source_kind="upload",
        upload_refs=[],
        owner="test-admin",
    )


async def _ingest(job: IngestJob) -> None:
    """Add the document on a worker thread, as the queue does."""
    await asyncio.to_thread(ProductionSteps().add_documents, job)


def _installed_scheduler() -> BookCatalogPrebuild:
    scheduler = BookCatalogPrebuild(BookCatalogBuilds(), loop=asyncio.get_running_loop())
    BookCatalogPrebuild.install(scheduler)
    return scheduler


def test_the_ingest_hook_builds_and_persists_the_catalog(library, tmp_path) -> None:
    async def run() -> None:
        scheduler = _installed_scheduler()
        await _ingest(_uploaded(library, tmp_path))
        await eventually(lambda: "a.pdf" in kept_catalogs(library) and not scheduler._pending)
        await scheduler.stop()

    asyncio.run(run())

    # Of that document only: the book from before waits for a reader or a sweep.
    assert list(kept_catalogs(library)) == ["a.pdf"]
    catalog = TreeCatalogBuilder.cached_document_sections(resource(library), "a.pdf")
    assert [section["title"] for section in catalog.sections] == ["第一章 合成主题"]


def test_ingest_completion_schedules_a_document_that_was_there_already(library, tmp_path) -> None:
    """The same content again is not indexed again, but its catalog may still be missing."""
    ProductionSteps().add_documents(_uploaded(library, tmp_path))
    assert kept_catalogs(library) == {}
    again = _uploaded(library, tmp_path)

    async def run() -> None:
        scheduler = _installed_scheduler()
        ProductionSteps().add_documents(again)
        # Only noted down: the loop builds it after the ingest returned.
        assert scheduler._pending == {(str(library.base), "kb1", "a.pdf")}
        await eventually(lambda: list(kept_catalogs(library)) == ["a.pdf"])
        await scheduler.stop()

    asyncio.run(run())

    assert again.notes == ["duplicate"]


def test_an_ingest_hook_failure_does_not_fail_the_ingest(library, tmp_path) -> None:
    class Broken(BookCatalogPrebuild):
        """The real one swallows its own errors, so a failure has to be made."""

        def schedule(self, resource, document_key: str) -> None:
            raise RuntimeError("the catalog hook is closed")

    BookCatalogPrebuild.install(Broken(BookCatalogBuilds()))

    ProductionSteps().add_documents(_uploaded(library, tmp_path))

    # The indexed document is still complete; only the optional pre-build failed.
    assert TreeCatalogBuilder.document_keys(resource(library)) == ["a.pdf", "earlier.pdf"]
    assert kept_catalogs(library) == {}


def test_an_ingest_build_waits_for_a_slot_and_then_persists(
    library, libraries, disk, monkeypatch
) -> None:
    """A full cap delays a bulk-upload prebuild instead of dropping it."""
    monkeypatch.setattr(BookCatalogBuilds, "MAX_CONCURRENT_BUILDS", 1)
    busy = libraries.site("busy")
    parsed = add_book(busy, "held.pdf", PAGES)
    busy.index()
    disk.hold(parsed)

    async def run() -> None:
        prebuild = _installed_scheduler()
        prebuild.RETRY_SECONDS = 0.01
        prebuild.SLOT_WAIT_SECONDS = HANG_GUARD_S
        reader = asyncio.ensure_future(
            prebuild.builds.build(resource(busy), "held.pdf", timeout=HANG_GUARD_S)
        )
        await eventually(lambda: bool(disk.begun))
        prebuild.schedule(resource(library), "earlier.pdf")
        await asyncio.sleep(0.05)
        assert kept_catalogs(library) == {}
        assert prebuild._pending == {(str(library.base), "kb1", "earlier.pdf")}
        # The reader's build finishes and frees the slot.
        disk.answer_all()
        await reader
        await eventually(lambda: list(kept_catalogs(library)) == ["earlier.pdf"])
        await prebuild.stop()

    asyncio.run(run())


def test_the_ingest_enqueue_path_skips_a_library_without_a_catalog_provider(libraries) -> None:
    made = {
        name: libraries.site(name, {"a.md": "# 第一章\n\n合成正文。\n"})
        for name in ("retired", "cheap")
    }
    # A library on a retired engine keeps its engine name and builds no catalog.
    for name, provider in (("retired", "graphrag"), ("cheap", "cheap_first")):
        made[name].index()
        made[name].configure(rag_provider=provider)

    async def run() -> None:
        prebuild = _installed_scheduler()
        prebuild.schedule(resource(made["retired"]), "a.md")
        assert prebuild._pending == set()
        prebuild.schedule(resource(made["cheap"]), "a.md")
        assert prebuild._pending == {(str(made["cheap"].base), "cheap", "a.md")}
        await eventually(lambda: not prebuild._pending)
        await prebuild.stop()

    asyncio.run(run())

    assert list(kept_catalogs(made["cheap"])) == ["a.md"]
    assert kept_catalogs(made["retired"]) == {}


def test_unindex_forgets_the_persisted_reader_catalog(library, tmp_path) -> None:
    job = _uploaded(library, tmp_path)
    ProductionSteps().add_documents(job)
    for key in ("a.pdf", "earlier.pdf"):
        library.open_book(key)
    assert sorted(kept_catalogs(library)) == ["a.pdf", "earlier.pdf"]

    KbOps(job, "tm_fts").unindex("a.pdf")

    # The file is gone, not only out of use, and the other book keeps its own.
    assert list(kept_catalogs(library)) == ["earlier.pdf"]
    assert TreeCatalogBuilder.document_keys(resource(library)) == ["earlier.pdf"]
