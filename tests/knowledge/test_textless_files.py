# MIT-licensed project file (not derived from DeepTutor sources).
"""A file without text stays in its library and does not disturb the others.

The library, its index, the parser and the upload task are real.
"""

from __future__ import annotations

import asyncio
from io import BytesIO
import json
import os
from pathlib import Path
from types import SimpleNamespace

from docx import Document
from fastapi import BackgroundTasks, UploadFile
from PIL import Image
from pptx import Presentation
import pytest

from deeptutor.access.account import account_context, get_current_user
from deeptutor.access.knowledge import account_kb_manager
from deeptutor.api.routers import knowledge
from deeptutor.knowledge.add_documents import DocumentAdder, remove_raw_document
from deeptutor.knowledge.initializer import KnowledgeBaseInitializer
from deeptutor.knowledge.library_work import working_on
from deeptutor.knowledge.staging import content_hash
from deeptutor.knowledge.textless import textless_files
from deeptutor.knowledge.unfinished import files_in_progress, start_files, unfinished_files
from deeptutor.services.kb_catalog.books import RecordedHashes
from deeptutor.services.ocr_incremental import service
from deeptutor.services.ocr_incremental.steps import KbOps
from deeptutor.services.rag import factory
from deeptutor.services.rag.factory import get_pipeline
from deeptutor.services.rag.pipelines.library_search.coverage import audit_kb_coverage
from deeptutor.services.rag.pipelines.library_search.fulltext_index import pipeline
from tests._support.pdf_fixtures import PDFBuilder
from tests.adapters.test_tm_source_attachment import scan
from tests.api.test_library_access import library_api as library_api  # noqa: F401
from tests.api.test_library_sharing import shared as shared

NAME = "notes"
# The shared accounts replace it.
upload_task = knowledge.run_upload_processing_task


def text_pdf(text: str) -> bytes:
    builder = PDFBuilder()
    builder.add_page().text((72, 72), text)
    return builder.to_bytes()


def slides() -> bytes:
    presentation = Presentation()
    presentation.slides.add_slide(presentation.slide_layouts[6])
    data = BytesIO()
    presentation.save(data)
    return data.getvalue()


SCAN = scan(2)
PDF = text_pdf("Spectral leakage and the Hann window in a readable file")
NOTE = b"# Sampling\n\nThe Nyquist frequency is half of the sampling rate.\n"


class Library:
    def __init__(self) -> None:
        with account_context("bob"):
            asyncio.run(self.create())
            self.base = account_kb_manager().base_dir
        self.folder: Path = self.base / NAME

    @staticmethod
    async def create() -> None:
        await knowledge.create_knowledge_base(
            BackgroundTasks(),
            name=NAME,
            files=[],
            rag_provider=knowledge.NEW_KB_DEFAULT_PROVIDER,
            rel_paths=None,
            embedding_model="",
            storage_workspace_id="",
        )

    def upload(self, **files: bytes) -> dict:
        paths = []
        for name, data in files.items():
            path = self.folder / "raw" / name.replace("_", ".")
            path.parent.mkdir(exist_ok=True)
            path.write_bytes(data)
            paths.append(str(path))
        with account_context("bob"):
            asyncio.run(upload_task(NAME, str(self.base), paths, "task", owner=get_current_user()))
        return self.entry()

    def rebuild(self) -> None:
        with account_context("bob"):
            asyncio.run(
                knowledge.run_reindex_task(
                    NAME, str(self.base), "rebuild", "library_search", owner=get_current_user()
                )
            )

    def entry(self) -> dict:
        return json.loads((self.base / "kb_config.json").read_text())["knowledge_bases"][NAME]

    def found(self, query: str) -> set[str]:
        with account_context("bob"):
            result = asyncio.run(
                get_pipeline("library_search", kb_base_dir=str(self.base)).search(query, NAME)
            )
        assert not result.get("needs_reindex"), result.get("error_type")
        return {row["document_key"] for row in result["sources"]}

    def forget(self) -> None:
        """As a library was left before this file kept the record."""
        path = self.folder / "metadata.json"
        metadata = json.loads(path.read_text())
        metadata.pop("textless_files")
        path.write_text(json.dumps(metadata))


