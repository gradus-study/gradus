# MIT-licensed project file (not derived from DeepTutor sources).
"""A file that arrives while the library builds its index waits for that and is then read in.

The library, the tasks and the index are real; only the reading of the first file is slowed down.
"""

from __future__ import annotations

import asyncio
import json
import threading

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

from deeptutor.access.account import account_context, get_current_user
from deeptutor.access.knowledge import account_kb_manager
from deeptutor.api.routers import knowledge
from deeptutor.knowledge.document_registry import document_id_for_path
from deeptutor.knowledge.initializer import KnowledgeBaseInitializer
from deeptutor.knowledge.unfinished import unfinished_files
from deeptutor.services.rag.library_search_client import from_env
from deeptutor.services.rag.pipelines.library_search.coverage import audit_kb_coverage
from deeptutor.services.rag.pipelines.library_search.pipeline import LibrarySearchPipeline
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
_BUILD_STARTED = threading.Event()
_PAUSE_BUILD = threading.Event()
_CONCURRENT_STARTED = threading.Event()


@pytest.fixture(autouse=True)
def slow_reading(monkeypatch):
    prepare = LibrarySearchPipeline._prepared_documents

    def slow(self, *args, **kwargs):
        if _PAUSE_BUILD.is_set():
            _BUILD_STARTED.set()
            assert _BUILD_RELEASE.wait(timeout=20), "document preparation was not released"
        return prepare(self, *args, **kwargs)

    monkeypatch.setattr(LibrarySearchPipeline, "_prepared_documents", slow)
    _BUILD_RELEASE.clear()
    _BUILD_STARTED.clear()
    yield


def one_during_the_other(first, second) -> None:
    """Release document preparation only after the concurrent operation has started."""

    async def act():
        _BUILD_RELEASE.clear()
        _BUILD_STARTED.clear()
        _CONCURRENT_STARTED.clear()
        _PAUSE_BUILD.set()

        async def run_concurrent():
            _CONCURRENT_STARTED.set()
            await second

        running = asyncio.create_task(first)
        assert await asyncio.to_thread(_BUILD_STARTED.wait, 20), "preparation did not start"
        concurrent = asyncio.create_task(run_concurrent())
        assert await asyncio.to_thread(_CONCURRENT_STARTED.wait, 20), (
            "concurrent task did not start"
        )
        _BUILD_RELEASE.set()
        try:
            await asyncio.gather(running, concurrent)
        finally:
            _PAUSE_BUILD.clear()

    asyncio.run(act())


async def upload(library, name: str, data: bytes) -> None:
    path = library.folder / "raw" / name
    path.write_bytes(data)
    await upload_task(NAME, str(library.base), [str(path)], name, owner=get_current_user())


def rebuild(library):
    return knowledge.run_reindex_task(
        NAME, str(library.base), "rebuild", "library_search", owner=get_current_user()
    )


def remove_service_document(library, name: str) -> None:
    metadata = json.loads((library.folder / "metadata.json").read_text())
    document_id = document_id_for_path(library.folder / "metadata.json", name)
    asyncio.run(
        from_env().remove_document(
            {
                "schema_version": "lib.remove_document.v1",
                "library_id": metadata["library_search_label"],
                "document_key": document_id,
            }
        )
    )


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
        one_during_the_other(
            upload_task(*chat.indexed[0][0], **chat.indexed[0][1]),
            upload_task(*chat.indexed[1][0], **chat.indexed[1][1]),
        )
        assert account_kb_manager().get_kb_entry(MINE)["status"] == "ready"
    coverage = audit_kb_coverage(folder)
    assert (coverage["status"], coverage["covered_documents"]) == ("complete", 2)
    metadata = json.loads((folder / "metadata.json").read_text())
    assert len(metadata["file_hashes"]) == 2
    assert unfinished_files(folder) == []


def test_two_files_uploaded_one_after_the_other_start_a_library(library):
    with account_context("bob"):
        one_during_the_other(upload(library, "note.md", NOTE), upload(library, "text.pdf", PDF))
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
        one_during_the_other(*(tasks if first == "create" else tasks[::-1]))
    assert_both_are_found(library)


def test_a_file_uploaded_while_a_broken_index_is_rebuilt(library):
    library.upload(note_md=NOTE)
    remove_service_document(library, "note.md")
    with account_context("bob"):
        one_during_the_other(rebuild(library), upload(library, "text.pdf", PDF))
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
        _BUILD_RELEASE.clear()
        _BUILD_STARTED.clear()
        _CONCURRENT_STARTED.clear()
        _PAUSE_BUILD.set()
        task = asyncio.create_task(rebuild(library))
        assert await asyncio.to_thread(_BUILD_STARTED.wait, 20), "rebuild preparation did not start"

        async def send_concurrently() -> int:
            _CONCURRENT_STARTED.set()
            return await asyncio.to_thread(send)

        sending = asyncio.create_task(send_concurrently())
        assert await asyncio.to_thread(_CONCURRENT_STARTED.wait, 20), "upload task did not start"
        _BUILD_RELEASE.set()
        try:
            code = await sending
            await task
            return code
        finally:
            _PAUSE_BUILD.clear()

    if not rebuilding:
        assert send() == 409
        return
    with account_context("bob"):
        assert asyncio.run(act()) == 200
    assert_both_are_found(library)


def test_a_broken_index_that_nobody_rebuilds_is_still_reported(library):
    library.upload(note_md=NOTE)
    metadata_path = library.folder / "metadata.json"
    metadata = json.loads(metadata_path.read_text())
    metadata.pop("library_search_label")
    metadata_path.write_text(json.dumps(metadata))
    entry = library.upload(text_pdf=PDF, more_md=b"# More")
    assert entry["status"] == "error"
    assert "Library search label is missing" in entry["progress"]["error"]
    assert unfinished_files(library.folder) == []
    assert (library.folder / "raw" / "text.pdf").is_file()
    assert (library.folder / "raw" / "more.md").is_file()
