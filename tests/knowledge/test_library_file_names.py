# MIT-licensed project file (not derived from DeepTutor sources).
"""A library's file names, marks and records stay true to its files.

The library, its index, the upload route and the upload task are real.
"""

from __future__ import annotations

import asyncio
from contextlib import contextmanager
import io
import json
from types import SimpleNamespace
import zipfile

from fastapi import HTTPException, UploadFile
import pytest

from deeptutor.access.account import account_context, get_current_user
from deeptutor.api.routers import knowledge
from deeptutor.knowledge.manager import KnowledgeBaseManager
from deeptutor.services.file_io import shared_path_lock
from deeptutor.services.github_source import sync
from deeptutor.services.rag import factory
from deeptutor.services.rag.factory import get_pipeline
from deeptutor.services.rag.pipelines.library_search.fulltext_index import storage
from tests.api.test_library_access import library_api as library_api  # noqa: F401
from tests.api.test_library_sharing import shared as shared
from tests.knowledge.test_textless_files import (
    BROKEN,
    NAME,
    NOTE,
    OTHER,
    PDF,
    marked,
    send,
    stopped,
)
from tests.knowledge.test_textless_files import library as library  # noqa: F401
from tests.knowledge.test_textless_files import upload_task as upload_task


@pytest.fixture(autouse=True)
def real_task(library, monkeypatch):  # noqa: F811
    # The shared accounts replace both.
    monkeypatch.setattr(knowledge, "run_upload_processing_task", upload_task)
    monkeypatch.setattr(factory, "get_pipeline", get_pipeline)


def put(**files: bytes) -> None:
    async def act() -> None:
        await (await send(NAME, **files))()

    with account_context("bob"):
        asyncio.run(act())


def delete(name: str) -> None:
    with account_context("bob"):
        asyncio.run(knowledge.delete_kb_file(NAME, name))


def names(library) -> dict[str, bytes]:  # noqa: F811
    raw = library.folder / "raw"
    return {
        path.relative_to(raw).as_posix(): path.read_bytes()
        for path in raw.rglob("*")
        if path.is_file()
    }


def packed(**files: bytes) -> bytes:
    data = io.BytesIO()
    with zipfile.ZipFile(data, "w") as archive:
        for name, content in files.items():
            archive.writestr(name.replace("_", "."), content)
    return data.getvalue()


@pytest.mark.parametrize("in_zip", [False, True])
def test_another_book_does_not_take_the_name_of_a_deleted_one(library, in_zip):  # noqa: F811
    put(book_md=NOTE)
    delete("book.md")
    put(**({"pack_zip": packed(book_md=OTHER)} if in_zip else {"book_md": OTHER}))
    # Old conversations cite "book.md"; opening that must say that it was deleted.
    assert names(library) == {"book (2).md": OTHER}
    assert library.found("low-pass filter") == {"book (2).md"}
    adders = json.loads((library.folder / "metadata.json").read_text())["adders"]
    assert set(adders) == {"book (2).md"}


@pytest.mark.parametrize("in_zip", [False, True])
def test_the_same_book_gets_its_name_back(library, in_zip):  # noqa: F811
    put(book_md=NOTE)
    delete("book.md")
    put(**({"pack_zip": packed(book_md=NOTE)} if in_zip else {"book_md": NOTE}))
    assert names(library) == {"book.md": NOTE}


def test_an_upload_still_replaces_a_book_that_was_not_deleted(library):  # noqa: F811
    put(book_md=NOTE)
    delete("book.md")
    put(book_md=NOTE)
    put(book_md=OTHER)
    assert names(library) == {"book.md": OTHER}


def test_a_third_book_overwrites_neither_the_second_nor_a_deleted_name(library):  # noqa: F811
    put(book_md=NOTE)
    delete("book.md")
    put(book_md=OTHER)
    put(book_md=OTHER + b"\nThird.")
    delete("book (2).md")
    put(book_md=OTHER + b"\nFourth.")
    assert names(library) == {
        "book (3).md": OTHER + b"\nThird.",
        "book (4).md": OTHER + b"\nFourth.",
    }