@pytest.fixture
def library(shared, library_search, monkeypatch) -> Library:  # noqa: F811
    # Scans are queued for recognition, which never runs here.
    monkeypatch.setattr(service, "_queue", None)
    monkeypatch.setattr(service, "ensure_ticker", lambda: None)
    return Library()


def test_a_scan_is_kept_and_later_uploads_work(library):
    entry = library.upload(scan_pdf=SCAN)
    assert (entry["status"], textless_files(library.folder)) == ("ready", {"scan.pdf"})
    assert (library.folder / "raw" / "scan.pdf").read_bytes() == SCAN
    assert library.upload(note_md=NOTE)["status"] == "ready"
    assert library.upload(text_pdf=PDF)["status"] == "ready"
    coverage = audit_kb_coverage(library.folder)
    assert (coverage["status"], coverage["covered_documents"]) == ("complete", 2)
    assert coverage["textless_document_count"] == 1
    with account_context("bob"):
        files = asyncio.run(knowledge.list_kb_raw_files(NAME))["files"]
    assert {row["name"]: row["textless"] for row in files} == {
        "scan.pdf": True,
        "note.md": False,
        "text.pdf": False,
    }


def processing(name: str = NAME) -> set[str]:
    with account_context("bob"):
        files = asyncio.run(knowledge.list_kb_raw_files(name))["files"]
    return {row["name"] for row in files if row.get("processing")}


def test_the_file_list_says_which_files_are_still_being_read(library):
    library.upload(scan_pdf=SCAN, note_md=NOTE)
    assert processing() == set()
    (library.folder / "raw" / "next.md").write_bytes(b"# Aliasing\n\nWaits for its task.")
    from deeptutor.knowledge.document_registry import register_library_document

    register_library_document(library.folder / "metadata.json", "next.md")
    start_files(library.folder, ["next.md"])
    with working_on(library.folder):
        # Neither the file already read nor the one without text.
        assert processing() == {"next.md"}
    # A server that stopped reads nothing.
    entry = library.entry() | {"status": "processing", "updated_at": "2020-01-01T00:00:00"}
    assert files_in_progress(library.folder, entry) == set()


def test_a_file_that_could_not_be_read_is_not_being_read_during_another_task(library):
    files = {"scan_pdf": SCAN, "broken_pdf": BROKEN, "blank_txt": b" \n", "deck_pptx": slides()}
    library.upload(note_md=NOTE, **files)
    with working_on(library.folder):
        assert processing() == set()
    # Sent again, it is read again.
    start_files(library.folder, ["broken.pdf"])
    with working_on(library.folder):
        assert processing() == {"broken.pdf"}


@pytest.fixture
def first_files(library, monkeypatch) -> BackgroundTasks:
    """The task of a library that was made together with its first files."""
    monkeypatch.setattr(knowledge, "run_upload_processing_task", upload_task)
    tasks = BackgroundTasks()
    files = {"note.md": NOTE, "text.pdf": PDF, "broken.pdf": BROKEN}
    with account_context("bob"):
        asyncio.run(
            knowledge.create_knowledge_base(
                tasks,
                name="made",
                files=[UploadFile(BytesIO(data), filename=name) for name, data in files.items()],
                rag_provider=knowledge.NEW_KB_DEFAULT_PROVIDER,
                rel_paths=None,
                embedding_model="",
                storage_workspace_id="",
            )
        )
    return tasks


