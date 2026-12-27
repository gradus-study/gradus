# MIT-licensed project file (not derived from DeepTutor sources).
"""Slides in a library are searched, and a citation names the slide.

The library, its index, the slide reader and the upload task are real; only LibreOffice is not.
"""

from __future__ import annotations

import asyncio
from io import BytesIO
import json
import os
from pathlib import Path
import shutil
import subprocess

from PIL import Image
from pptx import Presentation
from pptx.util import Inches
import pytest

from deeptutor.access.account import account_context
from deeptutor.api.routers import knowledge
from deeptutor.knowledge.add_documents import DocumentAdder
from deeptutor.knowledge.progress_tracker import ProgressTracker
from deeptutor.knowledge.textless import textless_files
from deeptutor.services import office_preview
from deeptutor.services.kb_catalog.books import IndexPageLengths
from deeptutor.services.rag.factory import get_pipeline
from deeptutor.services.rag.pipelines.library_search.book_catalog import TreeCatalogBuilder
from deeptutor.services.rag.pipelines.library_search.coverage import audit_kb_coverage
from deeptutor.services.rag.pipelines.library_search.fulltext_index import pipeline
from deeptutor.services.rag.source_pages import page_catalog
from deeptutor.utils.document_extractor import (
    DocumentReaderBusyError,
    DocumentReaderStoppedError,
    DocumentTimeoutError,
)
from tests._support.pdf_fixtures import PDFBuilder
from tests.api.test_library_access import library_api as library_api  # noqa: F401
from tests.api.test_library_sharing import shared as shared
from tests.knowledge.test_textless_files import (
    NAME,
    NOTE,
    Library,
)
from tests.knowledge.test_textless_files import library as library  # noqa: F401

SAMPLING = "The Nyquist frequency limits sampling"
WINDOW = "Spectral leakage and the Hann window"


def picture() -> BytesIO:
    data = BytesIO()
    Image.new("RGB", (400, 300), "navy").save(data, "PNG")
    data.seek(0)
    return data


def deck(*slides: str | None) -> bytes:
    """One slide per text; None is a slide that is only a picture."""
    presentation = Presentation()
    for text in slides:
        slide = presentation.slides.add_slide(presentation.slide_layouts[6])
        if text is None:
            slide.shapes.add_picture(picture(), 0, 0, Inches(8))
        elif text:
            slide.shapes.add_textbox(0, 0, Inches(8), Inches(1)).text_frame.text = text
    data = BytesIO()
    presentation.save(data)
    return data.getvalue()


def slide_pdf(*slides: str) -> bytes:
    builder = PDFBuilder()
    for text in slides:
        page = builder.add_page()
        if text:
            page.text((72, 72), text)
    return builder.to_bytes()


def hits(library: Library, query: str) -> list[tuple[str, int]]:
    with account_context("bob"):
        result = asyncio.run(
            get_pipeline("library_search", kb_base_dir=str(library.base)).search(query, NAME)
        )
    assert not result.get("needs_reindex"), result.get("error_type")
    return [(row["document_key"], row["page"]) for row in result["sources"]]


def marked(library: Library) -> set[str]:
    with account_context("bob"):
        files = asyncio.run(knowledge.list_kb_raw_files(NAME))["files"]
    return {row["name"] for row in files if row["textless"]}


@pytest.fixture
def before_slides(library, monkeypatch):  # noqa: F811
    """Store files as the version did that had no reader for slides."""

    def store(**files: bytes) -> None:
        with monkeypatch.context() as patch:
            patch.setattr(pipeline, "SLIDE_SUFFIXES", frozenset())
            library.upload(**files)
        for file in (library.folder / "raw").iterdir():
            os.utime(file, (1, 1))
        path = library.folder / "metadata.json"
        metadata = json.loads(path.read_text())
        metadata.pop("slides_read", None)
        path.write_text(json.dumps(metadata))

    return store


@pytest.fixture
def read_files(monkeypatch) -> list[set[str]]:
    """What each task handed to the index."""
    seen: list[set[str]] = []
    index = DocumentAdder.process_new_documents

    async def look(self, files, **kwargs):
        seen.append({Path(path).name for path in files})
        return await index(self, files, **kwargs)

    monkeypatch.setattr(DocumentAdder, "process_new_documents", look)
    return seen


