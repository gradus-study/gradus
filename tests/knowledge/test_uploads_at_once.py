# MIT-licensed project file (not derived from DeepTutor sources).
"""A file that arrives while the library builds its index waits for that and is then read in.

The library, the tasks and the index are real; only the reading of the first file is slowed down.
"""

from __future__ import annotations

import asyncio
import json
import shutil
import threading

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

from deeptutor.access.account import account_context, get_current_user
from deeptutor.access.knowledge import account_kb_manager
from deeptutor.api.routers import knowledge
from deeptutor.knowledge.initializer import KnowledgeBaseInitializer
from deeptutor.knowledge.unfinished import unfinished_files
from deeptutor.services.rag.pipelines.library_search.coverage import audit_kb_coverage
from deeptutor.services.rag.pipelines.library_search.fulltext_index.pipeline import FulltextIndex
from tests.adapters.test_tm_library_copies import MINE, book
from tests.adapters.test_tm_library_copies import chat as chat
from tests.adapters.test_tm_own_materials import world as world  # noqa: F401
from tests.api.test_library_access import library_api as library_api  # noqa: F401
from tests.api.test_library_sharing import shared as shared
from tests.knowledge.test_one_bad_file import set_entry
from tests.knowledge.test_textless_files import NAME, NOTE, PDF, upload_task
from tests.knowledge.test_textless_files import library as library

# The shared accounts replace it.
create_task = knowledge.run_initialization_task
_BUILD_RELEASE = threading.Event()


@pytest.fixture(autouse=True)
def slow_reading(monkeypatch):
    load = FulltextIndex._load_chunks

    def slow(self, *args, **kwargs):
        _BUILD_RELEASE.wait(timeout=20)
        return load(self, *args, **kwargs)

    monkeypatch.setattr(FulltextIndex, "_load_chunks", slow)
    _BUILD_RELEASE.clear()
    yield


def one_during_the_other(folder, first, second) -> None:
    """Start ``second`` when ``first`` has begun to build an index."""

    async def act():
        running = asyncio.create_task(first)
        async with asyncio.timeout(20):
            while not any(folder.glob("version-*/.building.json")):
                assert not running.done()
                await asyncio.sleep(0)
        _BUILD_RELEASE.set()
        await asyncio.gather(running, second)

    asyncio.run(act())


async def upload(library, name: str, data: bytes) -> None:
    path = library.folder / "raw" / name
    path.write_bytes(data)
    await upload_task(NAME, str(library.base), [str(path)], name, owner=get_current_user())


def rebuild(library):
    return knowledge.run_reindex_task(
        NAME, str(library.base), "rebuild", "library_search", owner=get_current_user()
    )


def break_index(library) -> None:
    for version in library.folder.glob("version-*"):
        shutil.rmtree(version)
    broken = library.folder / "version-1"
    broken.mkdir()
    meta = {"provider": "library_search", "signature": "library_search", "version": "version-1"}
    (broken / "meta.json").write_text(json.dumps(meta))


def assert_both_are_found(library) -> None:
    assert library.entry()["status"] == "ready"
    assert library.found("Nyquist frequency") == {"note.md"}
    assert library.found("Hann window") == {"text.pdf"}
    hashes = json.loads((library.folder / "metadata.json").read_text())["file_hashes"]
    assert "text.pdf" in hashes


def test_two_long_files_of_one_message_start_a_new_library(chat, monkeypatch):
    first_text, second_text = "Sampling and the Nyquist frequency", "The Hann window"
    chat.send(("a", "one.pdf", book(text=first_text)), ("b", "two.pdf", book(text=second_text)))
    assert len(chat.indexed) == 2
    monkeypatch.setattr(knowledge, "run_upload_processing_task", upload_task)
    with account_context("bob"):
        manager = account_kb_manager()
        folder = manager.base_dir / MINE
        one_during_the_other(folder, *(upload_task(*a, **kw) for a, kw in chat.indexed))
        assert account_kb_manager().get_kb_entry(MINE)["status"] == "ready"
    coverage = audit_kb_coverage(folder)
    assert (coverage["status"], coverage["covered_documents"]) == ("complete", 2)
    metadata = json.loads((folder / "metadata.json").read_text())
    assert len(metadata["file_hashes"]) == 2
    assert unfinished_files(folder) == []


def test_two_files_uploaded_one_after_the_other_start_a_library(library):
    with account_context("bob"):
        one_during_the_other(
            library.folder, upload(library, "note.md", NOTE), upload(library, "text.pdf", PDF)
        )
    assert_both_are_found(library)


@pytest.mark.parametrize("first", ["create", "upload"])
def test_a_file_uploaded_while_the_library_is_created(library, first):
    (library.folder / "raw" / "note.md").write_bytes(NOTE)
    with account_context("bob"):
        initializer = KnowledgeBaseInitializer(
            kb_name=NAME, base_dir=str(library.base), rag_provider="library_search"
        )
        initializer.owner = get_current_user()
        tasks = [create_task(initializer, "create"), upload(library, "text.pdf", PDF)]
        one_during_the_other(library.folder, *(tasks if first == "create" else tasks[::-1]))
    assert_both_are_found(library)


def test_a_file_uploaded_while_a_broken_index_is_rebuilt(library):
    library.upload(note_md=NOTE)
    break_index(library)
    with account_context("bob"):
        one_during_the_other(library.folder, rebuild(library), upload(library, "text.pdf", PDF))
    assert_both_are_found(library)


@pytest.mark.parametrize("rebuilding", [True, False])
def test_the_upload_page_takes_a_file_for_a_library_that_is_being_rebuilt(
    library, monkeypatch, rebuilding
):
    library.upload(note_md=NOTE)
    set_entry(library, needs_reindex=True, status="needs_reindex")
    monkeypatch.setattr(knowledge, "run_upload_processing_task", upload_task)
    app = FastAPI()
    app.include_router(knowledge.router)

    def send() -> int:
        with account_context("bob"), TestClient(app) as client:
            return client.post(
                f"/knowledge-bases/account:kb:{NAME}/upload",
                files={"files": ("text.pdf", PDF, "application/pdf")},
            ).status_code

    async def act():
        task = asyncio.create_task(rebuild(library))
        async with asyncio.timeout(20):
            while not any(library.folder.glob("version-*/.building.json")):
                await asyncio.sleep(0)
        code = await asyncio.to_thread(send)
        await task
        return code

    if not rebuilding:
        assert send() == 409
        return
    with account_context("bob"):
        assert asyncio.run(act()) == 200
    assert_both_are_found(library)


def test_a_broken_index_that_nobody_rebuilds_is_still_reported(library):
    library.upload(note_md=NOTE)
    break_index(library)
    entry = library.upload(text_pdf=PDF, more_md=b"# More")
    assert entry["status"] == "error"
    assert "reindex required" in entry["progress"]["error"]