def test_files_that_came_with_the_library_are_not_read_again(library, first_files, monkeypatch):
    folder = library.base / "made"
    assert processing("made") == {"note.md", "text.pdf", "broken.pdf"}
    with account_context("bob"):
        asyncio.run(first_files())
    assert unfinished_files(folder) == []
    assert set(RecordedHashes.of(folder)) == {"note.md", "text.pdf"}

    seen = []
    index = DocumentAdder.process_new_documents

    async def look(self, *args, **kwargs):
        seen.append(await asyncio.to_thread(processing, "made"))
        return await index(self, *args, **kwargs)

    async def add() -> None:
        tasks = await send("made", later_md=OTHER)
        seen.append(await asyncio.to_thread(processing, "made"))
        await tasks()

    monkeypatch.setattr(DocumentAdder, "process_new_documents", look)
    with account_context("bob"):
        asyncio.run(add())
    assert seen == [{"later.md"}, {"later.md"}]
    assert processing("made") == set()
    assert "later.md" in RecordedHashes.of(folder)


def stopped(library, name: str, *files: str) -> None:
    """The server stopped a while ago, before the task of these files was done."""
    for file in files:
        os.utime(library.base / name / "raw" / file, (1, 1))
    path = library.base / "kb_config.json"
    config = json.loads(path.read_text())
    config["knowledge_bases"][name]["updated_at"] = "2020-01-01T00:00:00"
    path.write_text(json.dumps(config))


async def send(name: str, **files: bytes) -> BackgroundTasks:
    """What the upload page does; the task has still to run."""
    tasks = BackgroundTasks()
    await knowledge.upload_files(
        name,
        tasks,
        files=[
            UploadFile(BytesIO(data), filename=file.replace("_", "."))
            for file, data in files.items()
        ],
        rag_provider=None,
        rel_paths=None,
        dest_subdir=None,
    )
    return tasks


@pytest.mark.parametrize("error", [asyncio.CancelledError, RuntimeError])
def test_first_files_that_were_not_read_are_read_by_the_next_upload(
    library, first_files, monkeypatch, error
):
    folder = library.base / "made"

    async def cut(self):
        raise error("cut")

    with monkeypatch.context() as patch, account_context("bob"):
        patch.setattr(KnowledgeBaseInitializer, "process_documents", cut)
        try:
            asyncio.run(first_files())
        except asyncio.CancelledError:
            assert error is asyncio.CancelledError
    assert set(unfinished_files(folder)) == {"note.md", "text.pdf", "broken.pdf"}

    stopped(library, "made", "note.md", "text.pdf", "broken.pdf")

    async def add() -> None:
        await (await send("made", later_md=OTHER))()

    with account_context("bob"):
        asyncio.run(add())
    assert set(RecordedHashes.of(folder)) == {"note.md", "text.pdf", "later.md"}
    # The broken one was read and is not tried for ever.
    assert unfinished_files(folder) == []
    config = json.loads((library.base / "kb_config.json").read_text())
    assert config["knowledge_bases"]["made"]["status"] == "ready"


def test_a_replaced_file_whose_task_never_ran_is_read_by_the_next_upload(library):
    library.upload(note_md=NOTE)
    with account_context("bob"):
        asyncio.run(send(NAME, note_md=OTHER))
    with working_on(library.folder):
        assert processing() == {"note.md"}
    stopped(library, NAME, "note.md")
    library.upload(text_pdf=PDF)
    assert unfinished_files(library.folder) == []
    assert library.found("low-pass filter") == {"note.md"}


@pytest.mark.parametrize("deleted", [True, False])
def test_a_file_left_by_an_earlier_task_does_not_fail_the_upload(library, monkeypatch, deleted):
    library.upload(note_md=NOTE)
    old = library.folder / "raw" / "old.pdf"
    old.write_bytes(BROKEN)
    from deeptutor.knowledge.document_registry import register_library_document

    register_library_document(library.folder / "metadata.json", "old.pdf")
    start_files(library.folder, ["old.pdf"])
    stopped(library, NAME, "old.pdf")
    index = DocumentAdder.process_new_documents

    async def wait(self, files, **kwargs):
        assert old in files
        if deleted:
            remove_raw_document(library.folder, old)
        return await index(self, files, **kwargs)

    monkeypatch.setattr(DocumentAdder, "process_new_documents", wait)
    assert library.upload(text_pdf=PDF)["status"] == "ready"
    assert unfinished_files(library.folder) == []
    assert marked(library) == (set() if deleted else {"old.pdf"})
    # A broken file of this upload is still reported.
    monkeypatch.setattr(DocumentAdder, "process_new_documents", index)
    assert library.upload(bad_pdf=BROKEN)["status"] == "error"