def test_slides_are_found_and_cited_by_their_number(library):  # noqa: F811
    data = deck("Introduction to signals", "", None, SAMPLING, WINDOW)
    entry = library.upload(lecture_pptx=data)
    assert (entry["status"], marked(library)) == ("ready", set())
    assert ("lecture.pptx", 4) in hits(library, "Nyquist frequency")
    assert ("lecture.pptx", 5) in hits(library, "Hann window")
    coverage = audit_kb_coverage(library.folder)
    assert (coverage["status"], coverage["covered_documents"]) == ("complete", 1)
    pages = page_catalog(Path(coverage["storage_dir"]))
    assert [page["page"] for page in pages] == [1, 2, 3, 4, 5]
    assert {page["page_count"] for page in pages} == {5}


def test_slides_open_as_a_document_of_that_many_pages(library):  # noqa: F811
    library.upload(lecture_pptx=deck(SAMPLING, WINDOW, ""))
    assert list(IndexPageLengths.of(library.folder).values()) == [3]
    resource = type("Resource", (), {"name": NAME, "base_dir": library.base})
    with account_context("bob"):
        documents, storage_dir, _ = TreeCatalogBuilder.build(resource)
        [document] = documents
        count = TreeCatalogBuilder.document_page_count(
            resource, "lecture.pptx", document.source_digest
        )
    assert count == 3
    # Slides have no chapters that a rebuild could add.
    assert not json.loads((storage_dir / "meta.json").read_text()).get("catalog_missing")


def test_slides_are_read_where_live_parsing_is_off(library):  # noqa: F811
    path = library.base / "kb_config.json"
    config = json.loads(path.read_text())
    config["knowledge_bases"][NAME]["parse_policy"] = "cache_only"
    path.write_text(json.dumps(config))
    library.upload(lecture_pptx=deck(SAMPLING))
    library.rebuild()
    assert ("lecture.pptx", 1) in hits(library, "Nyquist frequency")


def test_slides_with_only_pictures_have_no_text(library):  # noqa: F811
    entry = library.upload(photos_pptx=deck(None, None), note_md=NOTE)
    assert (entry["status"], textless_files(library.folder)) == ("ready", {"photos.pptx"})
    assert marked(library) == {"photos.pptx"}
    assert hits(library, "Nyquist frequency")[0][0] == "note.md"


def test_damaged_slides_are_an_unreadable_file(library):  # noqa: F811
    library.upload(note_md=NOTE)
    assert library.upload(broken_pptx=b"PK\x03\x04 cut off")["status"] == "error"
    assert marked(library) == {"broken.pptx"}
    assert textless_files(library.folder) == set()
    assert hits(library, "Nyquist frequency")[0][0] == "note.md"


def test_old_slides_are_read_from_their_pdf(library, monkeypatch):  # noqa: F811
    seen = []

    async def render(data, filename, cache_dir, **_):
        seen.append((data, filename, cache_dir.name))
        return slide_pdf("", SAMPLING)

    monkeypatch.setattr(office_preview, "render_office_pdf", render)
    assert library.upload(old_ppt=b"\xd0\xcf old format")["status"] == "ready"
    assert seen == [(b"\xd0\xcf old format", "old.ppt", "office_preview")]
    assert ("old.ppt", 2) in hits(library, "Nyquist frequency")


@pytest.mark.skipif(shutil.which("soffice") is None, reason="needs LibreOffice")
def test_real_old_slides_keep_their_numbers(library, tmp_path):  # noqa: F811
    (tmp_path / "old.pptx").write_bytes(deck("", None, SAMPLING))
    profile = f"-env:UserInstallation={(tmp_path / 'profile').as_uri()}"
    command = ["soffice", profile, "--headless", "--convert-to", "ppt", "--outdir", str(tmp_path)]
    command.append(str(tmp_path / "old.pptx"))
    subprocess.run(command, check=True, capture_output=True, timeout=100)
    library.upload(old_ppt=(tmp_path / "old.ppt").read_bytes())
    assert ("old.ppt", 3) in hits(library, "Nyquist frequency")


