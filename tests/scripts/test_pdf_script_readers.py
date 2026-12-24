"""Exercise offline script adapters with native PDF work executed without a pool."""

import pytest

from deeptutor.utils import pdf_backend
from deeptutor.utils.pdf_backend import _worker
from scripts.book_meta_extract import _read_pdf
from scripts.book_meta_extract import main as book_meta_main
from scripts.catalog_outline_eval import OutlineReader
from tests._support.pdf_fixtures import PDFBuilder


@pytest.fixture
def synthetic_pdf(tmp_path, monkeypatch):
    monkeypatch.setattr(
        pdf_backend,
        "call",
        lambda operation, source, *args, **kwargs: _worker.execute(operation, source, *args),
    )
    builder = PDFBuilder()
    for index in range(5):
        builder.add_page().text((40, 60), f"Synthetic page {index}")
    builder.metadata = {"title": "Synthetic document"}
    builder.outline = [(1, "Synthetic start", 1), (1, "Synthetic end", 5)]
    path = tmp_path / "synthetic.pdf"
    builder.write(path)
    return path


def test_metadata_reader_keeps_front_back_indices(synthetic_pdf):
    pages, metadata, error = _read_pdf(synthetic_pdf, front=1, back=1)
    assert error is None
    assert len(pages) == 5
    assert pages[0].strip() == "Synthetic page 0"
    assert pages[1:4] == ["", "", ""]
    assert pages[4].strip() == "Synthetic page 4"
    assert metadata["title"] == "Synthetic document"


def test_outline_reader_preserves_one_based_pages(synthetic_pdf):
    assert OutlineReader._load(synthetic_pdf) == (
        5,
        [(1, "Synthetic start", 1), (1, "Synthetic end", 5)],
    )


def test_metadata_reader_retains_partial_page_errors(synthetic_pdf, monkeypatch):
    original = pdf_backend.page_text

    def read(source, index):
        if index == 4:
            raise ValueError("synthetic unreadable page")
        return original(source, index)

    monkeypatch.setattr(pdf_backend, "page_text", read)
    pages, metadata, error = _read_pdf(synthetic_pdf, front=1, back=1)
    assert pages[0].strip() == "Synthetic page 0"
    assert pages[4] == ""
    assert metadata["title"] == "Synthetic document"
    assert error == "page read failed: ValueError"


@pytest.mark.parametrize("missing", ["--source-root", "--ocr-cache"])
def test_book_meta_directories_must_be_named(tmp_path, capsys, missing):
    names = [name for name in ("--plan", "--out", "--source-root", "--ocr-cache") if name != missing]
    with pytest.raises(SystemExit):
        book_meta_main([part for name in names for part in (name, str(tmp_path))])
    assert f"required: {missing}" in capsys.readouterr().err
