"""A cited slide opens at that slide: parsed pages and preview pages both count every slide.

The deck has the slides that used to shift the numbers: blank, drawing only and hidden.
"""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

import asyncio
import io
from pathlib import Path
import shutil
import subprocess

from pptx import Presentation
from pptx.util import Inches
import pytest

from deeptutor.services.office_preview import (
    OfficePreviewConversionFailed,
    OfficePreviewInvalid,
    render_office_pdf,
)
from deeptutor.services.path_service import PathService
from deeptutor.services.rag import (
    attachment_parse_attempt,
    attachment_parse_status,
    search_attachment_chunks,
    submit_attachment_parse,
)
from deeptutor.services.rag.attachment_source import AttachmentParse, attachment_page_texts
from deeptutor.services.rag.attachment_store import LocalDiskAttachmentStore
from deeptutor.services.rag.attachments import _parsed_passages
from deeptutor.utils import pdf_backend
from deeptutor.utils.document_extractor import extract_text_from_bytes

SLIDES = 24
BLANK = {2, 5, SLIDES}
DRAWING = {3}
HIDDEN = {4, 5, 9}
TEXTLESS = BLANK | DRAWING
#: One word per slide, none contained in another.
WORDS = {n: f"topic{n:02d}" for n in range(1, SLIDES + 1) if n not in TEXTLESS}
PPTX = "application/vnd.openxmlformats-officedocument.presentationml.presentation"

needs_libreoffice = pytest.mark.skipif(
    shutil.which("soffice") is None, reason="needs LibreOffice, as in the production image"
)
pytestmark = pytest.mark.usefixtures("library_search")


def deck() -> bytes:
    presentation = Presentation()
    for number in range(1, SLIDES + 1):
        slide = presentation.slides.add_slide(presentation.slide_layouts[6])
        if number in DRAWING:
            slide.shapes.add_shape(1, 0, 0, Inches(2), Inches(2))
        elif number in WORDS:
            box = slide.shapes.add_textbox(0, 0, Inches(8), Inches(1))
            box.text_frame.text = f"{WORDS[number]} explains resonance in circuits"
        if number in HIDDEN:
            slide._element.set("show", "0")
    stream = io.BytesIO()
    presentation.save(stream)
    return stream.getvalue()


@pytest.fixture
def parse(tmp_path: Path, monkeypatch):
    paths = PathService(workspace_root=tmp_path / "data")
    store = LocalDiskAttachmentStore(tmp_path / "attachments")
    monkeypatch.setattr("deeptutor.services.rag.attachments.get_path_service", lambda: paths)
    monkeypatch.setattr(
        "deeptutor.services.rag.attachment_store.get_attachment_store", lambda: store
    )
    monkeypatch.setattr(
        "deeptutor.services.rag.attachment_source.get_attachment_store", lambda: store
    )
    monkeypatch.setattr(
        "deeptutor.services.ocr.get_ocr_service",
        lambda: pytest.fail("a slide without text is not a scanned page"),
    )

    async def run(content: bytes) -> dict:
        await store.put(
            session_id="s",
            attachment_id="deck",
            filename="deck.pptx",
            data=content,
            mime_type=PPTX,
        )
        status = await submit_attachment_parse(
            "s", "deck", filename="deck.pptx", content=content, media_type=PPTX
        )
        assert status is not None
        return status

    return run


def words_on(text: str) -> list[int]:
    squeezed = "".join(text.split())
    return [number for number, word in WORDS.items() if word in squeezed]


@pytest.mark.asyncio
async def test_a_slide_without_text_is_an_empty_page_that_was_read(parse) -> None:
    status = await parse(deck())
    assert (status["state"], status["page_count"], status["failure"]) == ("parsed", SLIDES, None)
    assert not status.get("unread_pages") and not status.get("ocr_pages")

    parsed = AttachmentParse("parsed", status["page_count"], status["request_id"])
    texts = await asyncio.to_thread(attachment_page_texts, "s", "deck", parsed)
    assert [number for number, text in enumerate(texts, 1) if text == ""] == sorted(TEXTLESS)
    assert [words_on(text or "") for text in texts] == [
        [number] if number in WORDS else [] for number in range(1, SLIDES + 1)
    ]
    passages = [(row["page_index"], row["text"]) for row in _parsed_passages("s", None)]
    assert [page + 1 for page, _text in passages] == sorted(WORDS)
    assert all(text.strip() for _page, text in passages)
    assert attachment_parse_attempt(attachment_parse_status("s", "deck"))["state"] == "parsed"


def test_text_of_the_whole_deck_names_the_slides_that_have_text() -> None:
    """Prompts and the library preview read this form; it has no entry for an empty slide."""
    text = extract_text_from_bytes("deck.pptx", deck())
    assert text.split("\n\n") == [
        f"--- Slide {number} ---\n{word} explains resonance in circuits"
        for number, word in WORDS.items()
    ]


@needs_libreoffice
@pytest.mark.asyncio
async def test_every_cited_slide_is_that_page_of_the_real_preview(parse, tmp_path: Path) -> None:
    content = deck()
    await parse(content)
    pdf = await render_office_pdf(content, "deck.pptx", tmp_path / "previews")
    pages = list(pdf_backend.page_texts(pdf))
    assert len(pages) == SLIDES
    for number, word in WORDS.items():
        [hit] = [
            hit for hit in search_attachment_chunks("s", word, top_k=SLIDES) if word in hit["text"]
        ]
        assert hit["page"] == number
        assert words_on(pages[hit["page"] - 1]) == [number]


@pytest.fixture(scope="module")
def old_deck(tmp_path_factory) -> bytes:
    folder = tmp_path_factory.mktemp("ppt")
    source = folder / "deck.pptx"
    source.write_bytes(deck())
    command = ["soffice", f"-env:UserInstallation={(folder / 'profile').as_uri()}", "--headless"]
    command += ["--convert-to", "ppt", "--outdir", str(folder), str(source)]
    subprocess.run(command, check=True, capture_output=True, timeout=100)
    return (folder / "deck.ppt").read_bytes()


@needs_libreoffice
@pytest.mark.asyncio
@pytest.mark.parametrize("new_format", [False, True])
async def test_an_old_ppt_is_parsed_from_a_pdf_with_every_slide(
    tmp_path: Path, old_deck: bytes, new_format: bool
) -> None:
    """The .ppt parser reads this PDF, and the preview shows the same one."""
    content = deck() if new_format else old_deck  # Some are new files under the old name.
    pdf = await render_office_pdf(content, "deck.ppt", tmp_path / "previews")
    assert [words_on(text) for text in pdf_backend.page_texts(pdf)] == [
        [number] if number in WORDS else [] for number in range(1, SLIDES + 1)
    ]


@needs_libreoffice
@pytest.mark.asyncio
@pytest.mark.parametrize("damage", ["half", "tail", "header", "page"])
async def test_a_damaged_ppt_is_not_converted_as_plain_text(
    tmp_path: Path, old_deck: bytes, damage: str
) -> None:
    content = {
        "half": old_deck[: len(old_deck) // 2],
        "tail": old_deck[:-3000],
        "header": bytes(512) + old_deck[512:],
        "page": b"<html><body>Please sign in to download the slides.</body></html>",
    }[damage]
    with pytest.raises((OfficePreviewInvalid, OfficePreviewConversionFailed)):
        await render_office_pdf(content, "deck.ppt", tmp_path / "previews")