def test_old_slides_that_cannot_be_converted_are_unreadable(library, monkeypatch):  # noqa: F811
    async def render(*_args, **_kwargs):
        raise office_preview.OfficePreviewConversionFailed("no PDF")

    monkeypatch.setattr(office_preview, "render_office_pdf", render)
    library.upload(note_md=NOTE)
    assert library.upload(old_ppt=b"\xd0\xcf damaged")["status"] == "error"
    assert marked(library) == {"old.ppt"}


def test_the_upload_accepts_the_old_format(library):  # noqa: F811
    types = asyncio.run(knowledge.get_supported_file_types())
    assert {".ppt", ".pptx"} <= set(types.extensions)


def test_a_rebuild_reads_slides_stored_before(library, before_slides):  # noqa: F811
    before_slides(lecture_pptx=deck("", SAMPLING), note_md=NOTE)
    assert marked(library) == {"lecture.pptx"}
    library.rebuild()
    assert ("lecture.pptx", 2) in hits(library, "Nyquist frequency")
    assert marked(library) == set()


def test_the_next_upload_reads_slides_stored_before(library, before_slides, read_files):
    before_slides(lecture_pptx=deck("", SAMPLING), photos_pptx=deck(None))
    read_files.clear()
    entry = library.upload(note_md=NOTE)
    assert read_files == [{"note.md", "lecture.pptx", "photos.pptx"}]
    assert ("lecture.pptx", 2) in hits(library, "Nyquist frequency")
    assert marked(library) == {"photos.pptx"}
    # The student sent a note, which can be read.
    assert entry["status"] == "ready"
    progress = ProgressTracker(NAME, library.base).get_progress()
    assert progress["message_key"] == "Successfully processed {{count}} files!"
    # Slides that turned out to have no text are not read again each time.
    library.upload(more_md=b"# Aliasing\n\nFrequencies fold back.\n")
    assert read_files[1:] == [{"more.md"}]


def test_damaged_slides_stored_before_do_not_fail_the_next_upload(
    library, before_slides, read_files
):
    before_slides(broken_pptx=b"PK\x03\x04 cut off")
    read_files.clear()
    assert library.upload(note_md=NOTE)["status"] == "ready"
    assert marked(library) == {"broken.pptx"}
    library.upload(more_md=b"# Aliasing\n\nFrequencies fold back.\n")
    assert read_files == [{"note.md", "broken.pptx"}, {"more.md"}]


@pytest.mark.parametrize(
    "error",
    [
        office_preview.OfficePreviewBusy,
        office_preview.OfficePreviewTimeout,
        office_preview.OfficePreviewUnavailable,
        DocumentReaderBusyError,
        DocumentReaderStoppedError,
        DocumentTimeoutError,
    ],
)
def test_slides_stored_before_are_tried_again_after_a_reader_failed(
    library,
    before_slides,
    monkeypatch,
    error,
):
    before_slides(old_ppt=b"old")

    async def fail(*_args, **_kwargs):
        raise error("try again")

    async def render(*_args, **_kwargs):
        return slide_pdf(SAMPLING)

    monkeypatch.setattr(office_preview, "render_office_pdf", fail)
    assert library.upload(note_md=NOTE)["status"] == "ready"
    monkeypatch.setattr(office_preview, "render_office_pdf", render)
    library.upload(more_md=b"# Aliasing\n\nFrequencies fold back.\n")
    assert ("old.ppt", 1) in hits(library, "Nyquist frequency")


def test_a_stopped_task_does_not_lose_slides_stored_before(library, before_slides, monkeypatch):
    before_slides(lecture_pptx=deck(SAMPLING))

    async def cut(*_args, **_kwargs):
        raise RuntimeError("cut")

    with monkeypatch.context() as patch:
        patch.setattr(DocumentAdder, "process_new_documents", cut)
        assert library.upload(note_md=NOTE)["status"] == "error"
    library.upload(more_md=b"# Aliasing\n\nFrequencies fold back.\n")
    assert ("lecture.pptx", 1) in hits(library, "Nyquist frequency")
