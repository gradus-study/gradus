# MIT-licensed project file (not derived from DeepTutor sources).
"""When the opening index of a book is built, kept, given out and deleted."""

import asyncio
import logging
import os
from pathlib import Path
import shutil
from types import SimpleNamespace

import pytest

from deeptutor.knowledge.add_documents import DocumentAdder, remove_raw_document
from deeptutor.knowledge.initializer import KnowledgeBaseInitializer
from deeptutor.runtime.isolated_worker import IsolatedWorkerCrashed, IsolatedWorkerTimeout
from deeptutor.services.rag import opening_index
from deeptutor.services.rag.opening_index import OpeningIndexes, find
from tests.utils.test_opening_index import UNFIT, book, update

LARGE = update(book(), 5000, b"<</Length 1100000>>\nstream\n%s\nendstream" % (b"x" * 1_100_000))


@pytest.fixture
def library(tmp_path) -> Path:
    kb_dir = (tmp_path / "books").resolve()
    (kb_dir / "raw" / "unit").mkdir(parents=True)
    return kb_dir


@pytest.fixture
def builds(monkeypatch) -> list[str]:
    """Which files the limited process was started for."""
    started = []
    run = opening_index.run_in_isolated_process

    async def counted(callable_path, path, **options):
        started.append(Path(path).name)
        return await run(callable_path, path, **options)

    monkeypatch.setattr(opening_index, "run_in_isolated_process", counted)
    return started


def add(library: Path, name: str = "book.pdf", content: bytes = LARGE) -> Path:
    path = library / "raw" / name
    path.write_bytes(content)
    return path


def kept(library: Path) -> list[str]:
    folder = library / ".opening"
    return sorted(path.suffix for path in folder.iterdir()) if folder.exists() else []


def prepare(library: Path, *paths: Path, times: int = 1, indexes: OpeningIndexes | None = None):
    async def run():
        mine = indexes or OpeningIndexes()
        await asyncio.gather(*(mine.prepare(library, path) for path in paths * times))

    asyncio.run(run())


def test_many_readers_at_once_have_it_built_once(library, builds):
    path = add(library, "unit/book.pdf")
    assert find(library, path) is None
    prepare(library, path, times=8)
    assert builds == ["book.pdf"]
    found = find(library, path)
    assert found is not None
    assert found.original_size == len(LARGE)
    assert found.tail.read_bytes().endswith(b"%%EOF\n")
    assert path.read_bytes() == LARGE

    prepare(library, path)
    assert builds == ["book.pdf"]
    assert kept(library) == [".tail"]


def test_one_book_after_the_other(library, monkeypatch):
    running, most = 0, 0

    async def slow(_callable, _path, **_options):
        nonlocal running, most
        running += 1
        most = max(most, running)
        await asyncio.sleep(0.02)
        running -= 1
        return b"tail", ""

    monkeypatch.setattr(opening_index, "run_in_isolated_process", slow)
    prepare(library, *(add(library, f"{number}.pdf") for number in range(3)))
    assert (most, len(kept(library))) == (1, 3)


@pytest.mark.parametrize(
    ("name", "content"), [("small.pdf", book()), ("notes.txt", b"x" * 2_000_000)]
)
def test_other_files_need_none(library, builds, name, content):
    prepare(library, add(library, name, content))
    assert (builds, kept(library)) == ([], [])


def test_a_replaced_file_loses_its_index(library, builds):
    path = add(library)
    prepare(library, path)
    before = find(library, path)
    os.utime(path, ns=(1, 1))
    assert find(library, path) is None
    prepare(library, path)
    after = find(library, path)
    assert after.version != before.version
    assert kept(library) == [".tail"]


def test_a_file_replaced_during_the_build_gets_no_index(library, monkeypatch):
    path = add(library)

    async def replaced(_callable, _path, **_options):
        os.utime(path, ns=(1, 1))
        return b"tail of the old file", ""

    monkeypatch.setattr(opening_index, "run_in_isolated_process", replaced)
    prepare(library, path)
    assert (find(library, path), kept(library)) == (None, [])


def test_a_library_deleted_during_the_build_does_not_come_back(library, monkeypatch, caplog):
    caplog.set_level(logging.INFO)
    path = add(library)

    async def deleted(_callable, _path, **_options):
        shutil.rmtree(library)
        return b"tail", ""

    monkeypatch.setattr(opening_index, "run_in_isolated_process", deleted)
    prepare(library, path)
    assert not library.exists()
    assert not [one for one in caplog.records if one.levelno >= logging.INFO]


def test_an_unfit_file_is_tried_once_and_the_log_says_why(library, builds, caplog):
    caplog.set_level(logging.INFO)
    make, why = UNFIT["wrong count"]
    path = add(library, content=make() + b"%" * 1_100_000)
    for _ in range(2):  # Also after a restart.
        prepare(library, path)
    assert find(library, path) is None
    assert (builds, kept(library)) == (["book.pdf"], [".refused"])
    lines = [record.getMessage() for record in caplog.records if why in record.getMessage()]
    assert len(lines) == 1


