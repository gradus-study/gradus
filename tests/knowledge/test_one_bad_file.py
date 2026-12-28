# MIT-licensed project file (not derived from DeepTutor sources).
"""A file that cannot be read never stops the search or the rebuild of the rest of its library.

The library, its index, the parser and the tasks are real.
"""

from __future__ import annotations

import asyncio
from contextlib import nullcontext
import contextvars
import json
import os
import shutil
import sqlite3
import threading

import pytest

from deeptutor.access.account import account_context, get_current_user
from deeptutor.access.knowledge import account_kb_manager
from deeptutor.api.routers import knowledge
from deeptutor.knowledge.indexing_run import IndexingRun
from deeptutor.knowledge.library_work import working_on
from deeptutor.knowledge.staging import content_hash
from deeptutor.services.ocr_incremental import service
from deeptutor.services.rag.factory import get_pipeline
from deeptutor.services.rag.pipelines.library_search.fulltext_index import pipeline, storage
from deeptutor.services.rag.service import RAGService
from deeptutor.tools.builtin import RAGTool
from tests.adapters.test_tm_source_attachment import scan
from tests.api.test_library_access import library_api as library_api  # noqa: F401
from tests.api.test_library_sharing import shared as shared
from tests.knowledge.test_textless_files import (
    NAME,
    NOTE,
    PDF,
    marked,
    upload_task,
    word_file,
)
from tests.knowledge.test_textless_files import library as library


def pdf_with_a_damaged_page() -> bytes:
    """Its second page is a number instead of a page."""
    objects = [
        b"<</Type/Catalog/Pages 2 0 R>>",
        b"<</Type/Pages/Count 2/Kids[3 0 R 7]>>",
        b"<</Type/Page/Parent 2 0 R/MediaBox[0 0 595 842]>>",
    ]
    data, offsets = b"%PDF-1.4\n", []
    for number, body in enumerate(objects, 1):
        offsets.append(len(data))
        data += b"%d 0 obj%s\nendobj\n" % (number, body)
    table = b"0000000000 65535 f \n" + b"".join(b"%010d 00000 n \n" % at for at in offsets)
    return b"%sxref\n0 4\n%strailer<</Size 4/Root 1 0 R>>\nstartxref\n%d\n%%%%EOF" % (
        data,
        table,
        len(data),
    )


BAD = {
    "damaged_pdf": ("bad.pdf", b"%PDF-1.4 broken"),
    "damaged_page": ("bad.pdf", pdf_with_a_damaged_page()),
    "damaged_word": ("bad.docx", b"PK broken"),
    "scan": ("bad.pdf", scan(1)),
    "pictures_in_word": ("bad.docx", word_file()),
    "stopped": ("bad.md", None),
    "being_read": ("bad.md", None),
}


def set_entry(library, **fields) -> None:
    path = library.base / "kb_config.json"
    config = json.loads(path.read_text())
    config["knowledge_bases"][NAME].update(fields)
    path.write_text(json.dumps(config))


def stored(library, name: str, data: bytes) -> None:
    """A file that was stored some time ago and has not been read yet."""
    path = library.folder / "raw" / name
    path.write_bytes(data)
    os.utime(path, (1, 1))


def chat_finds(library, query: str) -> set[str]:
    with account_context("bob"):
        result = asyncio.run(RAGService(kb_base_dir=str(library.base)).search(query, NAME))
    assert not result.get("needs_reindex") and not result.get("error_type")
    return {row["document_key"] for row in result["sources"]}


def tutor_finds(library, query: str) -> set[str]:
    with account_context("bob"):
        own = asyncio.run(
            get_pipeline("library_search", kb_base_dir=str(library.base)).search_own_libraries(
                query, {f"account:kb:{NAME}": library.folder}, intent=None
            )
        )
    return {row["document_key"] for row in own["own"].sources}


@pytest.mark.parametrize("kind", BAD)
def test_the_other_files_are_searched_and_rebuilt(library, kind):
    name, data = BAD[kind]
    library.upload(note_md=NOTE, text_pdf=PDF)
    if data is not None:
        library.upload(**{name.replace(".", "_"): data})
        os.utime(library.folder / "raw" / name, (1, 1))
    else:
        stored(library, name, b"# Aliasing\n\nNot read yet.")
        set_entry(library, status="processing", updated_at="2020-01-01T00:00:00")
    with working_on(library.folder) if kind == "being_read" else nullcontext():
        assert library.found("Nyquist frequency") == {"note.md"}
        assert chat_finds(library, "Hann window") == {"text.pdf"}
        assert tutor_finds(library, "Hann window") == {"text.pdf"}
        assert marked(library) == (set() if kind == "being_read" else {name})

    library.rebuild()
    assert library.entry()["status"] == "ready"
    assert library.found("Nyquist frequency") == {"note.md"}
    assert chat_finds(library, "Hann window") == {"text.pdf"}
    assert marked(library) == (set() if data is None else {name})
    assert library.upload(later_md=b"# Quantization\n\nRounding noise.")["status"] == "ready"