def test_a_file_sent_again_unchanged_is_not_left_unfinished(library):
    library.upload(note_md=NOTE)
    start_files(library.folder, ["note.md"])
    library.upload(note_md=NOTE)
    metadata = json.loads((library.folder / "metadata.json").read_text())
    assert metadata["unfinished_files"] == []


@pytest.mark.parametrize("name", ["scan_pdf", "deck_pptx", "blank_md"])
def test_one_upload_of_mixed_files_takes_in_what_has_text(library, name):
    data = {"scan_pdf": SCAN, "deck_pptx": slides(), "blank_md": b"  \n"}[name]
    entry = library.upload(**{name: data, "note_md": NOTE})
    assert entry["status"] == "ready"
    assert audit_kb_coverage(library.folder)["status"] == "complete"
    assert set(json.loads((library.folder / "metadata.json").read_text())["file_hashes"]) == {
        "note.md"
    }


def test_the_library_is_searched_without_the_scan(library):
    library.upload(scan_pdf=SCAN, note_md=NOTE)
    assert library.found("Nyquist frequency") == {"note.md"}


def test_deleting_the_scan_leaves_nothing_of_it(library):
    library.upload(scan_pdf=SCAN, note_md=NOTE)
    remove_raw_document(library.folder, library.folder / "raw" / "scan.pdf")
    assert textless_files(library.folder) == set()
    assert library.upload(text_pdf=PDF)["status"] == "ready"
    assert audit_kb_coverage(library.folder)["textless_document_count"] == 0


def test_a_scan_replaced_by_a_readable_file_is_indexed(library):
    library.upload(scan_pdf=SCAN, note_md=NOTE)
    library.upload(scan_pdf=PDF)
    assert textless_files(library.folder) == set()
    assert audit_kb_coverage(library.folder)["covered_documents"] == 2


def test_a_library_that_a_scan_had_blocked_takes_new_files_again(library):
    """What an earlier upload left out is found again by a rebuild, not by the next upload."""
    library.upload(scan_pdf=SCAN, note_md=NOTE)
    library.forget()
    (library.folder / "raw" / "refused.md").write_bytes(b"# Aliasing\n\nRefused earlier.")
    assert library.upload(text_pdf=PDF)["status"] == "ready"
    coverage = audit_kb_coverage(library.folder)
    assert coverage["missing_document_keys"] == ["refused.md", "scan.pdf"]

    raw = library.folder / "raw"
    with account_context("bob"):
        paths = [str(path) for path in raw.iterdir()]
        asyncio.run(
            get_pipeline("library_search", kb_base_dir=str(library.base)).initialize(NAME, paths)
        )
    coverage = audit_kb_coverage(library.folder)
    assert (coverage["status"], coverage["covered_documents"]) == ("complete", 3)


def test_a_file_that_failed_for_another_reason_is_still_a_failure(library):
    library.upload(note_md=NOTE)
    assert library.upload(broken_pdf=b"%PDF-1.4 broken")["status"] == "error"
    assert textless_files(library.folder) == set()
    assert library.upload(text_pdf=PDF)["status"] == "ready"


def test_a_broken_file_in_place_of_a_scan_is_a_failure(library):
    library.upload(scan_pdf=SCAN, note_md=NOTE)
    assert library.upload(scan_pdf=b"%PDF-1.4 broken")["status"] == "error"
    assert textless_files(library.folder) == set()
    assert audit_kb_coverage(library.folder)["missing_document_keys"] == ["scan.pdf"]