@pytest.mark.parametrize("in_zip", [False, True])
@pytest.mark.parametrize("content", [OTHER, BROKEN])
def test_the_same_new_file_sent_again_is_not_stored_twice(library, in_zip, content):  # noqa: F811
    put(book_pdf=PDF)
    delete("book.pdf")
    for _ in range(3):
        put(**({"pack_zip": packed(book_pdf=content)} if in_zip else {"book_pdf": content}))
    assert names(library) == {"book (2).pdf": content}
    adders = json.loads((library.folder / "metadata.json").read_text())["adders"]
    assert adders == {"book (2).pdf": "bob"}


def test_the_same_file_of_another_account_stays_that_accounts(library):  # noqa: F811
    put(book_md=NOTE)
    delete("book.md")
    put(book_md=OTHER)
    path = library.folder / "metadata.json"
    metadata = json.loads(path.read_text())
    metadata["adders"]["book (2).md"] = "alice"
    path.write_text(json.dumps(metadata))
    put(book_md=OTHER)
    assert set(names(library)) == {"book (2).md", "book (3).md"}
    assert json.loads(path.read_text())["adders"] == {"book (2).md": "alice", "book (3).md": "bob"}


def test_a_refused_upload_keeps_the_stored_file_it_repeats(library):  # noqa: F811
    put(book_md=NOTE)
    delete("book.md")
    put(book_md=OTHER)
    batch = [
        UploadFile(io.BytesIO(OTHER), filename="book.md"),
        UploadFile(io.BytesIO(b"PK"), filename="broken.zip"),
    ]
    with account_context("bob"), pytest.raises(HTTPException):
        knowledge._save_uploaded_files(batch, library.folder / "raw", {".md"})
    assert names(library) == {"book (2).md": OTHER}


def sync_folder(library, folder) -> None:  # noqa: F811
    paths = [str(path) for path in folder.iterdir()]
    with account_context("bob"):
        owner = get_current_user()
        asyncio.run(
            upload_task(
                NAME,
                str(library.base),
                paths,
                "sync",
                folder_id="f",
                folder_root=str(folder),
                owner=owner,
            )
        )


def test_a_linked_folder_does_not_give_a_deleted_name_to_another_file(
    library,  # noqa: F811
    tmp_path,
    monkeypatch,
):
    monkeypatch.setattr(knowledge, "_allowed_files", lambda _base, paths: paths)
    folder = tmp_path / "linked"
    folder.mkdir()
    (folder / "book.md").write_bytes(NOTE)
    sync_folder(library, folder)
    delete("book.md")
    (folder / "book.md").write_bytes(OTHER)
    sync_folder(library, folder)
    sync_folder(library, folder)
    assert names(library) == {"book (2).md": OTHER}


def test_a_github_file_keeps_its_library_name_after_a_deletion(library):  # noqa: F811
    commits = {"a": NOTE, "b": OTHER, "c": OTHER + b"\nThird."}
    head = "a"

    class Client:
        async def get_latest_commit_sha(self, *_args):
            return head

        async def get_tree(self, *_args, **_kwargs):
            return [SimpleNamespace(path="book.md")]

        async def compare_commits(self, *_args):
            status = "modified" if head in commits else "removed"
            return [SimpleNamespace(path="book.md", status=status)]

        async def download_file(self, _repo, _path, sha):
            return commits[sha]

    manager = KnowledgeBaseManager(base_dir=str(library.base))
    with account_context("bob"):
        manager.add_github_source(NAME, "o/r", added_by="bob")

    def run() -> None:
        with account_context("bob"):
            [stored] = manager.get_github_sources(NAME)
            result = asyncio.run(
                sync.sync_source(NAME, stored, base_dir=str(library.base), client=Client())
            )
        assert result.ok, result.error

    run()
    assert names(library) == {"book.md": NOTE}
    delete("book.md")
    head = "b"
    run()
    assert names(library) == {"book (2).md": OTHER}
    head = "c"
    run()  # An ordinary change still replaces the file.
    assert names(library) == {"book (2).md": commits["c"]}
    head = "d"
    run()
    assert names(library) == {}