@pytest.mark.parametrize("error", [IsolatedWorkerTimeout("slow"), IsolatedWorkerCrashed("memory")])
def test_a_build_stopped_by_a_limit_is_tried_again_after_a_restart(library, monkeypatch, error):
    path = add(library)
    tried = []

    async def stopped(*_args, **_options):
        tried.append(1)
        raise error

    monkeypatch.setattr(opening_index, "run_in_isolated_process", stopped)
    indexes = OpeningIndexes()
    prepare(library, path, indexes=indexes)
    prepare(library, path, indexes=indexes)
    assert (len(tried), kept(library)) == (1, [])
    prepare(library, path)
    assert len(tried) == 2


def test_the_build_is_limited_in_memory_and_time(library, monkeypatch):
    seen = {}

    async def run(_callable, _path, **options):
        seen.update(options)
        return b"tail", ""

    monkeypatch.setattr(opening_index, "run_in_isolated_process", run)
    prepare(library, add(library))
    # The memory limit is the default of that function.
    assert seen == {"timeout": 60.0}


def test_an_opening_does_not_wait_for_a_slow_build(library, monkeypatch):
    path = add(library)

    async def run():
        go = asyncio.Event()

        async def slow(*_args, **_options):
            await go.wait()
            return b"tail", ""

        monkeypatch.setattr(opening_index, "run_in_isolated_process", slow)
        indexes = OpeningIndexes()
        await indexes.prepare(library, path, wait=0.01)
        assert find(library, path) is None
        go.set()
        await indexes.prepare(library, path)

    asyncio.run(run())
    assert find(library, path) is not None


def test_a_half_written_index_is_never_seen(library, monkeypatch):
    path = add(library)
    seen = []

    def interrupted(source, target):
        seen.append((Path(source).suffix, Path(target).exists()))
        raise OSError("disk full")

    monkeypatch.setattr(opening_index.os, "replace", interrupted)
    prepare(library, path)
    assert seen == [("", False)]
    assert (find(library, path), kept(library)) == (None, [])


def test_deleting_the_file_deletes_its_index(library):
    path, other = add(library), add(library, "other.pdf")
    prepare(library, path, other)
    remove_raw_document(library, path)
    assert kept(library) == [".tail"]
    assert find(library, other) is not None


def test_the_sweep_builds_what_is_missing_and_clears_what_is_left(library, builds, monkeypatch):
    monkeypatch.setattr(OpeningIndexes, "SWEEP_PAUSE_SECONDS", 0)
    moved, stays = add(library), add(library, "stays.pdf")
    prepare(library, moved, stays)
    moved.rename(library / "raw" / "unit" / "moved.pdf")
    leftover = library / ".opening" / ".new-abc"
    leftover.write_bytes(b"half")
    for path in (library / ".opening").iterdir():
        os.utime(path, (1, 1))
    builds.clear()
    asyncio.run(OpeningIndexes().sweep([library.parent / "missing", library]))
    assert builds == ["moved.pdf"]
    assert kept(library) == [".tail", ".tail"]
    assert find(library, library / "raw" / "unit" / "moved.pdf") is not None


def test_the_sweep_finds_the_libraries_and_can_be_stopped(library, monkeypatch):
    from deeptutor.services.rag.book_catalog_prebuild import BookCatalogPrebuild

    path = add(library)
    monkeypatch.setattr(OpeningIndexes, "SWEEP_DELAY_SECONDS", 0)
    monkeypatch.setattr(
        BookCatalogPrebuild,
        "library_resources",
        classmethod(lambda _cls: [SimpleNamespace(name=library.name, base_dir=library.parent)]),
    )

    async def run():
        indexes = OpeningIndexes()
        await indexes.start_sweep()
        async with asyncio.timeout(30):
            while find(library, path) is None:
                await asyncio.sleep(0.02)
        await indexes.stop()

    asyncio.run(run())


def test_a_file_that_enters_a_library_gets_its_index_at_once(library, tmp_path):
    outside = tmp_path / "sent.pdf"
    outside.write_bytes(LARGE)

    async def run():
        indexes = OpeningIndexes()
        indexes.listen()
        adder = DocumentAdder(
            kb_name=library.name, base_dir=str(library.parent), rag_provider="tm_fts"
        )
        # As the uploads do it: in a thread of its own.
        [staged] = await asyncio.to_thread(adder.add_documents, [str(outside)])
        async with asyncio.timeout(30):
            while find(library, staged.resolve()) is None:
                await asyncio.sleep(0.02)
        await indexes.stop()
        opening_index.files_added(library, [add(library, "after.pdf")])
        assert not indexes._begun

    asyncio.run(run())


def test_a_new_library_builds_for_the_files_it_starts_with(library, monkeypatch):
    path = add(library)
    named = []
    monkeypatch.setattr(opening_index, "files_added", lambda kb, paths: named.append((kb, paths)))

    class Stop(Exception):
        pass

    def stop(*_args, **_kwargs):
        raise Stop

    monkeypatch.setattr("deeptutor.knowledge.initializer.RAGService", stop)
    made = KnowledgeBaseInitializer(library.name, base_dir=str(library.parent), rag_provider="tm_fts")
    with pytest.raises(Stop):
        asyncio.run(made.process_documents())
    assert [(kb.resolve(), [one.resolve() for one in paths]) for kb, paths in named] == [
        (library, [path])
    ]