@pytest.mark.parametrize("others", [{}, {"note_md": NOTE}])
def test_a_scan_in_place_of_a_readable_file_leaves_no_old_text(library, others):
    library.upload(scan_pdf=PDF, **others)
    assert library.found("Hann window") == {"scan.pdf"}
    assert library.upload(scan_pdf=SCAN)["status"] == "ready"
    assert library.found("Hann window") == set()
    hashes = json.loads((library.folder / "metadata.json").read_text())["file_hashes"]
    assert set(hashes) == {name.replace("_", ".") for name in others}


def test_a_scan_in_place_of_a_readable_file_in_a_larger_upload(library):
    library.upload(scan_pdf=PDF)
    assert library.upload(scan_pdf=SCAN, note_md=NOTE)["status"] == "ready"
    assert library.found("Hann window") == set()


def test_a_library_of_scans_is_searched_rebuilt_and_added_to(library):
    library.upload(scan_pdf=SCAN)
    assert library.found("Hann window") == set()

    library.rebuild()
    entry = library.entry()
    assert (entry["status"], entry["needs_reindex"]) == ("ready", False)
    assert textless_files(library.folder) == {"scan.pdf"}
    assert library.found("Hann window") == set()
    with account_context("bob"):
        assert account_kb_manager().get_info(NAME)["status"] == "ready"

    assert library.upload(note_md=NOTE)["status"] == "ready"
    assert library.found("Nyquist frequency") == {"note.md"}


@pytest.mark.parametrize("operation", ["initialize", "add_documents"])
@pytest.mark.parametrize(
    "composition",
    [
        "readable",
        "readable_and_unreadable",
        "unreadable",
        "new_scan",
        "replacement_scan",
        "recognized_scan",
        "blank_markdown",
    ],
)
def test_batch_outcomes_keep_readable_text_and_reject_false_index_receipts(
    library, operation, composition
):
    library.upload(note_md=NOTE)
    if composition == "replacement_scan":
        library.upload(scan_pdf=PDF)
    elif composition == "recognized_scan":
        library.upload(scan_pdf=SCAN)
    readable = b"# Interpolation\n\nSynthetic interpolation reconstructs intermediate values.\n"
    batches = {
        "readable": {"next.md": readable},
        "readable_and_unreadable": {"next.md": readable, "broken.pdf": b"%PDF-1.4 broken"},
        "unreadable": {"broken.pdf": b"%PDF-1.4 broken"},
        "new_scan": {"scan.pdf": SCAN},
        "replacement_scan": {"scan.pdf": SCAN},
        "recognized_scan": {"scan.pdf": SCAN},
        "blank_markdown": {"blank.md": b" \n"},
    }
    paths = []
    for name, data in batches[composition].items():
        path = library.folder / "raw" / name
        path.write_bytes(data)
        paths.append(str(path))
    with account_context("bob"):
        provider = get_pipeline("library_search", kb_base_dir=str(library.base))
        call = getattr(provider, operation)
        if composition == "unreadable":
            with pytest.raises(RuntimeError, match="failed to read PDF"):
                asyncio.run(call(NAME, paths))
        elif operation == "add_documents" and composition.endswith("scan"):
            with pytest.raises(pipeline.FulltextIndexNeedsMineruParse, match="No searchable text"):
                asyncio.run(call(NAME, paths))
        else:
            result = asyncio.run(call(NAME, paths))
            assert result is (operation == "initialize" or composition != "blank_markdown")
    expected = {"next.md"} if composition.startswith("readable") else set()
    assert library.found("interpolation reconstructs") == expected
    assert library.found("Nyquist frequency") == {"note.md"}
    assert library.found("Hann window") == set()
    if composition.endswith("scan"):
        assert textless_files(library.folder) == {"scan.pdf"}
        metadata = json.loads((library.folder / "metadata.json").read_text())
        assert "scan.pdf" not in metadata.get("file_hashes", {})