def test_a_full_disk_does_not_mark_files_that_can_be_read(library, monkeypatch):  # noqa: F811
    library.upload(note_md=NOTE)

    def full(*_args, **_kwargs):
        raise OSError("No space left on device")

    with monkeypatch.context() as patch:
        patch.setattr(storage, "replace_document", full)
        entry = library.upload(a_pdf=BROKEN, other_md=OTHER, z_md=OTHER + b"\nZ.")
        assert (entry["status"], marked(library)) == ("error", {"a.pdf"})
        # What an earlier task could not read is still marked after the next one.
        assert library.upload(later_md=OTHER + b"\nLater.")["status"] == "error"
        assert marked(library) == {"a.pdf"}


def test_without_an_index_only_files_that_cannot_be_read_are_marked(
    library,  # noqa: F811
    monkeypatch,
):
    def full(*_args, **_kwargs):
        raise OSError("No space left on device")

    monkeypatch.setattr(storage.LocatorSchema, "create", full)
    assert library.upload(note_md=NOTE)["status"] == "error"
    assert marked(library) == set()
    assert library.upload(broken_pdf=BROKEN, other_md=OTHER)["status"] == "error"
    assert marked(library) == {"broken.pdf"}


def test_several_first_files_that_cannot_be_read_are_all_marked(library):  # noqa: F811
    assert library.upload(a_pdf=BROKEN, b_pdf=BROKEN + b"\n")["status"] == "error"
    assert marked(library) == {"a.pdf", "b.pdf"}


@pytest.fixture
def locks(monkeypatch) -> list[bool]:
    """For each time a library's lock is taken, whether the event loop had to wait for it."""
    seen = []

    @contextmanager
    def lock(path):
        try:
            asyncio.get_running_loop()
            seen.append(True)
        except RuntimeError:
            seen.append(False)
        with shared_path_lock(path):
            yield

    for module in ("deeptutor.api.routers.knowledge", "deeptutor.knowledge.add_documents"):
        monkeypatch.setattr(f"{module}.shared_path_lock", lock)
    return seen


def test_an_upload_waits_for_the_library_off_the_event_loop(library, locks):  # noqa: F811
    put(book_md=NOTE, pack_zip=packed(other_md=OTHER))
    assert locks and not any(locks)


def test_moving_a_file_waits_for_the_library_off_the_event_loop(library, locks):  # noqa: F811
    raw = library.folder / "raw"
    raw.mkdir(exist_ok=True)
    (raw / "deck.md").write_bytes(NOTE)
    payload = knowledge.MoveFilePayload(source="deck.md", dest_folder="week1")
    with account_context("bob"):
        asyncio.run(knowledge.move_kb_file(NAME, payload))
    assert locks and not any(locks)
    assert names(library) == {"week1/deck.md": NOTE}


def test_a_github_deletion_waits_for_the_library_off_the_event_loop(tmp_path, locks):
    folder = tmp_path / "kb"
    (folder / "raw").mkdir(parents=True)
    gone = folder / "raw" / "gone.md"
    gone.write_bytes(NOTE)

    class Client:
        async def compare_commits(self, *_args):
            return [SimpleNamespace(path="gone.md", status="removed")]

    asyncio.run(
        sync._incremental_sync(
            Client(), "kb", folder / "raw", "o/r", "main", "", "*.md", "a", "b", tmp_path
        )
    )
    assert locks and not any(locks)
    assert not gone.exists()


def test_a_folder_file_that_fails_again_after_a_stop_is_a_failure(
    library,  # noqa: F811
    tmp_path,
    monkeypatch,
):
    """The first sync stored the file and stopped; the second one reads it again."""
    library.upload(note_md=NOTE)
    source = tmp_path / "linked" / "bad.pdf"
    source.parent.mkdir()
    source.write_bytes(BROKEN)
    stored = library.folder / "raw" / "bad.pdf"
    stored.write_bytes(BROKEN)
    knowledge.start_files(library.folder, ["bad.pdf"])
    stopped(library, NAME, "bad.pdf")
    advanced = []
    manager = type(knowledge.get_kb_manager())
    monkeypatch.setattr(
        manager, "update_folder_sync_state", lambda _self, *args: advanced.append(args)
    )
    monkeypatch.setattr(knowledge, "_allowed_files", lambda _base, paths: paths)
    with account_context("bob"):
        asyncio.run(
            upload_task(
                NAME,
                str(library.base),
                [str(source)],
                "sync",
                folder_id="f",
                folder_root=str(source.parent),
                owner=get_current_user(),
            )
        )
    assert (library.entry()["status"], advanced) == ("error", [])