def test_a_file_deleted_from_disk_only_is_not_found_and_hides_nothing(library):
    library.upload(note_md=NOTE, text_pdf=PDF)
    (library.folder / "raw" / "text.pdf").unlink()
    assert library.found("Nyquist frequency") == {"note.md"}
    assert library.found("Hann window") == set()


def database(library):
    return next(library.folder.glob(f"version-*/{storage.DB_FILENAME}"))


def test_a_broken_missing_or_foreign_index_still_asks_for_a_rebuild(library):
    library.upload(note_md=NOTE)
    good = database(library).read_bytes()

    def refusal() -> str:
        with account_context("bob"):
            result = asyncio.run(
                get_pipeline("library_search", kb_base_dir=str(library.base)).search("Nyquist", NAME)
            )
        assert result["needs_reindex"]
        return result["error_type"]

    database(library).write_bytes(b"not a database" * 100)
    assert refusal() == "fts_unsupported_layout"
    database(library).write_bytes(good)
    connection = sqlite3.connect(database(library), isolation_level=None)
    (current,) = connection.execute("PRAGMA user_version").fetchone()
    connection.execute("PRAGMA user_version=1")
    assert refusal() == "fts_schema_mismatch"
    connection.execute(f"PRAGMA user_version={current}")
    connection.close()
    # Not one present file is in it: this is the index of something else.
    (library.folder / "raw" / "note.md").rename(library.folder / "raw" / "other.md")
    assert refusal() == "fts_coverage_incomplete"
    database(library).unlink()
    assert refusal() == "fts_index_missing"


def test_a_rebuild_keeps_the_text_of_a_file_it_cannot_read_any_more(library, monkeypatch):
    """The text may come from paid recognition."""
    library.upload(note_md=NOTE, text_pdf=PDF, gone_md=b"# Gone\n\nOverlap and add.")
    hashes = json.loads((library.folder / "metadata.json").read_text())["file_hashes"]
    (library.folder / "raw" / "gone.md").unlink()

    def unreadable(self, path, *_args, **_kwargs):
        raise RuntimeError("Failed to load page.")

    with monkeypatch.context() as patch:
        patch.setattr(pipeline.FulltextIndex, "_load_pdf_pages", unreadable)
        library.rebuild()
    assert library.entry()["status"] == "ready"
    assert library.found("Hann window") == {"text.pdf"}
    assert library.found("Nyquist frequency") == {"note.md"}
    assert library.found("Overlap and add") == set()
    assert marked(library) == set()
    now = json.loads((library.folder / "metadata.json").read_text())["file_hashes"]
    assert now == {name: hashes[name] for name in ("note.md", "text.pdf")}

    # Other content under the same name: the old text is not that of this file.
    (library.folder / "raw" / "text.pdf").write_bytes(b"%PDF-1.4 broken")
    os.utime(library.folder / "raw" / "text.pdf", (1, 1))
    library.rebuild()
    assert library.found("Hann window") == set()
    assert marked(library) == {"text.pdf"}


def test_a_rebuild_that_reads_nothing_fails_and_keeps_the_old_index(library, monkeypatch):
    library.upload(broken_pdf=b"%PDF-1.4 broken")
    library.rebuild()
    assert library.entry()["status"] == "error"
    assert not list(library.folder.glob("version-*"))


def chat_says(library, query: str) -> str:
    with account_context("bob"):
        return asyncio.run(RAGTool().execute(query=query, kb_name=f"account:kb:{NAME}")).content


@pytest.mark.parametrize("kind", ["damaged_pdf", "scan"])
def test_the_assistant_is_told_what_was_not_read(library, kind):
    name, data = BAD[kind]
    library.upload(note_md=NOTE)
    assert "not read" not in chat_says(library, "Nyquist frequency")
    library.upload(**{name.replace(".", "_"): data})
    for query in ("Nyquist frequency", "zebra"):
        said = chat_says(library, query)
        assert "1 file" in said and "not read" in said and name in said
    assert "0.5" not in said and "No matching content" in said


def test_only_a_few_unread_files_are_named(library):
    library.upload(note_md=NOTE)
    for number in range(8):
        stored(library, f"bad{number}.md", b"# Not read")
    said = chat_says(library, "zebra")
    assert "8 files" in said and "bad0.md" in said and "bad7.md" not in said


def lose_index(library) -> None:
    for version in library.folder.glob("version-*"):
        shutil.rmtree(version)


def test_an_upload_after_the_index_was_lost_brings_back_every_file(library):
    library.upload(note_md=NOTE, text_pdf=PDF)
    library.upload(bad_pdf=b"%PDF-1.4 broken")
    lose_index(library)
    assert library.upload(later_md=b"# Quantization\n\nRounding noise.")["status"] == "ready"
    assert library.found("Rounding noise") == {"later.md"}
    assert library.found("Nyquist frequency") == {"note.md"}
    assert library.found("Hann window") == {"text.pdf"}