def test_a_rebuild_with_only_scans_left_leaves_no_old_text(library):
    library.upload(scan_pdf=PDF)
    (library.folder / "raw" / "scan.pdf").write_bytes(SCAN)
    library.rebuild()
    assert library.found("Hann window") == set()


@pytest.mark.parametrize(
    ("data", "error"), [(SCAN, "No searchable text"), (b"%PDF-1.4 broken", "failed to read PDF")]
)
def test_failing_to_index_a_recognized_scan_does_not_block_the_library(library, data, error):
    library.upload(scan_pdf=SCAN, note_md=NOTE)
    path = library.folder / "raw" / "scan.pdf"
    path.write_bytes(data)
    job = SimpleNamespace(kb_id=NAME, kb_base=library.base, kb_dir=library.folder)
    with account_context("bob"), pytest.raises(RuntimeError, match=error):
        KbOps(job, "library_search").index(path, allow_duplicates=True)
    assert library.found("Nyquist frequency") == {"note.md"}


def test_a_replacement_cut_short_can_be_undone_by_sending_the_old_file(library, monkeypatch):
    library.upload(scan_pdf=PDF, note_md=NOTE)
    record = pipeline.record_textless_files
    with monkeypatch.context() as patch:

        def full(*_args, textless, **_kwargs):
            if textless:
                raise OSError("No space left on device")

        patch.setattr(pipeline, "record_textless_files", full)
        assert library.upload(scan_pdf=SCAN)["status"] == "error"
    assert pipeline.record_textless_files is record
    assert library.upload(scan_pdf=PDF)["status"] == "ready"
    assert library.found("Hann window") == {"scan.pdf"}


def word_file(words: str = "", pictures: int = 1) -> bytes:
    document, data = Document(), BytesIO()
    for _ in range(pictures):
        picture = BytesIO()
        Image.frombytes("RGB", (300, 200), os.urandom(180_000)).save(picture, "JPEG")
        document.add_picture(picture)
    if words:
        document.add_paragraph(words)
    document.save(data)
    return data.getvalue()


# More pictures than are taken out leave a second kind of remark.
@pytest.mark.parametrize("pictures", [1, 14])
def test_a_word_file_of_pictures_only_has_no_text(library, pictures):
    entry = library.upload(pictures_docx=word_file(pictures=pictures), note_md=NOTE)
    assert (entry["status"], textless_files(library.folder)) == ("ready", {"pictures.docx"})
    assert library.found("Nyquist frequency") == {"note.md"}


def test_words_beside_a_picture_count_even_if_they_look_like_a_remark(library):
    library.upload(lecture_docx=word_file("Hann window, see [图片 7: window.png]"))
    assert textless_files(library.folder) == set()
    assert library.found("Hann window") == {"lecture.docx"}


def marked(library) -> set[str]:
    with account_context("bob"):
        files = asyncio.run(knowledge.list_kb_raw_files(NAME))["files"]
    return {row["name"] for row in files if row.get("textless")}


BROKEN = b"%PDF-1.4\n1 0 obj <</Type/Catalog/Pages 7 0 R>> endobj\n%%EOF"


@pytest.mark.parametrize("before", [True, False])
def test_a_file_that_could_not_be_read_is_marked_in_the_list(library, before):
    if before:
        library.upload(note_md=NOTE)
    assert library.upload(broken_pdf=BROKEN)["status"] == "error"
    assert marked(library) == {"broken.pdf"}
    # Not while a task may still read it.
    with account_context("bob"):
        account_kb_manager().update_kb_status(NAME, "processing")
    assert marked(library) == set()


def test_a_picture_file_indexed_by_its_remark_does_not_stop_a_rebuild(library, monkeypatch):
    with monkeypatch.context() as before:
        before.setattr(pipeline, "has_words", lambda text: bool(text.strip()))
        library.upload(pictures_docx=word_file(), note_md=NOTE)
    assert textless_files(library.folder) == set()
    library.rebuild()
    assert library.entry()["status"] == "ready"
    assert textless_files(library.folder) == {"pictures.docx"}
    assert library.found("Nyquist frequency") == {"note.md"}


@pytest.mark.parametrize("gone, left", [("a.md", "b.md"), ("b.md", "a.md")])
def test_a_second_copy_of_a_file_is_searched_and_outlives_the_first(
    library, shared, monkeypatch, gone, left
):
    # The shared accounts replace it.
    monkeypatch.setattr(factory, "get_pipeline", get_pipeline)
    library.upload(a_md=NOTE)
    library.upload(b_md=NOTE)
    assert audit_kb_coverage(library.folder)["status"] == "complete"
    assert (marked(library), library.entry()["status"]) == (set(), "ready")
    assert library.found("Nyquist frequency") in ({"a.md"}, {"b.md"})
    listing = shared("bob", "GET", f"/{NAME}/files")
    assert listing.status_code == 200, listing.text
    ids = {row["name"]: row["document_id"] for row in listing.json()["files"]}
    assert ids["a.md"] != ids["b.md"]
    removed = shared("bob", "DELETE", f"/{NAME}/documents/{ids[gone]}")
    assert removed.status_code == 200, removed.text
    assert removed.json()["document_id"] == ids[gone]
    assert not (library.folder / "raw" / gone).exists()
    assert shared("bob", "GET", f"/{NAME}/documents/{ids[gone]}/file").status_code == 404
    opened = shared("bob", "GET", f"/{NAME}/documents/{ids[left]}/file")
    assert opened.status_code == 200, opened.text
    assert opened.content == NOTE
    assert library.found("Nyquist frequency") == {left}


def test_a_file_that_was_just_stored_is_not_marked_yet(library):
    library.upload(note_md=NOTE)
    path = library.folder / "raw" / "new.md"
    path.write_bytes(NOTE)
    from deeptutor.knowledge.document_registry import register_library_document

    register_library_document(library.folder / "metadata.json", "new.md")
    assert marked(library) == set()
    os.utime(path, (0, 0))
    assert marked(library) == {"new.md"}


OTHER = (
    b"# Filters\n\n" + b"A low-pass filter keeps slow changes. " * 9 + b"See Nyquist frequency.\n"
)


def test_two_copies_of_a_file_give_one_result_that_can_be_opened(library, shared):
    library.upload(a_md=NOTE, b_md=NOTE, c_md=OTHER)
    with account_context("bob"):
        result = asyncio.run(
            get_pipeline("library_search", kb_base_dir=str(library.base)).search(
                "Nyquist frequency", NAME, top_k=2
            )
        )
        keys = [row["document_key"] for row in result["sources"]]
        assert len(keys) == 2 and "c.md" in keys
        (copy,) = set(keys) - {"c.md"}
    listing = shared("bob", "GET", f"/{NAME}/files")
    assert listing.status_code == 200, listing.text
    ids = {row["name"]: row["document_id"] for row in listing.json()["files"]}
    assert len(set(ids.values())) == 3
    opened = shared("bob", "GET", f"/{NAME}/documents/{ids[copy]}/file")
    assert opened.status_code == 200, opened.text
    assert opened.content == NOTE


@pytest.mark.parametrize("provider", ["library_search"])
def test_the_text_indexes_take_in_a_second_copy(tmp_path, provider):
    raw = tmp_path / NAME / "raw"
    raw.mkdir(parents=True)
    for name in ("a.md", "b.md"):
        (raw / name).write_bytes(NOTE)
    metadata = {"file_hashes": {"a.md": content_hash(raw / "a.md")}}
    metadata["library_search_label"] = "synthetic-library"
    (tmp_path / NAME / "metadata.json").write_text(json.dumps(metadata))
    adder = DocumentAdder.__new__(DocumentAdder)
    adder.kb_name, adder.rag_provider, adder.raw_dir = NAME, provider, raw
    adder.metadata_file = tmp_path / NAME / "metadata.json"
    staged = adder.add_documents([str(raw / "a.md"), str(raw / "b.md")])
    assert staged == [raw / "b.md"]