def test_a_scan_sent_after_the_index_was_lost_is_not_taken_for_indexed(library):
    library.upload(note_md=NOTE)
    lose_index(library)
    assert library.upload(scan_pdf=scan(1))["status"] == "ready"
    assert library.found("Nyquist frequency") == {"note.md"}
    metadata = json.loads((library.folder / "metadata.json").read_text())
    assert set(metadata["file_hashes"]) == {"note.md"}
    assert metadata["textless_files"] == ["scan.pdf"]
    assert "scan.pdf" in [row.name for row in service.get_queue().list_files()]


def rebuild_while_waiting(library, change, monkeypatch) -> None:
    """Rebuild the library while another task has it; ``change`` happens meanwhile."""

    waiting_started = threading.Event()
    original_start = IndexingRun._start

    def observed_start(self, *args, **kwargs):
        if self.task_id != "other":
            waiting_started.set()
        return original_start(self, *args, **kwargs)

    monkeypatch.setattr(IndexingRun, "_start", observed_start)

    async def act():
        # A task started inside the run would count as part of it.
        outside = contextvars.copy_context()
        async with IndexingRun(library.folder, [], task_id="other", action="upload") as other:
            task = asyncio.create_task(
                knowledge.run_reindex_task(
                    NAME, str(library.base), "rebuild", "library_search", owner=get_current_user()
                ),
                context=outside,
            )
            assert await asyncio.to_thread(waiting_started.wait, 2)
            assert not task.done()
            change()
            other.finish("completed")
        await task

    with account_context("bob"):
        asyncio.run(act())


def test_a_file_that_arrives_while_a_rebuild_waits_is_in_the_new_index(library, monkeypatch):
    library.upload(note_md=NOTE)

    def arrive():
        (library.folder / "raw" / "text.pdf").write_bytes(PDF)
        path = library.folder / "metadata.json"
        metadata = json.loads(path.read_text())
        metadata["file_hashes"]["text.pdf"] = content_hash(library.folder / "raw" / "text.pdf")
        path.write_text(json.dumps(metadata))

    rebuild_while_waiting(library, arrive, monkeypatch)
    assert library.found("Hann window") == {"text.pdf"}
    hashes = json.loads((library.folder / "metadata.json").read_text())["file_hashes"]
    assert set(hashes) == {"note.md", "text.pdf"}


def test_a_hash_is_kept_only_for_a_file_in_the_new_index(library, monkeypatch):
    library.upload(note_md=NOTE)
    write = knowledge.hashes_for_indexed_files

    def slow(*args):
        # An upload records its hash at this moment, but its file is not in the index.
        (library.folder / "raw" / "lost.md").write_bytes(b"# Lost")
        path = library.folder / "metadata.json"
        metadata = json.loads(path.read_text())
        metadata["file_hashes"]["lost.md"] = "0"
        path.write_text(json.dumps(metadata))
        return write(*args)

    monkeypatch.setattr(knowledge, "hashes_for_indexed_files", slow)
    library.rebuild()
    hashes = json.loads((library.folder / "metadata.json").read_text())["file_hashes"]
    assert set(hashes) == {"note.md"}


@pytest.mark.parametrize("task", ["upload", "rebuild"])
def test_a_library_deleted_while_a_task_waits_stays_deleted(library, task, monkeypatch):
    library.upload(note_md=NOTE)
    waiting_started = threading.Event()
    original_start = IndexingRun._start

    def observed_start(self, *args, **kwargs):
        if self.task_id != "other":
            waiting_started.set()
        return original_start(self, *args, **kwargs)

    monkeypatch.setattr(IndexingRun, "_start", observed_start)

    async def act():
        # A task started inside the run would count as part of it.
        outside = contextvars.copy_context()
        async with IndexingRun(library.folder, [], task_id="other", action="upload") as other:
            if task == "upload":
                path = library.folder / "raw" / "text.pdf"
                path.write_bytes(PDF)
                job = upload_task(
                    NAME, str(library.base), [str(path)], "task", owner=get_current_user()
                )
            else:
                job = knowledge.run_reindex_task(
                    NAME, str(library.base), "task", "library_search", owner=get_current_user()
                )
            waiting = asyncio.create_task(job, context=outside)
            assert await asyncio.to_thread(waiting_started.wait, 2)
            assert not waiting.done()
            other.finish("completed")
            account_kb_manager().delete_knowledge_base(NAME, confirm=True)
        await waiting

    with account_context("bob"):
        asyncio.run(act())
    assert not library.folder.exists()
    config = json.loads((library.base / "kb_config.json").read_text())
    assert NAME not in config["knowledge_bases"]


def test_a_task_that_starts_after_the_deletion_brings_nothing_back(library):
    with account_context("bob"):
        account_kb_manager().delete_knowledge_base(NAME, confirm=True)
        asyncio.run(
            upload_task(
                NAME,
                str(library.base),
                [str(library.folder / "raw" / "a.md")],
                "task",
                owner=get_current_user(),
            )
        )
    assert not library.folder.exists()
    config = json.loads((library.base / "kb_config.json").read_text())
    assert NAME not in config["knowledge_bases"]
